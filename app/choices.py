"""Buttons on a platform without them (WhatsApp). Each button goes out as a number under
the message ("1 = Approve, 2 = Decline"); a reply of just that number in the same chat is
read back as that button's data, so the tap handlers in the harness work unchanged.

Numbers keep counting up in a chat while earlier choices are still open, so "3" never
means two things at once. Who may act is still checked by the tap handler (approver)."""
import re
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import clock
from app.models import ButtonChoice

OPEN_FOR = timedelta(hours=48)  # a reply after this is ordinary text again
WRAP_AT = 90                    # numbers stay short
NUMBER_ONLY = re.compile(r"^\s*(\d{1,2})\s*[.)]?\s*$")


def render(session: Session, chat_id: str, buttons: list, now: datetime | None = None) -> str:
    """The lines to add under the message text, and the numbers saved for the reply."""
    now = now or clock.now(session)
    flat = [b for row in buttons for b in row]
    last = session.scalar(select(func.max(ButtonChoice.number)).where(
        ButtonChoice.chat_id == chat_id, ButtonChoice.created_at >= now - OPEN_FOR))
    start = 1 if not last or last + len(flat) > WRAP_AT else last + 1
    lines = []
    for offset, button in enumerate(flat):
        number = start + offset
        session.add(ButtonChoice(chat_id=chat_id, number=number, data=button["data"], created_at=now))
        lines.append(f"{number} = {button['text']}")
    return "\n\nJawab mein sirf number bhejiye:\n" + "\n".join(lines)


def resolve(session: Session, chat_id: str, text: str | None, now: datetime | None = None) -> str | None:
    """The button data a bare number reply stands for, or None if it is ordinary text."""
    match = NUMBER_ONLY.match(text or "")
    if not match:
        return None
    now = now or clock.now(session)
    return session.scalar(select(ButtonChoice.data).where(
        ButtonChoice.chat_id == chat_id, ButtonChoice.number == int(match.group(1)),
        ButtonChoice.created_at >= now - OPEN_FOR,
    ).order_by(ButtonChoice.created_at.desc()).limit(1))
