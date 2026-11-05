"""Permission checks. Enforced in code, never by a model. This module is the single
definition of who may see or do what; both retrieval gates and every action use it.

Access label (JSON on each disclosable record):
    team_ids:     teams the record belongs to; empty means company-wide
    min_role:     worker | supervisor | owner
    allow_people: person ids that may always see it
    deny_people:  person ids that may never see it
    restricted:   True means only allow_people (and the owner) see it. A team match
                  alone then delivers nothing, which is demo case D7.
"""
from app.models import Person, Task
from app.policy import Policy

ROLE_RANK = {"worker": 1, "supervisor": 2, "owner": 3}


def label(team_ids=(), min_role="worker", allow_people=(), deny_people=(), restricted=False) -> dict:
    return {
        "team_ids": list(team_ids),
        "min_role": min_role,
        "allow_people": list(allow_people),
        "deny_people": list(deny_people),
        "restricted": restricted,
    }


def narrowest(*labels: dict) -> dict:
    """Combine labels for something derived from several sources. The result is
    never wider than any source."""
    result = label()
    team_sets = [set(l.get("team_ids") or []) for l in labels if l.get("team_ids")]
    if team_sets:
        result["team_ids"] = sorted(set.intersection(*team_sets))
        if not result["team_ids"]:
            # No common team. An empty team list means company-wide, so lock it instead.
            result["restricted"] = True
    result["min_role"] = max(
        (l.get("min_role", "worker") for l in labels), key=ROLE_RANK.__getitem__, default="worker"
    )
    for l in labels:
        result["deny_people"] = sorted(set(result["deny_people"]) | set(l.get("deny_people") or []))
    restricted = [l for l in labels if l.get("restricted")]
    if restricted:
        result["restricted"] = True
        allow_sets = [set(l.get("allow_people") or []) for l in restricted]
        result["allow_people"] = sorted(set.intersection(*allow_sets))
    return result


def team_ids(person: Person) -> set[str]:
    return {m.team_id for m in person.memberships}


def supervised_team_ids(person: Person) -> set[str]:
    return {m.team_id for m in person.memberships if m.role == "supervisor"}


def is_supervisor(person: Person) -> bool:
    return bool(supervised_team_ids(person))


def role_rank_for(person: Person, team_scope: set[str]) -> int:
    """Rank of the person, using their role only in the teams that matter."""
    if person.is_owner:
        return ROLE_RANK["owner"]
    roles = [m.role for m in person.memberships if not team_scope or m.team_id in team_scope]
    # An enrolled person with no team is still a worker for company-wide records.
    return max((ROLE_RANK[r] for r in roles), default=0 if team_scope else ROLE_RANK["worker"])


def can_see(person: Person, access: dict) -> bool:
    if person.status != "active" or person.id in (access.get("deny_people") or []):
        return False
    if person.is_owner or person.id in (access.get("allow_people") or []):
        return True
    if access.get("restricted"):
        return False
    teams = set(access.get("team_ids") or [])
    if teams and not teams & team_ids(person):
        return False
    return role_rank_for(person, teams) >= ROLE_RANK[access.get("min_role", "worker")]


def can_see_task(person: Person, task: Task) -> bool:
    if person.status != "active":
        return False
    return person.id in (task.assignee_id, task.assigner_id) or can_see(person, task.access)


def can_assign(policy: Policy, person: Person, team_id: str) -> bool:
    """Only supervisors and the owner assign work."""
    if person.is_owner:
        return True
    if policy.authority.supervisor_scope == "any_team":
        return is_supervisor(person)
    return team_id in supervised_team_ids(person)


def can_change_terms(policy: Policy, person: Person, task: Task) -> bool:
    """Assigner, responsible supervisor or business owner. Role alone is not access
    to every task, hence the team scope."""
    return person.id == task.assigner_id or can_assign(policy, person, task.team_id)


def can_confirm_completion(policy: Policy, person: Person, task: Task) -> bool:
    """Assigner or supervisor, or the business owner, who may close any work (brief 5)."""
    if person.is_owner or person.id == task.assigner_id:
        return True
    if policy.authority.supervisor_scope == "any_team":
        return is_supervisor(person)
    return task.team_id in supervised_team_ids(person)


def can_upload(person: Person) -> bool:
    """POC boundary 4.6: admins and supervisors seed documents."""
    return person.is_owner or person.is_admin or is_supervisor(person)


def can_verify(policy: Policy, person: Person, owner_team_id: str | None) -> bool:
    allowed = policy.authority.verifiers
    if "owner" in allowed and person.is_owner:
        return True
    if "team_supervisor" in allowed and owner_team_id in supervised_team_ids(person):
        return True
    return False
