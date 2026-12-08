"""Turns a raw Telegram update (WhatsApp messages arrive in the same shape, see
whatsapp_adapter) into one saved event. Fast and model-free, so the
webhook can answer 200 at once; the worker does the thinking."""
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app import clock, roster
from app.messenger import is_chat_app
from app.models import Company, Event, Group, Person, new_id


def _message_fields(message: dict) -> dict:
    kind, text, file_id = "service", message.get("text"), None
    if text is not None:
        kind = "text"
    elif "voice" in message or "audio" in message:
        kind, file_id = "voice", (message.get("voice") or message["audio"])["file_id"]
    elif "photo" in message:
        kind, file_id = "photo", message["photo"][-1]["file_id"]
    elif "document" in message:
        kind, file_id = "document", message["document"]["file_id"]
    elif "video" in message or "video_note" in message:
        kind, file_id = "video", (message.get("video") or message["video_note"])["file_id"]
    return {
        "kind": kind,
        "text": text if text is not None else message.get("caption"),
        "file_id": file_id,
        "chat_id": message["chat"]["id"],
        "chat_type": message["chat"]["type"],
        "message_id": message.get("message_id"),
        "from_user_id": (message.get("from") or {}).get("id"),
        "is_forward": "forward_origin" in message or "forward_date" in message,
    }


def parse(update: dict) -> dict:
    if "message" in update:
        return _message_fields(update["message"])
    if "edited_message" in update:
        return {**_message_fields(update["edited_message"]), "kind": "edit"}
    if "callback_query" in update:
        query = update["callback_query"]
        message = query.get("message") or {}
        return {
            "kind": "callback", "text": query.get("data"), "file_id": None,
            "chat_id": (message.get("chat") or {}).get("id"),
            "chat_type": (message.get("chat") or {}).get("type"),
            "message_id": message.get("message_id"),
            "from_user_id": query["from"]["id"], "is_forward": False,
        }
    member = update.get("my_chat_member") or update.get("chat_member") or {}
    chat = member.get("chat") or {}
    return {
        "kind": "service", "text": None, "file_id": None, "chat_id": chat.get("id"),
        "chat_type": chat.get("type"), "message_id": None,
        "from_user_id": (member.get("from") or {}).get("id"), "is_forward": False,
    }


def _sender(update: dict) -> dict | None:
    for key in ("message", "edited_message", "callback_query"):
        if key in update:
            return update[key].get("from")
    return None


def _text_id(value) -> str | None:
    """Ids are stored as text: Telegram's numbers and WhatsApp's "...@c.us" alike."""
    return None if value is None else str(value)


def save_update(session: Session, update: dict) -> bool:
    """Save once. Returns False for a duplicate delivery."""
    fields = parse(update)
    for key in ("chat_id", "message_id", "from_user_id"):
        fields[key] = _text_id(fields[key])
    is_group = fields["chat_type"] in ("group", "supergroup")
    person = None
    if fields["from_user_id"] is not None:
        person = session.scalar(
            select(Person).where(Person.telegram_user_id == fields["from_user_id"])
        )
    company_id = person.company_id if person else None
    if is_group:
        group = session.scalar(select(Group).where(Group.chat_id == fields["chat_id"]))
        if group is None:
            # A group the bot just met: visible to admins, tied to no company yet.
            session.execute(insert(Group).values(
                id=new_id(), chat_id=fields["chat_id"], team_ids=[],
                title=(update.get("message") or update.get("my_chat_member") or {})
                .get("chat", {}).get("title", ""),
            ).on_conflict_do_nothing(index_elements=["chat_id"]))
        else:
            company_id = group.company_id
            if person and group.company_id != person.company_id:
                person = None  # never link a person across tenants
    if person is None and fields["kind"] not in ("service",) and is_chat_app():
        # Our chat app: everyone in it is a company member (signup needs the company code).
        sender = _sender(update) or {}
        company = session.get(Company, company_id) if company_id else (
            None if is_group or sender.get("company_id") else roster.company_for_app(session))
        person = roster.enroll(session, company, sender)
        company_id = person.company_id if person else company_id

    # Recording starts only after the owner's written agreement (A5).
    company = session.get(Company, company_id) if company_id else None
    no_consent = company is not None and company.consent_at is None
    if is_group and (company is None or no_consent):
        fields.update(text=None, file_id=None)
        raw: dict = {"redacted": True}
        state = "done"
    else:
        raw, state = update, "pending"

    edit_of = None
    if fields["kind"] == "edit":
        edit_of = session.scalar(select(Event.id).where(
            Event.chat_id == fields["chat_id"], Event.message_id == fields["message_id"],
            Event.edit_of.is_(None),
        ).limit(1))

    created = session.execute(insert(Event).values(
        id=new_id(), update_id=_text_id(update["update_id"]), company_id=company_id,
        person_id=person.id if person else None, raw=raw, state=state, attempts=0,
        is_forward=fields.pop("is_forward"), edit_of=edit_of,
        received_at=clock.now(session), **fields,
    ).on_conflict_do_nothing(index_elements=["update_id"]).returning(Event.id)).first()
    session.commit()
    return created is not None
