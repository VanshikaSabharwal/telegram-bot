"""Questions to the bot: Gate 1, retrieve, draft, Gate 2, denied path (brief 3.3, 4.4).

Every reply goes back where the question was asked. In a group the answer is drawn only
from what the whole group may see (tasks given in that group, knowledge open to all its
members), so nothing private reaches the group and nothing is sent by DM instead."""
import difflib
import re
from datetime import timedelta

from sqlalchemy import or_, select

from app import access, knowledge, messages as msg, outbox
from app.ai.base import Extraction
from app.config import get_settings
from app.context import Ctx
from app.models import (Document, Event, Group, KnowledgeItem, Membership, Outbox, PendingAction, Person,
                        RetrievalLog, Task)
from app.tasks import OPEN, origin_group, task_groups

# Plain words for the model, so a status code never reaches a worker.
STATUS_WORDS = {
    "confirmed": "not started yet", "accepted": "accepted, not started yet", "in_progress": "in progress",
    "blocked": "stuck", "done_pending": "done, waiting for the supervisor to confirm",
    "closed": "done and confirmed", "cancelled": "cancelled, nobody has to do it",
}
HISTORY_LINES = 6
HISTORY_WINDOW = timedelta(minutes=30)


def addressed_to_bot(event) -> bool:
    """An @mention of the bot, or a reply to one of its messages. On WhatsApp the adapter
    has already worked this out from the tags and the quoted message."""
    message = event.raw.get("message") or {}
    if message.get("bot_mentioned"):
        return True
    username = get_settings().telegram_bot_username.lower()
    if not username:
        return False
    replied = (message.get("reply_to_message") or {}).get("from") or {}
    return f"@{username}" in (event.text or "").lower() or (
        bool(replied.get("is_bot")) and (replied.get("username") or "").lower() == username)


def without_mention(text: str) -> str:
    """The text without the bot's tag: "@demo_bot" on Telegram, "@919876543210" on WhatsApp."""
    settings = get_settings()
    for name in filter(None, [settings.telegram_bot_username, settings.periskope_phone.lstrip("+")]):
        text = re.sub(rf"@\+?{re.escape(name)}\b", " ", text, flags=re.IGNORECASE)
    return " ".join(text.split())


def _in_group(ctx: Ctx) -> bool:
    """True if the answer is posted in the group it was asked in."""
    return ctx.event.chat_type in ("group", "supergroup") and not ctx.private_answer


def _open_to_group(ctx: Ctx, items: list[KnowledgeItem]) -> bool:
    """True if every active member of the group's teams may see every item. Anyone else in
    the Telegram group sees only what that team's workers already may."""
    group = ctx.session.scalar(select(Group).where(
        Group.chat_id == ctx.event.chat_id, Group.company_id == ctx.company.id))
    if group is None or not group.team_ids:
        return False
    members = list(ctx.session.scalars(select(Person).join(Membership, Membership.person_id == Person.id).where(
        Person.company_id == ctx.company.id, Person.status == "active", Membership.team_id.in_(group.team_ids),
    ).distinct()))
    for item in items:
        label = item.access or {}
        teams = set(label.get("team_ids") or [])
        if label.get("restricted") or label.get("min_role", "worker") != "worker":
            return False
        if teams and not set(group.team_ids) <= teams:
            return False
        if not all(access.can_see(p, label) for p in members):
            return False
    return True


def _reply(ctx: Ctx, text: str) -> None:
    """Back where the question was asked."""
    if _in_group(ctx):
        outbox.queue_group(ctx.session, ctx.company.id, ctx.event.chat_id,
                           msg.GROUP_ANSWER.format(name=ctx.person.name, answer=text), f"answer:{ctx.event.id}",
                           category="answer")
    else:
        outbox.queue(ctx.session, ctx.company.id, ctx.person, text, f"answer:{ctx.event.id}", category="answer")


def _record(ctx: Ctx, question: str, items=(), tasks=()) -> None:
    ctx.session.add(RetrievalLog(
        company_id=ctx.company.id, event_id=ctx.event.id, person_id=ctx.person.id, question=question,
        item_ids=[i.id for i in items], task_ids=[t.id for t in tasks], at=ctx.now,
    ))


def _deny(ctx: Ctx, question: str, category: str | None, why: str) -> None:
    """Same words whether or not such records exist, so a refusal reveals nothing."""
    _record(ctx, question)
    ctx.log("gate", "denied", why, category=category)
    _reply(ctx, msg.DENIED)


def _blocked_by_category(ctx: Ctx, category: str | None) -> bool:
    """Decided from the question alone, before any record is touched."""
    wanted = (category or "").strip().casefold()
    required = next((role for name, role in ctx.policy.restricted_question_categories.items()
                     if name.casefold() == wanted), None)
    if not required:
        return False
    return access.role_rank_for(ctx.person, set()) < access.ROLE_RANK[required]


def _source(ctx: Ctx, item: KnowledgeItem) -> str:
    if item.document_id:
        document = ctx.session.get(Document, item.document_id)
        revision = f", {document.revision_label}" if document.revision_label else ""
        return f"{document.title} v{document.version}{revision}"
    verifier = ctx.session.get(Person, item.verified_by) if item.verified_by else None
    return f"verified by {verifier.name}" if verifier else "company memory"


def answer_question(ctx: Ctx, ext: Extraction) -> None:
    question = without_mention(ctx.event.text or "")
    if _blocked_by_category(ctx, ext.question_category):
        return _deny(ctx, question, ext.question_category, "category above asker's level")
    if (document := knowledge.replied_document(ctx)) is not None:
        return _answer_from_document(ctx, question, document)
    if ext.question_type == "task":
        refusal = _team_refusal(ctx, ext)
        if refusal:
            _record(ctx, question)
            ctx.log("gate", "denied", "team task list outside asker's supervision")
            return _reply(ctx, refusal)
        if _in_group(ctx) and (elsewhere := _other_teams_asked(ctx, ext)):
            return _answer_privately(ctx, question, ext, elsewhere)
        return _answer_tasks(ctx, question, ext)
    _answer_company(ctx, question, ext.question_category)


def _match_team(ctx: Ctx, name: str):
    """The team a name means, allowing a misspelling ("modling" is Molding)."""
    teams = {team.name.casefold(): team for team in ctx.teams()}
    wanted = (name or "").strip().casefold()
    if wanted in teams:
        return teams[wanted]
    close = difflib.get_close_matches(wanted, list(teams), n=1, cutoff=0.75)
    return teams[close[0]] if close else None


def _asked_teams(ctx: Ctx, ext: Extraction) -> dict:
    """The teams a task question is about: named ones, or for "saare kaam" in a group, its team."""
    asked = {team.id: team for name in ext.target_team_names if (team := _match_team(ctx, name))}
    if not asked and ext.task_scope == "team" and _in_group(ctx):
        group = ctx.session.scalar(select(Group).where(
            Group.chat_id == ctx.event.chat_id, Group.company_id == ctx.company.id))
        team_ids = set(group.team_ids or []) if group else set()
        asked = {team.id: team for team in ctx.teams() if team.id in team_ids}
    return asked


def _team_refusal(ctx: Ctx, ext: Extraction) -> str | None:
    """A team's tasks are for its own people: the supervisor sees all of them, a worker the
    ones already posted in the team's group. Someone outside the team is told so plainly
    and offered what they may see. Asking for one's own tasks is never refused."""
    if ctx.person.is_owner or ext.task_scope == "own":
        return None
    mine = access.team_ids(ctx.person)
    blocked = [team.name for tid, team in _asked_teams(ctx, ext).items() if tid not in mine]
    if not blocked:
        return None
    team = ", ".join(blocked)
    supervised = access.supervised_team_ids(ctx.person)
    own = ", ".join(t.name for t in ctx.teams() if t.id in supervised)
    if own:
        return msg.TEAM_TASKS_DENIED.format(own=own, team=team)
    return msg.TEAM_TASKS_DENIED_WORKER.format(team=team)


def _group_team_ids(ctx: Ctx) -> set[str]:
    group = ctx.session.scalar(select(Group).where(
        Group.chat_id == ctx.event.chat_id, Group.company_id == ctx.company.id))
    return set(group.team_ids or []) if group else set()


def _other_teams_asked(ctx: Ctx, ext: Extraction) -> list:
    """Named teams this group is not for ("molding ke kaam" asked in the Toolroom group)."""
    here = _group_team_ids(ctx)
    return [team for tid, team in _asked_teams(ctx, ext).items() if tid not in here]


def _answer_privately(ctx: Ctx, question: str, ext: Extraction, teams: list) -> None:
    """Another team's tasks are not for this group to read, so the list goes to the asker
    by DM and the group is told why, in words that fit the asker's role there."""
    names = ", ".join(t.name for t in teams)
    supervised = access.supervised_team_ids(ctx.person)
    if ctx.person.is_owner or all(t.id in supervised for t in teams):
        note = msg.TASKS_SENT_PRIVATELY.format(name=ctx.person.name, team=names)
    else:
        note = msg.TASKS_SENT_PRIVATELY_WORKER.format(name=ctx.person.name, team=names)
    outbox.queue_group(ctx.session, ctx.company.id, ctx.event.chat_id, note, f"answer-dm-note:{ctx.event.id}",
                       category="answer")
    ctx.log("qa", "answered_privately", names)
    ctx.private_answer = True
    _answer_tasks(ctx, question, ext)


def _posted_in_team_groups(ctx: Ctx, team_ids: set[str]) -> set[int]:
    """Chats of these teams' groups: a task posted there was seen by every member."""
    return {g.chat_id for g in ctx.session.scalars(select(Group).where(Group.company_id == ctx.company.id))
            if set(g.team_ids or []) & team_ids}


def _answer_tasks(ctx: Ctx, question: str, ext: Extraction | None = None) -> None:
    query = select(Task).where(Task.company_id == ctx.company.id)
    lookback = ctx.policy.closed_task_lookback_days
    if lookback is not None:  # finished tasks still answer "what was assigned on 1 Nov"
        query = query.where(or_(Task.status.in_(OPEN), Task.closed_at >= ctx.now - timedelta(days=lookback)))
    asked = _asked_teams(ctx, ext) if ext else {}
    # "Molding ke kaam" from a Molding worker: also the Molding tasks already posted in a
    # Molding group, which they saw there. Never tasks given privately.
    seen_in = set()
    if ext and ext.task_scope != "own":
        member_of = set(asked) & access.team_ids(ctx.person)
        seen_in = _posted_in_team_groups(ctx, member_of)
    tasks = [t for t in ctx.session.scalars(query.order_by(Task.created_at))
             if access.can_see_task(ctx.person, t)
             or (seen_in and t.team_id in asked and origin_group(ctx, t) in seen_in)]
    if asked:  # a named team narrows the list to it ("molding mein mere kaam")
        tasks = [t for t in tasks if t.team_id in asked]
    if _in_group(ctx):
        # Only tasks already posted in this group: everyone here saw them, so the answer
        # can stay here. A task never posted here is never shown here.
        tasks = [t for t in tasks if ctx.event.chat_id in task_groups(ctx, t)]
    _record(ctx, question, tasks=tasks)
    waiting = _awaiting_confirmation(ctx)
    if not tasks and not waiting:
        ctx.log("qa", "no_tasks")
        if asked:  # a team's task list was asked for: documents are not its tasks
            return _reply(ctx, msg.NO_TEAM_TASKS.format(team=", ".join(t.name for t in asked.values())))
        return _answer_company(ctx, question, None, fallback=msg.NO_TASKS)
    # The assignee is named so "Vikram ka kaam" can be matched to a task; the team so
    # "molding mein kya chal raha hai"; the assigned date and assigner so "1 Nov ko kya
    # assign hua" and "Vikram ne kya diya" can.
    team_names = {team.id: team.name for team in ctx.teams()}
    records = [{"id": t.id, "text": f"{t.title} | assigned to {ctx.session.get(Person, t.assignee_id).name} "
                                    f"| team {team_names.get(t.team_id, '-')} "
                                    f"| assigned by {ctx.session.get(Person, t.assigner_id).name} "
                                    f"on {ctx.fmt_time(t.created_at, with_year=True)} "
                                    f"| status {STATUS_WORDS.get(t.status, t.status)} "
                                    f"| due {ctx.fmt_time(t.deadline, with_year=True)}"} for t in tasks]
    records += [{"id": p.id, "text": f"{p.payload['draft']['title']} "
                                     f"| to be assigned to {ctx.session.get(Person, p.payload['assignee_id']).name} "
                                     f"| team {team_names.get(p.payload['team_id'], '-')} "
                                     f"| given by {ctx.session.get(Person, p.requester_id).name} "
                                     f"on {ctx.fmt_time(p.created_at, with_year=True)} "
                                     f"| status not a task yet, waiting for "
                                     f"{ctx.session.get(Person, p.approver_id).name} to tap Confirm "
                                     f"| due {ctx.fmt_time(ctx.parse_deadline(p.payload['deadline']), with_year=True)}"}
                for p in waiting]
    result = ctx.ai.answer(question, records, ctx.policy.language_style, ctx.person.name, recent_lines(ctx),
                           complete=True, today_iso=ctx.today_iso)
    ctx.log("qa", "answered" if result.value.sufficient else "insufficient", "task ledger", result=result)
    if result.value.sufficient:
        # The model answers in one line and picks the tasks; their details are laid out
        # here, which is fast and always complete.
        by_id = {r.id: r for r in [*tasks, *waiting]}
        chosen = [by_id[i] for i in dict.fromkeys(result.value.used_ids) if i in by_id]
        # Only the model's first line is kept: every detail comes from the template.
        line = next((part.strip() for part in result.value.answer.splitlines() if part.strip()), "")
        if not chosen and not waiting and not any(t.status in OPEN for t in tasks):
            # Only finished work in the ledger: say plainly that nothing is pending rather
            # than the model's "poori jaankari nahi hai".
            return _reply(ctx, msg.NO_OPEN_TASKS)
        return _reply(ctx, _task_list(ctx, chosen, line) if chosen else line or msg.NO_TASKS)
    # The model may have misjudged the question's type.
    _answer_company(ctx, question, None, fallback=msg.NO_TASKS)


def _task_list(ctx: Ctx, rows: list, summary: str = "") -> str:
    """The model's one-line answer, then the tasks and waiting assignments grouped by
    assignee, so "kisko kya diya hai" reads at a glance; soonest deadline first. Numbers
    run across groups so "2 wala" means one task."""
    def fields(row) -> dict:
        if isinstance(row, Task):
            return {"title": row.title, "assignee": ctx.session.get(Person, row.assignee_id).name,
                    "assigner": ctx.session.get(Person, row.assigner_id).name, "deadline": row.deadline,
                    "open": row.status in OPEN, "status": msg.STATUS_LABELS.get(row.status, row.status)}
        return {"title": row.payload["draft"]["title"],
                "assignee": ctx.session.get(Person, row.payload["assignee_id"]).name,
                "assigner": ctx.session.get(Person, row.requester_id).name,
                "deadline": ctx.parse_deadline(row.payload["deadline"]), "open": True,
                "status": msg.STATUS_WAITING.format(approver=ctx.session.get(Person, row.approver_id).name)}

    by_person: dict[str, list] = {}
    for row in rows:
        f = fields(row)
        by_person.setdefault(f["assignee"], []).append((f, row.created_at))
    number, groups = 0, []
    for assignee, items in sorted(by_person.items()):
        cards = []
        for f, given in sorted(items, key=lambda i: (i[0]["deadline"] is None, i[0]["deadline"] or i[1])):
            number += 1
            late = msg.TASK_LATE if f["open"] and f["deadline"] and f["deadline"] < ctx.now else ""
            cards.append(msg.TASK_LIST_ITEM.format(number=number, title=f["title"], status=f["status"],
                                                   deadline=ctx.fmt_time(f["deadline"]), late=late,
                                                   assigner=f["assigner"], given=ctx.fmt_time(given)))
        groups.append(msg.TASK_LIST_PERSON.format(assignee=assignee, count=len(items), cards="\n".join(cards)))
    return msg.TASK_LIST.format(summary=summary.strip() or msg.TASK_LIST_TITLE.format(count=len(rows)),
                                groups="\n\n".join(groups))


def _awaiting_confirmation(ctx: Ctx) -> list[PendingAction]:
    """Assignments still waiting for their Confirm tap. They are not tasks yet, so only
    someone who could assign that work hears about them, never the assignee (brief D3).
    In a group, only those given in that group."""
    rows = ctx.session.scalars(select(PendingAction).where(
        PendingAction.company_id == ctx.company.id, PendingAction.kind == "task_candidate",
        PendingAction.state == "awaiting_tap",
    ).order_by(PendingAction.created_at))
    waiting = []
    for p in rows:
        if not (p.requester_id == ctx.person.id or access.can_assign(ctx.policy, ctx.person, p.payload["team_id"])):
            continue
        if _in_group(ctx):
            event = ctx.session.get(Event, p.source_event_ids[0]) if p.source_event_ids else None
            if event is None or event.chat_id != ctx.event.chat_id:
                continue
        waiting.append(p)
    return waiting


def _ask_model(ctx: Ctx, question: str, records: list[dict]):
    return ctx.ai.answer(question, records, ctx.policy.language_style, ctx.person.name, recent_lines(ctx))


def recent_lines(ctx: Ctx) -> list[str]:
    """The last few lines between this person and the bot in this chat, so a follow-up like
    "kisi or ke liye?" can be read. In a group, only their own lines and the bot's lines
    to them: other people's talk there is not this person's conversation."""
    if ctx.event is None or ctx.person is None:
        return []
    since = ctx.event.received_at - HISTORY_WINDOW
    said_query = select(Event.received_at, Event.text).where(
        Event.chat_id == ctx.event.chat_id, Event.id != ctx.event.id, Event.text.is_not(None),
        Event.kind != "callback", Event.received_at >= since, Event.received_at <= ctx.event.received_at,
    )
    replied_query = select(Outbox.next_attempt_at, Outbox.text).where(
        Outbox.chat_id == ctx.event.chat_id, Outbox.next_attempt_at >= since,
    )
    if _in_group(ctx):  # group lines to a person start "Name:" or "Name,"
        said_query = said_query.where(Event.person_id == ctx.person.id)
        # Task cards they gave or got count too: "time 7 baje kar do" right after the
        # card needs its date and title.
        replied_query = replied_query.where(or_(Outbox.text.startswith(f"{ctx.person.name}:"),
                                                Outbox.text.startswith(f"{ctx.person.name},"),
                                                Outbox.text.contains(f"Kisne diya: {ctx.person.name}"),
                                                Outbox.text.contains(f"Kisko: {ctx.person.name}")))
    said = ctx.session.execute(said_query.order_by(Event.received_at.desc()).limit(HISTORY_LINES)).all()
    replied = ctx.session.execute(replied_query.order_by(Outbox.next_attempt_at.desc()).limit(HISTORY_LINES)).all()
    lines = sorted([(at, f"{ctx.person.name}: {text[:300]}") for at, text in said]
                   + [(at, f"Bot: {text[:300]}") for at, text in replied])
    return [line for _, line in lines[-HISTORY_LINES:]]


def _answer_company(ctx: Ctx, question: str, category: str | None, fallback: str = msg.NO_KNOWLEDGE) -> None:
    mine = knowledge.search(ctx, ctx.person, question)
    items = mine
    if _in_group(ctx):  # the answer is posted here, so only what everyone here may see
        items = [i for i in mine if _open_to_group(ctx, [i])]
    _record(ctx, question, items=items)
    if not items:
        ctx.log("qa", "no_knowledge", category=category)
        return _nothing_here(ctx, question, mine, fallback)
    records = [{"id": i.id, "text": i.text} for i in items]
    result = _ask_model(ctx, question, records)
    answer = result.value
    if not answer.sufficient or not answer.used_ids:
        ctx.log("qa", "insufficient", result=result, category=category)
        return _nothing_here(ctx, question, [i for i in mine if i not in items], fallback)

    # Gate 2: the model's citations are claims. Re-read each and re-check rights. An id that
    # names no record at all (the model garbled it) cannot leak anything, so it is dropped.
    allowed = {i.id for i in items}
    cited = [ctx.session.get(KnowledgeItem, item_id) for item_id in dict.fromkeys(answer.used_ids)]
    if any(i and i.id not in allowed for i in cited):  # a real record, of any company, not given to it
        return _deny(ctx, question, category, "gate 2: answer cites a record not given to it")
    used = [i for i in cited if i]
    if not used:
        ctx.log("qa", "insufficient", "no citation names a record", result=result, category=category)
        return _reply(ctx, fallback)
    if not all(i.status == "verified" and access.can_see(ctx.person, i.access) for i in used):
        return _deny(ctx, question, category, "gate 2: answer cites an unpermitted record")
    sources = ", ".join(dict.fromkeys(_source(ctx, i) for i in used))
    ctx.log("qa", "answered", result=result, category=category)
    _reply(ctx, format_answer(answer) + msg.SOURCE_LINE.format(sources=sources))


def _visible_to_whole_group(ctx: Ctx, document: Document) -> bool:
    """Everyone here may see it: a company-wide file in the company group, or as for any
    record in a team group."""
    label = document.access or {}
    if knowledge.in_company_group(ctx):
        return not label.get("team_ids") and not label.get("restricted") and label.get("min_role", "worker") == "worker"
    return _open_to_group(ctx, [document])


def _answer_from_document(ctx: Ctx, question: str, document: Document) -> None:
    """A question asked as a reply to a file is about that file: answered from it, when the
    asker may see it. It may not be verified yet; the source line says so. In a group, the
    answer stays in the group only if everyone there may see the file, else it goes by DM."""
    if not access.can_see(ctx.person, document.access or {}):
        return _deny(ctx, question, None, "replied file not visible to asker")
    if _in_group(ctx) and not _visible_to_whole_group(ctx, document):
        ctx.private_answer = True
    _record(ctx, question)
    text = knowledge.document_text(ctx, document)
    result = ctx.ai.answer(question, [{"id": document.id, "text": text}] if text else [],
                           ctx.policy.language_style, ctx.person.name, recent_lines(ctx))
    if not result.value.sufficient:
        ctx.log("qa", "insufficient", "replied file", result=result)
        return _reply(ctx, msg.NO_ANSWER_IN_FILE)
    status = "" if document.status == "verified" else msg.FILE_UNVERIFIED
    source = f"{document.title} v{document.version}{status}"
    ctx.log("qa", "answered", "replied file", result=result)
    _reply(ctx, format_answer(result.value) + msg.SOURCE_LINE.format(sources=source))


def format_answer(answer) -> str:
    """The same layout every time: a heading, one point per fact, then the source.
    Falls back to the model's one line if it gave no parts."""
    # Only a bullet or "1." / "1)" the model added; "12 mm" keeps its number.
    points = [re.sub(r"^\s*(?:[-•*]|\d+[.)])\s+", "", p).strip() for p in answer.points if p.strip()]
    if not points:
        return answer.answer
    body = "\n".join(msg.ANSWER_POINT.format(point=p) for p in points)
    return f"{msg.ANSWER_HEADER.format(topic=answer.topic.strip())}\n\n{body}" if answer.topic.strip() else body


def _nothing_here(ctx: Ctx, question: str, held_back: list[KnowledgeItem], fallback: str) -> None:
    """No answer from what may be shown here. If the asker may see a record that answers it
    and only this group may not, point them to where it can be shared; nobody else is told a
    record exists. Otherwise say plainly what this person, or this group, gets answers about."""
    if _in_group(ctx) and held_back:
        result = _ask_model(ctx, question, [{"id": i.id, "text": i.text} for i in held_back])
        answering = [i for i in held_back if i.id in set(result.value.used_ids)]
        if result.value.sufficient and answering:
            teams = _team_list(ctx, {t for i in answering for t in (i.access or {}).get("team_ids") or []}
                               & access.team_ids(ctx.person))
            ctx.log("qa", "ask_elsewhere", teams, result=result)
            return _reply(ctx, msg.ASK_IN_OWN_GROUP.format(teams=teams or "aapki team"))
    if fallback != msg.NO_KNOWLEDGE or ctx.person.is_owner or not ctx.person.memberships:
        return _reply(ctx, fallback)
    if _in_group(ctx):
        group = ctx.session.scalar(select(Group).where(
            Group.chat_id == ctx.event.chat_id, Group.company_id == ctx.company.id))
        here = set(group.team_ids or []) if group else set()
        roles = [m for m in ctx.person.memberships if m.team_id in here] or list(ctx.person.memberships)
        return _reply(ctx, msg.NO_KNOWLEDGE_IN_GROUP.format(role=_role_list(ctx, roles), teams=_team_list(ctx, here)))
    _reply(ctx, msg.NO_KNOWLEDGE_FOR_ROLE.format(role=_role_list(ctx, ctx.person.memberships)))


def _team_list(ctx: Ctx, team_ids) -> str:
    return ", ".join(sorted(t.name for t in ctx.teams() if t.id in team_ids))


def _role_list(ctx: Ctx, memberships) -> str:
    """"Molding ke worker", or "Toolroom ke supervisor, Molding ke worker"."""
    names = {t.id: t.name for t in ctx.teams()}
    return ", ".join(f"{names.get(m.team_id, '-')} ke {m.role}" for m in memberships)
