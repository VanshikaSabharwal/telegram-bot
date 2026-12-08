"""Our own chat app: the admin links people by username, and the assistant shows it is
typing while it works. The rest of the pipeline is the same as on Telegram."""
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import messenger
from app.main import app
from app.models import Event
from tests.world import TOOLROOM

AUTH = ("admin", "test-key")


def _link(world, monkeypatch, name, username):
    monkeypatch.setattr(messenger, "get_client", lambda: world.tg)
    person_id = world.person(name).id
    return TestClient(app).post(f"/admin/{world.company.id}/people/{person_id}/chat-account",
                                auth=AUTH, json={"username": username})


def test_linking_by_username_makes_them_active_and_welcomed(world, monkeypatch):
    world.tg.accounts["ramesh_k"] = 900
    linked = _link(world, monkeypatch, "Ramesh", "@Ramesh_K")
    assert linked.status_code == 200, linked.text
    assert linked.json()["status"] == "active" and linked.json()["telegram_linked"]
    world.s.expire_all()
    world.pump()
    assert any("Namaste Ramesh" in text for text in world.messages_to("Ramesh"))

    # What he sends from that account is his.
    world.user_ids["Ramesh"] = 900
    update = world.dm("Ramesh", "hello")
    event = world.s.scalar(select(Event).where(Event.update_id == str(update["update_id"])))
    assert event.person_id == world.person("Ramesh").id


def test_unknown_or_taken_accounts_are_refused(world, monkeypatch):
    assert _link(world, monkeypatch, "Ramesh", "nobody").status_code == 404
    world.tg.accounts["shared"] = 901
    assert _link(world, monkeypatch, "Ramesh", "shared").status_code == 200
    taken = _link(world, monkeypatch, "Suresh", "shared")
    assert taken.status_code == 409 and "someone else" in taken.json()["detail"]
    world.s.expire_all()
    assert world.person("Suresh").status == "invited"


def test_a_deactivated_person_is_reactivated_not_relinked(world, monkeypatch):
    world.tg.accounts["mohan"] = 902
    _link(world, monkeypatch, "Mohan", "mohan")
    client = TestClient(app)
    client.post(f"/admin/{world.company.id}/people/{world.person('Mohan').id}/deactivate", auth=AUTH)
    assert _link(world, monkeypatch, "Mohan", "mohan").status_code == 409


def test_linking_by_username_needs_the_chat_app(world, monkeypatch):
    monkeypatch.setattr(messenger, "get_client", lambda: object())  # e.g. WhatsApp
    person_id = world.person("Ramesh").id
    r = TestClient(app).post(f"/admin/{world.company.id}/people/{person_id}/chat-account",
                             auth=AUTH, json={"username": "ramesh"})
    assert r.status_code == 409


def test_typing_shows_for_dms_and_messages_to_the_bot_only(world):
    world.enroll_all()
    world.tg.actions.clear()
    world.dm("Ramesh", "mere kitne kaam hain")
    world.group("Ramesh", TOOLROOM, "chai break ho gaya")
    world.group("Ramesh", TOOLROOM, "@demo_bot mere kaam batao")
    assert world.tg.actions == [(world.uid("Ramesh"), "typing"), (TOOLROOM, "typing")]
