"""Task ledger: assignment, the three approvals, progress and corrections (brief 3.1, 3.6)."""
import re
from datetime import timedelta, timezone

from sqlalchemy import select

from app import access, messages as msg, outbox
from app.ai.base import Extraction, TaskDraft
from app.context import Ctx
from app.models import Event, Group, Job, PendingAction, Person, ReviewItem, Task, TaskHistory, Team

OPEN = ("confirmed", "accepted", "in_progress", "blocked", "done_pending")


def origin_group(ctx: Ctx, task: Task) -> int | None:
    """The company group the task was assigned in; None if it was given by DM."""
    if not task.source_event_ids:
        return None
    event = ctx.session.get(Event, task.source_event_ids[0])
    if event is None or event.chat_type not in ("group", "supergroup"):
        return None
    group = ctx.session.scalar(select(Group).where(
        Group.chat_id == event.chat_id, Group.company_id == ctx.company.id))
    return group.chat_id if group else None


def task_groups(ctx: Ctx, task: Task) -> list[int]:
    """Where the task's updates are posted, if the company posts them: the group it was
    given in, or for a task given by DM, every group of its team (when dm_tasks is on)."""
    replies = ctx.policy.group_replies
    if not replies.task_updates:
        return []
    origin = origin_group(ctx, task)
    if origin is not None:
        return [origin]
    if not replies.dm_tasks:
        return []
    return list(ctx.session.scalars(select(Group.chat_id).where(
        Group.company_id == ctx.company.id, Group.team_ids.contains([task.team_id]))))


def announce(ctx: Ctx, task: Task, text: str, dedupe_key: str) -> None:
    for chat_id in task_groups(ctx, task):
        outbox.queue_group(ctx.session, ctx.company.id, chat_id, text, f"{dedupe_key}:{chat_id}")


def history(ctx: Ctx, task: Task, event_type: str, before=None, after=None, actor=None) -> TaskHistory:
    row = TaskHistory(
        company_id=task.company_id, task_id=task.id, event_type=event_type,
        actor_id=(actor or ctx.person).id if (actor or ctx.person) else None,
        source_event_id=ctx.event.id if ctx.event else None,
        before=before or {}, after=after or {}, at=ctx.now,
    )
    ctx.session.add(row)
    ctx.session.flush()
    return row


def observe(ctx: Ctx, text: str, team_id: str | None = None, task: Task | None = None,
            kind: str = "observation") -> None:
    """Record it and show the supervisor. Changes nothing else."""
    sender = ctx.person
    team_id = team_id or (task.team_id if task else None) or group_team(ctx) or next(
        iter(sorted(access.team_ids(sender))), None
    )
    item = ReviewItem(
        company_id=ctx.company.id, kind=kind, text=text, person_id=sender.id,
        task_id=task.id if task else None, access=access.label([team_id] if team_id else [], "supervisor"),
        source_event_id=ctx.event.id if ctx.event else None, created_at=ctx.now,
    )
    ctx.session.add(item)
    ctx.session.flush()
    notice = msg.OBSERVATION.format(name=sender.name, text=text)
    for supervisor in ctx.supervisors_of(team_id) or ctx.owners():
        if supervisor.id != sender.id:
            outbox.queue(ctx.session, ctx.company.id, supervisor, notice, f"obs:{item.id}:{supervisor.id}")
    ctx.log("observation", "recorded", kind)


def group_team(ctx: Ctx) -> str | None:
    if not ctx.event or ctx.event.chat_type not in ("group", "supergroup"):
        return None
    group = ctx.session.scalar(select(Group).where(Group.chat_id == ctx.event.chat_id))
    return group.team_ids[0] if group and group.team_ids else None


def _pick_team(ctx: Ctx, assignee: Person) -> str | None:
    supervised = access.supervised_team_ids(ctx.person)
    team = group_team(ctx)
    if team and (ctx.person.is_owner or (team in supervised and team in access.team_ids(assignee))):
        return team
    for membership in assignee.memberships:
        if membership.team_id in supervised:
            return membership.team_id
    # Not the group's team: scope follows the assignee, so another team's worker is refused.
    return next((m.team_id for m in assignee.memberships), None) or team


def ask_chat(ctx: Ctx) -> int | None:
    """The company group this message came from, if any. A question is asked where the
    instruction was given: everyone there already saw it."""
    if not ctx.event or ctx.event.chat_type not in ("group", "supergroup"):
        return None
    group = ctx.session.scalar(select(Group).where(
        Group.chat_id == ctx.event.chat_id, Group.company_id == ctx.company.id))
    return group.chat_id if group else None


def ask_in_place(ctx: Ctx, question: str, dedupe_key: str) -> int | None:
    """In the group, addressed by name; otherwise in the sender's DM. Returns the group."""
    chat_id = ask_chat(ctx)
    if chat_id is None:
        outbox.queue(ctx.session, ctx.company.id, ctx.person, question, dedupe_key, category="question")
    else:
        outbox.queue_group(ctx.session, ctx.company.id, chat_id,
                           msg.GROUP_QUESTION.format(name=ctx.person.name, question=question),
                           dedupe_key, category="question")
    return chat_id


def _ask(ctx: Ctx, pending: PendingAction, question: str) -> None:
    pending.state = "clarifying"
    if pending.payload.get("siblings"):  # other tasks from the same message: say which one
        question = f"'{pending.payload['draft']['title']}': {question}"
    chat_id = ask_in_place(ctx, question, f"ask:{pending.id}:{ctx.event.id if ctx.event else 'x'}")
    pending.payload = {**pending.payload, "question": question, "ask_chat_id": chat_id}
    ctx.session.flush()
    ctx.log("clarify", "asked", question)


def describe_person(ctx: Ctx, person: Person) -> str:
    """Name plus teams, so two people with one name can be told apart."""
    teams = [team.name for m in person.memberships if (team := ctx.session.get(Team, m.team_id))]
    return f"{person.name} ({', '.join(teams)})" if teams else person.name


def ask_which_person(name: str, options: list[dict]) -> str:
    return msg.ASK_WHICH_PERSON.format(name=name, count=len(options),
                                       options=", ".join(o["title"] for o in options))


def pick_assignee(ctx: Ctx, pending: PendingAction, text: str) -> Person | None:
    """The reply to "which Ramesh?". Kept on the candidate, so a later question
    (the deadline, say) does not ask it again."""
    candidates = pending.payload.get("candidates")
    if not candidates:
        return None
    result = ctx.ai.pick(text, candidates)
    ctx.log("pick_person", "picked" if result.value.id else "unclear", result=result)
    if result.value.id not in {c["id"] for c in candidates}:
        return None
    pending.payload = {**pending.payload, "assignee_choice": result.value.id}
    return ctx.session.get(Person, result.value.id)


def _gate(ctx: Ctx, name: str, confidence: float = 1.0) -> bool:
    """True if this needs a tap. Decision 2 sets the mode per workflow; an unsure
    extraction is always read back, even in auto mode."""
    mode = getattr(ctx.policy.confirmation, name)
    return mode == "one_tap" or confidence < ctx.policy.confidence_threshold


def _tap_buttons(pending: PendingAction) -> list:
    return [[{"text": "Confirm", "data": f"p:{pending.id}:yes"},
             {"text": "Cancel", "data": f"p:{pending.id}:no"}]]


def _confirm(ctx: Ctx, pending: PendingAction, text: str) -> None:
    """Buttons always go to the person's own DM, never the group: only they decide, and
    the group stays quiet (brief D3)."""
    outbox.queue(ctx.session, ctx.company.id, ctx.person, text, f"tap:{pending.id}", _tap_buttons(pending), "confirm")


# ---- assignment ----

def has_no_role(ctx: Ctx) -> bool:
    """Not the owner and in no team, so neither worker nor supervisor anywhere."""
    return ctx.person is not None and not ctx.person.is_owner and not ctx.person.memberships


def cannot_assign(ctx: Ctx) -> None:
    """Someone who supervises no team gave work. Nothing is created; they are told why,
    where they said it, and a worker's words still reach their supervisor or the owner."""
    if has_no_role(ctx):
        ask_in_place(ctx, msg.NO_ROLE, f"no-role:{ctx.event.id}")
        ctx.log("role_check", "no_role", "assignment")
        return
    observe(ctx, ctx.event.text or "")
    ask_in_place(ctx, msg.CANNOT_ASSIGN, f"cannot-assign:{ctx.event.id}")
    ctx.log("role_check", "denied", "assignment by someone who supervises no team")


def handle_assignment(ctx: Ctx, ext: Extraction) -> None:
    if not (ctx.person.is_owner or access.is_supervisor(ctx.person)):
        return cannot_assign(ctx)
    drafts = _merge_unclear(ctx, ext.tasks)
    for draft in drafts:
        pending = PendingAction(
            company_id=ctx.company.id, kind="task_candidate", state="clarifying",
            requester_id=ctx.person.id, payload={"draft": draft.model_dump(), "siblings": len(drafts) > 1},
            source_event_ids=ctx.sources, created_at=ctx.now,
        )
        ctx.session.add(pending)
        ctx.session.flush()
        advance_candidate(ctx, pending, draft, ext.confidence)


def _merge_unclear(ctx: Ctx, drafts: list[TaskDraft]) -> list[TaskDraft]:
    """Steps of one instruction ("nikalo, phir group mein batao") come back as several
    drafts. Those missing the person or the deadline, with the same person and deadline,
    are one task: otherwise the same question is asked once per step."""
    merged: dict[tuple, TaskDraft] = {}
    result: list[TaskDraft] = []
    for draft in drafts:
        if ctx.find_person(draft.assignee_name) and ctx.parse_deadline(draft.deadline_iso):
            result.append(draft)
            continue
        key = ((draft.assignee_name or "").strip().lower(), draft.deadline_iso)
        if key in merged:
            first = merged[key]
            merged[key] = first.model_copy(update={
                "title": f"{first.title}; {draft.title}", "quantity": first.quantity or draft.quantity,
                "confidence": min(first.confidence, draft.confidence),
            })
        else:
            merged[key] = draft
    return [*result, *merged.values()]


def advance_candidate(ctx: Ctx, pending: PendingAction, draft: TaskDraft, confidence: float = 1.0) -> None:
    """Who, what and deadline clear? Then role check, then the gate."""
    matches = ctx.people_named(draft.assignee_name)
    choice = pending.payload.get("assignee_choice")
    chosen = ctx.session.get(Person, choice) if choice else None
    # The earlier pick stands while the reply still means that person, or names nobody new.
    if chosen and chosen.status == "active" and (not matches or chosen in matches):
        draft = draft.model_copy(update={"assignee_name": chosen.name})
        matches = [chosen]
    pending.payload = {**pending.payload, "draft": draft.model_dump()}
    if not draft.title.strip():
        return _ask(ctx, pending, msg.ASK_TITLE)
    if len(matches) > 1:
        options = [{"id": p.id, "title": describe_person(ctx, p)} for p in matches]
        pending.payload = {**pending.payload, "candidates": options}
        return _ask(ctx, pending, ask_which_person(draft.assignee_name, options))
    pending.payload = {k: v for k, v in pending.payload.items() if k != "candidates"}
    assignee = matches[0] if matches else None
    deadline = ctx.parse_deadline(draft.deadline_iso)
    if draft.assignee_name and assignee is None:
        return _ask(ctx, pending, msg.ASK_UNKNOWN_PERSON.format(name=draft.assignee_name))
    if assignee is None and deadline is None:
        return _ask(ctx, pending, msg.ASK_ASSIGNEE_AND_DEADLINE)
    if assignee is None:
        return _ask(ctx, pending, msg.ASK_ASSIGNEE)
    if deadline is None:
        return _ask(ctx, pending, msg.ASK_DEADLINE)
    if deadline < ctx.now:
        return _ask(ctx, pending, msg.ASK_PAST_DEADLINE.format(when=ctx.fmt_time(deadline)))

    team_id = _pick_team(ctx, assignee)
    if team_id is None or not access.can_assign(ctx.policy, ctx.person, team_id):
        pending.state = "rejected"
        observe(ctx, ctx.event.text or draft.title, team_id)
        return
    pending.payload = {**pending.payload, "assignee_id": assignee.id, "team_id": team_id,
                       "deadline": deadline.isoformat()}
    # The same work said twice must not become two tasks (and two sets of reminders), so a
    # repeat is asked about even when assignments need no tap.
    existing = _same_open_task(ctx, assignee, draft.title)
    # No confidence read-back here: the card sent after assigning shows what was understood,
    # and a wrong detail is fixed by just saying so.
    if existing is None and not _gate(ctx, "assignment"):
        return apply_task_candidate(ctx, pending)
    pending.state = "awaiting_tap"
    pending.approver_id = ctx.person.id
    ctx.session.flush()
    fields = {"title": draft.title, "assignee": assignee.name, "deadline": ctx.fmt_time(deadline)}
    if existing is None:
        text = msg.card(msg.CONFIRM_TASK, fields)
    else:
        text = msg.card(msg.CONFIRM_DUPLICATE_TASK.format(assignee=assignee.name), fields,
                        msg.DUPLICATE_EXISTING.format(title=existing.title, deadline=ctx.fmt_time(existing.deadline)))
    _confirm(ctx, pending, text)
    ctx.log("gate", "awaiting_tap", "assignment" if existing is None else "possible duplicate")


def _same_open_task(ctx: Ctx, assignee: Person, title: str) -> Task | None:
    open_tasks = list(ctx.session.scalars(select(Task).where(
        Task.company_id == ctx.company.id, Task.assignee_id == assignee.id, Task.status.in_(OPEN))))
    if not open_tasks:
        return None
    result = ctx.ai.same_task(title, [{"id": t.id, "title": t.title} for t in open_tasks])
    match = next((t for t in open_tasks if t.id == result.value.id), None)
    ctx.log("same_task", "match" if match else "new", result=result)
    return match


def apply_task_candidate(ctx: Ctx, pending: PendingAction) -> Task | None:
    draft = TaskDraft.model_validate(pending.payload["draft"])
    assignee = ctx.session.get(Person, pending.payload["assignee_id"])
    assigner = ctx.session.get(Person, pending.requester_id)
    # Re-check at apply time: the tap may come long after the candidate was made.
    if assignee.status != "active" or not access.can_assign(ctx.policy, assigner, pending.payload["team_id"]):
        pending.state = "rejected"
        ctx.log("role_check", "denied", "assignment at apply")
        return None
    task = create_task(ctx, draft, assignee, assigner, pending.payload["team_id"], pending.source_event_ids,
                       ctx.parse_deadline(pending.payload["deadline"]))
    pending.state = "applied"
    dispatch(ctx, task, owner_alert=True)
    tell_team_supervisors(ctx, task)
    card = task_card(ctx, task)
    announce(ctx, task, card, f"group-new:{task.id}")
    if assigner.id != assignee.id:
        # Whoever gave it hears back personally, wherever they gave it: what was understood,
        # and that a change is just a message away.
        outbox.queue(ctx.session, ctx.company.id, assigner, card + msg.TASK_HELP, f"assigned:{task.id}",
                     category="task")
    return task


def tell_team_supervisors(ctx: Ctx, task: Task) -> None:
    """Work the owner gives goes past the team's supervisors, so each is told by DM;
    a supervisor's own assignment needs no such notice."""
    owner = ctx.session.get(Person, task.assigner_id)
    if not owner.is_owner:
        return
    assignee = ctx.session.get(Person, task.assignee_id)
    team = ctx.session.get(Team, task.team_id)
    text = task_card(ctx, task, msg.OWNER_ASSIGNED, msg.OWNER_ASSIGNED_AFTER, team=team.name if team else "-",
                     assigner=f"{owner.name} (Owner)", given=ctx.fmt_time(task.created_at))
    for supervisor in ctx.supervisors_of(task.team_id):
        if supervisor.id not in (owner.id, assignee.id):
            outbox.queue(ctx.session, ctx.company.id, supervisor, text, f"owner-task:{task.id}:{supervisor.id}",
                         category="task")


def task_fields(ctx: Ctx, task: Task, **extra) -> dict:
    """The facts every task message shows, straight from the ledger."""
    late = msg.TASK_LATE if task.status in OPEN and task.deadline and task.deadline < ctx.now else ""
    return {"title": task.title, "assignee": ctx.session.get(Person, task.assignee_id).name,
            "deadline": ctx.fmt_time(task.deadline) + late,
            "status": msg.STATUS_LABELS.get(task.status, task.status),
            "assigner": ctx.session.get(Person, task.assigner_id).name, **extra}


def task_card(ctx: Ctx, task: Task, header: str = msg.TASK_NEW, after: str = "", **extra) -> str:
    """Every message about a task: a header, then the same card (see messages.card)."""
    return msg.card(header, task_fields(ctx, task, **extra), after)


def create_task(ctx: Ctx, draft: TaskDraft, assignee: Person, assigner: Person, team_id: str,
                sources: list[str], deadline, job: Job | None = None) -> Task:
    title = draft.title
    if draft.quantity and draft.quantity.lower() not in title.lower():
        title = f"{draft.quantity} {title}"
    label = access.label([team_id], "supervisor")
    if job and job.access:
        label = access.narrowest(label, job.access)
    task = Task(
        company_id=ctx.company.id, title=title, quantity=draft.quantity,
        assignee_id=assignee.id, assigner_id=assigner.id, team_id=team_id, deadline=deadline,
        job_id=job.id if job else None, status="confirmed", source_event_ids=sources,
        access=label, created_at=ctx.now, last_progress_at=ctx.now,
    )
    ctx.session.add(task)
    ctx.session.flush()
    history(ctx, task, "created", after={"assignee": assignee.name, "deadline": str(deadline)}, actor=assigner)
    return task


def dispatch(ctx: Ctx, task: Task, owner_alert: bool) -> None:
    """Delivery to the worker never waits on the owner's acknowledgement. No buttons for
    the worker: they accept or report by just telling the bot."""
    assignee = ctx.session.get(Person, task.assignee_id)
    outbox.queue(ctx.session, ctx.company.id, assignee, task_card(ctx, task) + msg.TASK_HELP,
                 f"task:{task.id}:{assignee.id}:{task.last_progress_at.timestamp()}", category="task")
    if owner_alert:
        text = task_card(ctx, task, msg.OWNER_ALERT)
        buttons = [[{"text": "Accept", "data": f"t:{task.id}:ack"},
                    {"text": "Flag problem", "data": f"t:{task.id}:flag"}]]
        for owner in ctx.owners():
            if owner.id == task.assigner_id:  # gave it themselves; the card already told them
                continue
            outbox.queue(ctx.session, ctx.company.id, owner, text, f"owner:{task.id}:{owner.id}", buttons, "owner")


# ---- task lists: day-one briefing and whiteboard photos ----

def handle_list(ctx: Ctx, drafts: list[TaskDraft]) -> None:
    if not (ctx.person.is_owner or access.is_supervisor(ctx.person)):
        return cannot_assign(ctx)
    pending = PendingAction(
        company_id=ctx.company.id, kind="task_list", state="clarifying", requester_id=ctx.person.id,
        payload={"drafts": [d.model_dump() for d in drafts]}, source_event_ids=ctx.sources,
        created_at=ctx.now,
    )
    ctx.session.add(pending)
    ctx.session.flush()
    advance_list(ctx, pending, drafts)


def _list_team(requester: Person, assignee: Person) -> str | None:
    supervised = access.supervised_team_ids(requester)
    return next((m.team_id for m in assignee.memberships if m.team_id in supervised), None) or (
        assignee.memberships[0].team_id if assignee.memberships else None
    )


def advance_list(ctx: Ctx, pending: PendingAction, drafts: list[TaskDraft]) -> None:
    pending.payload = {**pending.payload, "drafts": [d.model_dump() for d in drafts]}
    for draft in drafts:
        matches = ctx.people_named(draft.assignee_name)
        if len(matches) > 1:  # the reply names one in full; apply looks it up again by name
            options = [{"id": p.id, "title": describe_person(ctx, p)} for p in matches]
            return _ask(ctx, pending, f"'{draft.title}': " + ask_which_person(draft.assignee_name, options))
        if not matches:
            return _ask(ctx, pending, msg.ASK_LIST_OWNER.format(title=draft.title))
    allowed = []
    for draft in drafts:
        team_id = _list_team(ctx.person, ctx.find_person(draft.assignee_name))
        if team_id and access.can_assign(ctx.policy, ctx.person, team_id):
            allowed.append(draft)
        else:
            observe(ctx, f"{draft.title} - {draft.assignee_name}", team_id)
    if not allowed:
        pending.state = "rejected"
        return
    drafts = allowed
    pending.payload = {**pending.payload, "drafts": [d.model_dump() for d in drafts]}

    def line(number: int, draft: TaskDraft) -> str:
        deadline = ctx.parse_deadline(draft.deadline_iso)
        when = f" ({ctx.fmt_time(deadline)})" if deadline else ""
        sure = f" [{draft.confidence:.0%} sure]" if draft.confidence < 1 else ""
        return f"{number}. {draft.title} - {draft.assignee_name}{when}{sure}"

    lines = "\n".join(line(i, d) for i, d in enumerate(drafts, 1))
    pending.state = "awaiting_tap"
    pending.approver_id = ctx.person.id
    ctx.session.flush()
    _confirm(ctx, pending, msg.CONFIRM_LIST.format(lines=lines))


def apply_task_list(ctx: Ctx, pending: PendingAction) -> list[Task]:
    requester = ctx.session.get(Person, pending.requester_id)
    created = []
    for raw in pending.payload["drafts"]:
        draft = TaskDraft.model_validate(raw)
        assignee = ctx.find_person(draft.assignee_name)
        if assignee is None:
            continue  # left the roster since the draft; the list was re-shown before tap
        team_id = _list_team(requester, assignee)
        if team_id is None or not access.can_assign(ctx.policy, requester, team_id):
            continue
        task = create_task(ctx, draft, assignee, requester, team_id, pending.source_event_ids,
                           ctx.parse_deadline(draft.deadline_iso))
        dispatch(ctx, task, owner_alert=False)
        tell_team_supervisors(ctx, task)
        created.append(task)
    pending.state = "applied"
    if created:  # one post for the whole list; every task shares the list's source
        lines = "\n\n".join(task_card(ctx, t) for t in created)
        announce(ctx, created[0], lines, f"group-list:{pending.id}")
        outbox.queue(ctx.session, ctx.company.id, requester, lines + msg.TASK_HELP, f"list-assigned:{pending.id}",
                     category="task")
    return created


# ---- progress on own task ----

def handle_progress(ctx: Ctx, ext: Extraction) -> None:
    # Work already reported done stays a candidate: "500 blades ho gayi" said twice must find
    # the blades task again, not the only other open task.
    tasks = list(ctx.session.scalars(select(Task).where(
        Task.company_id == ctx.company.id, Task.assignee_id == ctx.person.id,
        Task.status.in_(("confirmed", "accepted", "in_progress", "blocked", "done_pending")),
    ).order_by(Task.created_at)))
    if not tasks:
        if ext.progress == "request":  # nothing of theirs to turn down: just show the supervisor
            return observe(ctx, ctx.event.text or "")
        return _note_on_visible_task(ctx, ext.progress or "note")
    if len(tasks) == 1:
        return apply_progress(ctx, tasks[0], ext.progress or "note", new_deadline_iso=ext.new_deadline_iso)
    options = [{"id": t.id, "title": t.title} for t in tasks]
    result = ctx.ai.pick(ctx.event.text or "", options)
    ctx.log("pick_task", "picked" if result.value.id else "unclear", result=result)
    task = next((t for t in tasks if t.id == result.value.id), None)
    if task:
        return apply_progress(ctx, task, ext.progress or "note", new_deadline_iso=ext.new_deadline_iso)
    pending = PendingAction(
        company_id=ctx.company.id, kind="progress_pick", state="clarifying", requester_id=ctx.person.id,
        payload={"progress": ext.progress or "note", "options": options, "text": ctx.event.text or "",
                 "new_deadline_iso": ext.new_deadline_iso},
        source_event_ids=ctx.sources, created_at=ctx.now,
    )
    ctx.session.add(pending)
    ctx.session.flush()
    _ask(ctx, pending, msg.ASK_WHICH_TASK.format(options=", ".join(o["title"] for o in options)))


def _note_on_visible_task(ctx: Ctx, progress: str = "note") -> None:
    """Someone other than the assignee updates a task ("part arrived"). It lands on the
    existing task as history and never moves its status, unless the owner said it: the
    owner may set any task's status ("Ankit ka die repair ho gaya")."""
    visible = [t for t in ctx.session.scalars(select(Task).where(
        Task.company_id == ctx.company.id, Task.status.in_(OPEN)
    )) if access.can_see_task(ctx.person, t)]
    task = None
    if visible:  # the assignee is named so "Ankit ka blades" picks Ankit's
        options = [{"id": t.id, "title": f"{t.title} ({ctx.session.get(Person, t.assignee_id).name})"}
                   for t in visible]
        result = ctx.ai.pick(ctx.event.text or "", options)
        ctx.log("pick_task", "picked" if result.value.id else "unclear", result=result)
        task = next((t for t in visible if t.id == result.value.id), None)
    if task is None:
        ctx.log("progress", "no_open_task")
        return
    if ctx.person.is_owner and progress in ("done", "stuck", "started"):
        return _owner_sets_status(ctx, task, progress)
    history(ctx, task, "update_note", after={"text": ctx.event.text})


def _owner_sets_status(ctx: Ctx, task: Task, progress: str) -> None:
    """Done closes the task at once: the owner is also the one who would confirm it.
    Acceptance stays the worker's own event (brief 3.6)."""
    before = task.status
    if progress == "done":
        confirm_completion(ctx, task)
    else:
        task.status = "blocked" if progress == "stuck" else "in_progress"
        task.last_progress_at = ctx.now
        history(ctx, task, "status_set_by_owner", {"status": before}, {"status": task.status})
        assignee = ctx.session.get(Person, task.assignee_id)
        status = msg.STATUS_LABELS.get(task.status, task.status)
        changed = msg.CHANGED.format(change=f"Status: {status}")
        outbox.queue(ctx.session, ctx.company.id, assignee, task_card(ctx, task, msg.TASK_UPDATED, changed),
                     f"owner-status:{task.id}:{ctx.event.id}", category="task")
        _report_update(ctx, task, ctx.event.text or "")
        # Like any confirmed change, the group the task lives in sees it.
        announce(ctx, task, task_card(ctx, task, msg.TASK_UPDATED_OWNER, changed),
                 f"group-owner-status:{task.id}:{ctx.event.id}")
    outbox.queue(ctx.session, ctx.company.id, ctx.person, task_card(ctx, task, msg.OWNER_STATUS_SET),
                 f"owner-status-ack:{ctx.event.id}", category="task")
    ctx.log("progress", task.status, f"set by owner: {progress}")


def apply_progress(ctx: Ctx, task: Task, progress: str, text: str | None = None,
                   new_deadline_iso: str | None = None) -> None:
    """text is the worker's own words, when they came in an earlier message than this one."""
    before = task.status
    if text is None:
        text = ctx.event.text if ctx.event and ctx.event.kind != "callback" else ""
    if progress == "done" and before == "done_pending":
        # Said again: nothing changes, and the supervisor is not asked a second time.
        _ack_worker(ctx, task, msg.ALREADY_DONE_PENDING.format(
            title=task.title, names=_names(_completion_confirmers(ctx, task)) or "Supervisor"), card=False)
        ctx.log("progress", "already_done_pending")
        return
    partial = _partial_count(text or "", task) if progress == "done" else None
    if partial:
        # "500 me se 200 ho gayi" is progress, not completion: the task stays open.
        ctx.log("progress", "partial", f"{partial[0]} of {partial[1]}")
        progress = "started"
    if progress == "request":
        deadline = ctx.parse_deadline(new_deadline_iso)
        # A time they offer is a new deadline; otherwise they are saying they cannot do it.
        return worker_request(ctx, task, text, {"deadline": deadline.isoformat()}
                              if deadline and deadline > ctx.now else {"release": True})
    if progress == "accepted":
        if task.status == "confirmed":
            task.status = "accepted"
            _report_accepted(ctx, task)
        history(ctx, task, "worker_accepted", {"status": before}, {"status": task.status})
    elif progress == "stuck":
        task.status = "blocked"
        history(ctx, task, "blocked", {"status": before}, {"status": "blocked"})
        if before != "blocked":  # the supervisor already knows
            escalate_blocked(ctx, task, ctx.event.text if ctx.event else "")
    elif progress == "note" and task.status == "blocked":
        history(ctx, task, "update_note", after={"text": text})
        _report_update(ctx, task, text)
    elif progress == "done":
        task.status = "done_pending"
        history(ctx, task, "done_reported", {"status": before}, {"status": "done_pending"})
        _ask_completion(ctx, task)
    else:
        task.status = "in_progress"
        if before == "blocked":  # work restarted, so the reminder chain may run again
            task.nudged_at = task.escalated_at = None
        history(ctx, task, "progress", {"status": before},
                {"status": "in_progress", "text": text})
        _report_update(ctx, task, text)
    task.last_progress_at = ctx.now
    ctx.log("progress", task.status, progress)
    if partial:
        header = msg.WORKER_ACK_PARTIAL.format(done=partial[0], total=partial[1])
    else:
        header = msg.WORKER_ACK
    told = _completion_confirmers(ctx, task) if progress == "done" else _update_readers(ctx, task)
    _ack_worker(ctx, task, header, msg.WORKER_ACK_TOLD.format(names=_names(told)) if told else "")


# "500 me se 200", "200/500", "200 out of 500"
_COUNT_OF = re.compile(r"(\d+)\s*(?:me|mein|men|में)\s*se\s*(\d+)", re.I)
_OUT_OF = re.compile(r"(\d+)\s*(?:/|out of|of)\s*(\d+)", re.I)
_COUNT_UNIT = re.compile(r"(\d+)\s+([^\W\d_]+)")


def _partial_count(text: str, task: Task) -> tuple[int, int] | None:
    """(done, total) when a "done" message reports only part of the job, else None. A
    number counts only next to the task's own words ("200 blades"), so "machine 2 ka kaam
    ho gaya" is not read as 2 of 500."""
    if m := _COUNT_OF.search(text):
        total, done = int(m[1]), int(m[2])
    elif m := _OUT_OF.search(text):
        done, total = int(m[1]), int(m[2])
    else:
        qty = re.search(r"\d+", task.quantity or task.title or "")
        if not qty:
            return None
        units = {w.lower() for w in re.findall(r"[^\W\d_]{3,}", task.title or "")}
        counts = [int(n) for n, word in _COUNT_UNIT.findall(text) if word.lower() in units]
        if not counts:
            return None
        done, total = max(counts), int(qty[0])
    return (done, total) if 0 < done < total else None


def _update_readers(ctx: Ctx, task: Task) -> list[Person]:
    """Who hears a worker's update: the team's supervisors and the assigner."""
    people = {p.id: p for p in ctx.supervisors_of(task.team_id)}
    people.setdefault(task.assigner_id, ctx.session.get(Person, task.assigner_id))
    return [p for p in people.values() if p and p.status == "active" and p.id != task.assignee_id]


def _completion_confirmers(ctx: Ctx, task: Task) -> list[Person]:
    people = {p.id: p for p in ctx.supervisors_of(task.team_id)}
    people[task.assigner_id] = ctx.session.get(Person, task.assigner_id)
    return [p for p in people.values() if p and p.status == "active" and p.id != task.assignee_id]


def _names(people: list[Person]) -> str:
    return ", ".join(p.name for p in people)


def _ack_worker(ctx: Ctx, task: Task, header: str, after: str = "", card: bool = True) -> None:
    """The worker's own message gets a reply, so they know it was understood. Only when the
    worker themself wrote it; a tap or someone else's update needs none."""
    if ctx.event is None or ctx.event.kind == "callback" or ctx.person is None or ctx.person.id != task.assignee_id:
        return
    text = task_card(ctx, task, header, after) if card else header
    outbox.queue(ctx.session, ctx.company.id, ctx.person, text, f"ack:{task.id}:{ctx.event.id}", category="task")


def _report_update(ctx: Ctx, task: Task, text: str) -> None:
    """The assigner and the team's supervisors hear the worker's own words ("part aane mein 5
    din"), so nobody has to ask. Stuck and done have their own messages; the sender is skipped."""
    if not ctx.policy.progress_updates_to_supervisor or ctx.event is None or not text:
        return
    assignee = ctx.session.get(Person, task.assignee_id)
    notice = task_card(ctx, task, msg.PROGRESS_UPDATE.format(assignee=assignee.name),
                       msg.WORKER_SAID.format(text=text))
    people = {p.id: p for p in ctx.supervisors_of(task.team_id)}
    people.setdefault(task.assigner_id, ctx.session.get(Person, task.assigner_id))
    for person in people.values():
        if person.status == "active" and person.id != (ctx.person.id if ctx.person else None):
            outbox.queue(ctx.session, ctx.company.id, person, notice,
                         f"update:{task.id}:{person.id}:{ctx.event.id}", category="task")


def _report_accepted(ctx: Ctx, task: Task) -> None:
    """The assigner, the team's supervisors and the admins hear by DM that the worker took it on.
    An admin hears only if they may see the task: the admin flag alone does not make a worker
    one of the people told about someone else's work."""
    assignee = ctx.session.get(Person, task.assignee_id)
    notice = task_card(ctx, task, msg.TASK_ACCEPTED.format(assignee=assignee.name))
    people = {p.id: p for p in ctx.supervisors_of(task.team_id)}
    people.setdefault(task.assigner_id, ctx.session.get(Person, task.assigner_id))
    people.update({p.id: p for p in ctx.active_people() if p.is_admin and access.can_see_task(p, task)})
    for person in people.values():
        if person.status == "active" and person.id != assignee.id:
            outbox.queue(ctx.session, ctx.company.id, person, notice, f"accepted:{task.id}:{person.id}",
                         category="task")


def escalate_blocked(ctx: Ctx, task: Task, detail: str) -> None:
    """A worker who says stuck has already spoken, so no nudge: straight to a human."""
    assignee = ctx.session.get(Person, task.assignee_id)
    task.escalated_at = ctx.now
    text = task_card(ctx, task, msg.BLOCKED.format(assignee=assignee.name),
                     msg.BLOCKED_WHY.format(detail=detail) if detail else "")
    for person in ctx.supervisors_of(task.team_id) or ctx.owners():
        outbox.queue(ctx.session, ctx.company.id, person, text, f"blocked:{task.id}:{person.id}:{ctx.now.timestamp()}")


def _ask_completion(ctx: Ctx, task: Task) -> None:
    assignee = ctx.session.get(Person, task.assignee_id)
    text = task_card(ctx, task, msg.DONE_CHECK.format(assignee=assignee.name))
    buttons = [[{"text": "Confirm done", "data": f"t:{task.id}:close"}]]
    people = {p.id: p for p in ctx.supervisors_of(task.team_id)}
    people[task.assigner_id] = ctx.session.get(Person, task.assigner_id)
    for person in people.values():
        if access.can_confirm_completion(ctx.policy, person, task):
            outbox.queue(ctx.session, ctx.company.id, person, text,
                         f"done:{task.id}:{person.id}:{ctx.now.timestamp()}", buttons, "confirm")


# ---- worker asks to drop or move their task ----
# "Main nahi kar paunga" or "kal tak hi ho payega" changes nothing by itself: it goes to the
# person who gave the task, who approves or declines with a tap, or answers in words. Only
# an approval is news for the owner and the group; a decline goes back to the worker alone.

def _request_approver(ctx: Ctx, task: Task) -> Person | None:
    """Whoever gave the task; if they cannot answer, the team's supervisor, then the owner."""
    assigner = ctx.session.get(Person, task.assigner_id)
    if assigner and assigner.status == "active" and assigner.id != task.assignee_id:
        return assigner
    return next((p for p in [*ctx.supervisors_of(task.team_id), *ctx.owners()]
                 if p.id != task.assignee_id), None)


def _request_changes(pending: PendingAction) -> dict:
    """What the worker asked for: deadline, quantity, assignee_id, or release (can't do it)."""
    changes = pending.payload.get("changes")
    if changes is None:  # requests made before edits were supported
        deadline = pending.payload.get("new_deadline")
        changes = {"deadline": deadline} if deadline else {"release": True}
    return changes


def _request_kind(ctx: Ctx, pending: PendingAction) -> str:
    changes = _request_changes(pending)
    if changes.get("release"):
        return msg.REQUEST_KIND_CANT
    parts = []
    if "deadline" in changes:
        parts.append(msg.REQUEST_KIND_TIME.format(deadline=ctx.fmt_time(ctx.parse_deadline(changes["deadline"]))))
    if "quantity" in changes:
        parts.append(msg.REQUEST_KIND_QUANTITY.format(quantity=changes["quantity"]))
    if "assignee_id" in changes:
        parts.append(msg.REQUEST_KIND_PERSON.format(name=ctx.session.get(Person, changes["assignee_id"]).name))
    return ", ".join(parts) or msg.REQUEST_KIND_CANT


def _decision_buttons(pending: PendingAction) -> list:
    return [[{"text": "Approve", "data": f"p:{pending.id}:yes"},
             {"text": "Decline", "data": f"p:{pending.id}:no"}]]


def open_request(ctx: Ctx, **where) -> PendingAction | None:
    query = select(PendingAction).where(
        PendingAction.company_id == ctx.company.id, PendingAction.kind == "worker_request",
        PendingAction.state == "awaiting_tap")
    for column, value in where.items():
        query = query.where(getattr(PendingAction, column) == value)
    return ctx.session.scalars(query.order_by(PendingAction.created_at.desc())).first()


def worker_request(ctx: Ctx, task: Task, text: str, changes: dict) -> None:
    """changes as in _request_changes. Nothing on the task moves until the approver says yes."""
    approver = _request_approver(ctx, task)
    if approver is None:
        return observe(ctx, text, task=task)
    # A newer request about the same task replaces the old one: only its buttons count.
    for old in ctx.session.scalars(select(PendingAction).where(
            PendingAction.kind == "worker_request", PendingAction.state == "awaiting_tap",
            PendingAction.requester_id == ctx.person.id)):
        if old.payload.get("task_id") == task.id:
            old.state = "expired"
    pending = PendingAction(
        company_id=ctx.company.id, kind="worker_request", state="awaiting_tap", requester_id=ctx.person.id,
        approver_id=approver.id,
        payload={"task_id": task.id, "text": text, "changes": changes, "snapshot": _terms(task)},
        source_event_ids=ctx.sources, created_at=ctx.now,
    )
    ctx.session.add(pending)
    ctx.session.flush()
    history(ctx, task, "request_made", after={"text": text, "changes": changes})
    request = _request_kind(ctx, pending)
    said = msg.REQUEST_SAID.format(request=request, who=ctx.person.name, text=text)
    outbox.queue(ctx.session, ctx.company.id, approver, task_card(
        ctx, task, msg.REQUEST_TO_SUPERVISOR.format(worker=ctx.person.name),
        f"{said}\n\n{msg.REQUEST_ASK_SUPERVISOR.format(worker=ctx.person.name)}",
    ), f"request:{pending.id}", _decision_buttons(pending), "confirm")
    ask_in_place(ctx, task_card(ctx, task, msg.REQUEST_SENT.format(supervisor=approver.name),
                                msg.REQUEST_SAID.format(request=request, who="Aap", text=text)),
                 f"request-sent:{pending.id}")
    ctx.log("request", "sent", request)


def apply_worker_request(ctx: Ctx, pending: PendingAction) -> None:
    task = ctx.session.get(Task, pending.payload["task_id"])
    worker = ctx.session.get(Person, pending.requester_id)
    supervisor = ctx.person
    if task is None or task.status not in OPEN or task.assignee_id != worker.id:
        pending.state = "rejected"
        ctx.log("request", "stale")
        return
    changes = _request_changes(pending)
    before = {"status": task.status, "deadline": str(task.deadline), "quantity": task.quantity,
              "assignee_id": task.assignee_id}
    lines = []
    new_assignee = None
    if changes.get("release"):
        lines.append(msg.REQUEST_CHANGE_RELEASED.format(worker=worker.name))
        task.status = "cancelled"
        task.closed_at = ctx.now
    else:
        if deadline := ctx.parse_deadline(changes.get("deadline")):
            lines.append(msg.REQUEST_CHANGE_TIME.format(old=ctx.fmt_time(task.deadline), new=ctx.fmt_time(deadline)))
            task.deadline = deadline
        if quantity := changes.get("quantity"):
            lines.append(msg.REQUEST_CHANGE_QUANTITY.format(old=task.quantity or "-", new=quantity))
            task.title = _retitle(task.title, task.quantity, quantity)
            task.quantity = quantity
        if changes.get("assignee_id"):
            new_assignee = ctx.session.get(Person, changes["assignee_id"])
            lines.append(msg.REQUEST_CHANGE_PERSON.format(worker=worker.name, new=new_assignee.name))
            task.assignee_id = new_assignee.id
            task.status = "confirmed"  # acceptance belonged to the previous person
        task.nudged_at = task.escalated_at = None  # new terms restart the reminder chain
        task.last_progress_at = ctx.now
    change = "\n".join(lines)
    row = history(ctx, task, "request_approved", before,
                  {"status": task.status, "deadline": str(task.deadline), "quantity": task.quantity,
                   "assignee_id": task.assignee_id, "by": supervisor.name})
    pending.state = "applied"
    reason = pending.payload.get("reason") or ""
    changed = msg.CHANGED.format(change=change)
    with_reason = f"{changed}\n{msg.REQUEST_REASON.format(reason=reason)}" if reason else changed
    outbox.queue(ctx.session, ctx.company.id, worker, task_card(
        ctx, task, msg.REQUEST_APPROVED_WORKER.format(supervisor=supervisor.name), with_reason),
        f"request-ok:{row.id}", category="task")
    said = msg.REQUEST_SAID.format(request=_request_kind(ctx, pending), who=worker.name,
                                   text=pending.payload.get("text", ""))
    notice = task_card(ctx, task, msg.REQUEST_APPROVED_NOTICE.format(worker=worker.name, supervisor=supervisor.name),
                       f"{changed}\n\n{said}")
    for owner in ctx.owners():
        if owner.id not in (supervisor.id, worker.id):
            outbox.queue(ctx.session, ctx.company.id, owner, notice, f"request-ok:{row.id}:{owner.id}",
                         category="owner")
    if (chat_id := origin_group(ctx, task)) is not None:  # where the task was given
        outbox.queue_group(ctx.session, ctx.company.id, chat_id, notice, f"request-ok:{row.id}:{chat_id}")
    outbox.queue(ctx.session, ctx.company.id, supervisor, task_card(
        ctx, task, msg.REQUEST_DONE_APPROVED.format(worker=worker.name), changed),
        f"request-ok:{row.id}:{supervisor.id}", category="task")
    if new_assignee is not None:  # the new person gets the task like any new one
        dispatch(ctx, task, owner_alert=False)
    ctx.log("request", "approved", change)


def decline_worker_request(ctx: Ctx, pending: PendingAction) -> None:
    """The worker alone hears it; the owner and the group never saw the request."""
    task = ctx.session.get(Task, pending.payload["task_id"])
    worker = ctx.session.get(Person, pending.requester_id)
    pending.state = "rejected"
    if task is None:
        return
    row = history(ctx, task, "request_declined", after={"by": ctx.person.name})
    reason = pending.payload.get("reason") or ""
    outbox.queue(ctx.session, ctx.company.id, worker, task_card(
        ctx, task, msg.REQUEST_DECLINED_WORKER.format(supervisor=ctx.person.name),
        msg.REQUEST_REASON.format(reason=reason) if reason else ""), f"request-no:{row.id}", category="task")
    outbox.queue(ctx.session, ctx.company.id, ctx.person, task_card(
        ctx, task, msg.REQUEST_DONE_DECLINED.format(worker=worker.name)),
        f"request-no:{row.id}:{ctx.person.id}", category="task")
    ctx.log("request", "declined")


def supervisor_reply(ctx: Ctx, text: str) -> bool:
    """The supervisor answers a request in words: approve, decline (with a reason), or a
    reason or question for the worker, which the bot passes on. False if it is not about it."""
    pending = open_request(ctx, approver_id=ctx.person.id)
    if pending is None:
        return False
    result = ctx.ai.read_supervisor_reply(pending.payload.get("text", ""), text)
    reply = result.value
    ctx.log("request_reply", reply.action, result=result)
    if reply.action == "unrelated":
        return False
    pending.payload = {**pending.payload, "reason": reply.message_to_worker.strip()}
    if reply.action == "approve":
        apply_worker_request(ctx, pending)
        return True
    if reply.action == "decline":
        decline_worker_request(ctx, pending)
        return True
    message = reply.message_to_worker.strip() or text
    task = ctx.session.get(Task, pending.payload["task_id"])
    worker = ctx.session.get(Person, pending.requester_id)
    pending.payload = {**pending.payload, "reason": "", "asked": True}
    history(ctx, task, "request_message", after={"from": ctx.person.name, "text": message})
    outbox.queue(ctx.session, ctx.company.id, worker, task_card(
        ctx, task, msg.REQUEST_SUPERVISOR_SAYS.format(supervisor=ctx.person.name),
        msg.REQUEST_SUPERVISOR_SAID.format(supervisor=ctx.person.name, text=message)),
        f"request-msg:{ctx.event.id}", category="task")
    outbox.queue(ctx.session, ctx.company.id, ctx.person, msg.REQUEST_RELAYED.format(
        worker=worker.name, text=message), f"request-msg-ack:{ctx.event.id}", category="task")
    return True


def worker_reply(ctx: Ctx, text: str) -> bool:
    """The worker answers what the supervisor asked; it goes back with the buttons again."""
    pending = open_request(ctx, requester_id=ctx.person.id)
    if pending is None or not pending.payload.get("asked"):
        return False
    task = ctx.session.get(Task, pending.payload["task_id"])
    supervisor = ctx.session.get(Person, pending.approver_id)
    pending.payload = {**pending.payload, "asked": False}
    history(ctx, task, "request_message", after={"from": ctx.person.name, "text": text})
    said = msg.REQUEST_SAID.format(request=_request_kind(ctx, pending), who=ctx.person.name, text=text)
    outbox.queue(ctx.session, ctx.company.id, supervisor, task_card(
        ctx, task, msg.REQUEST_WORKER_REPLY.format(worker=ctx.person.name),
        f"{said}\n\n{msg.REQUEST_ASK_SUPERVISOR.format(worker=ctx.person.name)}"),
        f"request-reply:{ctx.event.id}", _decision_buttons(pending), "confirm")
    outbox.queue(ctx.session, ctx.company.id, ctx.person, msg.REQUEST_RELAYED_TO_SUPERVISOR.format(
        supervisor=supervisor.name), f"request-reply-ack:{ctx.event.id}", category="task")
    ctx.log("request", "worker_replied")
    return True


# ---- corrections to task terms ----

def handle_term_change(ctx: Ctx, ext: Extraction) -> None:
    visible = [t for t in ctx.session.scalars(select(Task).where(
        Task.company_id == ctx.company.id, Task.status.in_(OPEN)
    )) if access.can_see_task(ctx.person, t)]
    task = None
    if visible:
        options = [{"id": t.id, "title": f"{t.title} ({ctx.session.get(Person, t.assignee_id).name})"}
                   for t in visible]
        # "Update the time to 7 pm" names no task: the recent lines in this chat do.
        from app.qa import recent_lines
        lines = recent_lines(ctx)
        text = ("Recent messages:\n" + "\n".join(lines) + "\nNew message: " if lines else "") + (ctx.event.text or "")
        result = ctx.ai.pick(text, options)
        ctx.log("pick_task", "picked" if result.value.id else "unclear", result=result)
        task = next((t for t in visible if t.id == result.value.id), None)
        if task is None:
            task = _just_given_here(ctx, visible)
    if task is None and not ext.new_assignee_name:
        # "actually Thursday" names no task, so it may correct news this person sent.
        from app import info
        if info.has_sent_items(ctx):
            return info.handle_info_correction(ctx, ext)
    # Role check runs in code before anything changes.
    if task is None or not access.can_change_terms(ctx.policy, ctx.person, task):
        # The worker asking to change their own task: it goes to the supervisor to decide.
        own = task if task is not None and task.assignee_id == ctx.person.id else (
            _own_task(ctx) if task is None else None)
        if own is not None:
            return _worker_edit(ctx, own, ext)
        ctx.log("role_check", "denied", "term change")
        observe(ctx, ctx.event.text or "", task=task)
        return

    changes: dict = {}
    if ext.cancel_task:
        changes["cancel"] = True
    elif ext.new_assignee_name:
        matches = ctx.people_named(ext.new_assignee_name)
        if len(matches) != 1:
            question = ask_which_person(ext.new_assignee_name, [
                {"id": p.id, "title": describe_person(ctx, p)} for p in matches
            ]) if matches else msg.ASK_UNKNOWN_PERSON.format(name=ext.new_assignee_name)
            ask_in_place(ctx, question, f"ask-person:{ctx.event.id}")
            return
        changes["assignee_id"] = matches[0].id
    if "cancel" in changes:
        pass
    elif deadline := ctx.parse_deadline(ext.new_deadline_iso):
        if deadline < ctx.now:
            ask_in_place(ctx, msg.ASK_PAST_DEADLINE.format(when=ctx.fmt_time(deadline)),
                         f"ask-deadline:{ctx.event.id}")
            return
        changes["deadline"] = deadline.isoformat()
    if ext.new_quantity and "cancel" not in changes:
        changes["quantity"] = ext.new_quantity
    if not changes:
        # The task is known but not what to change: ask, never stay silent.
        ctx.log("term_change", "nothing_to_change")
        ask_in_place(ctx, msg.ASK_WHAT_CHANGE.format(title=task.title), f"ask-change:{ctx.event.id}")
        return

    pending = PendingAction(
        company_id=ctx.company.id, kind="term_change", state="awaiting_tap", requester_id=ctx.person.id,
        approver_id=ctx.person.id, payload={"task_id": task.id, "changes": changes, "snapshot": _terms(task)},
        source_event_ids=ctx.sources, created_at=ctx.now,
    )
    ctx.session.add(pending)
    ctx.session.flush()
    # No read-back on an edit: the reply shows the task as it now stands, and a wrong
    # detail is fixed by just saying so.
    if not _gate(ctx, "term_change"):
        return apply_term_change(ctx, pending)
    _confirm(ctx, pending, task_card(ctx, task, msg.CONFIRM_TERM_CHANGE,
                                     msg.CHANGED.format(change=describe_change(ctx, task, changes))))
    ctx.log("gate", "awaiting_tap", "term_change")


def _own_task(ctx: Ctx) -> Task | None:
    """The sender's own open task that the message is about, if it can be told."""
    tasks = list(ctx.session.scalars(select(Task).where(
        Task.company_id == ctx.company.id, Task.assignee_id == ctx.person.id, Task.status.in_(OPEN),
    ).order_by(Task.created_at)))
    if len(tasks) == 1:
        return tasks[0]
    if not tasks:
        return None
    result = ctx.ai.pick(ctx.event.text or "", [{"id": t.id, "title": t.title} for t in tasks])
    return next((t for t in tasks if t.id == result.value.id), None)


def _worker_edit(ctx: Ctx, task: Task, ext: Extraction) -> None:
    """"Deadline badha do", "quantity kam kar do", "Suresh ko de do", "hata do", from the
    person doing it. Becomes a request with Approve / Decline for whoever gave the task."""
    changes: dict = {}
    if ext.cancel_task:
        changes["release"] = True
    else:
        if ext.new_assignee_name:
            matches = [p for p in ctx.people_named(ext.new_assignee_name) if p.id != ctx.person.id]
            if len(matches) != 1:
                question = ask_which_person(ext.new_assignee_name, [
                    {"id": p.id, "title": describe_person(ctx, p)} for p in matches
                ]) if matches else msg.ASK_UNKNOWN_PERSON.format(name=ext.new_assignee_name)
                ask_in_place(ctx, question, f"ask-person:{ctx.event.id}")
                return
            changes["assignee_id"] = matches[0].id
        if deadline := ctx.parse_deadline(ext.new_deadline_iso):
            if deadline < ctx.now:
                ask_in_place(ctx, msg.ASK_PAST_DEADLINE.format(when=ctx.fmt_time(deadline)),
                             f"ask-deadline:{ctx.event.id}")
                return
            changes["deadline"] = deadline.isoformat()
        if ext.new_quantity:
            changes["quantity"] = ext.new_quantity
    if not changes:
        ask_in_place(ctx, msg.ASK_WHAT_CHANGE.format(title=task.title), f"ask-change:{ctx.event.id}")
        return
    worker_request(ctx, task, ctx.event.text or "", changes)


def _just_given_here(ctx: Ctx, visible: list[Task]) -> Task | None:
    """The one task this person gave or got in this chat in the last half hour, if there is
    exactly one: what a bare "time badal do" right after it means."""
    since = ctx.now - timedelta(minutes=30)
    recent = []
    for task in visible:
        if ctx.person.id not in (task.assigner_id, task.assignee_id) or task.created_at < since:
            continue
        first = ctx.session.get(Event, task.source_event_ids[0]) if task.source_event_ids else None
        if first is not None and first.chat_id == ctx.event.chat_id:
            recent.append(task)
    if len(recent) == 1:
        ctx.log("pick_task", "recent", recent[0].title)
        return recent[0]
    return None


def _retitle(title: str, old: str | None, new: str) -> str:
    """The title carries the quantity (see create_task), so it must change with it."""
    return title.replace(old, new, 1) if old and old in title else f"{new} {title}"


def _terms(task: Task) -> dict:
    """What a pending change was shown against. A tap on an older view must not apply."""
    deadline = task.deadline.astimezone(timezone.utc).isoformat() if task.deadline else None
    return {"assignee_id": task.assignee_id, "deadline": deadline, "quantity": task.quantity}


def describe_change(ctx: Ctx, task: Task, changes: dict) -> str:
    if changes.get("cancel"):
        return "Kaam hata dena hai"
    parts = []
    if "assignee_id" in changes:
        parts.append(f"Kisko: {ctx.session.get(Person, changes['assignee_id']).name}")
    if "deadline" in changes:
        parts.append(f"Kab tak: {ctx.fmt_time(ctx.parse_deadline(changes['deadline']))}")
    if "quantity" in changes:
        parts.append(f"Quantity: {changes['quantity']}")
    return "\n".join(parts)


def apply_term_change(ctx: Ctx, pending: PendingAction) -> None:
    """Same task updated, then close the loop with everyone affected."""
    task = ctx.session.get(Task, pending.payload["task_id"])
    changes = pending.payload["changes"]
    requester = ctx.session.get(Person, pending.requester_id)
    # Re-check at apply time: authority or the task may have changed since the candidate was made.
    stale = pending.payload.get("snapshot") not in (None, _terms(task))
    if stale or task.status not in OPEN or not access.can_change_terms(ctx.policy, requester, task):
        pending.state = "rejected"
        ctx.log("role_check", "denied", "term change at apply")
        return
    old_assignee = ctx.session.get(Person, task.assignee_id)
    if changes.get("cancel"):
        return _cancel_task(ctx, pending, task, requester, old_assignee)
    before = {"assignee_id": task.assignee_id, "deadline": str(task.deadline), "quantity": task.quantity,
              "title": task.title}
    if "assignee_id" in changes:
        task.assignee_id = changes["assignee_id"]
        task.status = "confirmed"  # acceptance belonged to the previous person
    if "deadline" in changes:
        task.deadline = ctx.parse_deadline(changes["deadline"])
    if "quantity" in changes:
        task.title = _retitle(task.title, task.quantity, changes["quantity"])
        task.quantity = changes["quantity"]
    # New terms restart the reminder chain.
    task.nudged_at = task.escalated_at = None
    task.last_progress_at = ctx.now
    row = history(ctx, task, "terms_corrected", before, changes, actor=requester)
    pending.state = "applied"

    changed = msg.CHANGED.format(change=describe_change(ctx, task, changes))
    assignee = ctx.session.get(Person, task.assignee_id)
    # "Kya badla" first, then the whole task as it now stands.
    _reply_done(ctx, task, requester, task_card(ctx, task, f"{msg.TASK_CHANGE_DONE}\n\n{changed}") + msg.TASK_HELP,
                f"change:{row.id}")
    if "assignee_id" in changes:
        outbox.queue(ctx.session, ctx.company.id, old_assignee,
                     task_card(ctx, task, msg.TASK_WITHDRAWN.format(new=assignee.name)),
                     f"withdrawn:{row.id}", category="task")
        dispatch(ctx, task, owner_alert=False)
    else:
        outbox.queue(ctx.session, ctx.company.id, assignee, task_card(ctx, task, msg.TASK_UPDATED, changed),
                     f"updated:{row.id}:{assignee.id}", category="task")
    for owner in ctx.owners():  # the owner saw the original alert
        if owner.id != requester.id and access.can_see_task(owner, task):
            outbox.queue(ctx.session, ctx.company.id, owner, task_card(ctx, task, msg.TASK_UPDATED_OWNER, changed),
                         f"updated:{row.id}:{owner.id}", category="owner")


def _cancel_task(ctx: Ctx, pending: PendingAction, task: Task, requester: Person, assignee: Person) -> None:
    before = task.status
    task.status = "cancelled"
    task.closed_at = ctx.now  # off the reminder scan, and ages out like a finished task
    row = history(ctx, task, "cancelled", {"status": before}, {"status": "cancelled"}, actor=requester)
    pending.state = "applied"
    by = msg.CANCELLED_BY.format(by=requester.name)
    _reply_done(ctx, task, requester, task_card(ctx, task, msg.TASK_CANCEL_DONE), f"change:{row.id}")
    if assignee.id != requester.id:
        outbox.queue(ctx.session, ctx.company.id, assignee, task_card(ctx, task, msg.TASK_CANCELLED, by),
                     f"cancelled:{row.id}", category="task")
    for owner in ctx.owners():
        if owner.id != requester.id and access.can_see_task(owner, task):
            outbox.queue(ctx.session, ctx.company.id, owner, task_card(ctx, task, msg.TASK_CANCELLED_OWNER, by),
                         f"cancelled:{row.id}:{owner.id}", category="owner")


def _reply_done(ctx: Ctx, task: Task, requester: Person, text: str, dedupe_key: str) -> None:
    """The full picture after a change: in the task's groups, and to the person who asked
    for it wherever they asked, so they always hear back once."""
    groups = task_groups(ctx, task)
    for chat_id in groups:
        outbox.queue_group(ctx.session, ctx.company.id, chat_id, text, f"group-{dedupe_key}:{chat_id}")
    asked_in = ctx.event.chat_id if ctx.event is not None else None
    if asked_in not in groups:
        outbox.queue(ctx.session, ctx.company.id, requester, text, f"{dedupe_key}:{requester.id}", category="task")


# ---- button actions ----

def acknowledged_by(ctx: Ctx, task: Task, person: Person) -> bool:
    return ctx.session.scalar(select(TaskHistory.id).where(
        TaskHistory.task_id == task.id, TaskHistory.event_type == "owner_acknowledged",
        TaskHistory.actor_id == person.id,
    ).limit(1)) is not None


def owner_acknowledge(ctx: Ctx, task: Task) -> None:
    """Records "seen" and nothing else. The status does not move."""
    history(ctx, task, "owner_acknowledged", {"status": task.status}, {"status": task.status})


def owner_flag(ctx: Ctx, task: Task) -> None:
    before = task.status
    task.status = "blocked"
    history(ctx, task, "owner_flagged", {"status": before}, {"status": "blocked"})
    for person in ctx.supervisors_of(task.team_id):
        outbox.queue(ctx.session, ctx.company.id, person, task_card(ctx, task, msg.FLAGGED),
                     f"flag:{task.id}:{person.id}")


def confirm_completion(ctx: Ctx, task: Task) -> None:
    before = task.status
    task.status = "closed"
    task.closed_at = ctx.now
    history(ctx, task, "completion_confirmed", {"status": before}, {"status": "closed"})
    assignee = ctx.session.get(Person, task.assignee_id)
    closed = task_card(ctx, task, msg.TASK_CLOSED)
    outbox.queue(ctx.session, ctx.company.id, assignee, closed, f"closed:{task.id}")
    announce(ctx, task, closed, f"group-closed:{task.id}")
