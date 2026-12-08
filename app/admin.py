"""POC admin: JSON endpoints plus one plain page. Not an owner dashboard (decision 8).
All of it sits behind HTTP Basic with ADMIN_API_KEY as the password."""
import html
import json
import logging
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import access, clock, enrollment, knowledge, messenger, roster, scheduler
from app.ai import get_ai
from app.config import get_settings
from app.context import Ctx
from app.db import Base, get_session
from app.models import (
    Company, DecisionLog, Discrepancy, Document, EnrollmentLink, Event, Group, KnowledgeItem, Membership,
    Outbox, Person, PendingAction, RetrievalLog, ReviewItem, Task, TaskHistory, Team,
)
from app.policy import Policy
from app.telegram import TelegramError

security = HTTPBasic()
log = logging.getLogger("admin")


def require_admin(credentials: HTTPBasicCredentials = Depends(security)) -> None:
    key = get_settings().admin_api_key
    if key == "change-me" or not secrets.compare_digest(credentials.password.encode(), key.encode()):
        raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Basic"})


def same_origin_only(request: Request) -> None:
    """A browser resends Basic credentials on any request, so a page on another site could
    otherwise press the admin page's buttons. curl sends neither header and is unaffected."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    if site not in (None, "same-origin", "none") or (
        origin and urlsplit(origin).netloc != request.headers.get("host")
    ):
        raise HTTPException(403, "cross-site request refused")


router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin), Depends(same_origin_only)])


def _company(session: Session, company_id: str) -> Company:
    company = session.get(Company, company_id)
    if company is None:
        raise HTTPException(404)
    return company


def _person(session: Session, company_id: str, person_id: str) -> Person:
    person = session.get(Person, person_id)
    if person is None or person.company_id != company_id:
        raise HTTPException(404)
    return person


class GroupMap(BaseModel):
    chat_id: str | int  # Telegram number or WhatsApp "...@g.us"; stored as text
    team_names: list[str]
    title: str = ""  # chat app: for a group the bot has not seen yet


class CompanyIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    timezone: str = "Asia/Kolkata"
    consent: bool = False  # the owner agreed to message recording (A5)


class TeamIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


TeamRole = Literal["worker", "supervisor"]


class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    is_owner: bool = False
    is_admin: bool = False
    roles: dict[str, TeamRole] = Field(default_factory=dict)  # team name -> role


class ChatAccount(BaseModel):
    username: str = Field(min_length=1, max_length=64)


class SafetyKeywords(BaseModel):
    keywords: list[str] = Field(max_length=200)


class PersonPatch(BaseModel):
    """Only the fields sent change. roles replaces the whole set: a team left out is removed."""
    is_owner: bool | None = None
    is_admin: bool | None = None
    roles: dict[str, TeamRole] | None = None


def _person_json(person: Person, teams: dict[str, str]) -> dict:
    return {
        "id": person.id, "name": person.name, "status": person.status,
        "is_owner": person.is_owner, "is_admin": person.is_admin,
        "telegram_linked": person.telegram_user_id is not None,
        "chat_user_id": person.telegram_user_id,  # the chat app account, for its dashboard
        "roles": {teams[m.team_id]: m.role for m in person.memberships},
    }


def _team_ids(session: Session, company_id: str) -> dict[str, str]:
    return {t.name: t.id for t in session.scalars(select(Team).where(Team.company_id == company_id))}


def _set_roles(session: Session, person: Person, roles: dict[str, str]) -> None:
    """Edited in place: a delete and an insert of the same team in one flush would
    collide on the unique (person, team) pair."""
    teams = _team_ids(session, person.company_id)
    unknown = [n for n in roles if n not in teams]
    if unknown:
        raise HTTPException(422, f"unknown teams: {', '.join(unknown)}")
    wanted = {teams[name]: role for name, role in roles.items()}
    for membership in list(person.memberships):
        if membership.team_id in wanted:
            membership.role = wanted.pop(membership.team_id)
        else:
            person.memberships.remove(membership)
    for team_id, role in wanted.items():
        person.memberships.append(Membership(
            company_id=person.company_id, person_id=person.id, team_id=team_id, role=role))


def _keep_an_owner(session: Session, person: Person) -> None:
    """Safety alerts and escalations fall back to the owner, so one must stay active."""
    others = session.scalar(select(func.count()).select_from(Person).where(
        Person.company_id == person.company_id, Person.id != person.id,
        Person.is_owner.is_(True), Person.status == "active",
    ))
    if person.is_owner and person.status == "active" and not others:
        raise HTTPException(409, f"{person.name} is the owner. Make someone else the owner first.")


def _current_owner(session: Session, company_id: str, but: str | None = None) -> Person | None:
    return session.scalar(select(Person).where(
        Person.company_id == company_id, Person.is_owner.is_(True), Person.status != "inactive",
        Person.id != but,
    ))


def _make_owner(session: Session, person: Person) -> None:
    """One owner per company in the POC: making someone the owner hands it over, so the
    previous owner stops being one in the same step."""
    previous = _current_owner(session, person.company_id, but=person.id)
    if previous is not None and person.status != "active":
        # The owner gets safety alerts and escalations, so it moves only to someone who can receive them.
        raise HTTPException(409, f"{person.name} must join and be approved before taking over from {previous.name}")
    for other in session.scalars(select(Person).where(
        Person.company_id == person.company_id, Person.id != person.id, Person.is_owner.is_(True),
    )):
        other.is_owner = False
    person.is_owner = True
    person.memberships.clear()  # the owner is above every team, never a worker or supervisor in one


def _no_roles_for_owner(roles: dict) -> None:
    if roles:
        raise HTTPException(422, "The owner has no team role: they already see and run every team.")


def _shared_first_name(session: Session, person: Person) -> str | None:
    """The bot matches a full or first name only when it is unique, so say so now."""
    first = person.name.split()[0].lower()
    clash = [p.name for p in session.scalars(select(Person).where(
        Person.company_id == person.company_id, Person.id != person.id, Person.status != "inactive",
    )) if p.name.split()[0].lower() == first]
    if not clash:
        return None
    return (f"{', '.join(clash)} has the same first name. Messages that use only "
            f"'{person.name.split()[0]}' will get a question back instead of a task.")


@router.get("/{company_id}/people")
def list_people(company_id: str, session: Session = Depends(get_session)):
    _company(session, company_id)
    names = {v: k for k, v in _team_ids(session, company_id).items()}
    people = session.scalars(select(Person).where(Person.company_id == company_id).order_by(Person.name))
    return [_person_json(p, names) for p in people]


@router.post("/{company_id}/people")
def add_person(company_id: str, body: PersonIn, session: Session = Depends(get_session)):
    _company(session, company_id)
    name = " ".join(body.name.split())
    if not name:
        raise HTTPException(422, "name is empty")
    taken = session.scalar(select(Person.id).where(
        Person.company_id == company_id, func.lower(Person.name) == name.lower()))
    if taken:
        raise HTTPException(409, f"{name} is already on the roster")
    if body.is_owner and (owner := _current_owner(session, company_id)):
        raise HTTPException(409, f"{owner.name} is already the owner. There is one owner: once {name} "
                                 "has joined, use Make owner in their row to hand it over.")
    if body.is_owner:
        _no_roles_for_owner(body.roles)
    person = Person(company_id=company_id, name=name, is_owner=body.is_owner,
                    is_admin=body.is_admin, status="invited", memberships=[])
    session.add(person)
    session.flush()
    _set_roles(session, person, body.roles)
    session.commit()
    names = {v: k for k, v in _team_ids(session, company_id).items()}
    return {**_person_json(person, names), "warning": _shared_first_name(session, person)}


@router.patch("/{company_id}/people/{person_id}")
def edit_person(company_id: str, person_id: str, body: PersonPatch,
                session: Session = Depends(get_session)):
    person = _person(session, company_id, person_id)
    if body.is_owner is False:
        _keep_an_owner(session, person)
        person.is_owner = False
    elif body.is_owner:
        _make_owner(session, person)
    if body.is_admin is not None:
        person.is_admin = body.is_admin
    if body.roles is not None:
        if person.is_owner:
            _no_roles_for_owner(body.roles)
        _set_roles(session, person, body.roles)
    session.commit()
    names = {v: k for k, v in _team_ids(session, company_id).items()}
    return _person_json(person, names)


@router.post("/{company_id}/people/{person_id}/link")
def create_link(company_id: str, person_id: str, session: Session = Depends(get_session)):
    person = _person(session, company_id, person_id)
    if person.status != "invited":
        raise HTTPException(409, "a start link is only for someone who has not joined yet")
    link = enrollment.create_link(session, person)
    session.commit()
    return {"link": link}


@router.post("/{company_id}/people/{person_id}/chat-account")
def link_chat_account(company_id: str, person_id: str, body: ChatAccount,
                      session: Session = Depends(get_session)):
    """Chat app only: link the person to their account by username. They are active at once
    and get the welcome message from the assistant, with no start link to tap."""
    person = _person(session, company_id, person_id)
    if person.status == "inactive":
        raise HTTPException(409, f"{person.name} is deactivated: reactivate them first")
    client = messenger.get_client()
    if not hasattr(client, "resolve_username"):
        raise HTTPException(409, "linking by username is only for the chat app; use a start link")
    username = body.username.strip().lstrip("@")
    try:
        user = client.resolve_username(username)
    except TelegramError as error:
        if error.status == 400:
            raise HTTPException(404, f"no chat app account is called @{username}")
        raise HTTPException(502, f"the chat app refused: {error}")
    except Exception:
        raise HTTPException(502, "the chat app could not be reached")
    try:
        enrollment.link_account(session, person, str(user["id"]))
    except ValueError as error:
        raise HTTPException(409, f"@{username}: {error}")
    session.commit()
    names = {v: k for k, v in _team_ids(session, company_id).items()}
    return _person_json(person, names)


@router.post("/{company_id}/people/{person_id}/approve")
def approve(company_id: str, person_id: str, session: Session = Depends(get_session)):
    person = _person(session, company_id, person_id)
    if person.status != "pending":
        raise HTTPException(409, "person has not used a start link")
    enrollment.approve(session, person)
    session.commit()
    return {"status": person.status}


@router.post("/{company_id}/people/{person_id}/deactivate")
def deactivate(company_id: str, person_id: str, session: Session = Depends(get_session)):
    """Removes access, not records: tasks, history and messages stay (decision 13).
    Also how a pending person is turned away."""
    person = _person(session, company_id, person_id)
    _keep_an_owner(session, person)
    person.status = "inactive"
    session.commit()
    return {"status": person.status}


def _records_of(session: Session, person: Person) -> list[str]:
    """Tables, other than roles and start links, that still point at this person."""
    found = []
    for table in Base.metadata.sorted_tables:
        if table.name in ("people", "memberships", "enrollment_links"):
            continue
        for column in table.columns:
            if any(fk.column.table.name == "people" for fk in column.foreign_keys):
                if session.scalar(select(func.count()).select_from(table).where(column == person.id)):
                    found.append(table.name)
                    break
    return found


@router.delete("/{company_id}/people/{person_id}")
def delete_person(company_id: str, person_id: str, session: Session = Depends(get_session)):
    """Only for someone added by mistake or never used. Anyone with tasks, messages or log
    entries is deactivated instead, so history stays whole (brief 3.1, decision 13)."""
    person = _person(session, company_id, person_id)
    if person.is_owner:
        raise HTTPException(409, f"{person.name} is the owner. Change the owner first.")
    records = _records_of(session, person)
    if records:
        raise HTTPException(409, f"{person.name} already has history ({', '.join(records)}), "
                                 "so they cannot be deleted. Use Deactivate: access ends, history stays.")
    session.execute(delete(EnrollmentLink).where(EnrollmentLink.person_id == person.id))
    session.execute(delete(Membership).where(Membership.person_id == person.id))
    session.expunge(person)
    session.execute(delete(Person).where(Person.id == person.id))
    session.commit()
    return {"deleted": person_id}


@router.post("/{company_id}/people/{person_id}/reactivate")
def reactivate(company_id: str, person_id: str, session: Session = Depends(get_session)):
    """Someone who had linked Telegram gets access back at once; anyone else needs a new link."""
    person = _person(session, company_id, person_id)
    if person.status != "inactive":
        raise HTTPException(409, "person is not deactivated")
    person.status = "active" if person.telegram_user_id is not None else "invited"
    if person.is_owner and _current_owner(session, company_id, but=person.id):
        person.is_owner = False  # someone took over while they were away; there is one owner
    session.commit()
    return {"status": person.status}


STARTER_CONFIG = Path(__file__).resolve().parent.parent / "config" / "demo_company.yaml"
STARTER_KEYS = ("safety", "authority", "restricted_question_categories", "noise_phrases", "group_replies",
                "confirmation")


def starter_policy() -> dict:
    """A new company's policy: the demo company's safety, authority and group settings (with
    none, a fire would alert nobody: decision 9 has no built-in list), and the default timers,
    not the demo's one-minute ones. Every value can be changed later."""
    with open(STARTER_CONFIG) as handle:
        demo = (yaml.safe_load(handle) or {}).get("policy") or {}
    return Policy.model_validate({k: demo[k] for k in STARTER_KEYS if k in demo}).model_dump()


@router.post("/companies")
def create_company(body: CompanyIn, session: Session = Depends(get_session)):
    """A company made from the chat app's dashboard, when its admin signs up."""
    try:
        ZoneInfo(body.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, f"unknown timezone {body.timezone}")
    company = Company(name=" ".join(body.name.split()), timezone=body.timezone, policy=starter_policy(),
                      consent_at=datetime.now(timezone.utc) if body.consent else None)
    session.add(company)
    session.commit()
    return {"id": company.id, "name": company.name}


@router.post("/{company_id}/teams")
def create_team(company_id: str, body: TeamIn, session: Session = Depends(get_session)):
    """A team, or the one already called that (any case)."""
    _company(session, company_id)
    name = " ".join(body.name.split())
    team = session.scalar(select(Team).where(Team.company_id == company_id, func.lower(Team.name) == name.lower()))
    if team is None:
        team = Team(company_id=company_id, name=name)
        session.add(team)
        session.commit()
    return {"id": team.id, "name": team.name}


@router.post("/{company_id}/groups")
def map_group(company_id: str, body: GroupMap, session: Session = Depends(get_session)):
    group = session.scalar(select(Group).where(Group.chat_id == str(body.chat_id)))
    if group is None and messenger.is_chat_app():
        # Made from the chat app's dashboard: it may be mapped before the bot has heard of it.
        group = Group(chat_id=str(body.chat_id), title=body.title, team_ids=[])
        session.add(group)
    if group is None or group.company_id not in (None, company_id):
        raise HTTPException(404)
    teams = {t.name: t.id for t in session.scalars(select(Team).where(Team.company_id == company_id))}
    unknown = [n for n in body.team_names if n not in teams]
    if unknown:
        raise HTTPException(422, f"unknown teams: {', '.join(unknown)}")
    group.company_id = company_id
    group.team_ids = [teams[n] for n in body.team_names]
    session.commit()
    if messenger.is_chat_app():
        # Chat app: the group's members get this team's roles now (admins as supervisors).
        try:
            roster.sync_roles(session, _company(session, company_id), messenger.get_client())
            session.commit()
        except Exception:
            session.rollback()  # the worker's periodic check will set them
            log.warning("could not read the group's members yet", exc_info=True)
    return {"ok": True}


@router.post("/{company_id}/consent")
def record_consent(company_id: str, session: Session = Depends(get_session)):
    company = _company(session, company_id)
    company.consent_at = clock.now(session)
    session.commit()
    return {"consent_at": company.consent_at}


def _safety_json(policy: Policy) -> dict:
    return {"keywords": policy.safety.keywords, "categories": policy.safety.categories,
            "recipients": policy.safety.recipients}


@router.get("/{company_id}/safety")
def get_safety(company_id: str, session: Session = Depends(get_session)):
    return _safety_json(Policy.model_validate(_company(session, company_id).policy or {}))


@router.put("/{company_id}/safety/keywords")
def set_safety_keywords(company_id: str, body: SafetyKeywords, session: Session = Depends(get_session)):
    """Replaces the whole list. Keywords match as substrings, so a very short one would alert
    on ordinary chat."""
    company = _company(session, company_id)
    keywords, seen = [], set()
    for word in body.keywords:
        word = " ".join(word.split())
        if not word or word.casefold() in seen:
            continue
        if not 3 <= len(word) <= 100:
            raise HTTPException(422, f'"{word}" must be 3 to 100 characters')
        seen.add(word.casefold())
        keywords.append(word)
    policy = Policy.model_validate(company.policy or {})
    policy.safety.keywords = keywords
    company.policy = policy.model_dump()  # a new dict, so the JSONB change is saved
    session.commit()
    return _safety_json(policy)


@router.post("/{company_id}/documents")
async def upload_document(
    company_id: str, uploader_id: str = Form(...), owner_team: str | None = Form(None),
    file: UploadFile = File(...), session: Session = Depends(get_session),
):
    """Admin upload route. Stored as unconfirmed, like any other upload."""
    company, uploader = _company(session, company_id), _person(session, company_id, uploader_id)
    if not access.can_upload(uploader):
        raise HTTPException(403)
    ctx = Ctx(session, get_ai(), company, uploader)
    team = ctx.team_named(owner_team) if owner_team else None
    document = knowledge.intake_document(
        ctx, await file.read(), file.content_type or "application/pdf", file.filename or "document",
        uploader, team.id if team else None,
    )
    if document is None:
        raise HTTPException(422, "unreadable file")
    session.commit()
    return {"document_id": document.id, "version": document.version, "status": document.status}


@router.post("/clock/advance")
def advance_clock(minutes: float, session: Session = Depends(get_session)):
    try:
        value = clock.advance(session, minutes)
    except ValueError as error:
        raise HTTPException(409, str(error))
    session.commit()
    return {"now": value}


@router.post("/{company_id}/scheduler/tick")
def run_tick(company_id: str, session: Session = Depends(get_session)):
    _company(session, company_id)
    scheduler.tick(session, get_ai())
    return {"ok": True}


@router.post("/{company_id}/rollup")
def run_rollup(company_id: str, session: Session = Depends(get_session)):
    counts = scheduler.rollup(Ctx(session, get_ai(), _company(session, company_id)))
    session.commit()
    return counts


def metrics_for(session: Session, company_id: str) -> dict:
    """Section 8A's team numbers: tier mix, cost and response time from the decision log."""
    rows = session.execute(
        select(DecisionLog.tier, func.count(), func.sum(DecisionLog.cost_usd), func.avg(DecisionLog.latency_ms))
        .where(DecisionLog.company_id == company_id, DecisionLog.model.is_not(None))
        .group_by(DecisionLog.tier)
    ).all()
    events = session.scalar(select(func.count()).select_from(Event).where(Event.company_id == company_id)) or 0
    routed = session.scalar(select(func.count()).select_from(DecisionLog).where(
        DecisionLog.company_id == company_id, DecisionLog.step == "route", DecisionLog.outcome == "noise")) or 0
    cost = sum(r[2] or 0 for r in rows)
    return {
        "events": events, "handled_without_model": routed,
        "model_calls_by_tier": {str(r[0]): r[1] for r in rows},
        "avg_latency_ms_by_tier": {str(r[0]): round(r[3] or 0) for r in rows},
        "total_cost_usd": round(cost, 6),
        "cost_per_event_usd": round(cost / events, 6) if events else 0,
    }


@router.get("/{company_id}/metrics")
def metrics(company_id: str, session: Session = Depends(get_session)):
    _company(session, company_id)
    return metrics_for(session, company_id)


def _cell(value) -> str:
    if value is None or value == [] or value == {}:
        return '<span class="muted">-</span>'
    if isinstance(value, bool):
        value = "yes" if value else "no"
    elif isinstance(value, datetime):
        value = f"{value:%Y-%m-%d %H:%M}"
    return html.escape(str(value))


def _table(title: str, headers: list[str], rows: list[list], open_: bool = True) -> str:
    """A collapsible card. The heading stays a bare <h2> because tests split the page on it."""
    head = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{_cell(c)}</td>" for c in row) + "</tr>" for row in rows) \
        or f'<tr><td colspan="{len(headers)}" class="empty">Nothing yet</td></tr>'
    return (f'<details class="card"{" open" if open_ else ""}><summary><h2>{html.escape(title)} '
            f'<span class="count">{len(rows)}</span></h2></summary><div class="scroll"><table class="paged">'
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div></details>")


def _metric_tiles(m: dict) -> str:
    def by_tier(values: dict, unit: str = "") -> str:
        return ", ".join(f"T{tier}: {v:,}{unit}" for tier, v in sorted(values.items())) or "-"

    tiles = [
        ("Events", f"{m['events']:,}"),
        ("Handled without model", f"{m['handled_without_model']:,}"),
        ("Model calls by tier", by_tier(m["model_calls_by_tier"])),
        ("Avg latency", by_tier(m["avg_latency_ms_by_tier"], " ms")),
        ("Total cost", f"${m['total_cost_usd']:.4f}"),
        ("Cost per event", f"${m['cost_per_event_usd']:.6f}"),
    ]
    return '<section class="card"><h2>Metrics</h2><div class="tiles">' + "".join(
        f'<div class="tile"><div class="label">{html.escape(label)}</div>'
        f'<div class="value">{html.escape(value)}</div></div>' for label, value in tiles) + "</div></section>"


PAGE_STYLE = """<meta name="viewport" content="width=device-width,initial-scale=1"><style>
:root{--bg:#f4f6f9;--card:#fff;--text:#1f2328;--muted:#656d76;--line:#e3e6ea;--head:#f8f9fb;
--accent:#2563eb;--accent-soft:#e8f0fe;--danger:#c62828;--warn:#8a5a00;--warn-bg:#fff6e0;--ok:#1a7f37;--ok-bg:#e6f4ea}
*{box-sizing:border-box}
body{font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;background:var(--bg);color:var(--text)}
main{max-width:1600px;margin:0 auto;padding:20px 16px 48px}
.top{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px;margin-bottom:16px}
h1{font-size:22px;margin:0 0 2px}
h2{font-size:16px;margin:0;display:inline-flex;align-items:center;gap:8px}
.muted{color:var(--muted)}
code{font:12px ui-monospace,monospace;background:var(--head);border:1px solid var(--line);border-radius:4px;padding:1px 5px}
.clock{background:var(--card);border:1px solid var(--line);border-radius:999px;padding:6px 14px;font-weight:600}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin-bottom:16px;
box-shadow:0 1px 2px rgba(0,0,0,.04)}
section.card>h2{margin-bottom:12px}
details.card{padding:0}
details.card>summary{padding:14px 16px;cursor:pointer;list-style:none;user-select:none}
details.card>summary::-webkit-details-marker{display:none}
details.card>summary::before{content:"\\25B8";display:inline-block;width:1.2em;color:var(--muted);transition:transform .15s}
details.card[open]>summary::before{transform:rotate(90deg)}
details.card .scroll{padding:0 16px 16px}
.count{font-size:12px;font-weight:600;background:var(--head);border:1px solid var(--line);border-radius:999px;
padding:0 8px;color:var(--muted)}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%}
th,td{border-bottom:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:middle}
td{max-width:36em;overflow-wrap:anywhere}
th{background:var(--head);font-size:12px;text-transform:uppercase;letter-spacing:.03em;color:var(--muted);
font-weight:600;white-space:nowrap}
tbody tr:hover td{background:#fafbfc}
td.empty{text-align:center;color:var(--muted);padding:16px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}
.tile{border:1px solid var(--line);border-radius:8px;padding:12px 14px;background:var(--head)}
.tile .label{font-size:12px;color:var(--muted)}
.tile .value{font-size:20px;font-weight:650;margin-top:4px}
.banner{background:var(--warn-bg);border:1px solid #f0c36d;color:var(--warn);border-radius:8px;padding:10px 14px;
margin-bottom:12px;font-weight:600}
.badge{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap}
.badge.active{background:var(--ok-bg);color:var(--ok)}
.badge.invited{background:var(--accent-soft);color:var(--accent)}
.badge.pending{background:var(--warn-bg);color:var(--warn)}
.badge.inactive{background:#eceef1;color:var(--muted)}
tr.waiting td{background:var(--warn-bg)}
tr.inactive td{color:var(--muted)}
td.name{font-weight:600;white-space:nowrap}
form.add{display:flex;flex-wrap:wrap;gap:10px 14px;align-items:flex-end;padding:12px;margin-bottom:12px;
border:1px dashed #cfd4da;border-radius:8px;background:var(--head)}
form.add>b{width:100%}
form.add[hidden]{display:none}
#add-roles{display:contents}
.field{display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--muted)}
.check{display:flex;align-items:center;gap:6px;height:32px}
input,select{font:inherit;color:inherit;background:var(--card);border:1px solid #cfd4da;border-radius:6px;
padding:4px 8px;height:32px}
input[type=checkbox]{width:16px;height:16px;padding:0;accent-color:var(--accent);cursor:pointer}
select{cursor:pointer}
select.set{border-color:var(--accent);background:var(--accent-soft);color:var(--accent);font-weight:600}
input:focus-visible,select:focus-visible,button:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
button{font:inherit;font-size:13px;font-weight:550;cursor:pointer;border-radius:6px;padding:4px 12px;height:32px;
border:1px solid #cfd4da;background:var(--card);color:var(--text);white-space:nowrap}
button:hover{background:var(--head)}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
button.primary:hover{background:#1d4fd8}
button.danger{color:var(--danger);border-color:#efc2c2}
button.danger:hover{background:#fdecec}
.actions{display:flex;flex-wrap:nowrap;gap:6px;align-items:center}
.actions button{flex:none;white-space:nowrap}
.note{min-height:1.2em;margin:0 0 8px;color:var(--ok)}.bad{color:var(--danger)}
input.link{width:22em;max-width:100%;font:12px ui-monospace,monospace}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px}
.chip{display:inline-flex;align-items:center;gap:4px;padding:2px 4px 2px 12px;border-radius:999px;
background:#fdecec;color:var(--danger);font-weight:600;border:1px solid #efc2c2}
.chip button{height:24px;width:24px;padding:0;border:0;background:none;color:inherit;border-radius:999px;font-size:16px}
.chip button:hover{background:#f8d4d4}
form.inline{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
form.inline input{width:18em;max-width:100%}
.pager{display:flex;gap:8px;align-items:center;justify-content:flex-end;padding-top:10px;color:var(--muted);font-size:13px}
details.card .pager{padding:0 16px 14px}
button:disabled{opacity:.45;cursor:default;background:var(--card)}</style>"""

# Client-side paging, so the page HTML (and anything reading it) keeps every row.
PAGER_SCRIPT = """<script>
(() => {
  const SIZE = 5;
  // Safe to call again after a table is re-rendered: the current page is kept.
  window.paginate = (table) => {
    const rows = [...(table.tBodies[0] || {rows: []}).rows].filter(r => !r.querySelector('td.empty'));
    const holder = table.closest('.scroll') || table;
    let nav = holder.nextElementSibling;
    if (!nav || !nav.classList.contains('pager')) {
      nav = Object.assign(document.createElement('div'), {className: 'pager'});
      holder.after(nav);
    }
    const pages = Math.max(1, Math.ceil(rows.length / SIZE));
    let page = Math.min(+(table.dataset.page || 0), pages - 1);
    const button = (text, step) => Object.assign(document.createElement('button'),
      {type: 'button', textContent: text, onclick: () => { page += step; show(); }});
    const prev = button('\\u2039 Prev', -1), next = button('Next \\u203a', 1);
    const info = document.createElement('span');
    nav.replaceChildren(prev, info, next);
    nav.hidden = !rows.length;
    function show() {
      table.dataset.page = page;
      rows.forEach((row, i) => { row.hidden = Math.floor(i / SIZE) !== page; });
      info.textContent = `${page * SIZE + 1}-${Math.min(rows.length, (page + 1) * SIZE)} of ${rows.length}`;
      prev.disabled = page === 0;
      next.disabled = page >= pages - 1;
    }
    show();
  };
  document.addEventListener('DOMContentLoaded',
    () => document.querySelectorAll('table.paged').forEach(window.paginate));
})();
</script>"""

PEOPLE_SECTION = """<section class="card"><h2>People</h2>
<div id="pending-banner" class="banner" hidden></div>
<form id="add-owner" class="add" hidden><b>Add owner</b>
<label class="field">Name<input name="name" placeholder="Business owner's full name" required maxlength="200"></label>
<label class="check"><input type="checkbox" name="is_admin" checked> Admin</label>
<button class="primary">Add owner and make start link</button>
<span class="muted">The owner has no team role: they see every team, assign to anyone and get every alert.</span></form>
<form id="change-owner" class="add" hidden><b>Change owner</b>
<label class="field">New owner<select name="person"></select></label>
<button class="primary">Make owner</button>
<span id="change-owner-note" class="muted"></span></form>
<form id="add-person" class="add"><b>Add person</b>
<label class="field">Name<input name="name" placeholder="Full name" required maxlength="200"></label>
<span id="add-roles"></span>
<label class="check"><input type="checkbox" name="is_admin"> Admin</label>
<button class="primary">Add and make start link</button></form>
<p id="people-status" class="note" role="status"></p>
<div class="scroll"><table id="people-table" class="paged"></table></div></section>"""

# Built with textContent only, never innerHTML, so a name cannot inject markup.
PEOPLE_SCRIPT = """<script>
(() => {
  const data = JSON.parse(document.getElementById('people-data').textContent);
  const base = '/admin/' + data.company_id;
  const links = {};  // person id -> start link, kept across refreshes
  const pageTitle = document.title;
  let shown = '';
  const statusLine = document.getElementById('people-status');
  const el = (tag, props, ...kids) => {
    const node = Object.assign(document.createElement(tag), props || {});
    node.append(...kids);
    return node;
  };
  const say = (text, bad) => { statusLine.textContent = text; statusLine.className = bad ? 'note bad' : 'note'; };

  async function call(method, path, body) {
    const response = await fetch(base + path, {
      method, headers: {'content-type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const out = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = out.detail;
      throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail || response.statusText));
    }
    return out;
  }

  async function act(work, done) {
    try {
      const out = await work();
      if (done) say(typeof done === 'function' ? done(out) : done);
      await refresh(true);
    } catch (error) {
      say(error.message, true);
    }
  }

  function roleSelect(team, current) {
    const select = el('select', {title: team});
    select.dataset.team = team;
    for (const [value, label] of [['', '-'], ['worker', 'worker'], ['supervisor', 'supervisor']]) {
      select.append(el('option', {value, textContent: label, selected: value === (current || '')}));
    }
    const mark = () => select.classList.toggle('set', !!select.value);
    select.addEventListener('change', mark);
    mark();
    return select;
  }

  function rolesFrom(container) {
    const roles = {};
    for (const select of container.querySelectorAll('select[data-team]')) {
      if (select.value) roles[select.dataset.team] = select.value;
    }
    return roles;
  }

  const STATUS = {
    invited: 'Invited: needs a start link',
    pending: 'Pressed Start: waiting for approval',
    active: 'Active',
    inactive: 'Deactivated',
  };

  function actions(person) {
    const box = el('div', {className: 'actions'});
    const cell = el('td', {}, box);
    const button = (label, work, done, ask, kind) => {
      const node = el('button', {type: 'button', textContent: label, className: kind || ''});
      node.onclick = () => { if (!ask || confirm(ask)) act(work, done); };
      box.append(node);
    };
    if (data.chat_app && person.status === 'invited') {
      // Chat app: people join by signing up there; roles come from the groups they are in.
      box.append(el('span', {className: 'muted', textContent: 'Joins by signing up in the chat app'}));
    }
    if (person.status === 'invited' && !data.chat_app) {
      button(links[person.id] ? 'New link' : 'Make start link',
             async () => { links[person.id] = (await call('POST', `/people/${person.id}/link`)).link; },
             `Link ready for ${person.name}. Copy it and send it to them.`, '', links[person.id] ? '' : 'primary');
      if (links[person.id]) {
        const field = el('input', {className: 'link', readOnly: true, value: links[person.id]});
        const copy = el('button', {type: 'button', textContent: 'Copy', className: 'primary'});
        copy.onclick = async () => {
          try { await navigator.clipboard.writeText(field.value); }
          catch (error) { field.select(); document.execCommand('copy'); }
          say(`Copied. Send it to ${person.name}: it works once and expires in ${data.link_hours} hours.`);
        };
        box.append(field, copy);
      }
    }
    if (person.status === 'pending') {
      button('Approve', () => call('POST', `/people/${person.id}/approve`),
             `${person.name} is approved and gets a welcome message.`, '', 'primary');
      button('Reject', () => call('POST', `/people/${person.id}/deactivate`), `${person.name} was turned away.`,
             `Turn ${person.name} away? You can reactivate them later.`, 'danger');
    }
    if (person.status === 'active' || person.status === 'invited') {
      button('Deactivate', () => call('POST', `/people/${person.id}/deactivate`),
             `${person.name} no longer has access. Their tasks and history are kept.`,
             `Remove ${person.name}'s access? Their tasks and history are kept, and you can reactivate them.`,
             'danger');
    }
    if (person.status === 'inactive') {
      button('Reactivate', () => call('POST', `/people/${person.id}/reactivate`),
             (out) => out.status === 'active' ? `${person.name} has access again.`
                                              : `${person.name} needs a new start link.`,
             person.telegram_linked ? `Give ${person.name} access again straight away?` : '');
    }
    // No delete button: removing someone is Deactivate, which keeps their history.
    return cell;
  }

  function row(person) {
    const tr = el('tr', {className: {pending: 'waiting', inactive: 'inactive'}[person.status] || ''});
    tr.append(el('td', {className: 'name', textContent: person.name}),
              el('td', {}, el('span', {className: 'badge ' + person.status,
                                       textContent: STATUS[person.status] || person.status})));
    if (person.is_owner) {  // above every team, so no per-team role
      tr.append(el('td', {colSpan: data.teams.length, className: 'muted', textContent: 'Owner (all teams)'}));
    } else {
      for (const team of data.teams) {
        const select = roleSelect(team, person.roles[team]);
        select.onchange = () => act(() => call('PATCH', `/people/${person.id}`, {roles: rolesFrom(tr)}),
                                    `Saved ${person.name}'s roles.`);
        tr.append(el('td', {}, select));
      }
    }
    const admin = el('input', {type: 'checkbox', checked: person.is_admin});
    admin.onchange = () => act(() => call('PATCH', `/people/${person.id}`, {is_admin: admin.checked}),
                               `Saved ${person.name}.`);
    tr.append(el('td', {}, admin), ownerCell(person, owner));
    tr.append(actions(person));
    return tr;
  }

  // One owner per company: the owner's row says so, and anyone else active can take it over.
  function ownerCell(person, owner) {
    const cell = el('td', {});
    if (person.is_owner) {
      cell.append(el('span', {className: 'badge active', textContent: 'Owner'}));
    } else if (person.status === 'active' || (!owner && person.status !== 'inactive')) {
      const roles = Object.keys(person.roles).length ? ' Their team roles are removed.' : '';
      const ask = owner
        ? `Make ${person.name} the owner? ${owner.name} stops being the owner. The owner sees every record.${roles}`
        : `Make ${person.name} the owner? The owner sees every record.${roles}`;
      const node = el('button', {type: 'button', textContent: 'Make owner'});
      node.onclick = () => { if (confirm(ask)) act(() => call('PATCH', `/people/${person.id}`, {is_owner: true}),
                                                  `${person.name} is now the owner.`); };
      cell.append(node);
    }
    return cell;
  }

  let owner = null;

  function render(people) {
    owner = people.find(p => p.is_owner && p.status !== 'inactive') || null;
    // A new owner can be added only while the company has none; after that it is handed over
    // to someone who has joined, so the owner's alerts always reach a person.
    ownerForm.hidden = !!owner;
    changeForm.hidden = !owner;
    const candidates = people.filter(p => p.status === 'active' && !p.is_owner);
    const pick = changeForm.querySelector('[name=person]');
    pick.replaceChildren(...candidates.map(p => el('option', {value: p.id, textContent: p.name})));
    changeForm.querySelector('button').disabled = !candidates.length;
    document.getElementById('change-owner-note').textContent = owner
      ? `Current owner: ${owner.name}. ` + (candidates.length
        ? `The person you pick loses their team roles and becomes the owner. ${owner.name} stops being `
          + 'the owner and has no team until you give them a role in their row.'
        : 'Add the new owner below, send the start link and approve them first.') : '';
    const table = document.getElementById('people-table');
    const head = el('tr', {}, el('th', {textContent: 'Name'}), el('th', {textContent: 'Status'}),
      ...data.teams.map(team => el('th', {textContent: team})),
      el('th', {textContent: 'Admin'}), el('th', {textContent: 'Owner'}), el('th', {textContent: 'Actions'}));
    const body = people.length ? people.map(row)
      : [el('tr', {}, el('td', {className: 'empty', colSpan: data.teams.length + 5, textContent: 'No people yet'}))];
    table.replaceChildren(el('thead', {}, head), el('tbody', {}, ...body));
    window.paginate(table);
    const waiting = people.filter(p => p.status === 'pending');
    const banner = document.getElementById('pending-banner');
    banner.hidden = !waiting.length;
    banner.textContent = waiting.length
      ? `${waiting.length} waiting for approval: ${waiting.map(p => p.name).join(', ')}` : '';
    document.title = waiting.length ? `(${waiting.length}) ${pageTitle}` : pageTitle;
  }

  async function refresh(force) {
    try {
      const people = await call('GET', '/people');
      const text = JSON.stringify(people);
      if (force || text !== shown) { shown = text; render(people); }
    } catch (error) {
      say('Could not refresh the people list: ' + error.message, true);
    }
  }

  const form = document.getElementById('add-person');
  const ownerForm = document.getElementById('add-owner');
  const changeForm = document.getElementById('change-owner');
  document.getElementById('add-roles').append(...data.teams.map(team => {
    const label = el('label', {className: 'field'}, team);
    label.append(roleSelect(team, ''));
    return label;
  }));
  function addWithLink(source, body) {
    act(async () => {
      const person = await call('POST', '/people', body);
      links[person.id] = (await call('POST', `/people/${person.id}/link`)).link;
      source.reset();
      source.querySelectorAll('select').forEach(select => select.classList.remove('set'));
      return person;
    }, (person) => `Added ${person.name}${person.is_owner ? ' as the owner' : ''}. `
                   + 'Copy the start link in their row and send it to them.'
                   + (person.warning ? ' Note: ' + person.warning : ''));
  }
  form.onsubmit = (event) => {
    event.preventDefault();
    const field = (name) => form.querySelector(`[name=${name}]`);
    addWithLink(form, {name: field('name').value, is_admin: field('is_admin').checked, roles: rolesFrom(form)});
  };
  changeForm.onsubmit = (event) => {
    event.preventDefault();
    const pick = changeForm.querySelector('[name=person]');
    const name = pick.selectedOptions[0]?.textContent;
    if (!name || !confirm(`Make ${name} the owner? ${owner.name} stops being the owner. `
                          + `The owner sees every record. ${name}'s team roles are removed.`)) return;
    act(() => call('PATCH', `/people/${pick.value}`, {is_owner: true}), `${name} is now the owner.`);
  };
  ownerForm.onsubmit = (event) => {
    event.preventDefault();
    const field = (name) => ownerForm.querySelector(`[name=${name}]`);
    addWithLink(ownerForm, {name: field('name').value, is_admin: field('is_admin').checked, is_owner: true});
  };

  shown = JSON.stringify(data.people);
  render(data.people);
  setInterval(refresh, 10000);
})();
</script>"""

SAFETY_SECTION = """<section class="card"><h2>Safety keywords</h2>
<p class="muted">A message containing any of these sends a safety alert at once, before the model runs,
so it still works in an outage. Matching ignores case and also hits inside longer words.
<span id="safety-route"></span></p>
<div id="safety-chips" class="chips"></div>
<form id="safety-add" class="inline">
<input name="keyword" placeholder="e.g. aag lagi" required minlength="3" maxlength="100">
<button class="primary">Add keyword</button></form>
<p id="safety-status" class="note" role="status"></p></section>"""

# Same rule as the people script: textContent only.
SAFETY_SCRIPT = """<script>
(() => {
  const data = JSON.parse(document.getElementById('safety-data').textContent);
  const url = '/admin/' + data.company_id + '/safety/keywords';
  const statusLine = document.getElementById('safety-status');
  const chips = document.getElementById('safety-chips');
  const form = document.getElementById('safety-add');
  let keywords = data.safety.keywords;
  const say = (text, bad) => { statusLine.textContent = text; statusLine.className = bad ? 'note bad' : 'note'; };

  document.getElementById('safety-route').textContent = data.safety.recipients.length
    ? 'Alerts go to: ' + data.safety.recipients.join(', ').replaceAll('_', ' ') + '.'
    : 'No alert recipients are set in the policy.';

  function render() {
    chips.replaceChildren(...(keywords.length ? keywords.map(word => {
      const remove = Object.assign(document.createElement('button'),
                                   {type: 'button', textContent: '\\u00d7', title: 'Remove ' + word});
      remove.onclick = () => {
        const last = keywords.length === 1;
        if (confirm(last ? `Remove "${word}"? No keyword alerts will fire until you add one.`
                         : `Remove "${word}"?`)) save(keywords.filter(k => k !== word), `Removed "${word}".`);
      };
      const chip = Object.assign(document.createElement('span'), {className: 'chip', textContent: word});
      chip.append(remove);
      return chip;
    }) : [Object.assign(document.createElement('span'), {className: 'muted', textContent: 'No keywords set.'})]));
  }

  async function save(next, done) {
    try {
      const response = await fetch(url, {method: 'PUT', headers: {'content-type': 'application/json'},
                                         body: JSON.stringify({keywords: next})});
      const out = await response.json().catch(() => ({}));
      if (!response.ok) {
        const detail = out.detail;
        throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail || response.statusText));
      }
      keywords = out.keywords;
      render();
      say(done);
      return true;
    } catch (error) {
      say(error.message, true);
      return false;
    }
  }

  form.onsubmit = async (event) => {
    event.preventDefault();
    const field = form.querySelector('[name=keyword]');
    const word = field.value.trim().replace(/\\s+/g, ' ');
    if (keywords.some(k => k.toLowerCase() === word.toLowerCase())) return say(`"${word}" is already there.`, true);
    if (await save([...keywords, word], `Added "${word}". It applies to the next message.`)) form.reset();
  };

  render();
})();
</script>"""


def _overview(session: Session, company_id: str) -> list[tuple[str, list[str], list[list], bool]]:
    """The activity tables: (title, headers, rows, open). Shown on this page and, as JSON,
    on the chat app's company dashboard."""
    def rows(model, order, limit=50):
        return list(session.scalars(
            select(model).where(model.company_id == company_id).order_by(order.desc()).limit(limit)
        ))

    names = {p.id: p.name for p in session.scalars(select(Person).where(Person.company_id == company_id))}
    teams = {t.id: t.name for t in session.scalars(select(Team).where(Team.company_id == company_id))}

    def _table(title, headers, data, open_=True):
        return (title, headers, data, open_)

    return [
        _table("Approval trail (demo values, decision 2)", ["At", "Who", "Action", "Approval"], [
            [d.at, names.get(d.person_id), d.reason or d.outcome,
             "one tap" if d.step == "gate" else "none"]
            for d in rows(DecisionLog, DecisionLog.at, 400)
            if d.step in ("gate", "progress", "safety", "observation", "learned")][:40]),
        _table("Task ledger", ["Title", "Assignee", "Team", "Status", "Deadline", "Flagged"], [
            [t.title, names.get(t.assignee_id), teams.get(t.team_id), t.status, t.deadline, t.flagged]
            for t in rows(Task, Task.created_at)]),
        _table("Task history", ["At", "Event", "Actor", "Before", "After"], [
            [h.at, h.event_type, names.get(h.actor_id), h.before, h.after] for h in rows(TaskHistory, TaskHistory.at)], open_=False),
        _table("Waiting on someone", ["Kind", "State", "From", "Payload"], [
            [p.kind, p.state, names.get(p.requester_id), p.payload]
            for p in rows(PendingAction, PendingAction.created_at) if p.state in ("clarifying", "awaiting_tap")]),
        _table("Review list", ["Kind", "Text", "From", "State"], [
            [r.kind, r.text, names.get(r.person_id), r.state] for r in rows(ReviewItem, ReviewItem.created_at)]),
        _table("Knowledge", ["Kind", "Status", "Text", "Repeats", "Min role"], [
            [k.kind, k.status, k.text[:120], k.repeat_count, k.access.get("min_role")]
            for k in rows(KnowledgeItem, KnowledgeItem.created_at)], open_=False),
        _table("Documents", ["Title", "Version", "Rev", "Status", "Uploader"], [
            [d.title, d.version, d.revision_label, d.status, names.get(d.uploader_id)]
            for d in rows(Document, Document.created_at)], open_=False),
        _table("Discrepancies", ["Report item", "Verified item", "Raised to", "Resolution"], [
            [d.report_item_id, d.verified_item_id, [names.get(i) for i in d.raised_to], d.resolution]
            for d in rows(Discrepancy, Discrepancy.created_at)]),
        _table("Retrieval record", ["At", "Who", "Question", "Items", "Tasks"], [
            [r.at, names.get(r.person_id), r.question, r.item_ids, r.task_ids]
            for r in rows(RetrievalLog, RetrievalLog.at)], open_=False),
        _table("Decision log", ["At", "Who", "Step", "Outcome", "Tier", "Reason", "Model", "ms", "USD"], [
            [d.at, names.get(d.person_id), d.step, d.outcome, d.tier, d.reason, d.model, d.latency_ms,
             round(d.cost_usd, 6)] for d in rows(DecisionLog, DecisionLog.at, 100)], open_=False),
        _table("Deliveries", ["State", "To", "Category", "Text", "Error"], [
            [o.state, names.get(o.person_id), o.category, o.text[:100], o.error]
            for o in rows(Outbox, Outbox.next_attempt_at)], open_=False),
        _table("Unmapped groups", ["Chat id", "Title"], [
            [g.chat_id, g.title] for g in session.scalars(select(Group).where(Group.company_id.is_(None)))]),
    ]


@router.get("/{company_id}/overview")
def overview(company_id: str, session: Session = Depends(get_session)):
    """Metrics and the activity tables, for the chat app's company dashboard."""
    _company(session, company_id)
    teams = sorted(t.name for t in session.scalars(select(Team).where(Team.company_id == company_id)))
    tables = [{"title": title, "headers": headers, "rows": rows, "open": open_}
              for title, headers, rows, open_ in _overview(session, company_id)
              if title != "Unmapped groups"]  # not this company's: never shown to its admin
    return jsonable_encoder({"metrics": metrics_for(session, company_id), "teams": teams, "tables": tables})


@router.get("/{company_id}", response_class=HTMLResponse)
def page(company_id: str, session: Session = Depends(get_session)):
    company = _company(session, company_id)
    teams = {t.id: t.name for t in session.scalars(select(Team).where(Team.company_id == company_id))}
    people = session.scalars(select(Person).where(Person.company_id == company_id).order_by(Person.name)).all()
    policy = Policy.model_validate(company.policy or {})
    people_data = {
        "company_id": company_id, "teams": sorted(teams.values()),
        "link_hours": policy.enrollment_link_ttl_hours,
        "chat_app": messenger.is_chat_app(),
        "people": [_person_json(p, teams) for p in people],
    }
    parts = [
        f"<title>{html.escape(company.name)}</title>", PAGE_STYLE, PAGER_SCRIPT, "<main>",
        f'<header class="top"><div><h1>{html.escape(company.name)}</h1>'
        f'<span class="muted">Company id <code>{html.escape(company_id)}</code></span></div>'
        f'<div class="clock">Clock {clock.now(session):%Y-%m-%d %H:%M} UTC</div></header>',
        _metric_tiles(metrics_for(session, company_id)),
        PEOPLE_SECTION,
        # JSON inside a script tag: "<" is escaped so a name cannot close the tag.
        '<script id="people-data" type="application/json">'
        f'{json.dumps(people_data).replace("<", chr(92) + "u003c")}</script>',
        PEOPLE_SCRIPT,
        SAFETY_SECTION,
        '<script id="safety-data" type="application/json">'
        f'{json.dumps({"company_id": company_id, "safety": _safety_json(policy)}).replace("<", chr(92) + "u003c")}'
        "</script>",
        SAFETY_SCRIPT,
        *[_table(title, headers, rows, open_=open_) for title, headers, rows, open_ in _overview(session, company_id)],
        "</main>",
    ]
    return "".join(parts)


@router.get("/{company_id}/events")
def events(company_id: str, session: Session = Depends(get_session)):
    rows = session.scalars(select(Event).where(Event.company_id == company_id)
                           .order_by(Event.received_at.desc()).limit(200))
    return [{"id": e.id, "kind": e.kind, "text": e.text, "state": e.state, "error": e.error} for e in rows]
