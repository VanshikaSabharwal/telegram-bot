"""What the chat app's company dashboard asks of the bot: a company per admin, teams made
from groups, groups mapped before the bot has seen them, and the activity as JSON."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import roster
from app.config import get_settings
from app.main import app
from app.models import Company, Group, Person, Team
from app.policy import Policy

AUTH = ("admin", "test-key")


@pytest.fixture
def client():
    return TestClient(app)


def test_create_company_starts_with_safety_settings_and_real_timers(world, client):
    made = client.post("/admin/companies", auth=AUTH, json={"name": " Coolwave  Fans ", "consent": True})
    assert made.status_code == 200, made.text
    company = world.s.get(Company, made.json()["id"])
    policy = Policy.model_validate(company.policy)
    assert company.name == "Coolwave Fans" and company.consent_at is not None
    assert policy.safety.keywords and policy.safety.recipients  # a fire alerts someone
    assert policy.timers.nudge_after_deadline_minutes == 60  # not the demo's 1 minute
    assert client.post("/admin/companies", auth=AUTH, json={"name": "X", "timezone": "Mars/Base"}).status_code == 422
    assert client.post("/admin/companies", json={"name": "X"}).status_code == 401


def test_teams_are_made_once(world, client):
    url = f"/admin/{world.company.id}/teams"
    first = client.post(url, auth=AUTH, json={"name": "Paint Shop"}).json()
    again = client.post(url, auth=AUTH, json={"name": "paint  shop"}).json()
    assert first == again and first["name"] == "Paint Shop"
    assert client.post(url, auth=AUTH, json={"name": "Toolroom"}).json()["name"] == "Toolroom"  # existing
    assert world.s.scalars(select(Team).where(Team.name == "Paint Shop")).all().__len__() == 1


def test_a_chat_app_group_can_be_mapped_before_the_bot_sees_it(world, client, monkeypatch):
    monkeypatch.setattr(get_settings(), "platform", "chatapp")
    r = client.post(f"/admin/{world.company.id}/groups", auth=AUTH,
                    json={"chat_id": -77, "title": "Paint Shop", "team_names": ["QC"]})
    assert r.status_code == 200, r.text
    group = world.s.scalar(select(Group).where(Group.chat_id == "-77"))
    assert group.company_id == world.company.id and group.title == "Paint Shop"
    # On Telegram an unknown group is still refused.
    monkeypatch.setattr(get_settings(), "platform", "telegram")
    r = client.post(f"/admin/{world.company.id}/groups", auth=AUTH, json={"chat_id": -78, "team_names": ["QC"]})
    assert r.status_code == 404


def test_overview_has_the_pages_tables_for_this_company_only(world, client):
    world.enroll_all()
    world.make_task("press-3 cleaning", "Ramesh")
    data = client.get(f"/admin/{world.company.id}/overview", auth=AUTH).json()
    titles = [t["title"] for t in data["tables"]]
    assert "Task ledger" in titles and "Decision log" in titles and "Unmapped groups" not in titles
    ledger = next(t for t in data["tables"] if t["title"] == "Task ledger")
    assert ledger["rows"][0][:2] == ["press-3 cleaning", "Ramesh"]
    assert "events" in data["metrics"] and "Toolroom" in data["teams"]
    people = client.get(f"/admin/{world.company.id}/people", auth=AUTH).json()
    assert {"chat_user_id"} <= set(people[0])


def test_enroll_follows_the_company_the_app_states(world, monkeypatch):
    other = Company(name="Other", policy={})
    world.s.add(other)
    world.s.commit()
    user = {"id": 990, "first_name": "Zoya", "username": "zoya", "company_id": other.id}
    person = roster.enroll(world.s, None, user)
    assert person.company_id == other.id
    # An account the app puts in another company is never enrolled here.
    assert roster.enroll(world.s, world.s.get(Company, world.company.id),
                         {"id": 991, "first_name": "Y", "company_id": other.id}) is None
    assert world.s.scalar(select(Person).where(Person.telegram_user_id == "991")) is None


def test_an_account_that_joins_a_new_company_is_enrolled_there(world):
    first = world.s.get(Company, world.company.id)
    old = roster.enroll(world.s, first, {"id": 992, "first_name": "Ashi", "username": "ashi"})
    other = Company(name="Test company", policy={})
    world.s.add(other)
    world.s.commit()
    # Without the app naming a company, the account never moves.
    assert roster.enroll(world.s, other, {"id": 992, "first_name": "Ashi"}) is None
    moved = roster.enroll(world.s, None, {"id": 992, "first_name": "Ashi", "username": "ashi", "company_id": other.id})
    world.s.commit()
    world.s.expire_all()
    assert moved.company_id == other.id and moved.status == "active" and moved.chat_id == "992"
    old = world.s.get(Person, old.id)
    assert old.status == "inactive" and old.telegram_user_id is None  # history kept, account freed
