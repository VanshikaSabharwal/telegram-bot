"""Interface every provider implements. Model choice is open decision 1, so nothing
outside this package knows which provider is in use.

Model output is always treated as untrusted data: it proposes, and code decides."""
from dataclasses import dataclass, field
from typing import Generic, Literal, Protocol, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


@dataclass
class AIResult(Generic[T]):
    value: T
    model: str = "none"
    tier: int = 1
    latency_ms: int = 0
    cost_usd: float = 0.0


class TaskDraft(BaseModel):
    title: str
    assignee_name: str | None = None
    deadline_iso: str | None = Field(None, description="ISO 8601 local datetime, or null if not stated")
    quantity: str | None = None
    confidence: float = 1.0


Intent = Literal[
    "chatter", "task_assignment", "briefing", "correction", "progress",
    "cross_team_info", "question", "knowledge_fact", "decision",
]


class Extraction(BaseModel):
    intent: Intent = "chatter"
    confidence: float = 1.0
    reason: str = ""
    safety_category: str | None = Field(None, description="One of the provided categories, else null")
    tasks: list[TaskDraft] = Field(default_factory=list)
    correction_kind: Literal["terms", "info"] | None = None
    new_assignee_name: str | None = None
    new_deadline_iso: str | None = None
    new_quantity: str | None = None
    cancel_task: bool = False
    corrected_text: str | None = None
    progress: Literal["accepted", "started", "stuck", "done", "note", "request"] | None = None
    info_text: str | None = None
    target_team_names: list[str] = Field(default_factory=list)
    job_name: str | None = None
    question_type: Literal["company", "task"] | None = None
    question_category: str | None = None
    # For a task question: "own" asks about the asker's (or one person's) tasks, "team"
    # about a team's, group's or everyone's tasks.
    task_scope: Literal["own", "team"] | None = None
    fact_text: str | None = None


class ImageReading(BaseModel):
    description: str = ""
    tasks: list[TaskDraft] = Field(default_factory=list)
    readable: bool = True


class VideoReading(ImageReading):
    transcript: str = ""


class DocumentReading(BaseModel):
    title: str = ""
    document_key: str = Field("", description="Stable name of the part/document, without revision")
    revision: str | None = None
    text: str = ""
    readable: bool = True


class ClarifyResult(BaseModel):
    related: bool = True
    tasks: list[TaskDraft] = Field(default_factory=list)


class Pick(BaseModel):
    id: str | None = None


class Rewrite(BaseModel):
    text: str = ""


class TaskIds(BaseModel):
    ids: list[str] = Field(default_factory=list)


class Conflict(BaseModel):
    conflicts: bool = False
    item_id: str | None = None


class DocNotice(BaseModel):
    """What a caption asks done with a document, and any notice drawn from it."""
    post: bool = False
    team_names: list[str] = Field(default_factory=list)
    heading: str = ""
    points: list[str] = Field(default_factory=list)
    attach_file: bool = True


class SupervisorReply(BaseModel):
    """How a supervisor answered a worker's request in words instead of a button."""
    action: Literal["approve", "decline", "message", "unrelated"] = "unrelated"
    # What goes to the worker, in the supervisor's words: a reason or a question.
    message_to_worker: str = ""


class Answer(BaseModel):
    answer: str = ""
    # Structured form of a company answer; code lays it out (see qa.format_answer).
    topic: str = Field("", description="2 to 5 words naming what was asked")
    points: list[str] = Field(default_factory=list, description="The answer as 1 to 5 short points, one fact each")
    used_ids: list[str] = Field(default_factory=list)
    sufficient: bool = False


@dataclass
class ClassifyInput:
    text: str
    sender_role: str
    chat_kind: str  # group | dm
    today_iso: str
    team_names: list[str] = field(default_factory=list)
    job_names: list[str] = field(default_factory=list)
    people_names: list[str] = field(default_factory=list)
    safety_categories: list[str] = field(default_factory=list)
    question_categories: list[str] = field(default_factory=list)
    style: str = ""
    # Recent lines between this sender and the bot, to read a short follow-up.
    history: list[str] = field(default_factory=list)


class AIProvider(Protocol):
    def classify(self, data: ClassifyInput, tier: int = 1) -> AIResult[Extraction]: ...
    def transcribe(self, audio: bytes, mime_type: str, names: list[str]) -> AIResult[str]: ...
    def read_image(self, image: bytes, mime_type: str, today_iso: str) -> AIResult[ImageReading]: ...
    def read_video(
        self, video: bytes, mime_type: str, names: list[str], today_iso: str
    ) -> AIResult[VideoReading]: ...
    def read_document(self, content: bytes, mime_type: str, filename: str) -> AIResult[DocumentReading]: ...
    def resolve_clarification(
        self, drafts: list[TaskDraft], question: str, reply: str, today_iso: str
    ) -> AIResult[ClarifyResult]: ...
    def pick(self, text: str, options: list[dict]) -> AIResult[Pick]: ...
    def same_task(self, new_task: str, tasks: list[dict]) -> AIResult[Pick]: ...
    def rewrite_info(self, old_text: str, correction: str) -> AIResult[Rewrite]: ...
    def read_supervisor_reply(self, request: str, reply: str) -> AIResult[SupervisorReply]: ...
    def document_notice(
        self, instruction: str, document_text: str, team_names: list[str], today_iso: str
    ) -> AIResult[DocNotice]: ...
    def detect_conflict(self, claim: str, items: list[dict]) -> AIResult[Conflict]: ...
    def affected_tasks(self, old_text: str, new_text: str, tasks: list[dict]) -> AIResult[TaskIds]: ...
    def answer(
        self, question: str, records: list[dict], style: str, asker: str = "", history: list[str] = (),
        complete: bool = False, today_iso: str = "",
    ) -> AIResult[Answer]: ...
    def embed(self, texts: list[str]) -> list[list[float]]: ...
