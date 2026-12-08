"""Send queue: rate limits, retry_after on 429, and failures that reach a person."""
import logging
from datetime import timedelta

from sqlalchemy import case, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app import choices, clock
from app.models import Outbox, Person, ReviewItem, new_id
from app.telegram import TelegramError

log = logging.getLogger("outbox")

MAX_ATTEMPTS = 5
MAX_MESSAGE_CHARS = 4000  # Telegram refuses anything over 4096


def _split(text: str) -> list[str]:
    """Break at line ends where possible, so a long list stays readable."""
    parts = []
    while len(text) > MAX_MESSAGE_CHARS:
        cut = text.rfind("\n", 0, MAX_MESSAGE_CHARS)
        cut = cut if cut > 0 else MAX_MESSAGE_CHARS
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return [*parts, text]


def _insert(session: Session, company_id: str, person_id: str | None, chat_id: str | None, text: str,
            dedupe_key: str, buttons: list | None, category: str) -> None:
    parts = _split(text)
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        session.execute(insert(Outbox).values(
            id=new_id(), company_id=company_id, person_id=person_id, chat_id=chat_id,
            text=part, buttons=(buttons or []) if last else [], category=category,
            dedupe_key=dedupe_key if index == 0 else f"{dedupe_key}:{index}",
            state="pending", attempts=0, next_attempt_at=clock.now(session),
        ).on_conflict_do_nothing(index_elements=["dedupe_key"]))


def queue(
    session: Session, company_id: str, person: Person, text: str, dedupe_key: str,
    buttons: list | None = None, category: str = "notice",
) -> None:
    """Queue a DM. A repeated dedupe_key is a no-op, so retries never double-send."""
    _insert(session, company_id, person.id, person.chat_id, text, dedupe_key, buttons, category)


def queue_group(session: Session, company_id: str, chat_id: str, text: str, dedupe_key: str,
                category: str = "group", buttons: list | None = None) -> None:
    """Queue a group post. Anyone there can tap a button, so the tap handler must check
    who tapped (pending actions check the approver)."""
    _insert(session, company_id, None, chat_id, text, dedupe_key, buttons, category)


DOCUMENT = "document"


def queue_group_document(session: Session, company_id: str, chat_id: str, file_id: str, caption: str,
                         dedupe_key: str) -> None:
    """Queue a file for a group, with the caption as its text. A document post has no
    buttons, so its Telegram file_id rides in that column (read back in drain)."""
    _insert(session, company_id, None, chat_id, caption, dedupe_key, [{"document": file_id}], DOCUMENT)


def queue_document(session: Session, company_id: str, person: Person, file_id: str, caption: str,
                   dedupe_key: str) -> None:
    """A file in someone's DM (a worker's file for their supervisor to approve)."""
    _insert(session, company_id, person.id, person.chat_id, caption, dedupe_key, [{"document": file_id}], DOCUMENT)


def _fail(session: Session, row: Outbox, error: str) -> None:
    row.state = "failed"
    row.error = error
    person = session.get(Person, row.person_id) if row.person_id else None
    who = person.name if person else f"group {row.chat_id}" if row.chat_id else "unknown"
    log.warning("FAILED -> %s [%s]: %s | %s", who, row.category, row.text.replace("\n", " / "), error)  # TEMP
    session.add(ReviewItem(
        company_id=row.company_id, kind="failed_delivery", person_id=row.person_id,
        text=f"Message to {who} could not be delivered: {row.text[:200]}",
        created_at=clock.now(session),
    ))


def drain(session: Session, telegram, limit: int = 25) -> int:
    """Send what is due. 25 per pass stays under Telegram's ~30/s bulk limit."""
    now = clock.now(session)
    rows = session.scalars(
        select(Outbox).where(Outbox.state == "pending", Outbox.next_attempt_at <= now)
        .order_by(case((Outbox.category == "safety", 0), else_=1), Outbox.next_attempt_at)
        .limit(limit).with_for_update(skip_locked=True)
    ).all()
    sent = 0
    for row in rows:
        if row.chat_id is None:
            _fail(session, row, "person has not started the bot")
            continue
        try:
            file_id = (row.buttons or [{}])[0].get("document") if row.category == DOCUMENT else None
            buttons = None if row.category == DOCUMENT else row.buttons or None
            text = row.text
            if buttons and not getattr(telegram, "supports_buttons", True):
                # WhatsApp: the buttons become numbered lines, read back by choices.resolve.
                text += choices.render(session, row.chat_id, buttons, now)
                buttons = None
            if file_id and hasattr(telegram, "send_document"):
                telegram.send_document(row.chat_id, file_id, text)
            else:
                telegram.send_message(row.chat_id, text, buttons)
            row.state, row.sent_at = "sent", now
            sent += 1
            # TEMP console trace for manual testing.
            person = session.get(Person, row.person_id) if row.person_id else None
            log.info("SENT -> %s [%s]: %s%s", person.name if person else f"group {row.chat_id}", row.category,
                     row.text.replace("\n", " / "), " (+buttons)" if row.buttons else "")
        except Exception as raised:
            # A timeout or a gateway's HTML page must not abort the pass: the rows sent
            # before it would roll back and go out again.
            error = raised if isinstance(raised, TelegramError) else TelegramError(0, str(raised))
            row.attempts += 1
            row.error = str(error)
            if error.permanent or row.attempts >= MAX_ATTEMPTS:
                _fail(session, row, str(error))
            else:
                wait = error.retry_after or 2 ** row.attempts
                row.next_attempt_at = now + timedelta(seconds=wait)
    session.commit()
    return sent
