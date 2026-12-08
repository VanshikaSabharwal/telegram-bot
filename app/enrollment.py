"""Enrollment: single-use expiring link, then admin verification. The link alone
proves nothing about identity or role."""
import hashlib
import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock, messages as msg, outbox
from app.config import get_settings
from app.models import Company, EnrollmentLink, Person
from app.policy import Policy


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_link(session: Session, person: Person) -> str:
    company = session.get(Company, person.company_id)
    ttl = Policy.model_validate(company.policy or {}).enrollment_link_ttl_hours
    token = secrets.token_urlsafe(24)
    session.add(EnrollmentLink(
        company_id=person.company_id, person_id=person.id, token_hash=_hash(token),
        expires_at=clock.now(session) + timedelta(hours=ttl),
    ))
    session.flush()
    settings = get_settings()
    if settings.platform == "whatsapp":  # opens a chat with the bot, "START <token>" typed in
        return f"https://wa.me/{settings.periskope_phone.lstrip('+')}?text=START%20{token}"
    if settings.platform not in ("whatsapp", "telegram"):
        # Chat app: "/start <token>" sent to the assistant. Usually not needed: the admin
        # links the account by username instead (link_account).
        return f"/start {token}"
    return f"https://t.me/{settings.telegram_bot_username}?start={token}"


def link_account(session: Session, person: Person, user_id: str) -> None:
    """Chat app: the admin names the person's account, so there is no link to tap and the
    admin's choice is the approval. One account is one person, as in redeem."""
    existing = session.scalar(select(Person).where(Person.telegram_user_id == user_id))
    if existing is not None and existing.id != person.id:
        if existing.status != "inactive":
            raise ValueError("that account is already linked to someone else on the roster")
        existing.telegram_user_id = existing.chat_id = None
        session.flush()  # the column is unique: free it before the new person takes it
    # In the chat app a person's direct chat with the assistant has the person's id.
    person.telegram_user_id, person.chat_id = user_id, user_id
    approve(session, person)


def redeem(session: Session, token: str, telegram_user_id: str, chat_id: str) -> Person | None:
    """Ties a Telegram account to a roster record, pending approval. None if rejected."""
    link = session.scalar(
        select(EnrollmentLink).where(EnrollmentLink.token_hash == _hash(token)).with_for_update()
    )
    now = clock.now(session)
    if link is None or link.used_at is not None or link.expires_at < now:
        return None
    existing = session.scalar(select(Person).where(Person.telegram_user_id == telegram_user_id))
    person = session.get(Person, link.person_id)
    if person.status != "invited":
        return None
    if existing is not None and existing.id != person.id:
        # One account is one person. A deactivated record gives the account up, so it can
        # take this new link; its history stays with it, and it needs a fresh link to come back.
        if existing.status != "inactive":
            return None
        existing.telegram_user_id = existing.chat_id = None
        session.flush()  # the column is unique: free it before the new person takes it
    link.used_at = now
    person.telegram_user_id, person.chat_id, person.status = telegram_user_id, chat_id, "pending"
    return person


def approve(session: Session, person: Person) -> None:
    person.status = "active"
    outbox.queue(session, person.company_id, person, msg.WELCOME.format(name=person.name), f"welcome:{person.id}")
