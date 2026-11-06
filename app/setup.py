"""Load a company definition (roster, teams, groups, jobs, knowledge, policy) from YAML."""
from datetime import datetime, timezone

import yaml
from sqlalchemy.orm import Session

from app import access
from app.ai import AIProvider
from app.models import Company, Group, Job, KnowledgeItem, Membership, Person, Team
from app.policy import Policy


def load_company(session: Session, path: str, ai: AIProvider) -> Company:
    with open(path) as handle:
        data = yaml.safe_load(handle)
    now = datetime.now(timezone.utc)
    company = Company(
        name=data["name"], timezone=data.get("timezone", "Asia/Kolkata"),
        policy=Policy.model_validate(data.get("policy") or {}).model_dump(),
        consent_at=now if data.get("consent_recorded") else None,
    )
    session.add(company)
    session.flush()
    teams = {}
    for name in data["teams"]:
        teams[name] = Team(company_id=company.id, name=name)
        session.add(teams[name])
    session.flush()
    owners = [entry["name"] for entry in data["people"] if entry.get("owner")]
    if len(owners) > 1:
        raise ValueError(f"one owner per company in the POC, found {len(owners)}: {', '.join(owners)}")
    people = {}
    for entry in data["people"]:
        person = Person(company_id=company.id, name=entry["name"], is_owner=entry.get("owner", False),
                        is_admin=entry.get("admin", False), status="invited")
        session.add(person)
        session.flush()
        for team, role in (entry.get("teams") or {}).items():
            session.add(Membership(company_id=company.id, person_id=person.id, team_id=teams[team].id, role=role))
        people[entry["name"]] = person
    session.flush()
    for entry in data.get("groups", []):
        session.add(Group(company_id=company.id, chat_id=str(entry["chat_id"]), title=entry["title"],
                          team_ids=[teams[t].id for t in entry["teams"]]))
    for entry in data.get("jobs", []):
        session.add(Job(
            company_id=company.id, name=entry["name"], team_ids=[teams[t].id for t in entry["teams"]],
            access=access.label(
                restricted=True, allow_people=[people[n].id for n in entry["access_people"]],
            ) if "access_people" in entry else {},
        ))
    for entry in data.get("knowledge", []):
        session.add(KnowledgeItem(
            company_id=company.id, kind="reference", text=entry["text"], status="verified",
            embedding=ai.embed([entry["text"]])[0], created_at=now, verified_at=now,
            access=access.label(min_role=entry.get("min_role", "worker")),
        ))
    session.commit()
    return company
