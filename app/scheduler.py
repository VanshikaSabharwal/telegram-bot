"""Scheduled scan. Nothing here needs a worker message: overdue and stalled tasks
move on their own, one nudge then one escalation, then it stops (brief 3.2)."""
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import messages as msg, outbox
from app.ai.base import AIProvider
from app.context import Ctx
from app.models import Company, PendingAction, Person, Task
from app.tasks import task_card

CHAIN_STATUSES = ("confirmed", "accepted", "in_progress")


def _run_chain(ctx: Ctx) -> None:
    timers = ctx.policy.timers
    nudge_after = timedelta(minutes=timers.nudge_after_deadline_minutes)
    escalate_after = timedelta(minutes=timers.escalate_after_nudge_minutes)
    stalled_after = timedelta(hours=timers.stalled_after_hours)
    tasks = ctx.session.scalars(select(Task).where(
        Task.company_id == ctx.company.id, Task.status.in_(CHAIN_STATUSES),
        Task.escalated_at.is_(None),
    ).with_for_update(skip_locked=True))
    for task in tasks:
        assignee = ctx.session.get(Person, task.assignee_id)
        if task.nudged_at is None:
            overdue = task.deadline is not None and ctx.now >= task.deadline + nudge_after
            stalled = ctx.now >= task.last_progress_at + stalled_after
            if overdue or stalled:
                task.nudged_at = ctx.now
                outbox.queue(ctx.session, ctx.company.id, assignee, task_card(ctx, task, msg.NUDGE),
                             f"nudge:{task.id}:{task.nudged_at.timestamp()}", category="nudge")
                ctx.log("scheduler", "nudged", task.id)
        elif task.last_progress_at <= task.nudged_at and ctx.now >= task.nudged_at + escalate_after:
            task.escalated_at = ctx.now
            text = task_card(ctx, task, msg.ESCALATE.format(assignee=assignee.name))
            for person in ctx.supervisors_of(task.team_id) or ctx.owners():
                outbox.queue(ctx.session, ctx.company.id, person, text,
                             f"escalate:{task.id}:{person.id}:{task.escalated_at.timestamp()}", category="escalation")
            ctx.log("scheduler", "escalated", task.id)


def _expire_clarifications(ctx: Ctx) -> None:
    """An unanswered question must not capture this person's messages for ever."""
    cutoff = ctx.now - timedelta(hours=ctx.policy.timers.clarification_expiry_hours)
    stale = ctx.session.scalars(select(PendingAction).where(
        PendingAction.company_id == ctx.company.id, PendingAction.state == "clarifying",
        PendingAction.created_at <= cutoff,
    ))
    for pending in stale:
        pending.state = "expired"
        requester = ctx.session.get(Person, pending.requester_id)
        if chat_id := pending.payload.get("ask_chat_id"):  # where the question was asked
            outbox.queue_group(ctx.session, ctx.company.id, chat_id,
                               msg.GROUP_QUESTION.format(name=requester.name, question=msg.CLARIFICATION_EXPIRED),
                               f"expired:{pending.id}", category="question")
        else:
            outbox.queue(ctx.session, ctx.company.id, requester,
                         msg.CLARIFICATION_EXPIRED, f"expired:{pending.id}", category="question")
        ctx.log("scheduler", "clarification_expired", pending.id)


def rollup(ctx: Ctx) -> dict:
    """Owner's end-of-day DM. Counts come straight from the ledger; the date in the
    dedupe key means one message per day."""
    today = ctx.now.astimezone(ctx.tz).date()
    tasks = list(ctx.session.scalars(select(Task).where(Task.company_id == ctx.company.id)))
    done = [t for t in tasks if t.status == "done_pending"
            or (t.status == "closed" and t.closed_at.astimezone(ctx.tz).date() == today)]
    pending = [t for t in tasks if t.status in CHAIN_STATUSES]
    stuck = [t for t in tasks if t.status == "blocked"]

    def titles(rows):
        return "\n".join(msg.ROLLUP_LINE.format(title=t.title, assignee=ctx.session.get(Person, t.assignee_id).name)
                         for t in rows) or "-"

    text = msg.ROLLUP.format(done=len(done), done_list=titles(done), pending=len(pending),
                             pending_list=titles(pending), stuck=len(stuck), stuck_list=titles(stuck))
    for owner in ctx.owners():
        outbox.queue(ctx.session, ctx.company.id, owner, text, f"rollup:{today}:{owner.id}", category="rollup")
    ctx.log("scheduler", "rollup")
    return {"done": len(done), "pending": len(pending), "stuck": len(stuck)}


def _digest(ctx: Ctx) -> None:
    today = ctx.now.astimezone(ctx.tz).date()
    for person in ctx.active_people():
        tasks = list(ctx.session.scalars(select(Task).where(
            Task.company_id == ctx.company.id, Task.assignee_id == person.id,
            Task.status.in_(CHAIN_STATUSES),
        )))
        if tasks:
            tasks.sort(key=lambda t: (t.deadline is None, t.deadline or t.created_at))
            lines = "\n".join(msg.DIGEST_LINE.format(
                number=number, title=t.title, deadline=ctx.fmt_time(t.deadline),
                late=msg.TASK_LATE if t.deadline and t.deadline < ctx.now else "",
                status=msg.STATUS_LABELS.get(t.status, t.status)) for number, t in enumerate(tasks, 1))
            outbox.queue(ctx.session, ctx.company.id, person, msg.DIGEST.format(count=len(tasks), lines=lines),
                         f"digest:{today}:{person.id}")


def tick(session: Session, ai: AIProvider) -> None:
    for company in session.scalars(select(Company)):
        ctx = Ctx(session, ai, company)
        _run_chain(ctx)
        _expire_clarifications(ctx)
        hour = ctx.now.astimezone(ctx.tz).hour
        daily = ctx.policy.daily
        if daily.rollup_hour is not None and hour >= daily.rollup_hour:
            rollup(ctx)
        if daily.morning_digest_hour is not None and hour == daily.morning_digest_hour:
            _digest(ctx)
    session.commit()
