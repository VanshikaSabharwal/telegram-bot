"""Per-company configuration for everything the brief leaves open. Nothing here is
a decided policy: the defaults only make the system runnable, and
config/demo_company.yaml holds the brief's stated demo values. See
docs/OPEN_DECISIONS.md."""
from typing import Literal

from pydantic import BaseModel, Field

Mode = Literal["one_tap", "auto"]
Role = Literal["worker", "supervisor", "owner"]
Recipient = Literal["team_supervisor", "owner"]


class Confirmation(BaseModel):  # decision 2
    assignment: Mode = "auto"
    term_change: Mode = "auto"  # the reply shows the changed task; a mistake is fixed by saying so
    cross_team: Mode = "one_tap"
    info_correction: Mode = "one_tap"


class Timers(BaseModel):  # decision 5
    nudge_after_deadline_minutes: float = 60
    escalate_after_nudge_minutes: float = 120
    stalled_after_hours: float = 24
    clarification_expiry_hours: float = 24  # question 14


class Safety(BaseModel):  # decision 9: no built-in list, by design
    categories: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    recipients: list[Recipient] = Field(default_factory=list)


class Authority(BaseModel):  # decisions 2, 3, 10
    # own_team: supervisors act on teams they supervise. any_team: any supervisor.
    supervisor_scope: Literal["own_team", "any_team"] = "own_team"
    verifiers: list[Recipient] = Field(default_factory=lambda: ["team_supervisor", "owner"])


class Daily(BaseModel):  # decision 5
    rollup_hour: int | None = Field(None, ge=0, le=23)  # local hour; None disables the automatic run
    morning_digest_hour: int | None = Field(None, ge=0, le=23)


class GroupReplies(BaseModel):  # question 5: off means groups stay silent
    # A status line in the group the task was assigned in: confirmed, changed, closed.
    task_updates: bool = False
    # With task_updates on: a task given by DM is also posted in its team's groups.
    dm_tasks: bool = True
    # An answer in the group when someone @mentions the bot or replies to it.
    answers: bool = False
    # With answers on: also answer a question that does not @mention the bot. Off keeps
    # the bot out of people's questions to each other.
    answers_without_mention: bool = False


class Policy(BaseModel):
    confirmation: Confirmation = Field(default_factory=Confirmation)
    timers: Timers = Field(default_factory=Timers)
    safety: Safety = Field(default_factory=Safety)
    authority: Authority = Field(default_factory=Authority)
    daily: Daily = Field(default_factory=Daily)
    group_replies: GroupReplies = Field(default_factory=GroupReplies)
    # The assignee's own status updates go to the assigner and team supervisors (question 17).
    progress_updates_to_supervisor: bool = True
    # How far back closed tasks still answer questions. None: all of them, so the owner's
    # "kitne kaam ho gaye" counts the full history. A number caps prompt size.
    closed_task_lookback_days: float | None = Field(None, gt=0)
    # Question category -> lowest role allowed to ask. decision 3.
    restricted_question_categories: dict[str, Role] = Field(default_factory=dict)
    enrollment_link_ttl_hours: float = 72
    language_style: str = "Simple Hinglish in Roman script, short sentences"  # decision 6
    confidence_threshold: float = 0.7
    noise_phrases: list[str] = Field(default_factory=list)
