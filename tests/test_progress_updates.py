"""The assignee's status updates reach the assigner and team supervisors (question 17)."""
from sqlalchemy import select

from app import messages as msg
from app.models import TaskHistory
from tests.world import TOOLROOM


def _update_for(name, title, text):
    return msg.PROGRESS_UPDATE.format(assignee=name, title=title, text=text)


def test_a_note_reaches_the_supervisor_and_is_kept_on_the_task(world):
    world.enroll_all()
    task = world.make_task("blades", "Ramesh")
    world.tg.sent.clear()
    world.script("blades aane mein 5 din hai", intent="progress", progress="note")
    world.group("Ramesh", TOOLROOM, "blades aane mein 5 din hai")
    assert world.messages_to("Vikram") == [_update_for("Ramesh", "blades", "blades aane mein 5 din hai")]
    rows = world.s.scalars(select(TaskHistory).where(TaskHistory.task_id == task.id)).all()
    assert any(r.after.get("text") == "blades aane mein 5 din hai" for r in rows)


def test_started_also_reaches_the_supervisor(world):
    world.enroll_all()
    world.make_task("die polish", "Harish")
    world.tg.sent.clear()
    world.script("shuru kar diya", intent="progress", progress="started")
    world.dm("Harish", "shuru kar diya")
    assert world.messages_to("Vikram") == [_update_for("Harish", "die polish", "shuru kar diya")]


def test_the_sender_is_not_told_about_their_own_update(world):
    world.enroll_all()
    world.make_task("blades", "Vikram")
    world.tg.sent.clear()
    world.script("blades aane mein 5 din hai", intent="progress", progress="note")
    world.dm("Vikram", "blades aane mein 5 din hai")
    # Not the "Vikram ka update" notice meant for others; only the acknowledgement.
    sent = world.messages_to("Vikram")
    assert len(sent) == 1 and sent[0].startswith(msg.WORKER_ACK)


def test_policy_off_keeps_updates_quiet(world):
    company = world.s.get(type(world.company), world.company.id)
    company.policy = {**company.policy, "progress_updates_to_supervisor": False}
    world.s.commit()
    world.enroll_all()
    world.make_task("blades", "Ramesh")
    world.tg.sent.clear()
    world.script("shuru kar diya", intent="progress", progress="started")
    world.dm("Ramesh", "shuru kar diya")
    assert world.messages_to("Vikram") == []


def test_after_which_task_the_update_carries_the_original_words(world):
    world.enroll_all()
    world.make_task("blades", "Ramesh")
    world.make_task("jig check", "Ramesh")
    world.tg.sent.clear()
    world.script("part aane mein 2 din", intent="progress", progress="note")
    world.dm("Ramesh", "part aane mein 2 din")
    assert world.messages_to("Ramesh")[-1].startswith("Kaunsa kaam?")
    world.ai.picks["blades wala"] = "blades"
    world.dm("Ramesh", "blades wala")
    assert world.messages_to("Vikram") == [_update_for("Ramesh", "blades", "part aane mein 2 din")]


def test_accept_reaches_assigner_supervisors_and_admin_by_dm(world):
    from app.ai.base import TaskDraft
    company = world.s.get(type(world.company), world.company.id)
    company.policy = {**company.policy, "confirmation": {**company.policy["confirmation"], "assignment": "auto"}}
    world.s.commit()
    world.enroll_all()
    world.script("make blades", intent="task_assignment", tasks=[TaskDraft(
        title="blades", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "make blades")
    world.tap_button("Ramesh", "Accept")
    world.tap_button("Ramesh", "Accept")  # a second tap tells nobody again
    notice = msg.TASK_ACCEPTED.format(assignee="Ramesh", title="blades")
    assert world.messages_to("Vikram").count(notice) == 1
    assert world.messages_to("Anil Kapoor").count(notice) == 1
    assert notice not in world.messages_to("Ramesh")
