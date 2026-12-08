"""A worker's file needs their supervisor's approval. The supervisor gets the file itself,
what the worker said about it, and Approve / Decline. On approval the file is filed by the
supervisor and the worker's instruction is carried out (for example, its details posted to
a group), with the supervisor's rights. The owner, admins and supervisors need no approval:
their files are filed at once (access.can_upload)."""
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from app import access, knowledge, messages as msg, outbox
from app.ai.base import DocNotice
from app.context import Ctx
from app.models import Document, PendingAction, Person, Team
from app.tasks import _decision_buttons, ask_in_place, group_team, observe


def _approver(ctx: Ctx, team_id: str | None) -> Person | None:
    """The supervisor of the team the file came in (or the worker's team), else the owner."""
    for person in ctx.supervisors_of(team_id) + ctx.owners():
        if person.id != ctx.person.id:
            return person
    return None


def request(ctx: Ctx, filename: str, mime: str, caption: str) -> None:
    """Called for a worker's file, already stored (ctx.event.file_ref)."""
    event = ctx.event
    team_id = group_team(ctx) or next(iter(sorted(access.team_ids(ctx.person))), None)
    approver = _approver(ctx, team_id)
    if approver is None:  # nobody to ask: noted for the record, as before
        observe(ctx, f"Document: {filename}", kind="worker_upload")
        outbox.queue(ctx.session, ctx.company.id, ctx.person, msg.UPLOAD_NOT_ALLOWED, f"media:{event.id}")
        return
    pending = PendingAction(
        company_id=ctx.company.id, kind="doc_approval", state="awaiting_tap", requester_id=ctx.person.id,
        approver_id=approver.id, source_event_ids=ctx.sources, created_at=ctx.now,
        payload={"file_ref": event.file_ref, "file_id": event.file_id, "filename": filename, "mime": mime,
                 "caption": caption, "team_id": team_id, "event_id": event.id},
    )
    ctx.session.add(pending)
    ctx.session.flush()
    worker = ctx.person.name
    if event.file_id:
        outbox.queue_document(ctx.session, ctx.company.id, approver, event.file_id,
                              msg.DOC_APPROVAL_FILE.format(worker=worker, filename=filename), f"doc-file:{pending.id}")
    outbox.queue(ctx.session, ctx.company.id, approver, _ask_text(pending, worker),
                 f"doc-ask:{pending.id}", _decision_buttons(pending), "confirm")
    outbox.queue(ctx.session, ctx.company.id, ctx.person, msg.DOC_APPROVAL_SENT.format(supervisor=approver.name),
                 f"media:{event.id}")
    ctx.log("doc_approval", "asked", filename)


def _ask_text(pending: PendingAction, worker: str) -> str:
    caption = (pending.payload.get("caption") or "").strip()
    return msg.DOC_APPROVAL_ASK.format(
        worker=worker, filename=pending.payload["filename"],
        said=msg.DOC_APPROVAL_SAID.format(worker=worker, text=caption) if caption else "",
        share=msg.DOC_APPROVAL_SHARE if caption else "")


def add_instruction(ctx: Ctx, file_event_id: str, text: str, window: timedelta) -> bool:
    """The worker's next message after a file awaiting approval says what to do with it:
    kept with the request, and the supervisor is told. Within the context window only."""
    pending = next((p for p in ctx.session.scalars(select(PendingAction).where(
        PendingAction.company_id == ctx.company.id, PendingAction.kind == "doc_approval",
        PendingAction.state == "awaiting_tap", PendingAction.requester_id == ctx.person.id,
        PendingAction.created_at >= ctx.now - window,
    ))if p.payload.get("event_id") == file_event_id), None)
    if pending is None:
        return False
    caption = " ".join(filter(None, [pending.payload.get("caption"), text.strip()]))
    pending.payload = {**pending.payload, "caption": caption}
    approver = ctx.session.get(Person, pending.approver_id)
    outbox.queue(ctx.session, ctx.company.id, approver, msg.DOC_APPROVAL_MORE.format(
        worker=ctx.person.name, filename=pending.payload["filename"], text=text.strip()), f"doc-more:{ctx.event.id}")
    outbox.queue(ctx.session, ctx.company.id, ctx.person, msg.DOC_APPROVAL_MORE_SENT.format(supervisor=approver.name),
                 f"doc-more-ok:{ctx.event.id}")
    ctx.log("doc_approval", "instruction_added")
    return True


def apply(ctx: Ctx, pending: PendingAction) -> None:
    """Approve: filed by the supervisor (ctx.person), then the worker's words carried out."""
    worker = ctx.session.get(Person, pending.requester_id)
    payload = pending.payload
    pending.state = "applied"
    content = Path(payload["file_ref"]).read_bytes()
    document = knowledge.intake_document(ctx, content, payload["mime"], payload["filename"], ctx.person,
                                         payload.get("team_id"))
    if document is None:
        outbox.queue(ctx.session, ctx.company.id, ctx.person,
                     msg.DOC_APPROVAL_UNREADABLE.format(filename=payload["filename"]), f"doc-unread:{pending.id}")
        return
    if payload.get("caption"):
        knowledge.handle_caption(ctx, document, payload["caption"], payload.get("file_id"))
    if worker is not None:
        outbox.queue(ctx.session, ctx.company.id, worker, msg.DOC_APPROVED_WORKER.format(
            supervisor=ctx.person.name, filename=payload["filename"]), f"doc-approved:{pending.id}")
    ctx.log("doc_approval", "approved", payload["filename"])


# ---- a file from the company group, to go to a team's group ----
# The company group has no roles, so a file posted there needs no approval. A team's group
# is that team's: whoever may not post there (anyone but the owner and its supervisors)
# needs its supervisor's approval first. The file is already filed, company-wide.

def request_share(ctx: Ctx, document: Document, team: Team, file_id: str | None, caption: str,
                  notice: DocNotice) -> None:
    approver = _approver(ctx, team.id)
    if approver is None:  # answered where it was asked, like every reply
        ask_in_place(ctx, msg.DOC_SHARE_NO_APPROVER.format(team=team.name),
                     f"doc-share-noapprover:{ctx.event.id}:{team.id}")
        return
    pending = PendingAction(
        company_id=ctx.company.id, kind="doc_share_approval", state="awaiting_tap", requester_id=ctx.person.id,
        approver_id=approver.id, source_event_ids=ctx.sources, created_at=ctx.now,
        payload={"document_id": document.id, "team_id": team.id, "file_id": file_id, "caption": caption,
                 "notice": notice.model_dump()},
    )
    ctx.session.add(pending)
    ctx.session.flush()
    worker = ctx.person.name
    if file_id:
        outbox.queue_document(ctx.session, ctx.company.id, approver, file_id,
                              msg.DOC_APPROVAL_FILE.format(worker=worker, filename=document.title),
                              f"doc-share-file:{pending.id}")
    outbox.queue(ctx.session, ctx.company.id, approver, msg.DOC_SHARE_APPROVAL_ASK.format(
        worker=worker, title=document.title, team=team.name,
        said=msg.DOC_APPROVAL_SAID.format(worker=worker, text=caption) if caption else ""),
        f"doc-share-ask:{pending.id}", _decision_buttons(pending), "confirm")
    chat_id = ask_in_place(ctx, msg.DOC_SHARE_APPROVAL_SENT.format(team=team.name, supervisor=approver.name),
                           f"doc-share-sent:{pending.id}")
    # The answer comes back to the same place, whenever the supervisor taps.
    pending.payload = {**pending.payload, "ask_chat_id": chat_id}
    ctx.log("doc_approval", "share_asked", team.name)


def _tell_requester(ctx: Ctx, pending: PendingAction, worker: Person, text: str, key: str) -> None:
    """In the group the request was made in, addressed by name; else by DM."""
    if chat_id := pending.payload.get("ask_chat_id"):
        outbox.queue_group(ctx.session, ctx.company.id, chat_id,
                           msg.GROUP_QUESTION.format(name=worker.name, question=text), key)
    else:
        outbox.queue(ctx.session, ctx.company.id, worker, text, key)


def _share_parts(ctx: Ctx, pending: PendingAction) -> tuple[Person | None, Document | None, Team | None]:
    team = next((t for t in ctx.teams() if t.id == pending.payload["team_id"]), None)
    return (ctx.session.get(Person, pending.requester_id), ctx.session.get(Document, pending.payload["document_id"]),
            team)


def apply_share(ctx: Ctx, pending: PendingAction) -> None:
    """Approve: posted to the team's group as the worker asked, naming the worker."""
    worker, document, team = _share_parts(ctx, pending)
    pending.state = "applied"
    if document is None or team is None:
        return
    payload = pending.payload
    knowledge.share_document(ctx, document, [team.id], payload.get("file_id"), payload.get("caption") or "",
                             DocNotice.model_validate(payload.get("notice") or {}), sender=worker)
    if worker is not None:
        _tell_requester(ctx, pending, worker, msg.DOC_SHARE_APPROVED_WORKER.format(
            supervisor=ctx.person.name, title=document.title, team=team.name), f"doc-share-approved:{pending.id}")
    ctx.log("doc_approval", "share_approved", team.name)


def decline_share(ctx: Ctx, pending: PendingAction) -> None:
    worker, document, team = _share_parts(ctx, pending)
    pending.state = "rejected"
    if worker is not None and document is not None and team is not None:
        _tell_requester(ctx, pending, worker, msg.DOC_SHARE_REJECTED_WORKER.format(
            supervisor=ctx.person.name, title=document.title, team=team.name), f"doc-share-rejected:{pending.id}")
    ctx.log("doc_approval", "share_declined", team.name if team else "")


def decline(ctx: Ctx, pending: PendingAction) -> None:
    worker = ctx.session.get(Person, pending.requester_id)
    pending.state = "rejected"
    if worker is not None:
        outbox.queue(ctx.session, ctx.company.id, worker, msg.DOC_REJECTED_WORKER.format(
            supervisor=ctx.person.name, filename=pending.payload["filename"]), f"doc-rejected:{pending.id}")
    ctx.log("doc_approval", "declined", pending.payload["filename"])
