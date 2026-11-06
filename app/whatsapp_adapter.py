"""Periskope webhook payload -> the Telegram-shaped update that ingest already reads, so
everything after ingest is the same on both platforms. Message fields follow
https://docs.periskope.app/api-reference/objects/the-message-object

A reply that is just a number for an open choice ("1" under "1 = Approve") becomes a
callback_query, exactly like a Telegram button tap."""
from sqlalchemy.orm import Session

from app import choices
from app.config import get_settings

MEDIA_KINDS = {"image": "photo", "document": "document", "video": "video", "ptt": "voice", "audio": "voice"}


def message_of(body: dict) -> dict | None:
    """The message inside a webhook delivery ({event_type, data, org_id, timestamp}), or None
    for anything that is not a new message from someone else."""
    event = body.get("event_type") or body.get("event")
    if event not in (None, "message.created"):
        return None
    message = body.get("data") if isinstance(body.get("data"), dict) else body
    if not message.get("message_id") or not message.get("chat_id") or message.get("from_me"):
        return None  # the bot's own messages come back too
    return message


def bot_id() -> str:
    return f"{get_settings().periskope_phone.lstrip('+')}@c.us"


def to_update(p: dict, session: Session) -> dict:
    chat_id = p["chat_id"]
    is_group = chat_id.endswith("@g.us")
    sender = p.get("sender_phone") or p.get("author") or p.get("from") or chat_id
    chat = {"id": chat_id, "type": "supergroup" if is_group else "private", "title": p.get("chat_name") or ""}

    tapped = choices.resolve(session, chat_id, p.get("body")) if p.get("message_type") == "chat" else None
    if tapped:
        return {"update_id": p["message_id"], "callback_query": {
            # The chat goes first so WhatsAppClient.answer_callback can reply there.
            "id": f"{chat_id}|{p['message_id']}", "from": {"id": sender}, "data": tapped,
            "message": {"message_id": p["message_id"], "chat": chat},
        }}

    message: dict = {"message_id": p["message_id"], "from": {"id": sender}, "chat": chat}
    kind = p.get("message_type") or "chat"
    media = p.get("media") or {}
    if kind == "chat":
        message["text"] = p.get("body") or ""
    elif kind in MEDIA_KINDS and media.get("path"):
        field = {"file_id": media["path"], "file_size": media.get("size") or 0,
                 "mime_type": media.get("mimetype") or ""}
        if MEDIA_KINDS[kind] == "photo":
            message["photo"] = [field]
        elif MEDIA_KINDS[kind] == "document":
            message["document"] = {**field, "file_name": media.get("filename") or "document"}
        else:
            message[MEDIA_KINDS[kind]] = field
        if p.get("body"):
            message["caption"] = p["body"]
    # Anything else (reactions, polls, locations) arrives with no text and is ignored.

    # Addressed to the bot: it was tagged, or the message replies to one of the bot's own
    # (a message_id starting "true_" was sent by the connected phone).
    quoted = p.get("quoted_message_id") or ""
    message["bot_mentioned"] = bot_id() in (p.get("mentioned_ids") or []) or quoted.startswith("true")
    if p.get("is_forwarded"):
        message["forward_date"] = 1
    return {"update_id": p["message_id"], "message": message}
