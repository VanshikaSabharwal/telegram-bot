"""Our own chat app: people enroll themselves (signup there needs the company code) and
their team roles follow the groups: a mapped group's admins are its team's supervisors."""
import pytest
from sqlalchemy import select

from app import messages as msg, roster
from app.ai.base import TaskDraft
from app.config import get_settings
from app.models import Company, Person
from tests.world import TOOLROOM


@pytest.fixture(autouse=True)
def chat_app(monkeypatch):
    monkeypatch.setattr(get_settings(), "platform", "chatapp")


def _user(uid, name, username=None):
    return {"id": uid, "is_bot": False, "first_name": name, "username": username or name.lower()}


def _dm(world, user, text):
    update = world._update({"message": {"message_id": world.next_update, "from": user,
                                        "chat": {"id": user["id"], "type": "private"}, "text": text}})
    world.deliver(update)
    return update


def _person(world, uid) -> Person:
    world.s.expire_all()
    return world.s.scalar(select(Person).where(Person.telegram_user_id == str(uid)))


def _roles(world, uid) -> dict:
    teams = {t.id: t.name for t in world.ctx().teams()}
    return {teams[m.team_id]: m.role for m in _person(world, uid).memberships}


def _sync(world):
    roster.sync_roles(world.s, world.s.get(Company, world.company.id), world.tg)
    world.s.commit()


def test_first_message_enrolls_them_with_a_welcome(world):
    _dm(world, _user(801, "Kiran"), "hello")
    kiran = _person(world, 801)
    assert kiran.status == "active" and kiran.name == "Kiran" and kiran.chat_id == "801"
    assert any("Namaste Kiran" in text for chat, text, _ in world.tg.sent if chat == 801)
    assert world.ai.context_seen  # and the message itself was handled, not refused


def test_group_admins_are_supervisors_and_members_workers(world):
    world.tg.members[str(TOOLROOM)] = [{"user": _user(801, "Kiran"), "status": "administrator"},
                                       {"user": _user(802, "Lata"), "status": "member"}]
    _sync(world)
    assert _roles(world, 801) == {"Toolroom": "supervisor"} and _roles(world, 802) == {"Toolroom": "worker"}

    # Kiran leaves the group, Lata becomes its admin.
    world.tg.members[str(TOOLROOM)] = [{"user": _user(802, "Lata"), "status": "administrator"}]
    _sync(world)
    assert _roles(world, 801) == {} and _roles(world, 802) == {"Toolroom": "supervisor"}
    assert _person(world, 801).status == "active"  # still in the company, just in no team


def test_a_member_change_in_a_group_updates_roles(world):
    world.tg.members[str(TOOLROOM)] = [{"user": _user(803, "Mehul"), "status": "administrator"}]
    world.deliver(world._update({"chat_member": {
        "chat": {"id": TOOLROOM, "type": "supergroup", "title": "Toolroom"}, "from": _user(803, "Mehul"),
        "old_chat_member": {"user": _user(803, "Mehul"), "status": "member"},
        "new_chat_member": {"user": _user(803, "Mehul"), "status": "administrator"}}}))
    assert _roles(world, 803) == {"Toolroom": "supervisor"}


def test_a_group_supervisor_assigns_work_end_to_end(world):
    world.tg.members[str(TOOLROOM)] = [{"user": _user(801, "Kiran"), "status": "administrator"},
                                       {"user": _user(802, "Lata"), "status": "member"}]
    _sync(world)
    world.user_ids.update({"Kiran": 801, "Lata": 802})
    text = "Lata 50 blades kal tak"
    world.script(text, intent="task_assignment",
                 tasks=[TaskDraft(title="50 blades", assignee_name="Lata", deadline_iso=world.tomorrow())])
    world.group("Kiran", TOOLROOM, text)
    world.tap_button("Kiran")
    task = world.task("50 blades")
    assert task.assignee_id == _person(world, 802).id and task.status == "confirmed"


def test_owner_comes_from_the_setting(world, monkeypatch):
    monkeypatch.setattr(get_settings(), "chat_app_owner", "@Anil_K")
    _dm(world, _user(804, "Anil", "anil_k"), "hi")
    _dm(world, _user(805, "Imposter", "anil_k2"), "hi")
    assert _person(world, 804).is_owner and not _person(world, 805).is_owner


def test_a_second_person_with_the_same_name_is_told_apart(world):
    _dm(world, _user(806, "Ramesh", "ramesh"), "hi")
    _dm(world, _user(807, "Ramesh", "ramesh_k"), "hi")
    assert _person(world, 806).name == "Ramesh" and _person(world, 807).name == "Ramesh (@ramesh_k)"


def test_a_deactivated_person_stays_blocked(world):
    _dm(world, _user(808, "Tarun"), "hi")
    person = _person(world, 808)
    person.status = "inactive"
    world.s.commit()
    _dm(world, _user(808, "Tarun"), "mere kaam?")
    world.s.expire_all()
    assert _person(world, 808).status == "inactive"
    assert world.tg.sent[-1] == (808, msg.DEACTIVATED, None)


def test_off_the_chat_app_strangers_still_need_a_start_link(world, monkeypatch):
    monkeypatch.setattr(get_settings(), "platform", "telegram")
    _dm(world, _user(809, "Stranger"), "hi")
    assert _person(world, 809) is None and world.tg.sent[-1][1] == msg.NOT_ENROLLED
