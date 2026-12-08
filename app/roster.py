"""Our own chat app: who people are and what their roles are come from the app itself, so
the admin links nobody (on WhatsApp and Telegram, start links and approval still apply).

- Everyone in the app is a company member: the app's signup needs the company code. The
  first message, tap or group seen from someone enrolls them, active, with a welcome.
- Team roles follow the groups. A group mapped to a team makes its members that team's
  workers and its admins that team's supervisors. Whenever a group's members change,
  every group is re-read and roles set to match, so a missed update fixes itself.
- The owner is the account named by CHAT_APP_OWNER (owners hold no team roles).
- An admin can still deactivate someone; they stay blocked whatever their groups say."""
import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import enrollment
from app.config import get_settings
from app.messenger import is_chat_app
from app.models import Company, Group, Membership, Person
from app.telegram import TelegramError

log = logging.getLogger("roster")
SUPERVISOR_STATUSES = ("administrator", "creator")


def company_for_app(session: Session) -> Company | None:
    """The company this deployment serves: CHAT_APP_COMPANY_ID, or the only one there is."""
    wanted = get_settings().chat_app_company_id
    if wanted:
        return session.get(Company, wanted)
    companies = session.scalars(select(Company).limit(2)).all()
    return companies[0] if len(companies) == 1 else None


def enroll(session: Session, company: Company | None, user: dict | None) -> Person | None:
    """The person for a chat app account, enrolled now if new. None for bots, and for an
    account that belongs to another company. The app says which company an account is in
    (company_id); without it, `company` (the deployment's own) is used."""
    if not user or user.get("is_bot") or not user.get("id"):
        return None
    if user.get("company_id"):
        stated = session.get(Company, str(user["company_id"]))
        if stated is None or (company is not None and stated.id != company.id):
            return None
        company = stated
    if company is None:
        return None
    user_id = str(user["id"])
    person = session.scalar(select(Person).where(Person.telegram_user_id == user_id))
    if person is not None and person.company_id == company.id:
        return person
    if person is not None:
        if not user.get("company_id"):
            return None  # no word from the app: never move an account between companies
        # The app says the account is now in this company (its owner typed the company's
        # code). The old record keeps its history but gives the account up, as in
        # enrollment.redeem, and the person is enrolled here afresh.
        log.info("%s moved to another company; their old record is deactivated", person.name)
        person.status = "inactive"
        person.telegram_user_id = person.chat_id = None
        session.flush()  # the column is unique: free it before the new record takes it
    username = (user.get("username") or "").lower()
    name = " ".join((user.get("first_name") or username or f"User {user_id}").split())[:200]
    taken = session.scalar(select(Person.id).where(
        Person.company_id == company.id, Person.status == "active", func.lower(Person.name) == name.lower()))
    if taken:  # two Rameshes: the second is told apart by username, so "Ramesh" stays exact
        name = f"{name} (@{username or user_id})"
    owner_name = get_settings().chat_app_owner.strip().lstrip("@").lower()
    is_owner = bool(owner_name) and username == owner_name and not session.scalar(select(Person.id).where(
        Person.company_id == company.id, Person.is_owner.is_(True), Person.status == "active"))
    person = Person(company_id=company.id, name=name, is_owner=is_owner, is_admin=is_owner,
                    telegram_user_id=user_id, chat_id=user_id, memberships=[])
    session.add(person)
    session.flush()
    enrollment.approve(session, person)  # active, and the welcome message
    log.info("enrolled %s from the chat app%s", name, " as owner" if is_owner else "")
    return person


def sync_roles(session: Session, company: Company, client) -> None:
    """Sets every app member's team roles from the company's mapped groups. Raises on a
    transient failure, so the caller's retry runs it again."""
    if not is_chat_app() or not hasattr(client, "get_chat_members"):
        return
    wanted: dict[tuple[str, str], str] = {}
    for group in session.scalars(select(Group).where(Group.company_id == company.id)):
        if not group.team_ids:
            continue
        try:
            members = client.get_chat_members(group.chat_id)
        except TelegramError as error:
            if error.permanent:  # the group is gone, or the assistant is not in it
                continue
            raise
        for member in members:
            person = enroll(session, company, member.get("user"))
            if person is None or person.is_owner:
                continue
            role = "supervisor" if member.get("status") in SUPERVISOR_STATUSES else "worker"
            for team_id in group.team_ids:
                if wanted.get((person.id, team_id)) != "supervisor":
                    wanted[(person.id, team_id)] = role

    people = session.scalars(select(Person).where(
        Person.company_id == company.id, Person.telegram_user_id.is_not(None), Person.is_owner.is_(False)))
    for person in people:
        roles = {team: role for (pid, team), role in wanted.items() if pid == person.id}
        for membership in list(person.memberships):
            if membership.team_id not in roles:
                person.memberships.remove(membership)
            elif membership.role != roles[membership.team_id]:
                membership.role = roles[membership.team_id]
        have = {m.team_id for m in person.memberships}
        for team_id, role in roles.items():
            if team_id not in have:
                person.memberships.append(Membership(company_id=company.id, person_id=person.id,
                                                     team_id=team_id, role=role))
    session.flush()


def sync_all(session: Session, client) -> None:
    """The worker's periodic check, in case a change was missed."""
    if not is_chat_app():
        return
    for company in session.scalars(select(Company)):
        sync_roles(session, company, client)
    session.commit()
