"""Cross-team news. Groups are labels, not routing: recipients come from a query,
then every recipient is checked against the item's access label (brief 3.1, D7)."""
from sqlalchemy import select

from app import access, knowledge, messages as msg, outbox
from app.ai.base import Extraction
from app.context import Ctx
from app.models import Group, InfoItem, Job, PendingAction, Person
from app.tasks import ask_in_place, group_team, observe


def _find_job(ctx: Ctx, name: str | None) -> Job | None:
    if not name:
        return None
    jobs = ctx.session.scalars(select(Job).where(Job.company_id == ctx.company.id))
    wanted = name.strip().lower()
    return next((j for j in jobs if j.name.lower() == wanted), None)


def _recipients(ctx: Ctx, ext: Extraction, job: Job | None, item_access: dict) -> list[Person]:
    if job:
        teams = set(job.team_ids)
        candidates = [p for p in ctx.active_people() if teams & access.team_ids(p)]
    else:
        # No job to scope it, so only the target teams' supervisors hear about it.
        candidates = []
        for name in ext.target_team_names:
            team = ctx.team_named(name)
            if team:
                candidates += ctx.supervisors_of(team.id)
    seen = {}
    for person in candidates:
        if person.id != ctx.person.id and access.can_see(person, item_access):
            seen[person.id] = person
    return list(seen.values())


def handle_cross_team(ctx: Ctx, ext: Extraction) -> None:
    """Anyone in the company may send a message to any team's group through the bot, member
    of that team or not, with no approval (company decision, 4 Nov 2026). It is posted in
    the team's group as a card saying who sent it. News about a restricted job still goes
    only to the people on that job's access list (brief D7)."""
    job = _find_job(ctx, ext.job_name)
    text = ext.info_text or ctx.event.text or ""
    if job and (job.access or {}).get("restricted"):
        return _send_to_job_people(ctx, ext, job, text)
    teams = list({t.id: t for t in (knowledge.teams_named(ctx, " ".join(ext.target_team_names))
                                    or knowledge.teams_named(ctx, ctx.event.text))}.values())
    if not teams:
        ask_in_place(ctx, msg.ASK_WHICH_TEAM_MESSAGE.format(options=", ".join(t.name for t in ctx.teams())),
                     f"ask-team-msg:{ctx.event.id}")
        ctx.log("cross_team", "no_team")
        return
    team_ids = [t.id for t in teams]
    members = [p for p in ctx.active_people() if p.id != ctx.person.id and set(team_ids) & access.team_ids(p)]
    item = InfoItem(
        company_id=ctx.company.id, author_id=ctx.person.id, job_id=None, text=text,
        recipient_ids=[p.id for p in members], access=access.label(team_ids),
        source_event_ids=ctx.sources, history=[], created_at=ctx.now, updated_at=ctx.now,
    )
    ctx.session.add(item)
    ctx.session.flush()
    card = msg.TEAM_MESSAGE.format(team=", ".join(t.name for t in teams), sender=ctx.person.name,
                                   from_team=_sender_team(ctx), text=text)
    posted = _post_to_teams(ctx, item, card, f"team-msg:{item.id}")
    ask_in_place(ctx, msg.TEAM_MESSAGE_SENT.format(groups=", ".join(posted), text=text),
                 f"team-msg-sent:{item.id}")
    ctx.log("cross_team", "sent", ", ".join(posted))


def _sender_team(ctx: Ctx) -> str:
    if ctx.person.is_owner:
        return "Owner"
    here = group_team(ctx)
    teams = [t for t in ctx.teams() if t.id == here] or [t for t in ctx.teams() if t.id in access.team_ids(ctx.person)]
    return ", ".join(t.name for t in teams) or "-"


def _post_to_teams(ctx: Ctx, item: InfoItem, text: str, key: str) -> list[str]:
    """Each team's group gets it; a team with no group hears by DM instead."""
    team_ids = set((item.access or {}).get("team_ids") or [])
    posted, covered = [], set()
    for group in ctx.session.scalars(select(Group).where(Group.company_id == ctx.company.id)):
        shared = set(group.team_ids or []) & team_ids
        if shared:
            outbox.queue_group(ctx.session, ctx.company.id, group.chat_id, text, f"{key}:{group.chat_id}",
                               category="info")
            posted.append(group.title or str(group.chat_id))
            covered |= shared
    for person_id in item.recipient_ids:
        person = ctx.session.get(Person, person_id)
        if not (access.team_ids(person) & covered) and access.can_see(person, item.access):
            outbox.queue(ctx.session, ctx.company.id, person, text, f"{key}:{person.id}", category="info")
            posted.append(person.name)
    return list(dict.fromkeys(posted))  # two groups of one team share a title


def _send_to_job_people(ctx: Ctx, ext: Extraction, job: Job, text: str) -> None:
    recipients = _recipients(ctx, ext, job, job.access)
    if not recipients:
        observe(ctx, ctx.event.text or "", kind="no_recipients")
        return
    pending = PendingAction(
        company_id=ctx.company.id, kind="cross_team", state="awaiting_tap", requester_id=ctx.person.id,
        approver_id=ctx.person.id, source_event_ids=ctx.sources, created_at=ctx.now,
        payload={"text": text, "job_id": job.id, "access": job.access,
                 "recipient_ids": [p.id for p in recipients]},
    )
    ctx.session.add(pending)
    ctx.session.flush()
    apply_cross_team(ctx, pending)


def apply_cross_team(ctx: Ctx, pending: PendingAction) -> InfoItem:
    data = pending.payload
    item = InfoItem(
        company_id=ctx.company.id, author_id=pending.requester_id, job_id=data["job_id"],
        text=data["text"], recipient_ids=data["recipient_ids"], access=data["access"],
        source_event_ids=pending.source_event_ids, history=[], created_at=ctx.now, updated_at=ctx.now,
    )
    ctx.session.add(item)
    ctx.session.flush()
    pending.state = "applied"
    for person_id in item.recipient_ids:
        person = ctx.session.get(Person, person_id)
        if access.can_see(person, item.access):  # second check, at the moment of disclosure
            outbox.queue(ctx.session, ctx.company.id, person, msg.INFO_NOTICE.format(text=item.text),
                         f"info:{item.id}:{person.id}", category="info")
    ctx.log("deliver", "queued", f"{len(item.recipient_ids)} recipients")
    return item


def has_sent_items(ctx: Ctx) -> bool:
    return ctx.session.scalar(select(InfoItem.id).where(
        InfoItem.company_id == ctx.company.id, InfoItem.author_id == ctx.person.id,
    ).limit(1)) is not None


def handle_info_correction(ctx: Ctx, ext: Extraction) -> None:
    items = [i for i in ctx.session.scalars(
        select(InfoItem).where(InfoItem.company_id == ctx.company.id).order_by(InfoItem.created_at.desc()).limit(20)
    ) if i.author_id == ctx.person.id or ctx.person.is_owner]
    item = None
    if items:
        result = ctx.ai.pick(ctx.event.text or "", [{"id": i.id, "title": i.text} for i in items])
        ctx.log("pick_info", "picked" if result.value.id else "unclear", result=result)
        item = next((i for i in items if i.id == result.value.id), None)
    if item is None:
        observe(ctx, ctx.event.text or "")
        return
    # Only now is the original known, so only now can the full corrected text be written.
    result = ctx.ai.rewrite_info(item.text, ctx.event.text or "")
    ctx.log("rewrite_info", "rewritten", result=result)
    new_text = result.value.text or ext.corrected_text
    if not new_text:
        observe(ctx, ctx.event.text or "")
        return
    pending = PendingAction(
        company_id=ctx.company.id, kind="info_correction", state="awaiting_tap", requester_id=ctx.person.id,
        approver_id=ctx.person.id, payload={"item_id": item.id, "text": new_text},
        source_event_ids=ctx.sources, created_at=ctx.now,
    )
    ctx.session.add(pending)
    ctx.session.flush()
    apply_info_correction(ctx, pending)  # no approval, like the message it corrects


def apply_info_correction(ctx: Ctx, pending: PendingAction) -> InfoItem:
    item = ctx.session.get(InfoItem, pending.payload["item_id"])
    old, new = item.text, pending.payload["text"]
    item.history = [*item.history, {
        "text": old, "by": pending.requester_id, "at": ctx.now.isoformat(),
        "source_event_ids": pending.source_event_ids,
    }]
    item.text = new
    item.updated_at = ctx.now
    pending.state = "applied"
    correction = msg.INFO_CORRECTION.format(new=new, old=old)
    if item.job_id is None:  # posted in team groups: the correction goes there too
        _post_to_teams(ctx, item, correction, f"info:{item.id}:{len(item.history)}")
        ask_in_place(ctx, msg.TEAM_MESSAGE_CORRECTED, f"info-fixed:{item.id}:{len(item.history)}")
        return item
    for person_id in item.recipient_ids:
        person = ctx.session.get(Person, person_id)
        if access.can_see(person, item.access):
            outbox.queue(ctx.session, ctx.company.id, person, msg.INFO_CORRECTION.format(new=new, old=old),
                         f"info:{item.id}:{person.id}:{len(item.history)}", category="info")
    return item
