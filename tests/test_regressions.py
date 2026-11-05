"""One test per defect in docs/QA_TEST_PLAN.pdf (F01 to F21)."""
import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from app import enrollment, outbox
from app.ai.base import ClarifyResult, ImageReading, TaskDraft, VideoReading
from app.main import app
from app.models import Company, PendingAction
from app.policy import Policy
from tests.world import FakeTelegram, TOOLROOM

SAFETY_WORD = "dhuan"


def client():
    return TestClient(app, raise_server_exceptions=False)


def add_keyword(world):
    company = world.s.get(Company, world.company.id)
    company.policy = {**company.policy, "safety": {**company.policy["safety"], "keywords": [SAFETY_WORD]}}
    world.s.commit()


def assign(world, title, assignee, sender="Vikram", chat=TOOLROOM, quantity=None):
    text = f"make {title}"
    world.script(text, intent="task_assignment", tasks=[TaskDraft(
        title=title, assignee_name=assignee, deadline_iso=world.tomorrow(), quantity=quantity)])
    world.group(sender, chat, text)


def close(world, task, title):
    world.script(f"done {title}", intent="progress", progress="done")
    world.group("Ramesh", TOOLROOM, f"done {title}")
    world.tap("Vikram", f"t:{task.id}:close")
    assert world.task(title).status == "closed"


def test_f01_network_error_does_not_resend_earlier_messages(world):
    world.enroll("Vikram", "Ramesh")

    class Flaky(FakeTelegram):
        def send_message(self, chat_id, text, buttons=None):
            if text == "two":
                raise httpx.ReadTimeout("timed out")
            super().send_message(chat_id, text, buttons)

    telegram = Flaky()
    outbox.queue(world.s, world.company.id, world.person("Vikram"), "one", "k1")
    outbox.queue(world.s, world.company.id, world.person("Ramesh"), "two", "k2")
    world.s.commit()
    outbox.drain(world.s, telegram)
    outbox.drain(world.s, telegram)
    assert [text for _, text, _ in telegram.sent] == ["one"]


def test_f02_owner_flag_leaves_a_closed_task_closed(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    close(world, task, "job")
    world.tap("Anil Kapoor", f"t:{task.id}:flag")
    assert world.task("job").status == "closed"


def test_f03_late_reassignment_tap_leaves_a_closed_task_closed(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    world.script("job Suresh ko do", intent="correction", correction_kind="terms", new_assignee_name="Suresh")
    world.group("Vikram", TOOLROOM, "job Suresh ko do")
    close(world, task, "job")
    world.tap_button("Vikram", "Confirm")
    assert world.task("job").status == "closed"
    assert world.task("job").assignee_id == world.person("Ramesh").id


def test_f04_briefing_cannot_assign_outside_supervised_team(world):
    world.enroll_all()
    world.script("aaj ke kaam", intent="briefing", tasks=[
        TaskDraft(title="molding job", assignee_name="Mohan"),
        TaskDraft(title="toolroom job", assignee_name="Ramesh"),
    ])
    world.group("Vikram", TOOLROOM, "aaj ke kaam")
    world.tap_button("Vikram")
    assert [t.title for t in world.tasks()] == ["toolroom job"]
    assert any("molding job" in m for m in world.messages_to("Deepak"))


def test_f05_model_category_in_another_case_still_alerts(world):
    world.enroll_all()
    world.script("ungli kat gayi", intent="chatter", safety_category="Injury")
    world.group("Ramesh", TOOLROOM, "ungli kat gayi")
    assert any("SAFETY" in m for m in world.messages_to("Vikram"))


@pytest.mark.parametrize("sender", ["Ramesh", "Vikram"])
def test_f06_hazard_in_a_document_caption_alerts(world, sender):
    world.enroll_all()
    world.script("store mein aag", intent="chatter", safety_category="fire or smoke")
    world.media(sender, TOOLROOM, "document", b"doc", caption="store mein aag")
    assert any("SAFETY" in m for m in world.messages_to("Anil Kapoor"))


def test_f07_restricted_category_in_another_case_is_refused(world):
    world.enroll_all()
    world.add_knowledge("Finance summary is confidential")
    world.script("profit?", intent="question", question_type="company", question_category="Finance")
    world.dm("Ramesh", "profit?")
    assert not any("confidential" in m for m in world.messages_to("Ramesh"))


@pytest.mark.parametrize("bad", [
    {"confirmation": {"assignment": "One_Tap"}},
    {"authority": {"supervisor_scope": "everyone"}},
    {"authority": {"verifiers": ["boss"]}},
    {"safety": {"recipients": ["manager"]}},
    {"daily": {"rollup_hour": 24}},
    {"restricted_question_categories": {"finance": "admin"}},
])
def test_f08_policy_typos_are_rejected(bad):
    with pytest.raises(ValidationError):
        Policy.model_validate(bad)


def test_f09_retry_does_not_repeat_the_photo_description(world):
    world.enroll_all()
    world.ai.images[b"img"] = ImageReading(description="board photo")
    real_classify = world.ai.classify

    def classify(data, tier=1):  # the caption's safety check passes, the full read fails
        if "board photo" in data.text:
            raise RuntimeError("model down")
        return real_classify(data, tier)

    world.ai.classify = classify
    update = world.media("Vikram", TOOLROOM, "photo", b"img", caption="aaj ka board")
    for _ in range(4):
        world.advance(10)
        world.pump()
    assert world.event_for(update).state == "failed"
    assert world.event_for(update).text == "aaj ka board board photo"


def test_f10_keyword_alert_claims_no_specific_category(world):
    world.enroll_all()
    add_keyword(world)
    world.group("Ramesh", TOOLROOM, "dhuan nikal raha")
    alert = [m for m in world.messages_to("Vikram") if SAFETY_WORD in m][0]
    assert "injury" not in alert and "SAFETY" in alert


def test_f11_quantity_change_updates_the_title(world):
    world.enroll_all()
    assign(world, "500 blades", "Ramesh", quantity="500")
    world.tap_button("Vikram")
    world.script("300 kar do", intent="correction", correction_kind="terms", new_quantity="300")
    world.group("Vikram", TOOLROOM, "300 kar do")
    world.tap_button("Vikram")
    assert world.tasks()[0].title == "300 blades"


def test_f12_repeat_owner_accept_is_one_history_row(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    world.tap("Anil Kapoor", f"t:{task.id}:ack")
    world.tap("Anil Kapoor", f"t:{task.id}:ack")
    assert world.history(world.task("job")).count("owner_acknowledged") == 1


@pytest.mark.parametrize("kwargs", [
    {"json": {"message": {}}},
    {"json": {"update_id": 1, "message": {}}},
    {"content": "not json"},
])
def test_f13_webhook_refuses_bad_bodies(world, kwargs):
    response = client().post("/webhook/telegram", headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret"}, **kwargs)
    assert response.status_code == 400


def test_f14_mapping_an_unknown_team_is_a_client_error(world):
    world.enroll("Vikram")
    world.group("Vikram", -9999, "hello")
    response = client().post(f"/admin/{world.company.id}/groups", auth=("a", "test-key"),
                             json={"chat_id": -9999, "team_names": ["Nope"]})
    assert response.status_code == 422


def test_f15_supervisor_cannot_assign_another_teams_worker(world):
    world.enroll_all()
    assign(world, "jig", "Mohan")
    assert not world.tasks()
    assert any("make jig" in m for m in world.messages_to("Deepak"))


def test_f15_shared_worker_stays_in_the_groups_team(world):
    world.enroll_all()
    assign(world, "jig", "Suresh")
    world.tap_button("Vikram")
    assert world.tasks()[0].title == "jig"


def test_f15_owner_may_still_assign_across_teams(world):
    world.enroll_all()
    assign(world, "jig", "Mohan", sender="Anil Kapoor")
    world.tap_button("Anil Kapoor")
    assert world.tasks()[0].assignee_id == world.person("Mohan").id


def test_f16_pending_sender_hazard_alerts_but_does_nothing_else(world):
    world.enroll("Vikram", "Anil Kapoor")
    add_keyword(world)
    link = enrollment.create_link(world.s, world.person("Ramesh"))
    world.s.commit()
    world.dm("Ramesh", f"/start {link.split('start=')[1]}")
    world.group("Ramesh", TOOLROOM, "dhuan nikal raha")
    assert any("Ramesh" in m and SAFETY_WORD in m for m in world.messages_to("Vikram"))


def test_f16_unenrolled_sender_hazard_alerts_through_the_model(world):
    world.enroll("Vikram", "Anil Kapoor")
    world.script("aag lag gayi", intent="task_assignment", safety_category="fire or smoke", tasks=[
        TaskDraft(title="never", assignee_name="Vikram", deadline_iso=world.tomorrow())])
    world.group("Stranger", TOOLROOM, "aag lag gayi")
    assert any("SAFETY" in m for m in world.messages_to("Anil Kapoor"))
    assert not world.tasks()
    assert not world.s.scalars(select(PendingAction)).all()


def test_f17_note_keeps_a_task_blocked_and_restart_resumes_the_chain(world):
    world.enroll_all()
    world.make_task("job", "Ramesh")
    world.script("atak gaya", intent="progress", progress="stuck")
    world.group("Ramesh", TOOLROOM, "atak gaya")
    world.script("part aa gaya", intent="progress", progress="note")
    world.group("Ramesh", TOOLROOM, "part aa gaya")
    assert world.task("job").status == "blocked"
    world.script("shuru kar diya", intent="progress", progress="started")
    world.group("Ramesh", TOOLROOM, "shuru kar diya")
    task = world.task("job")
    assert task.status == "in_progress" and task.escalated_at is None


def test_f18_unanswered_question_expires_and_says_so(world):
    world.enroll_all()
    world.script("koi kar de", intent="task_assignment", tasks=[TaskDraft(title="z", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "koi kar de")
    world.advance(60 * 25)
    world.tick()
    world.s.expire_all()
    assert world.s.scalars(select(PendingAction)).one().state == "expired"
    assert "dobara" in world.messages_to("Vikram")[-1]


def test_f19_video_gets_a_reply_and_its_caption_is_checked(world):
    world.enroll_all()
    add_keyword(world)
    world.media("Ramesh", world.person("Ramesh").chat_id, "video", b"blurry", caption="dhuan hai")
    assert "samajh nahi aaya" in world.messages_to("Ramesh")[-1]
    assert any(SAFETY_WORD in m for m in world.messages_to("Anil Kapoor"))


def test_video_speech_assigns_like_a_voice_note(world):
    world.enroll_all()
    world.ai.videos[b"clip"] = VideoReading(transcript="Ramesh, kal tak 500 blades",
                                            description="A man points at a press")
    text = "Ramesh, kal tak 500 blades A man points at a press"
    world.script(text, intent="task_assignment", tasks=[
        TaskDraft(title="500 blades", assignee_name="Ramesh", deadline_iso=world.tomorrow(), quantity="500")])
    update = world.media("Vikram", TOOLROOM, "video", b"clip")
    assert world.event_for(update).file_ref
    world.tap_button("Vikram")
    assert world.task("500 blades").assignee_id == world.person("Ramesh").id


def test_video_hazard_in_speech_alerts(world):
    world.enroll_all()
    add_keyword(world)
    world.ai.videos[b"smoke"] = VideoReading(transcript="machine se dhuan nikal raha hai")
    world.media("Ramesh", TOOLROOM, "video", b"smoke")
    assert any(SAFETY_WORD in m for m in world.messages_to("Vikram"))


def test_large_video_is_refused_before_download(world):
    world.enroll_all()
    update = world.media("Ramesh", world.person("Ramesh").chat_id, "video", b"big", file_size=15 * 1024 * 1024)
    assert "badi" in world.messages_to("Ramesh")[-1]
    assert world.event_for(update).file_ref is None


def test_f20_clock_cannot_run_backwards(world):
    response = client().post("/admin/clock/advance?minutes=-60", auth=("a", "test-key"))
    assert response.status_code == 409


def test_f21_tap_for_someone_no_longer_active_creates_no_task(world):
    world.enroll_all()
    assign(world, "x", "Ramesh")
    world.person("Ramesh").status = "left"
    world.s.commit()
    world.tap_button("Vikram")
    assert not world.tasks()


def test_open_clarification_is_dropped_after_demotion(world):
    """A supervisor's half-made task must not keep asking questions once they are a worker."""
    world.enroll_all()
    world.script("assign", intent="task_assignment", tasks=[TaskDraft(title="blades", assignee_name="Ramesh")])
    world.group("Vikram", TOOLROOM, "assign")
    asked = len(world.messages_to("Vikram"))
    assert asked

    TestClient(app).patch(f"/admin/{world.company.id}/people/{world.person('Vikram').id}",
                          auth=("admin", "test-key"), json={"roles": {"Toolroom": "worker"}})
    world.s.expire_all()
    world.ai.clarifications["kal tak"] = ClarifyResult(tasks=[TaskDraft(title="blades", assignee_name="Ramesh")])
    world.group("Vikram", TOOLROOM, "kal tak")

    assert len(world.messages_to("Vikram")) == asked
    assert not world.s.scalars(select(PendingAction).where(PendingAction.state == "clarifying")).all()
