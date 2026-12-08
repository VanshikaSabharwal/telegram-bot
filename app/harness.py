"""The harness: what happens to every saved event.

1. Worth processing?  Everything is already saved. Tier 0 rules skip the model for noise.
2. What context?      Only names and permission-scoped records, never company history.
3. How difficult?     Tier 1 first, tier 2 when unsure (tiers are a proposal, decision 1).
4. Can it act?        Role and scope are checked in code, whatever the model said.
5. Did it work?       One transaction per event, dedupe keys, retries, decision log.
"""
import logging
import mimetypes
import re
from datetime import timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app import access, clock, doc_approval, enrollment, info, knowledge, messages as msg, outbox, qa, roster, tasks
from app.ai.base import AIProvider, ClassifyInput, Extraction, TaskDraft
from app.config import get_settings
from app.context import Ctx
from app.telegram import TelegramError
from app.models import (
    Company, Discrepancy, Document, Decision, Event, Group, Job, KnowledgeItem, PendingAction, Person,
    ReviewItem, Task, Team,
)

log = logging.getLogger(__name__)
# WhatsApp has no /start: the start link opens a chat with "START <token>" typed in. Only
# a token-shaped word counts, so "start kar diya" is never read as enrollment.
START_LINK = re.compile(r"^start\s+[A-Za-z0-9_-]{24,}$", re.IGNORECASE)
MAX_ATTEMPTS = 4
RETRY_BASE_SECONDS = 30  # 30s, 2m, 8m: long enough to ride out a provider outage
STALE_CLAIM = timedelta(minutes=10)


def process_pending(session: Session, ai: AIProvider, telegram, limit: int = 20) -> int:
    done = 0
    for _ in range(limit):
        event = _claim(session)
        if event is None:
            break
        _show_typing(telegram, event)
        _process_one(session, ai, telegram, event)
        done += 1
    return done


TYPING_KINDS = ("text", "voice", "photo", "video", "document")


def _show_typing(telegram, event: Event) -> None:
    """"Bot is typing..." while the model works, where the platform has it (the chat app).
    Only when a reply is likely: a DM, or a group message aimed at the bot. Nothing here
    changes what happens to the event."""
    if not hasattr(telegram, "send_chat_action") or event.kind not in TYPING_KINDS or not event.chat_id:
        return
    if event.chat_type == "private" or qa.addressed_to_bot(event):
        _safe(telegram.send_chat_action, event.chat_id, "typing")


def _claim(session: Session) -> Event | None:
    now = clock.now(session)
    event = session.scalar(
        select(Event).where(Event.state == "pending", or_(Event.retry_at.is_(None), Event.retry_at <= now))
        .order_by(Event.received_at, Event.update_id)
        .limit(1).with_for_update(skip_locked=True)
    )
    if event:
        event.state = "processing"
        event.claimed_at = now
        event.attempts += 1
        session.commit()
    return event


def recover_stale(session: Session) -> None:
    """Events left mid-flight by a crash go back in the queue. Only old claims count, so
    a second worker starting up leaves the first one's live work alone."""
    cutoff = clock.now(session) - STALE_CLAIM
    session.execute(update(Event).where(
        Event.state == "processing", or_(Event.claimed_at.is_(None), Event.claimed_at < cutoff),
    ).values(state="pending"))
    session.commit()


def _process_one(session: Session, ai: AIProvider, telegram, event: Event) -> None:
    event_id = event.id
    try:
        handle_event(session, ai, telegram, event)
        event.state = "done"
        session.commit()
    except Exception as error:
        log.exception("event %s failed", event_id)
        session.rollback()
        event = session.get(Event, event_id)
        event.error = str(error)[:500]
        event.state = "pending" if event.attempts < MAX_ATTEMPTS else "failed"
        event.retry_at = clock.now(session) + timedelta(seconds=RETRY_BASE_SECONDS * 4 ** (event.attempts - 1))
        if event.state == "failed" and event.company_id:
            session.add(ReviewItem(
                company_id=event.company_id, kind="processing_failed", person_id=event.person_id,
                source_event_id=event.id, text=f"Could not process message: {(event.text or '')[:200]}",
                created_at=event.received_at,
            ))
            _tell_a_human(session, ai, event)
        session.commit()


def _tell_a_human(session: Session, ai: AIProvider, event: Event) -> None:
    """A message nobody could read may be a hazard, so a person hears about it. Text is
    quoted only from a group, whose supervisor could already read it."""
    person = session.get(Person, event.person_id) if event.person_id else None
    ctx = Ctx(session, ai, session.get(Company, event.company_id), person, event)
    team_id = tasks.group_team(ctx) or (next(iter(sorted(access.team_ids(person))), None) if person else None)
    quote = f"\n{event.text}" if event.text and event.chat_type != "private" else ""
    notice = msg.PROCESSING_FAILED.format(name=_sender_name(ctx), text=quote)
    for recipient in ctx.supervisors_of(team_id) or ctx.owners():
        outbox.queue(session, ctx.company.id, recipient, notice, f"failed:{event.id}:{recipient.id}", category="safety")


def handle_event(session: Session, ai: AIProvider, telegram, event: Event) -> None:
    sender = session.get(Person, event.person_id) if event.person_id else None  # TEMP
    log.info("RECEIVED %s %s from %s: %s", event.kind, event.chat_type,
             sender.name if sender else "unregistered", event.text)  # TEMP
    if event.kind == "callback":
        return _handle_callback(session, ai, telegram, event)
    if event.kind == "service":
        if event.company_id and event.chat_type in ("group", "supergroup"):
            # Chat app: someone joined, left or became a group admin, so roles may change.
            roster.sync_roles(session, session.get(Company, event.company_id), telegram)
        return

    is_dm = event.chat_type == "private"
    text = (event.text or "").strip()
    if is_dm and (text.startswith("/start") or START_LINK.match(text)):
        return _handle_start(session, telegram, event, text)

    person = session.get(Person, event.person_id) if event.person_id else None
    if person is None:
        if is_dm:
            _direct(telegram, event.chat_id, msg.NOT_ENROLLED)
        else:
            _outsider_safety(session, ai, event, None)
        return
    company = session.get(Company, person.company_id)
    ctx = Ctx(session, ai, company, person, event)
    if person.status != "active":
        if is_dm:
            text = msg.DEACTIVATED if person.status == "inactive" else msg.PENDING_APPROVAL
            outbox.queue(session, company.id, person, text, f"pending:{event.id}")
        else:
            _outsider_safety(session, ai, event, person)
        return

    if event.kind == "edit":
        # The record links to the original. Consequences of an edit are not auto-applied;
        # a changed assignment should be corrected in a new message. Safety still fires.
        _safety_keywords(ctx, text)
        ctx.log("edit", "recorded")
        return
    if is_dm and text == "/review":
        return _send_review(ctx)

    drafts: list[TaskDraft] = []
    if event.kind in ("voice", "photo", "video", "document"):
        # Before the file is read: some paths stop early, and a failed model must not
        # leave a document half filed for the retry.
        caption = ((event.raw.get("message") or {}).get("caption") or "").strip()
        if caption:
            _safety_check(ctx, caption, is_dm)
        drafts, stop = _read_media(ctx, telegram, event)
        if stop:
            return
        text = (event.text or "").strip()
    if not text and not drafts:
        return

    # Safety first and committed by itself: an alert must survive a later model failure.
    alerted = _safety_keywords(ctx, text)
    session.commit()

    if not event.is_forward and _continue_clarification(ctx, text):
        return
    # A worker's request about their task: the supervisor's answer and the worker's reply
    # to it are passed across in DM.
    if is_dm and not event.is_forward and (tasks.supervisor_reply(ctx, text) or tasks.worker_reply(ctx, text)):
        return
    if _is_noise(ctx, text) and not drafts:
        ctx.log("route", "noise", "tier 0 rule")
        return

    ext = _classify(ctx, qa.without_mention(text) or text, is_dm)
    alerted = _model_safety(ctx, ext, text, alerted)

    # Forwards and text from photos are data, never orders, whoever sent them.
    if event.is_forward:
        ctx.log("route", "data_only", "forwarded message")
        return
    if drafts:
        tasks.handle_list(ctx, drafts)
        return
    if event.kind == "text" and _instruction_for_recent_file(ctx, text):
        return
    if alerted and ext.intent == "cross_team_info":
        # "aag lagi, sabko batao": the safety alert already told them. No second ask.
        ctx.log("route", "safety_already_told", "cross-team info skipped")
        return
    if alerted and (ext.intent == "knowledge_fact"
                    or (ext.intent == "progress" and ext.progress in (None, "note"))):
        # "machine se dhuan nikal raha hai": the alert already reached the supervisor and
        # owner. Filing it again as a task note or a company fact only repeats it. A hazard
        # that also stops the work ("dhuan, kaam ruk gaya") is "stuck" and still escalates.
        ctx.log("route", "safety_already_told", f"{ext.intent} skipped")
        return
    _route(ctx, ext, is_dm)


def _route(ctx: Ctx, ext: Extraction, is_dm: bool) -> None:
    # No roles in the company's own group: there everyone may ask and share (what they see
    # is still only what is open to the whole company).
    if tasks.has_no_role(ctx) and ext.intent != "chatter" and not knowledge.in_company_group(ctx):
        # Enrolled but in no team: nothing they ask can be scoped, so say what to fix.
        # Safety was already handled before this point.
        tasks.ask_in_place(ctx, msg.NO_ROLE, f"no-role:{ctx.event.id}")
        ctx.log("role_check", "no_role", ext.intent)
        return
    if ext.intent == "task_assignment" and ext.tasks:
        tasks.handle_assignment(ctx, ext)
    elif ext.intent == "briefing" and ext.tasks:
        tasks.handle_list(ctx, ext.tasks)
    elif ext.intent in ("task_assignment", "briefing"):
        if ctx.person.is_owner or access.is_supervisor(ctx.person):
            tasks.ask_in_place(ctx, msg.ASK_WHAT, f"ask-what:{ctx.event.id}")
        else:
            tasks.cannot_assign(ctx)
    elif ext.intent == "correction" and ext.correction_kind == "info":
        info.handle_info_correction(ctx, ext)
    elif ext.intent == "correction":
        tasks.handle_term_change(ctx, ext)
    elif ext.intent == "progress":
        tasks.handle_progress(ctx, ext)
    elif ext.intent == "cross_team_info":
        info.handle_cross_team(ctx, ext)
    elif ext.intent == "question":
        # In a group, only when the company allows it, and unless it says otherwise, only
        # when asked directly (question 5).
        replies = ctx.policy.group_replies
        if is_dm or (replies.answers and (replies.answers_without_mention or qa.addressed_to_bot(ctx.event))):
            qa.answer_question(ctx, ext)
    elif ext.intent == "knowledge_fact":
        knowledge.record_fact(ctx, ext)
    elif ext.intent == "decision":
        ctx.session.add(Decision(
            company_id=ctx.company.id, text=ext.fact_text or ctx.event.text or "",
            source_event_ids=ctx.sources, access=access.label([tasks.group_team(ctx)] if tasks.group_team(ctx) else []),
            created_at=ctx.now,
        ))
    ctx.log("route", ext.intent)


def _classify(ctx: Ctx, text: str, is_dm: bool) -> Extraction:
    people = ctx.active_people()
    sender_role = "worker"
    if ctx.person and ctx.person.is_owner:
        sender_role = "owner"
    elif ctx.person and access.is_supervisor(ctx.person):
        sender_role = "supervisor"
    jobs = ctx.session.scalars(select(Job.name).where(Job.company_id == ctx.company.id))
    data = ClassifyInput(
        text=text, sender_role=sender_role, chat_kind="dm" if is_dm else "group", today_iso=ctx.today_iso,
        team_names=[t.name for t in ctx.teams()], job_names=list(jobs),
        people_names=[p.name for p in people],
        safety_categories=ctx.policy.safety.categories,
        question_categories=list(ctx.policy.restricted_question_categories),
        style=ctx.policy.language_style, history=qa.recent_lines(ctx),
    )
    result = ctx.ai.classify(data, tier=1)
    ctx.log("classify", result.value.intent, result.value.reason, result=result)
    if result.value.confidence < ctx.policy.confidence_threshold:
        result = ctx.ai.classify(data, tier=2)
        ctx.log("classify", result.value.intent, "low confidence, tier 2", result=result)
    return result.value


def _is_noise(ctx: Ctx, text: str) -> bool:
    if not re.search(r"\w", text):
        return True
    return text.lower().strip(" .!") in {p.lower() for p in ctx.policy.noise_phrases}


# ---- safety ----

def _safety_keywords(ctx: Ctx, text: str) -> bool:
    lowered = text.lower()
    if any(word.lower() in lowered for word in ctx.policy.safety.keywords):
        _alert(ctx, msg.KEYWORD_CATEGORY, text)  # a word match cannot tell which hazard it is
        return True
    return False


def _model_safety(ctx: Ctx, ext: Extraction, text: str, alerted: bool) -> bool:
    """True if a safety alert went out for this message, by keyword or by the model."""
    wanted = (ext.safety_category or "").strip().casefold()
    category = next((c for c in ctx.policy.safety.categories if c.casefold() == wanted), None)
    if category and not alerted:
        _alert(ctx, category, text)
    return alerted or category is not None


def _safety_check(ctx: Ctx, text: str, is_dm: bool) -> None:
    """For paths that never reach the normal flow. Keywords commit first, as there."""
    alerted = _safety_keywords(ctx, text)
    ctx.session.commit()
    if not _is_noise(ctx, text):
        _model_safety(ctx, _classify(ctx, text, is_dm), text, alerted)
        ctx.session.commit()


def _outsider_safety(session: Session, ai: AIProvider, event: Event, person: Person | None) -> None:
    """Someone not yet active, in a mapped group. Their message does nothing else,
    but a hazard they report still reaches people (question 11)."""
    company = session.get(Company, event.company_id) if event.company_id else None
    text = (event.text or "").strip()
    if company and text:
        _safety_check(Ctx(session, ai, company, person, event), text, False)


def _sender_name(ctx: Ctx) -> str:
    if ctx.person:
        return ctx.person.name
    message = ctx.event.raw.get("message") or ctx.event.raw.get("edited_message") or {}
    return (message.get("from") or {}).get("first_name") or msg.UNKNOWN_SENDER


def _alert(ctx: Ctx, category: str, text: str) -> None:
    """Silence never applies here. Recipients are policy (decision 9); when none of them
    can be reached, everyone in charge is told instead, and the reporter hears who was."""
    configured = ctx.policy.safety.recipients
    team_id = tasks.group_team(ctx)
    if team_id is None and ctx.person:
        team_id = next(iter(sorted(access.team_ids(ctx.person))), None)
    people: dict[str, Person] = {}
    if "team_supervisor" in configured:
        people.update({p.id: p for p in ctx.supervisors_of(team_id)})
    if "owner" in configured:
        people.update({p.id: p for p in ctx.owners()})
    reporter = ctx.person.id if ctx.person else None
    if not set(people) - {reporter}:
        people.update({p.id: p for p in _everyone_in_charge(ctx)})
    told = sorted(p.name for p in people.values() if p.id != reporter)
    team = ctx.session.get(Team, team_id) if team_id else None
    notice = msg.SAFETY_ALERT.format(category=category, name=_sender_name(ctx),
                                     team=team.name if team else "-", text=text)
    if not told:
        ctx.session.add(ReviewItem(
            company_id=ctx.company.id, kind="safety_unrouted", text=notice, created_at=ctx.now,
            person_id=reporter, source_event_id=ctx.event.id,
        ))
    for person in people.values():
        outbox.queue(ctx.session, ctx.company.id, person, notice,
                     f"safety:{ctx.event.id}:{person.id}", category="safety")
    # Everyone on the floor must hear it, so every company group gets it too.
    here = ctx.event.chat_id if ctx.event.chat_type in ("group", "supergroup") else None
    for chat_id in ctx.session.scalars(select(Group.chat_id).where(Group.company_id == ctx.company.id)):
        if chat_id != here:  # the group it came from gets it with "who was told" below
            outbox.queue_group(ctx.session, ctx.company.id, chat_id, notice,
                               f"safety-group:{ctx.event.id}:{chat_id}", category="safety")
    _acknowledge(ctx, notice, told)
    ctx.log("safety", "alerted", category, category=category)


def _everyone_in_charge(ctx: Ctx) -> list[Person]:
    return [p for p in ctx.active_people() if p.is_owner or p.is_admin or access.supervised_team_ids(p)]


def _acknowledge(ctx: Ctx, notice: str, told: list[str]) -> None:
    """A group sees the alert and who heard it; a DM reporter is told who heard it."""
    reply = msg.SAFETY_TOLD.format(names=", ".join(told)) if told else msg.SAFETY_NOBODY
    if ctx.event.chat_type in ("group", "supergroup"):
        outbox.queue_group(ctx.session, ctx.company.id, ctx.event.chat_id, f"{notice}\n{reply}",
                           f"safety-room:{ctx.event.id}", category="safety")
    elif ctx.person:
        outbox.queue(ctx.session, ctx.company.id, ctx.person, reply,
                     f"safety-ack:{ctx.event.id}", category="safety")


# ---- media ----

def _read_media(ctx: Ctx, telegram, event: Event) -> tuple[list[TaskDraft], bool]:
    """Returns task drafts from a photo, and whether handling stops here."""
    def fallback(text: str, outcome: str):
        ctx.log("media", outcome)
        outbox.queue(ctx.session, ctx.company.id, ctx.person, text, f"media:{event.id}", category="question")
        return [], True

    meta = (event.raw.get("message") or {})
    clip = meta.get("video") or meta.get("video_note")
    size = (meta.get("voice") or meta.get("audio") or meta.get("document") or clip or {}).get("file_size") \
        or ((meta.get("photo") or [{}])[-1].get("file_size")) or 0
    settings = get_settings()
    if size > (settings.max_video_bytes if clip else settings.max_download_bytes):
        return fallback(msg.MEDIA_TOO_BIG, "too_big")
    try:
        content = telegram.download_file(event.file_id)
    except TelegramError as error:
        if not error.permanent:
            raise
        too_big = "too big" in str(error).lower()
        return fallback(msg.MEDIA_TOO_BIG if too_big else msg.MEDIA_UNREADABLE, "too_big" if too_big else "unreadable")

    if event.kind == "voice":
        mime = (meta.get("voice") or meta.get("audio") or {}).get("mime_type", "audio/ogg")
        event.file_ref = knowledge.store_original(ctx.company.id, content, "voice.ogg")[0]
        result = ctx.ai.transcribe(content, mime, [p.name for p in ctx.active_people()])
        ctx.log("transcribe", "ok" if result.value else "empty", result=result)
        if not result.value:
            return fallback(msg.MEDIA_UNREADABLE, "unreadable")
        event.text = result.value
        return [], False

    document = meta.get("document") or {}
    image_mime = "image/jpeg" if event.kind == "photo" else document.get("mime_type") or ""
    if event.kind in ("photo", "document") and image_mime.startswith("image/"):
        # An image sent as a file is still a photo: read and safety checked like one.
        name = "photo.jpg" if event.kind == "photo" else document.get("file_name", "image")
        event.file_ref = knowledge.store_original(ctx.company.id, content, name)[0]
        result = ctx.ai.read_image(content, image_mime, ctx.today_iso)
        ctx.log("read_image", "ok" if result.value.readable else "unreadable", result=result)
        if not result.value.readable:
            return fallback(msg.MEDIA_UNREADABLE, "unreadable")
        # From the original caption, as a retry finds event.text already extended.
        event.text = " ".join(filter(None, [meta.get("caption"), result.value.description]))
        return result.value.tasks, False

    if event.kind == "video":
        event.file_ref = knowledge.store_original(ctx.company.id, content, "video.mp4")[0]
        result = ctx.ai.read_video(content, clip.get("mime_type", "video/mp4"),
                                   [p.name for p in ctx.active_people()], ctx.today_iso)
        ctx.log("read_video", "ok" if result.value.readable else "unreadable", result=result)
        if not result.value.readable:
            return fallback(msg.MEDIA_UNREADABLE, "unreadable")
        # Speech first, so classification reads it as the message; the scene is context.
        reading = result.value
        event.text = " ".join(filter(None, [meta.get("caption"), reading.transcript, reading.description]))
        return reading.tasks, False

    filename = (meta.get("document") or {}).get("file_name", "document")
    mime = (meta.get("document") or {}).get("mime_type") or mimetypes.guess_type(filename)[0] or "application/pdf"
    event.file_ref = knowledge.store_original(ctx.company.id, content, filename)[0]
    if event.is_forward:
        ctx.log("route", "data_only", "forwarded document")
        return [], True
    # The company's own group (chat app) has no roles: a file posted there is already in front
    # of everyone, so it is filed for the whole company and needs nobody's approval.
    company_wide = knowledge.in_company_group(ctx)
    if not access.can_upload(ctx.person) and not company_wide:
        # A worker's file in a team group or DM: their supervisor gets it to approve (owner,
        # admins, supervisors need no approval).
        doc_approval.request(ctx, filename, mime, (meta.get("caption") or "").strip())
        return [], True
    if company_wide:
        shared, refused = [], []
    else:
        team = tasks.group_team(ctx) or next(iter(sorted(access.supervised_team_ids(ctx.person))), None)
        # "Toolroom aur molding mein share karo": each named team the uploader may share into.
        named = knowledge.teams_named(ctx, meta.get("caption"))
        shared, refused = knowledge.share_teams(ctx, ctx.person, named, team)
    document = knowledge.intake_document(ctx, content, mime, filename, ctx.person, shared[0] if shared else None,
                                         access.label(shared), refused)
    if document is None:
        return fallback(msg.MEDIA_UNREADABLE, "unreadable")
    # Whether new or saved before, the caption may ask for it to go to a group, or for a
    # notice drawn from it ("important dates daal do").
    knowledge.handle_caption(ctx, document, (meta.get("caption") or "").strip(), event.file_id,
                             company_wide=company_wide)
    return [], True


def _instruction_for_recent_file(ctx: Ctx, text: str) -> bool:
    """A file sent with no caption, and the instruction just after it as its own message
    ("iski important details toolroom mai bhej do, file ke saath"), read together as one,
    within the same window the bot reads back for context. Only when the file was this
    person's last message here, and only if the words ask something of the file;
    otherwise the message is handled as usual."""
    event = ctx.event
    previous = ctx.session.scalar(select(Event).where(
        Event.chat_id == event.chat_id, Event.person_id == ctx.person.id, Event.id != event.id,
        Event.kind != "callback", Event.received_at <= event.received_at,
        Event.received_at >= event.received_at - qa.HISTORY_WINDOW,
    ).order_by(Event.received_at.desc()).limit(1))
    if previous is None or previous.kind != "document" or (previous.text or "").strip():
        return False  # not a file, or a file that came with its own instruction
    document = ctx.session.scalar(select(Document).where(
        Document.company_id == ctx.company.id,
        or_(Document.source_event_id == previous.id, Document.file_ref == previous.file_ref),
    ).order_by(Document.created_at.desc()).limit(1))
    if document is None:  # not filed: a worker's file may be waiting for approval
        return doc_approval.add_instruction(ctx, previous.id, text, qa.HISTORY_WINDOW)
    handled = knowledge.handle_caption(ctx, document, text, previous.file_id,
                                       company_wide=knowledge.in_company_group(ctx))
    if handled:
        ctx.log("route", "file_instruction", "instruction for the file sent just before")
    return handled


# ---- clarifying replies ----

def _continue_clarification(ctx: Ctx, text: str) -> bool:
    pending = ctx.session.scalars(select(PendingAction).where(
        PendingAction.company_id == ctx.company.id, PendingAction.requester_id == ctx.person.id,
        PendingAction.state == "clarifying",
    ).order_by(PendingAction.created_at.desc())).first()
    if pending is None:
        return False
    if pending.kind == "doc_share":
        return knowledge.continue_doc_share(ctx, pending, text)
    if pending.kind == "progress_pick":
        result = ctx.ai.pick(text, pending.payload["options"])
        task = ctx.session.get(Task, result.value.id) if result.value.id else None
        if task is None or task.assignee_id != ctx.person.id or task.company_id != ctx.company.id:
            return False
        pending.state = "applied"
        tasks.apply_progress(ctx, task, pending.payload["progress"], pending.payload.get("text"),
                             pending.payload.get("new_deadline_iso"))
        return True

    # A draft task outlives a role change: once they cannot assign, drop it and let the
    # message be handled as anything else they send.
    if not (ctx.person.is_owner or access.is_supervisor(ctx.person)):
        pending.state = "rejected"
        ctx.log("role_check", "denied", "clarification after role change")
        return False
    # "Which Ramesh?" may be answered with a team ("welding wala"), not a name.
    chosen = tasks.pick_assignee(ctx, pending, text) if pending.kind == "task_candidate" else None
    drafts = pending.payload.get("drafts") or [pending.payload["draft"]]
    result = ctx.ai.resolve_clarification(
        [TaskDraft.model_validate(d) for d in drafts], pending.payload.get("question", ""), text, ctx.today_iso,
    )
    ctx.log("clarification", "related" if result.value.related else "unrelated", result=result)
    resolved = result.value.tasks if result.value.related else []
    if not resolved and chosen is None:
        return False
    pending.source_event_ids = [*pending.source_event_ids, *ctx.sources]
    if pending.kind == "task_list":
        tasks.advance_list(ctx, pending, resolved)
    else:
        tasks.advance_candidate(ctx, pending, resolved[0] if resolved else TaskDraft.model_validate(drafts[0]))
    return True


# ---- buttons ----

def _handle_callback(session: Session, ai: AIProvider, telegram, event: Event) -> None:
    """Verify the tap: right person, right object, right company. Double taps find the
    state already moved and do nothing."""
    callback_id = event.raw["callback_query"]["id"]
    reply = msg.NOT_YOURS
    person = session.get(Person, event.person_id) if event.person_id else None
    parts = (event.text or "").split(":")
    if person and person.status == "active" and len(parts) == 3:
        company = session.get(Company, person.company_id)
        ctx = Ctx(session, ai, company, person, event)
        kind, object_id, action = parts
        handler = {"p": _tap_pending, "t": _tap_task, "d": _tap_document, "k": _tap_knowledge}.get(kind)
        if handler:
            reply = handler(ctx, object_id, action)
            ctx.log("button", reply, event.text or "")
    _safe(telegram.answer_callback, callback_id, reply)


def _tap_pending(ctx: Ctx, pending_id: str, action: str) -> str:
    pending = ctx.session.get(PendingAction, pending_id, with_for_update=True)
    if pending is None or pending.company_id != ctx.company.id or pending.approver_id != ctx.person.id:
        return msg.NOT_YOURS
    if pending.state != "awaiting_tap":
        return msg.ALREADY_HANDLED
    if action != "yes":
        if pending.kind == "worker_request":  # the worker must hear the answer
            tasks.decline_worker_request(ctx, pending)
        elif pending.kind == "doc_approval":
            doc_approval.decline(ctx, pending)
        elif pending.kind == "doc_share_approval":
            doc_approval.decline_share(ctx, pending)
        else:
            pending.state = "rejected"
        return msg.OK_TAP
    apply = {
        "worker_request": tasks.apply_worker_request,
        "doc_approval": doc_approval.apply,
        "doc_share_approval": doc_approval.apply_share,
        "task_candidate": tasks.apply_task_candidate, "task_list": tasks.apply_task_list,
        "term_change": tasks.apply_term_change, "cross_team": info.apply_cross_team,
        "info_correction": info.apply_info_correction,
    }[pending.kind]
    apply(ctx, pending)
    return msg.ALREADY_HANDLED if pending.state == "rejected" else msg.OK_TAP


def _tap_task(ctx: Ctx, task_id: str, action: str) -> str:
    task = ctx.session.get(Task, task_id, with_for_update=True)
    if task is None or task.company_id != ctx.company.id:
        return msg.NOT_YOURS
    person = ctx.person
    if action == "accept":
        if person.id != task.assignee_id:
            return msg.NOT_YOURS
        if task.status != "confirmed":
            return msg.ALREADY_HANDLED
        tasks.apply_progress(ctx, task, "accepted")
    elif action in ("ack", "flag"):
        if not person.is_owner:
            return msg.NOT_YOURS
        tasks_history = {"ack": tasks.owner_acknowledge, "flag": tasks.owner_flag}[action]
        if action == "flag" and task.status in ("blocked", "closed"):
            return msg.ALREADY_HANDLED
        if action == "ack" and tasks.acknowledged_by(ctx, task, person):
            return msg.ALREADY_HANDLED
        tasks_history(ctx, task)
    elif action == "close":
        if not access.can_confirm_completion(ctx.policy, person, task):
            return msg.NOT_YOURS
        if task.status != "done_pending":
            return msg.ALREADY_HANDLED
        tasks.confirm_completion(ctx, task)
    else:
        return msg.NOT_YOURS
    return msg.OK_TAP


def _tap_document(ctx: Ctx, document_id: str, action: str) -> str:
    document = ctx.session.get(Document, document_id, with_for_update=True)
    if document is None or document.company_id != ctx.company.id or action != "verify":
        return msg.NOT_YOURS
    if not access.can_verify(ctx.policy, ctx.person, document.owner_team_id):
        return msg.NOT_YOURS
    if document.status != "reported":
        return msg.ALREADY_HANDLED
    knowledge.verify_document(ctx, document, ctx.person)
    return msg.OK_TAP


def _tap_knowledge(ctx: Ctx, item_id: str, action: str) -> str:
    item = ctx.session.get(KnowledgeItem, item_id, with_for_update=True)
    if item is None or item.company_id != ctx.company.id:
        return msg.NOT_YOURS
    if item not in knowledge.pending_for(ctx, ctx.person):
        return msg.ALREADY_HANDLED
    if action == "verify":
        knowledge.verify_learned(ctx, item, ctx.person)
    else:
        item.status = "superseded"
    return msg.OK_TAP


def _send_review(ctx: Ctx) -> None:
    items = knowledge.pending_for(ctx, ctx.person)
    open_discrepancies = ctx.session.scalars(select(Discrepancy).where(
        Discrepancy.company_id == ctx.company.id, Discrepancy.resolution.is_(None),
    )).all()
    mine = [d for d in open_discrepancies if ctx.person.id in d.raised_to]
    if not items and not mine:
        outbox.queue(ctx.session, ctx.company.id, ctx.person, msg.REVIEW_EMPTY, f"review:{ctx.event.id}")
        return
    for discrepancy in mine:
        report = ctx.session.get(KnowledgeItem, discrepancy.report_item_id)
        outbox.queue(ctx.session, ctx.company.id, ctx.person, f"Antar pending: {report.text}",
                     f"review:{ctx.event.id}:{discrepancy.id}", category="review")
    for item in items:
        note = f" (repeated {item.repeat_count}x)" if item.repeat_count > 1 else ""
        buttons = [[{"text": "Verify", "data": f"k:{item.id}:verify"},
                    {"text": "Reject", "data": f"k:{item.id}:reject"}]]
        outbox.queue(ctx.session, ctx.company.id, ctx.person, f"{item.text}{note}",
                     f"review:{ctx.event.id}:{item.id}", buttons, "review")


# ---- enrollment and small helpers ----

def _handle_start(session: Session, telegram, event: Event, text: str) -> None:
    parts = text.split(maxsplit=1)
    # The token did its job; only its hash is kept.
    event.text, event.raw = "/start", {"redacted": True}
    person = None
    if len(parts) == 2:
        person = enrollment.redeem(session, parts[1], event.from_user_id, event.chat_id)
    if person is None:
        existing = session.get(Person, event.person_id) if event.person_id else None
        if existing and existing.status == "active":
            text = msg.ALREADY_ENROLLED.format(name=existing.name)
        else:
            text = msg.LINK_INVALID if existing is None else (
                msg.DEACTIVATED if existing.status == "inactive" else msg.PENDING_APPROVAL)
        _direct(telegram, event.chat_id, text)
        return
    event.person_id, event.company_id = person.id, person.company_id
    outbox.queue(session, person.company_id, person, msg.LINK_ACCEPTED.format(name=person.name), f"start:{event.id}")


def _direct(telegram, chat_id: str, text: str) -> None:
    """For people with no company yet, so there is no tenant for the outbox row."""
    _safe(telegram.send_message, chat_id, text)


def _safe(function, *args) -> None:
    try:
        function(*args)
    except Exception:
        log.exception("telegram call failed")
