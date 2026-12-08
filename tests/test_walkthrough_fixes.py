"""Defects seen while recording the walkthrough video (Nov 2026)."""
from app import messages as msg
from app.ai.base import Answer
from app.ai.fake import AIResult
from tests.world import TOOLROOM


def test_partial_count_is_progress_not_done(world):
    world.enroll_all()
    world.make_task("500 blades grinding", "Ramesh")
    world.tg.sent.clear()
    world.script("500 me se 200 blades ho gayi", intent="progress", progress="done")
    world.group("Ramesh", TOOLROOM, "500 me se 200 blades ho gayi")
    assert world.task("500 blades grinding").status == "in_progress"
    assert not any("Confirm karein" in m for m in world.messages_to("Vikram"))
    assert world.messages_to("Ramesh")[-1].startswith(
        msg.WORKER_ACK_PARTIAL.format(done=200, total=500))


def test_unit_count_below_quantity_is_partial_but_full_count_is_done(world):
    world.enroll_all()
    world.make_task("500 blades grinding", "Ramesh")
    world.script("200 blades ho gaye", intent="progress", progress="done")
    world.dm("Ramesh", "200 blades ho gaye")
    assert world.task("500 blades grinding").status == "in_progress"
    world.script("500 blades ho gaye", intent="progress", progress="done")
    world.dm("Ramesh", "500 blades ho gaye")
    assert world.task("500 blades grinding").status == "done_pending"


def test_a_machine_number_is_not_a_count(world):
    world.enroll_all()
    world.make_task("500 blades grinding", "Ramesh")
    world.script("machine 2 wala kaam ho gaya", intent="progress", progress="done")
    world.dm("Ramesh", "machine 2 wala kaam ho gaya")
    assert world.task("500 blades grinding").status == "done_pending"


def test_done_said_again_finds_the_same_task_not_the_other(world):
    world.enroll_all()
    world.make_task("blades", "Ramesh")
    world.make_task("drill bits", "Ramesh")
    world.ai.picks["blades ho gaye"] = "blades"
    world.script("blades ho gaye", intent="progress", progress="done")
    world.dm("Ramesh", "blades ho gaye")
    assert world.task("blades").status == "done_pending"
    world.tg.sent.clear()
    world.dm("Ramesh", "blades ho gaye")  # said again
    assert world.task("drill bits").status == "confirmed"
    assert world.messages_to("Vikram") == []  # not asked to confirm twice
    assert "pehle hi 'ho gaya'" in world.messages_to("Ramesh")[-1]


def test_worker_is_told_their_update_arrived(world):
    world.enroll_all()
    world.make_task("blades", "Ramesh")
    world.tg.sent.clear()
    world.script("shuru kar diya", intent="progress", progress="started")
    world.group("Ramesh", TOOLROOM, "shuru kar diya")
    ack = world.messages_to("Ramesh")
    assert len(ack) == 1 and ack[0].startswith(msg.WORKER_ACK) and "Vikram" in ack[0]


def test_hazard_is_not_also_filed_as_a_task_note(world):
    world.enroll_all()
    world.make_task("blades", "Ramesh")
    world.tg.sent.clear()
    world.script("aag lagi hai machine pe", intent="progress", progress="note")
    world.group("Ramesh", TOOLROOM, "aag lagi hai machine pe")
    to_vikram = world.messages_to("Vikram")
    assert any("SAFETY ALERT" in m for m in to_vikram)
    assert not any("ka update" in m for m in to_vikram)
    assert world.task("blades").status == "confirmed"


def test_hazard_that_stops_work_still_escalates(world):
    world.enroll_all()
    world.make_task("blades", "Ramesh")
    world.script("aag lagi hai, kaam ruk gaya", intent="progress", progress="stuck")
    world.group("Ramesh", TOOLROOM, "aag lagi hai, kaam ruk gaya")
    assert world.task("blades").status == "blocked"


def test_only_finished_work_says_nothing_is_pending(world, monkeypatch):
    world.enroll_all()
    world.make_task("blades", "Ramesh")
    task = world.task("blades")
    task.status, task.closed_at = "closed", world.now()
    world.s.commit()
    monkeypatch.setattr(world.ai, "answer", lambda *a, **k: AIResult(
        Answer(answer="Poori jaankari available nahi hai.", used_ids=[], sufficient=True), "fake"))
    world.tg.sent.clear()
    world.script("sab teams ka status?", intent="question", question_type="task", task_scope="team")
    world.dm("Anil Kapoor", "sab teams ka status?")
    assert world.messages_to("Anil Kapoor")[-1] == msg.NO_OPEN_TASKS
