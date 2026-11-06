"""Database tables. Every tenant table carries company_id; records that can be
disclosed also carry an access label (see app/access.py)."""
import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

EMBEDDING_DIM = 768


def new_id() -> str:
    return uuid.uuid4().hex


def pk():
    return mapped_column(String(32), primary_key=True, default=new_id)


def company_fk(nullable: bool = False):
    return mapped_column(ForeignKey("companies.id"), nullable=nullable, index=True)


class Company(Base):
    __tablename__ = "companies"
    id: Mapped[str] = pk()
    name: Mapped[str] = mapped_column(String(200))
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Per-company policy for every open decision; see app/policy.py.
    policy: Mapped[dict] = mapped_column(JSONB, default=dict)


class Team(Base):
    __tablename__ = "teams"
    __table_args__ = (UniqueConstraint("company_id", "name"),)
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    name: Mapped[str] = mapped_column(String(100))


class Person(Base):
    __tablename__ = "people"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    name: Mapped[str] = mapped_column(String(200))
    is_owner: Mapped[bool] = mapped_column(Boolean, default=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    # invited -> pending (tapped link) -> active; inactive when an admin removes access
    status: Mapped[str] = mapped_column(String(20), default="invited")
    # The chat platform's ids, as text: Telegram numbers or WhatsApp "91...@c.us". The
    # column keeps its Telegram name; it holds the WhatsApp sender id on that platform.
    telegram_user_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    chat_id: Mapped[str | None] = mapped_column(String(100))
    memberships: Mapped[list["Membership"]] = relationship(
        lazy="selectin", cascade="all, delete-orphan"
    )


class Membership(Base):
    """One person can hold different roles in different teams."""
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("person_id", "team_id"),)
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    person_id: Mapped[str] = mapped_column(ForeignKey("people.id"))
    team_id: Mapped[str] = mapped_column(ForeignKey("teams.id"))
    role: Mapped[str] = mapped_column(String(20))  # worker | supervisor


class EnrollmentLink(Base):
    __tablename__ = "enrollment_links"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    person_id: Mapped[str] = mapped_column(ForeignKey("people.id"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Group(Base):
    """Telegram chat mapped to teams. company_id stays null until an admin maps it."""
    __tablename__ = "groups"
    id: Mapped[str] = pk()
    company_id: Mapped[str | None] = company_fk(nullable=True)
    chat_id: Mapped[str] = mapped_column(String(100), unique=True)  # Telegram id or "...@g.us"
    title: Mapped[str] = mapped_column(String(200), default="")
    team_ids: Mapped[list] = mapped_column(JSONB, default=list)


class Event(Base):
    """Every update the bot saw, once. update_id is the dedupe key."""
    __tablename__ = "events"
    __table_args__ = (Index("ix_events_chat_msg", "chat_id", "message_id"),)
    id: Mapped[str] = pk()
    update_id: Mapped[str] = mapped_column(String(200), unique=True)
    company_id: Mapped[str | None] = company_fk(nullable=True)
    person_id: Mapped[str | None] = mapped_column(ForeignKey("people.id"))
    chat_id: Mapped[str | None] = mapped_column(String(100))
    chat_type: Mapped[str | None] = mapped_column(String(20))
    message_id: Mapped[str | None] = mapped_column(String(200))
    from_user_id: Mapped[str | None] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20))  # text voice photo video document callback edit service
    text: Mapped[str | None] = mapped_column(Text)
    file_id: Mapped[str | None] = mapped_column(String(300))
    file_ref: Mapped[str | None] = mapped_column(String(500))  # stored original
    is_forward: Mapped[bool] = mapped_column(Boolean, default=False)
    edit_of: Mapped[str | None] = mapped_column(ForeignKey("events.id"))
    raw: Mapped[dict] = mapped_column(JSONB)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # pending -> processing -> done | failed
    state: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    name: Mapped[str] = mapped_column(String(200))
    team_ids: Mapped[list] = mapped_column(JSONB, default=list)
    access: Mapped[dict] = mapped_column(JSONB, default=dict)


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    title: Mapped[str] = mapped_column(String(500))
    description: Mapped[str] = mapped_column(Text, default="")
    quantity: Mapped[str | None] = mapped_column(String(100))
    assignee_id: Mapped[str | None] = mapped_column(ForeignKey("people.id"))
    assigner_id: Mapped[str] = mapped_column(ForeignKey("people.id"))
    team_id: Mapped[str] = mapped_column(ForeignKey("teams.id"))
    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"))
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    priority: Mapped[str] = mapped_column(String(20), default="normal")
    # proposed confirmed accepted in_progress done_pending blocked closed
    status: Mapped[str] = mapped_column(String(20), default="confirmed", index=True)
    source_event_ids: Mapped[list] = mapped_column(JSONB, default=list)
    access: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_progress_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The reminder chain's state: one nudge, one escalation, then it stops.
    nudged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    flagged: Mapped[bool] = mapped_column(Boolean, default=False)


class TaskHistory(Base):
    """The three approvals stay distinct events here: owner_acknowledged,
    worker_accepted and completion_confirmed."""
    __tablename__ = "task_history"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    event_type: Mapped[str] = mapped_column(String(40))
    actor_id: Mapped[str | None] = mapped_column(ForeignKey("people.id"))
    source_event_id: Mapped[str | None] = mapped_column(ForeignKey("events.id"))
    before: Mapped[dict] = mapped_column(JSONB, default=dict)
    after: Mapped[dict] = mapped_column(JSONB, default=dict)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Decision(Base):
    """Non-task things decided in chat that must be remembered."""
    __tablename__ = "decisions"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    text: Mapped[str] = mapped_column(Text)
    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"))
    source_event_ids: Mapped[list] = mapped_column(JSONB, default=list)
    access: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InfoItem(Base):
    """Cross-team news. Saved so a correction updates the same item."""
    __tablename__ = "info_items"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    author_id: Mapped[str] = mapped_column(ForeignKey("people.id"))
    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"))
    text: Mapped[str] = mapped_column(Text)
    recipient_ids: Mapped[list] = mapped_column(JSONB, default=list)
    access: Mapped[dict] = mapped_column(JSONB, default=dict)
    source_event_ids: Mapped[list] = mapped_column(JSONB, default=list)
    history: Mapped[list] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PendingAction(Base):
    """A candidate waiting for a person: a clarifying answer or a one-tap confirm.
    Nothing here is a task or a notification yet."""
    __tablename__ = "pending_actions"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    # task_candidate task_list term_change cross_team info_correction doc_verify
    kind: Mapped[str] = mapped_column(String(30))
    # clarifying -> awaiting_tap -> applied | rejected
    state: Mapped[str] = mapped_column(String(20), index=True)
    requester_id: Mapped[str] = mapped_column(ForeignKey("people.id"))
    approver_id: Mapped[str | None] = mapped_column(ForeignKey("people.id"))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    source_event_ids: Mapped[list] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ReviewItem(Base):
    """Things shown to a supervisor without changing anything: unauthorized
    requests, worker observations, failed deliveries."""
    __tablename__ = "review_items"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    kind: Mapped[str] = mapped_column(String(30))
    text: Mapped[str] = mapped_column(Text)
    person_id: Mapped[str | None] = mapped_column(ForeignKey("people.id"))
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    source_event_id: Mapped[str | None] = mapped_column(ForeignKey("events.id"))
    access: Mapped[dict] = mapped_column(JSONB, default=dict)
    state: Mapped[str] = mapped_column(String(20), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    title: Mapped[str] = mapped_column(String(300))
    document_key: Mapped[str] = mapped_column(String(200), index=True)
    file_ref: Mapped[str] = mapped_column(String(500))
    sha256: Mapped[str] = mapped_column(String(64))
    mime_type: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer, default=1)
    revision_label: Mapped[str | None] = mapped_column(String(50))
    uploader_id: Mapped[str] = mapped_column(ForeignKey("people.id"))
    owner_team_id: Mapped[str | None] = mapped_column(ForeignKey("teams.id"))
    access: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="reported")
    supersedes_id: Mapped[str | None] = mapped_column(ForeignKey("documents.id"))
    source_event_id: Mapped[str | None] = mapped_column(ForeignKey("events.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class KnowledgeItem(Base):
    __tablename__ = "knowledge_items"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    kind: Mapped[str] = mapped_column(String(20))  # reference | learned
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list | None] = mapped_column(Vector(EMBEDDING_DIM))
    # reported | verified | superseded | disputed
    status: Mapped[str] = mapped_column(String(20), default="reported", index=True)
    access: Mapped[dict] = mapped_column(JSONB, default=dict)
    document_id: Mapped[str | None] = mapped_column(ForeignKey("documents.id"))
    source_event_ids: Mapped[list] = mapped_column(JSONB, default=list)
    repeat_count: Mapped[int] = mapped_column(Integer, default=1)
    verified_by: Mapped[str | None] = mapped_column(ForeignKey("people.id"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    supersedes_id: Mapped[str | None] = mapped_column(ForeignKey("knowledge_items.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Discrepancy(Base):
    __tablename__ = "discrepancies"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    verified_item_id: Mapped[str] = mapped_column(ForeignKey("knowledge_items.id"))
    report_item_id: Mapped[str] = mapped_column(ForeignKey("knowledge_items.id"))
    raised_to: Mapped[list] = mapped_column(JSONB, default=list)
    resolution: Mapped[str | None] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DecisionLog(Base):
    """Every routing decision: tier, why, latency, cost. Denied requests too."""
    __tablename__ = "decision_log"
    id: Mapped[str] = pk()
    company_id: Mapped[str | None] = company_fk(nullable=True)
    event_id: Mapped[str | None] = mapped_column(ForeignKey("events.id"))
    person_id: Mapped[str | None] = mapped_column(ForeignKey("people.id"))
    step: Mapped[str] = mapped_column(String(40))
    tier: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(Text, default="")
    outcome: Mapped[str] = mapped_column(String(60), default="")
    category: Mapped[str | None] = mapped_column(String(60))
    model: Mapped[str | None] = mapped_column(String(100))
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RetrievalLog(Base):
    """What actually entered the model's context for one question."""
    __tablename__ = "retrieval_log"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    event_id: Mapped[str | None] = mapped_column(ForeignKey("events.id"))
    person_id: Mapped[str] = mapped_column(ForeignKey("people.id"))
    question: Mapped[str] = mapped_column(Text)
    item_ids: Mapped[list] = mapped_column(JSONB, default=list)
    task_ids: Mapped[list] = mapped_column(JSONB, default=list)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Outbox(Base):
    """Send queue. dedupe_key stops a retried event from messaging anyone twice."""
    __tablename__ = "outbox"
    id: Mapped[str] = pk()
    company_id: Mapped[str] = company_fk()
    person_id: Mapped[str | None] = mapped_column(ForeignKey("people.id"))
    chat_id: Mapped[str | None] = mapped_column(String(100))
    text: Mapped[str] = mapped_column(Text)
    buttons: Mapped[list] = mapped_column(JSONB, default=list)
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True)
    category: Mapped[str] = mapped_column(String(40), default="notice")
    state: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ButtonChoice(Base):
    """WhatsApp has no inline buttons, so each button goes out as a number ("1 = Approve").
    A reply of just that number in the same chat is read back as the button's data."""
    __tablename__ = "button_choices"
    id: Mapped[str] = pk()
    chat_id: Mapped[str] = mapped_column(String(100), index=True)
    number: Mapped[int] = mapped_column(Integer)
    data: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ClockState(Base):
    """Demo clock offset, shared between the web and worker processes."""
    __tablename__ = "clock_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    offset_seconds: Mapped[float] = mapped_column(Float, default=0.0)
