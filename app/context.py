import logging
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.ai.base import AIProvider, AIResult
from app.models import Company, DecisionLog, Event, Membership, Person, Team
from app.policy import Policy

log = logging.getLogger("bot")


@dataclass
class Ctx:
    """Everything one unit of work needs. company comes from the server-side lookup,
    never from model output, and every query below filters on it."""
    session: Session
    ai: AIProvider
    company: Company
    person: Person | None = None
    event: Event | None = None
    # Asked in a group, answered by DM (another team's tasks): see qa._answer_privately.
    private_answer: bool = False

    @property
    def policy(self) -> Policy:
        return Policy.model_validate(self.company.policy or {})

    @property
    def now(self) -> datetime:
        return clock.now(self.session)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.company.timezone)

    @property
    def today_iso(self) -> str:
        # With the time, so "abhi 2 ghante baad" can be resolved.
        return self.now.astimezone(self.tz).strftime("%Y-%m-%d %H:%M (%A)")

    @property
    def sources(self) -> list[str]:
        return [self.event.id] if self.event else []

    def log(self, step: str, outcome: str, reason: str = "", tier: int = 0,
            result: AIResult | None = None, category: str | None = None) -> None:
        # TEMP console trace for manual testing.
        log.info("DECISION [%s] %s -> %s %s", self.person.name if self.person else "-", step, outcome,
                 f"({reason})" if reason else "")
        self.session.add(DecisionLog(
            company_id=self.company.id, event_id=self.event.id if self.event else None,
            person_id=self.person.id if self.person else None, step=step, outcome=outcome,
            reason=reason, category=category, at=self.now,
            tier=result.tier if result else tier,
            model=result.model if result else None,
            latency_ms=result.latency_ms if result else 0,
            cost_usd=result.cost_usd if result else 0.0,
        ))

    # Directory lookups, all tenant-scoped.
    def active_people(self) -> list[Person]:
        return list(self.session.scalars(select(Person).where(
            Person.company_id == self.company.id, Person.status == "active"
        )))

    def people_named(self, name: str | None) -> list[Person]:
        """Everyone the name could mean: a full name or a first name on the roster."""
        if not name or not name.strip():
            return []
        wanted = name.strip().lower()
        return [p for p in self.active_people()
                if wanted in (p.name.lower(), p.name.lower().split()[0])]

    def find_person(self, name: str | None) -> Person | None:
        """Exact roster match only. Two matches means unclear, so return None and ask."""
        matches = self.people_named(name)
        return matches[0] if len(matches) == 1 else None

    def owners(self) -> list[Person]:
        # TEMP console trace: an owner who is not active is silently skipped otherwise.
        for person in self.session.scalars(select(Person).where(
            Person.company_id == self.company.id, Person.is_owner.is_(True), Person.status != "active",
        )):
            log.info("OWNER SKIPPED %s is %s, so gets nothing", person.name, person.status)
        return [p for p in self.active_people() if p.is_owner]

    def supervisors_of(self, team_id: str | None) -> list[Person]:
        if team_id is None:
            return []
        return list(self.session.scalars(
            select(Person).join(Membership, Membership.person_id == Person.id).where(
                Person.company_id == self.company.id, Person.status == "active",
                Membership.team_id == team_id, Membership.role == "supervisor",
            )
        ))

    def teams(self) -> list[Team]:
        return list(self.session.scalars(select(Team).where(Team.company_id == self.company.id)))

    def team_named(self, name: str) -> Team | None:
        for team in self.teams():
            if team.name.lower() == name.strip().lower():
                return team
        return None

    def fmt_time(self, value: datetime | None, with_year: bool = False) -> str:
        """with_year for records the model reads, so 3 Sep 2025 and 3 Sep 2026 differ."""
        if value is None:
            return "-"
        return value.astimezone(self.tz).strftime("%a %d %b %Y %I:%M %p" if with_year else "%a %d %b %I:%M %p")

    def parse_deadline(self, iso: str | None) -> datetime | None:
        if not iso:
            return None
        try:
            value = datetime.fromisoformat(iso)
        except ValueError:
            return None
        if len(iso) == 10:  # a bare date means the end of that working day
            value = value.replace(hour=18)
        return value if value.tzinfo else value.replace(tzinfo=self.tz)
