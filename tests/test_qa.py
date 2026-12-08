"""QA suite for docs/QA_TEST_PLAN.pdf. Test names carry the plan's IDs; RULING marks
expected results that assume the safer answer to a rule the brief leaves open."""
import concurrent.futures
import itertools
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, func, select, text

from app import access, clock, enrollment, harness, ingest, knowledge, messages as msg, outbox, scheduler
from app.ai.base import ClarifyResult, DocumentReading, ImageReading, TaskDraft
from app.config import get_settings
from app.db import Base, SessionLocal
from app.main import app
from app.models import (
    Company, Decision, DecisionLog, Discrepancy, Document, Event, Group, InfoItem, KnowledgeItem,
    Outbox, PendingAction, Person, RetrievalLog, ReviewItem, Task, TaskHistory,
)
from app.policy import Policy
from app.telegram import TelegramClient, TelegramError
from tests.test_demo import _doc
from tests.world import MOLDING, TOOLROOM, World

AUTH = ("admin", "test-key")


class StrictTelegram:
    """Telegram's real limits, which the plain fake does not enforce."""

    def __init__(self, world):
        self.inner = world.tg.send_message
        world.tg.send_message = self.send

    def send(self, chat_id, text, buttons=None):
        if len(text) > 4096:
            raise TelegramError(400, "message is too long")
        for row in buttons or []:
            for button in row:
                if len(button["data"].encode()) > 64:
                    raise TelegramError(400, "BUTTON_DATA_INVALID")
        self.inner(chat_id, text, buttons)


def policy(world, **changes):
    company = world.s.get(Company, world.company.id)
    data = dict(company.policy)
    for key, value in changes.items():
        data[key] = {**data[key], **value} if isinstance(value, dict) else value
    company.policy = data
    world.s.commit()


def task_row(world, title, assignee="Ramesh", status="confirmed", **fields):
    now = world.now()
    person = world.person(assignee)
    team = person.memberships[0].team_id
    row = Task(company_id=world.company.id, title=title, assignee_id=person.id,
               assigner_id=world.person("Vikram").id, team_id=team, status=status,
               source_event_ids=[], access=access.label([team], "supervisor"),
               created_at=now, last_progress_at=now, **fields)
    world.s.add(row)
    world.s.commit()
    return row


def close(world, task):
    world.script("ho gaya", intent="progress", progress="done")
    name = world.s.get(Person, task.assignee_id).name
    world.dm(name, "ho gaya")
    world.tap_button("Vikram", "Confirm done")


def safety_alerts(world, name):
    return [m for m in world.messages_to(name) if "SAFETY" in m]


# ---- section 1: defects as written in the plan ----

def test_F01_DEL003_network_error_does_not_resend(world):
    world.enroll("Ramesh", "Suresh")
    ramesh, suresh = world.person("Ramesh"), world.person("Suresh")
    outbox.queue(world.s, world.company.id, ramesh, "one", "k1")
    outbox.queue(world.s, world.company.id, suresh, "two", "k2")
    world.s.commit()
    send, calls = world.tg.send_message, []

    def flaky(chat_id, text, buttons=None):
        calls.append(text)
        if text == "two" and calls.count("two") == 1:
            raise httpx.ReadTimeout("timed out")
        send(chat_id, text, buttons)

    world.tg.send_message = flaky
    try:
        outbox.drain(world.s, world.tg)
    except httpx.HTTPError:
        world.s.rollback()
    outbox.drain(world.s, world.tg)
    assert calls.count("one") == 1


def test_F02_BTN006_flag_cannot_reopen_closed_task(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    close(world, task)
    world.tap("Anil Kapoor", f"t:{task.id}:flag")
    assert world.task("job").status == "closed"


def test_F03_COR006_late_tap_cannot_reopen_closed_task(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    world.script("job Suresh ko do", intent="correction", correction_kind="terms", new_assignee_name="Suresh")
    world.group("Vikram", TOOLROOM, "job Suresh ko do")
    button = world.tg.sent[-1][2][0][0]["data"]
    close(world, task)
    world.tap("Vikram", button)
    assert world.task("job").status == "closed"


def test_F04_ASG017_list_respects_team_scope(world):
    world.enroll_all()
    world.script("briefing", intent="briefing", tasks=[TaskDraft(title="molding job", assignee_name="Mohan")])
    world.group("Vikram", TOOLROOM, "briefing")
    if world.tg.sent and world.tg.sent[-1][2]:
        world.tap_button("Vikram")
    assert world.tasks() == []


def test_F05_SAF006_category_case_still_alerts(world):
    world.enroll_all()
    world.script("haath kat gaya", intent="chatter", safety_category="Injury")
    world.group("Mohan", MOLDING, "haath kat gaya")
    assert safety_alerts(world, "Deepak")


def test_F06_SAF007_document_caption_is_checked(world):
    world.enroll_all()
    world.ai.documents[b"d"] = _doc()
    world.script("panel mein aag lagi", intent="chatter", safety_category="fire or smoke")
    world.media("Vikram", TOOLROOM, "document", b"d", caption="panel mein aag lagi")
    assert safety_alerts(world, "Anil Kapoor")


def test_F07_ACC006_category_case_still_refused(world):
    world.enroll_all()
    world.script("profit?", intent="question", question_type="company", question_category="Finance")
    world.dm("Ramesh", "profit?")
    assert world.messages_to("Ramesh")[-1] == msg.DENIED


def test_F08_CFG001_mode_typo_rejected():
    with pytest.raises(ValidationError):
        Policy.model_validate({"confirmation": {"assignment": "One_Tap"}})


def test_F09_DEL010_retry_does_not_duplicate_description(world):
    world.enroll_all()
    world.ai.images[b"p"] = ImageReading(description="board photo")
    world.ai.fail_classify = RuntimeError("down")
    update = world.media("Vikram", TOOLROOM, "photo", b"p")
    for _ in range(3):
        world.advance(10)
        world.pump()
    assert world.event_for(update).text.count("board photo") == 1


def test_F10_SAF009_keyword_alert_names_the_right_category(world):
    world.enroll_all()
    policy(world, safety={"keywords": ["dhuan"]})
    world.group("Mohan", MOLDING, "dhuan aa raha hai")
    assert "injury" not in safety_alerts(world, "Deepak")[0]


def test_F11_COR003_quantity_change_updates_title(world):
    world.enroll_all()
    world.script("assign", intent="task_assignment", tasks=[TaskDraft(
        title="500 blades", quantity="500", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "assign")
    world.tap_button("Vikram")
    world.script("300 kar do", intent="correction", correction_kind="terms", new_quantity="300")
    world.ai.picks["300 kar do"] = "blades"
    world.group("Vikram", TOOLROOM, "300 kar do")
    world.tap_button("Vikram")
    assert "300" in world.tasks()[0].title and "500" not in world.tasks()[0].title


def test_F12_BTN002_repeat_owner_accept_one_row(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    world.tap("Anil Kapoor", f"t:{task.id}:ack")
    world.tap("Anil Kapoor", f"t:{task.id}:ack")
    assert world.history(task).count("owner_acknowledged") == 1


def test_F13_ING007_update_without_id_is_4xx(world):
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post("/webhook/telegram", json={"message": {}},
                           headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret"})
    assert 400 <= response.status_code < 500


def test_F14_ADM006_unknown_team_is_4xx(world):
    world.group("Ramesh", -9999, "hi")
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post(f"/admin/{world.company.id}/groups", auth=AUTH,
                           json={"chat_id": -9999, "team_names": ["Nope"]})
    assert 400 <= response.status_code < 500


def test_F15_ASG016_RULING_other_teams_worker_from_own_group(world):
    world.enroll_all()
    world.script("Mohan karo", intent="task_assignment", tasks=[TaskDraft(
        title="x", assignee_name="Mohan", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "Mohan karo")
    assert not world.s.scalars(select(PendingAction).where(PendingAction.state == "awaiting_tap")).all()


def test_F16_SAF008_RULING_pending_sender_hazard_alerts(world):
    world.enroll("Anil Kapoor", "Deepak")
    policy(world, safety={"keywords": ["aag"]})
    person = world.person("Mohan")
    link = enrollment.create_link(world.s, person)
    world.s.commit()
    world.dm("Mohan", f"/start {link.split('start=')[1]}")
    world.group("Mohan", MOLDING, "aag lagi hai")
    assert safety_alerts(world, "Deepak")


def test_F17_TSK009_RULING_note_keeps_task_blocked(world):
    world.enroll_all()
    world.make_task("job", "Ramesh")
    world.script("atak gaya", intent="progress", progress="stuck")
    world.script("part aa gaya", intent="progress", progress="note")
    world.dm("Ramesh", "atak gaya")
    world.dm("Ramesh", "part aa gaya")
    assert world.task("job").status == "blocked"


def test_F18_ASG006_RULING_clarification_expires(world):
    world.enroll_all()
    world.script("kisi ko bolo", intent="task_assignment", tasks=[TaskDraft(title="y")])
    world.group("Vikram", TOOLROOM, "kisi ko bolo")
    world.advance(30 * 24 * 60)
    world.tick()
    world.ai.clarifications["suresh"] = ClarifyResult(tasks=[TaskDraft(title="y", assignee_name="Suresh")])
    world.tg.sent.clear()
    world.dm("Vikram", "Suresh")
    assert not world.tg.sent


def test_F19_MED009_RULING_video_gets_a_reply(world):
    world.enroll_all()
    world.tg.files["v"] = b"note"
    update = world._update({"message": world._message(
        "Ramesh", world.person("Ramesh").chat_id, "private", video_note={"file_id": "v"})})
    world.deliver(update)
    assert world.messages_to("Ramesh")


def test_F20_SCH015_RULING_clock_cannot_rewind(world):
    response = TestClient(app).post("/admin/clock/advance?minutes=-60", auth=AUTH)
    assert response.status_code >= 400


def test_F21_ASG018_inactive_assignee_blocks_tap(world):
    world.enroll_all()
    world.script("assign", intent="task_assignment", tasks=[TaskDraft(
        title="z", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "assign")
    world.person("Ramesh").status = "invited"
    world.s.commit()
    world.tap_button("Vikram")
    assert world.tasks() == []


# ---- ingest, enrollment, consent ----

def test_ING003_no_secret_configured_fails_closed(world, monkeypatch):
    monkeypatch.setattr(get_settings(), "telegram_webhook_secret", "")
    client = TestClient(app)
    update = {"update_id": 5, "message": {"chat": {"id": 1, "type": "private"}, "text": "x"}}
    assert client.post("/webhook/telegram", json=update).status_code == 401
    assert client.post("/webhook/telegram", json=update,
                       headers={"X-Telegram-Bot-Api-Secret-Token": ""}).status_code == 401


def test_ING005_concurrent_duplicate_delivery(world):
    update = {"update_id": 321, "message": {"message_id": 1, "from": {"id": 1},
                                            "chat": {"id": 1, "type": "private"}, "text": "x"}}

    def save(_):
        with SessionLocal() as session:
            return ingest.save_update(session, update)

    with concurrent.futures.ThreadPoolExecutor(10) as pool:
        list(pool.map(save, range(10)))
    assert world.s.scalar(select(func.count()).select_from(Event).where(Event.update_id == "321")) == 1


def test_QA01_save_update_reports_new_or_duplicate(world):
    update = {"update_id": 322, "message": {"message_id": 1, "from": {"id": 1},
                                            "chat": {"id": 1, "type": "private"}, "text": "x"}}
    assert ingest.save_update(world.s, update) is True
    assert ingest.save_update(world.s, update) is False


def test_ING006_malformed_json_is_4xx(world):
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post("/webhook/telegram", content="{not json",
                           headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret"})
    assert 400 <= response.status_code < 500


def test_ING008_every_kind_parses():
    base = {"message_id": 1, "from": {"id": 1}, "chat": {"id": 1, "type": "private"}}
    assert ingest.parse({"message": {**base, "text": "x"}})["kind"] == "text"
    assert ingest.parse({"message": {**base, "voice": {"file_id": "a"}}})["kind"] == "voice"
    assert ingest.parse({"message": {**base, "audio": {"file_id": "a"}}})["kind"] == "voice"
    assert ingest.parse({"message": {**base, "photo": [{"file_id": "s"}, {"file_id": "l"}]}})["file_id"] == "l"
    assert ingest.parse({"message": {**base, "document": {"file_id": "a"}, "caption": "c"}})["text"] == "c"
    assert ingest.parse({"edited_message": {**base, "text": "x"}})["kind"] == "edit"
    assert ingest.parse({"callback_query": {"from": {"id": 1}, "data": "d"}})["kind"] == "callback"
    assert ingest.parse({"message": {**base, "text": "x", "forward_date": 1}})["is_forward"]
    assert ingest.parse({"message": {**base, "text": "x", "forward_origin": {}}})["is_forward"]


def test_ING012_channel_style_message_without_from(world):
    update = world._update({"message": {"message_id": 1, "chat": {"id": TOOLROOM, "type": "supergroup"},
                                        "sender_chat": {"id": 7}, "text": "hi"}})
    world.deliver(update)
    assert world.event_for(update).person_id is None and world.event_for(update).state == "done"


def test_group_upgrade_to_supergroup_keeps_mapping(world):
    """Telegram gives a group a new chat id when it becomes a supergroup."""
    world.enroll_all()
    world.script("Ramesh karo", intent="task_assignment", tasks=[TaskDraft(
        title="after upgrade", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.deliver(world._update({"message": world._message(
        "Vikram", TOOLROOM, "group", migrate_to_chat_id=-1007)}))
    world.group("Vikram", -1007, "Ramesh karo")
    assert world.s.scalars(select(PendingAction)).all()


def test_ENR003_expired_link(world):
    link = enrollment.create_link(world.s, world.person("Suresh"))
    world.s.commit()
    world.advance(73 * 60)
    world.dm("Suresh", f"/start {link.split('start=')[1]}")
    assert world.person("Suresh").status == "invited" and world.tg.sent[-1][1] == msg.LINK_INVALID


def test_ENR004_bad_token_and_no_token(world):
    world.dm("Suresh", "/start nonsense")
    world.dm("Suresh", "/start")
    assert [t for _, t, _ in world.tg.sent] == [msg.LINK_INVALID, msg.LINK_INVALID]


def test_ENR006_account_tied_to_another_person(world):
    world.enroll("Suresh")
    link = enrollment.create_link(world.s, world.person("Ramesh"))
    world.s.commit()
    world.dm("Suresh", f"/start {link.split('start=')[1]}")
    assert world.person("Ramesh").telegram_user_id is None


def test_ENR007_simultaneous_redemption(world):
    link = enrollment.create_link(world.s, world.person("Suresh"))
    world.s.commit()
    token = link.split("start=")[1]

    def redeem(user):
        with SessionLocal() as session:
            person = enrollment.redeem(session, token, str(user), str(user))  # ids are text
            session.commit()
            return person is not None

    with concurrent.futures.ThreadPoolExecutor(5) as pool:
        assert sum(pool.map(redeem, range(9000, 9005))) == 1


def test_ENR008_pending_person_gets_no_processing(world):
    link = enrollment.create_link(world.s, world.person("Suresh"))
    world.s.commit()
    world.dm("Suresh", f"/start {link.split('start=')[1]}")
    world.ai.context_seen.clear()
    world.dm("Suresh", "hello")
    assert world.ai.context_seen == [] and world.tg.sent[-1][1] == msg.PENDING_APPROVAL


def test_ENR009_approve_before_link_is_409(world):
    response = TestClient(app).post(
        f"/admin/{world.company.id}/people/{world.person('Suresh').id}/approve", auth=AUTH)
    assert response.status_code == 409


def test_ENR010_token_not_stored_in_plaintext(world):
    link = enrollment.create_link(world.s, world.person("Suresh"))
    world.s.commit()
    token = link.split("start=")[1]
    update = world.dm("Suresh", f"/start {token}")
    event = world.event_for(update)
    assert token not in (event.text or "") and token not in str(event.raw)


def test_CON002_unmapped_group_has_no_content(world):
    update = world.group("Ramesh", -777, "secret")
    event = world.event_for(update)
    assert event.text is None and event.raw == {"redacted": True}


def test_CON003_CON004_edit_and_media_without_consent(world):
    world.enroll_all()
    company = world.s.get(Company, world.company.id)
    company.consent_at = None
    world.s.commit()
    update = world.media("Ramesh", TOOLROOM, "voice", b"a")
    edit = world._update({"edited_message": world._message("Ramesh", TOOLROOM, "supergroup", text="secret")})
    world.deliver(edit)
    assert world.event_for(update).file_id is None
    assert world.event_for(edit).text is None


def test_CON005_consent_then_processing(world):
    world.enroll_all()
    company = world.s.get(Company, world.company.id)
    company.consent_at = None
    world.s.commit()
    before = world.group("Ramesh", TOOLROOM, "old")
    company.consent_at = world.now()
    world.s.commit()
    after = world.group("Ramesh", TOOLROOM, "new")
    assert world.event_for(before).text is None and world.event_for(after).text == "new"


# ---- routing ----

def test_RTE002_noise_needs_no_model(world):
    world.enroll_all()
    world.ai.context_seen.clear()
    world.group("Ramesh", TOOLROOM, "theek hai")
    world.group("Ramesh", TOOLROOM, "👍")
    assert world.ai.context_seen == []


def test_RTE006_assignment_with_empty_task_list_not_lost(world):
    world.enroll_all()
    world.script("kuch karo", intent="task_assignment", tasks=[])
    world.tg.sent.clear()
    world.group("Vikram", TOOLROOM, "kuch karo")
    assert world.tg.sent or world.s.scalars(select(ReviewItem)).all()


def test_RTE007_group_question_stays_silent(world):
    world.enroll_all()
    world.script("size?", intent="question", question_type="company")
    world.group("Ramesh", TOOLROOM, "size?")
    assert world.tg.sent == []


def test_RTE011_edit_of_unseen_message(world):
    world.enroll_all()
    update = world._update({"edited_message": world._message("Ramesh", TOOLROOM, "supergroup", text="x")})
    world.deliver(update)
    assert world.event_for(update).edit_of is None and world.event_for(update).state == "done"


def test_RTE012_review_for_each_role(world):
    world.enroll_all()
    world.dm("Ramesh", "/review")
    assert world.messages_to("Ramesh")[-1] == msg.REVIEW_EMPTY
    world.dm("Vikram", "/review")
    assert world.messages_to("Vikram")[-1] == msg.REVIEW_EMPTY


# ---- safety ----

def test_SAF004_model_outage_without_keywords_still_reaches_a_human(world):
    """RULING: the demo config has no keywords, so an outage may hide a hazard."""
    world.enroll_all()
    world.ai.fail_classify = RuntimeError("down")
    world.group("Mohan", MOLDING, "panel mein aag lagi")
    assert safety_alerts(world, "Deepak") and safety_alerts(world, "Anil Kapoor")


@pytest.mark.parametrize("kind", ["voice", "edit", "photo_caption"])
def test_SAF010_hazard_in_each_input(world, kind):
    world.enroll_all()
    text_ = "aag lagi hai"
    world.script(text_, intent="chatter", safety_category="fire or smoke")
    policy(world, safety={"keywords": ["aag"]} if kind == "edit" else {})
    if kind == "voice":
        world.ai.transcripts[b"h"] = text_
        world.media("Mohan", MOLDING, "voice", b"h")
    elif kind == "edit":
        world.deliver(world._update({"edited_message": world._message("Mohan", MOLDING, "supergroup", text=text_)}))
    else:
        world.ai.images[b"i"] = ImageReading(description="")
        world.media("Mohan", MOLDING, "photo", b"i", caption=text_)
    assert safety_alerts(world, "Deepak")


def test_SAF011_forwarded_hazard_alerts_without_task(world):
    world.enroll_all()
    world.script("aag lagi", intent="task_assignment", safety_category="fire or smoke", tasks=[TaskDraft(
        title="x", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.group("Mohan", MOLDING, "aag lagi", forward_origin={"type": "user"})
    assert safety_alerts(world, "Deepak") and world.tasks() == []


def test_SAF012_failed_transcription_is_visible(world):
    world.enroll_all()
    world.media("Mohan", MOLDING, "voice", b"unknown")
    assert world.messages_to("Mohan")[-1] == msg.MEDIA_UNREADABLE


def test_SAF013_keyword_and_model_alert_once(world):
    world.enroll_all()
    policy(world, safety={"keywords": ["aag"]})
    world.script("aag lagi", intent="chatter", safety_category="fire or smoke")
    world.group("Mohan", MOLDING, "aag lagi")
    assert len(safety_alerts(world, "Deepak")) == 1


def test_SAF016_no_team_or_no_supervisor_still_reaches_owner(world):
    world.enroll("Anil Kapoor", "Geeta")  # QC has no supervisor
    world.script("aag lagi", intent="chatter", safety_category="fire or smoke")
    world.group("Geeta", -1003, "aag lagi")
    assert safety_alerts(world, "Anil Kapoor")


def test_SAF017_no_recipients_visible_to_admin(world):
    world.enroll("Geeta")  # no owner enrolled, no QC supervisor
    world.script("aag lagi", intent="chatter", safety_category="fire or smoke")
    world.group("Geeta", -1003, "aag lagi")
    assert world.s.scalars(select(ReviewItem)).all()


def test_SAF018_unreachable_recipient_does_not_block_others(world):
    world.enroll_all()
    world.tg.direct_only_failures[world.person("Deepak").chat_id] = TelegramError(403, "blocked")
    world.script("aag lagi", intent="chatter", safety_category="fire or smoke")
    world.group("Mohan", MOLDING, "aag lagi")
    assert safety_alerts(world, "Anil Kapoor")
    assert world.s.scalars(select(ReviewItem).where(ReviewItem.kind == "failed_delivery")).all()


def test_SAF019_alert_jumps_a_full_queue(world):
    world.enroll_all()
    deepak = world.person("Deepak")
    for i in range(100):
        outbox.queue(world.s, world.company.id, deepak, f"bulk {i}", f"bulk{i}")
    world.s.commit()
    world.script("aag lagi", intent="chatter", safety_category="fire or smoke")
    ingest.save_update(world.s, world._update({"message": world._message("Mohan", MOLDING, "supergroup", text="aag lagi")}))
    harness.process_pending(world.s, world.ai, world.tg)
    outbox.drain(world.s, world.tg)  # one pass, 25 messages
    assert safety_alerts(world, "Deepak")


def test_SAF020_long_hazard_message_is_delivered(world):
    world.enroll_all()
    StrictTelegram(world)
    long_text = "aag lagi " * 600
    world.script(long_text, intent="chatter", safety_category="fire or smoke")
    world.group("Mohan", MOLDING, long_text)
    assert safety_alerts(world, "Deepak")


# ---- assignment ----

def test_ASG005_unrelated_reply_handled_as_new_message(world):
    world.enroll_all()
    world.script("kisi ko bolo", intent="task_assignment", tasks=[TaskDraft(title="y")])
    world.group("Vikram", TOOLROOM, "kisi ko bolo")
    world.script("fact", intent="knowledge_fact", fact_text="press needs oil")
    world.dm("Vikram", "fact")
    assert world.s.scalars(select(KnowledgeItem).where(KnowledgeItem.kind == "learned")).all()


def test_ASG007_two_open_clarifications_both_resolve(world):
    world.enroll_all()
    world.script("first", intent="task_assignment", tasks=[TaskDraft(title="first job")])
    world.script("second", intent="task_assignment", tasks=[TaskDraft(title="second job")])
    world.group("Vikram", TOOLROOM, "first")
    world.group("Vikram", TOOLROOM, "second")
    world.ai.clarifications["a"] = ClarifyResult(tasks=[TaskDraft(
        title="second job", assignee_name="Suresh", deadline_iso=world.tomorrow())])
    world.ai.clarifications["b"] = ClarifyResult(tasks=[TaskDraft(
        title="first job", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.dm("Vikram", "a")
    world.dm("Vikram", "b")
    assert not world.s.scalars(select(PendingAction).where(PendingAction.state == "clarifying")).all()


def test_ASG009_cancel(world):
    world.enroll_all()
    world.script("assign", intent="task_assignment", tasks=[TaskDraft(
        title="z", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "assign")
    world.tap_button("Vikram", "Cancel")
    assert world.tasks() == [] and world.messages_to("Ramesh") == []


def test_ASG011_duplicate_first_name_asks(world):
    world.enroll_all()
    person = Person(company_id=world.company.id, name="Ramesh Kumar", status="active")
    world.s.add(person)
    world.s.commit()
    world.script("assign", intent="task_assignment", tasks=[TaskDraft(
        title="z", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "assign")
    assert "Ramesh" in world.messages_to("Vikram")[-1] and world.tasks() == []
    assert not world.s.scalars(select(PendingAction).where(PendingAction.state == "awaiting_tap")).all()


def test_ASG012_inactive_assignee_not_assignable(world):
    world.enroll("Vikram")
    world.script("assign", intent="task_assignment", tasks=[TaskDraft(
        title="z", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "assign")
    assert not world.s.scalars(select(PendingAction).where(PendingAction.state == "awaiting_tap")).all()


def test_ASG013_past_deadline_is_queried(world):
    world.enroll_all()
    past = (world.now() - timedelta(days=2)).replace(tzinfo=None).isoformat()
    world.script("assign", intent="task_assignment", tasks=[TaskDraft(
        title="z", assignee_name="Ramesh", deadline_iso=past)])
    world.group("Vikram", TOOLROOM, "assign")
    assert not world.s.scalars(select(PendingAction).where(PendingAction.state == "awaiting_tap")).all()


def test_ASG014_date_only_deadline_is_end_of_day_local(world):
    world.enroll_all()
    day = (world.now() + timedelta(days=3)).date().isoformat()
    world.script("assign", intent="task_assignment", tasks=[TaskDraft(
        title="z", assignee_name="Ramesh", deadline_iso=day)])
    world.group("Vikram", TOOLROOM, "assign")
    world.tap_button("Vikram")
    assert world.tasks()[0].deadline.astimezone(world.ctx().tz).hour == 18


def test_ASG015_two_tasks_two_taps(world):
    world.enroll_all()
    world.script("two", intent="task_assignment", tasks=[
        TaskDraft(title="a", assignee_name="Ramesh", deadline_iso=world.tomorrow()),
        TaskDraft(title="b", assignee_name="Suresh", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "two")
    world.tap_button("Vikram")
    assert len(world.tasks()) == 1
    world.tap_button("Vikram")
    assert len(world.tasks()) == 1  # newest button is already used
    first = [b for _, _, bs in world.tg.sent for r in bs or [] for b in r if b["text"] == "Confirm"]
    for button in first:
        world.tap("Vikram", button["data"])
    assert len(world.tasks()) == 2


def test_ASG019_low_confidence_read_back_in_auto_mode(world):
    world.enroll_all()
    policy(world, confirmation={"assignment": "auto"})
    world.script("assign", intent="task_assignment", confidence=0.75, tasks=[TaskDraft(
        title="z", assignee_name="Ramesh", deadline_iso=world.tomorrow(), confidence=0.4)])
    world.group("Vikram", TOOLROOM, "assign")
    assert world.tasks() == []


def test_ASG020_auto_mode_needs_no_tap(world):
    world.enroll_all()
    policy(world, confirmation={"assignment": "auto", "term_change": "auto"})
    world.script("assign", intent="task_assignment", tasks=[TaskDraft(
        title="z", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "assign")
    assert len(world.tasks()) == 1
    world.script("Suresh ko do", intent="correction", correction_kind="terms", new_assignee_name="Suresh")
    world.group("Vikram", TOOLROOM, "Suresh ko do")
    assert world.tasks()[0].assignee_id == world.person("Suresh").id


def test_ASG023_person_leaves_before_list_tap_sender_told(world):
    world.enroll_all()
    world.script("brief", intent="briefing", tasks=[
        TaskDraft(title="a", assignee_name="Ramesh"), TaskDraft(title="b", assignee_name="Suresh")])
    world.group("Vikram", TOOLROOM, "brief")
    world.person("Suresh").status = "invited"
    world.s.commit()
    world.tg.sent_before = len(world.tg.sent)
    world.tap_button("Vikram")
    assert len(world.tasks()) == 1
    assert any("b" in t.split() or "skip" in t.lower() for t in world.messages_to("Vikram")[-1:])


# ---- lifecycle ----

def test_TSK003_TSK004_several_open_tasks(world):
    world.enroll_all()
    world.make_task("first job", "Ramesh")
    world.make_task("second job", "Ramesh")
    world.script("second job shuru", intent="progress", progress="started")
    world.ai.picks["second job shuru"] = "second job"
    world.dm("Ramesh", "second job shuru")
    assert world.task("second job").status == "in_progress" and world.task("first job").status == "confirmed"
    world.script("shuru", intent="progress", progress="started")
    world.ai.picks["shuru"] = "no such"
    world.dm("Ramesh", "shuru")
    assert world.messages_to("Ramesh")[-1].startswith("Kaunsa kaam?")
    assert world.task("first job").status == "confirmed"


def test_TSK005_cannot_touch_someone_elses_task_by_reply(world):
    world.enroll_all()
    world.make_task("mine", "Ramesh")
    other = world.make_task("theirs", "Suresh")
    world.script("shuru", intent="progress", progress="started")
    world.ai.picks["shuru"] = "theirs"
    world.dm("Ramesh", "shuru")
    assert world.task("theirs").status == other.status


def test_TSK008_repeated_stuck_does_not_flood(world):
    world.enroll_all()
    world.make_task("job", "Ramesh")
    world.tg.sent.clear()
    world.script("atak gaya", intent="progress", progress="stuck")
    for _ in range(3):
        world.dm("Ramesh", "atak gaya")
    assert len(world.messages_to("Vikram")) == 1


def test_TSK010_restarted_blocked_task_can_nudge_again(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    world.script("atak gaya", intent="progress", progress="stuck")
    world.script("shuru", intent="progress", progress="started")
    world.dm("Ramesh", "atak gaya")
    world.dm("Ramesh", "shuru")
    world.tg.sent.clear()
    world.advance((task.deadline - world.now()).total_seconds() / 60 + 2)
    world.tick()
    assert world.messages_to("Ramesh")


def test_TSK011_done_twice_one_confirmation(world):
    world.enroll_all()
    world.make_task("job", "Ramesh")
    world.tg.sent.clear()
    world.script("ho gaya", intent="progress", progress="done")
    world.dm("Ramesh", "ho gaya")
    world.dm("Ramesh", "ho gaya")
    assert len(world.messages_to("Vikram")) == 1


def test_TSK012_progress_with_no_task(world):
    world.enroll_all()
    world.script("ho gaya", intent="progress", progress="done")
    update = world.dm("Ramesh", "ho gaya")
    assert world.event_for(update).state == "done"


def test_TSK014_owner_cannot_close_someone_elses_task(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    world.script("ho gaya", intent="progress", progress="done")
    world.dm("Ramesh", "ho gaya")
    world.tap("Anil Kapoor", f"t:{task.id}:close")
    assert world.task("job").status == "done_pending"


STATUSES = ["confirmed", "accepted", "in_progress", "blocked", "done_pending", "closed"]


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("tap,who,allowed_from", [
    ("accept", "Ramesh", {"confirmed"}),
    ("close", "Vikram", {"done_pending"}),
    ("ack", "Anil Kapoor", set()),
    ("flag", "Anil Kapoor", {"confirmed", "accepted", "in_progress", "done_pending"}),
])
def test_TSK015_transition_matrix_buttons(world, status, tap, who, allowed_from):
    world.enroll_all()
    task = task_row(world, "job", status=status)
    world.tap(who, f"t:{task.id}:{tap}")
    after = world.task("job").status
    if status not in allowed_from:
        assert after == status
    else:
        assert after != status


@pytest.mark.parametrize("progress", ["accepted", "started", "stuck", "done", "note"])
def test_TSK015_closed_and_done_ignore_progress(world, progress):
    world.enroll_all()
    task_row(world, "job a", status="closed")
    world.script("update", intent="progress", progress=progress)
    world.dm("Ramesh", "update")
    assert world.task("job a").status == "closed"


# ---- corrections and news ----

def test_COR002_deadline_change_restarts_timers(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    world.advance((task.deadline - world.now()).total_seconds() / 60 + 2)
    world.tick()
    assert world.task("job").nudged_at
    new = (world.now() + timedelta(days=2)).replace(tzinfo=None).isoformat()
    world.script("job badha do", intent="correction", correction_kind="terms", new_deadline_iso=new)
    world.group("Vikram", TOOLROOM, "job badha do")
    world.tap_button("Vikram")
    assert world.task("job").nudged_at is None
    assert any("badal gaya" in m for m in world.messages_to("Ramesh"))


def test_COR007_conflicting_pending_changes(world):
    world.enroll_all()
    world.make_task("job", "Ramesh")
    world.script("Suresh ko", intent="correction", correction_kind="terms", new_assignee_name="Suresh")
    world.script("Harish ko", intent="correction", correction_kind="terms", new_assignee_name="Harish")
    world.group("Vikram", TOOLROOM, "Suresh ko")
    first = world.tg.sent[-1][2][0][0]["data"]
    world.group("Vikram", TOOLROOM, "Harish ko")
    second = world.tg.sent[-1][2][0][0]["data"]
    world.tap("Vikram", first)
    world.tap("Vikram", second)
    assert world.task("job").assignee_id == world.person("Suresh").id


def test_COR012_recipient_loses_access_before_tap(world):
    world.enroll_all()
    world.script("news", intent="cross_team_info", info_text="Mould ready",
                 target_team_names=["Molding"], job_name="Mould M-17")
    world.group("Vikram", TOOLROOM, "news")
    world.person("Mohan").status = "invited"
    world.s.commit()
    world.tap_button("Vikram")
    assert world.messages_to("Mohan") == [] and world.messages_to("Deepak")


def test_COR010_COR013_worker_news_and_unknown_team(world):
    world.enroll_all()
    world.script("news", intent="cross_team_info", info_text="x", target_team_names=["Molding"])
    world.group("Ramesh", TOOLROOM, "news")
    world.script("other", intent="cross_team_info", info_text="x", target_team_names=["Nope"])
    world.group("Vikram", TOOLROOM, "other")
    assert world.messages_to("Deepak") == [] and world.s.scalars(select(InfoItem)).all() == []


def test_COR015_COR016_correction_authority_and_repeat(world):
    world.enroll_all()
    world.script("news", intent="cross_team_info", info_text="Mould Friday",
                 target_team_names=["Molding"], job_name="Mould M-17")
    world.group("Vikram", TOOLROOM, "news")
    world.tap_button("Vikram")
    world.script("fix", intent="correction", correction_kind="info")
    world.ai.rewrites["fix"] = "Mould Monday"
    world.group("Deepak", MOLDING, "fix")
    assert "Friday" in world.s.scalar(select(InfoItem)).text
    world.script("fix2", intent="correction", correction_kind="info")
    world.ai.rewrites["fix2"] = "Mould Thursday"
    world.group("Vikram", TOOLROOM, "fix2")
    world.tap_button("Vikram")
    world.script("fix3", intent="correction", correction_kind="info")
    world.ai.rewrites["fix3"] = "Mould Wednesday"
    world.group("Vikram", TOOLROOM, "fix3")
    world.tap_button("Vikram")
    item = world.s.scalar(select(InfoItem))
    world.s.refresh(item)
    assert len(item.history) == 2 and sum("Sudhar" in m for m in world.messages_to("Mohan")) == 2


# ---- scheduler ----

def test_SCH002_timer_boundaries(world):
    world.enroll_all()
    # Under the 24-hour stalled rule, so only the deadline timer can fire whatever the hour.
    task = world.make_task("job", "Ramesh", deadline=(world.now() + timedelta(hours=2)).isoformat())
    world.tg.sent.clear()
    to_deadline = (task.deadline - world.now()).total_seconds() / 60
    world.advance(to_deadline + 0.9)
    world.tick()
    assert world.messages_to("Ramesh") == []
    world.advance(0.2)
    world.tick()
    assert len(world.messages_to("Ramesh")) == 1


def test_SCH003_stalled_without_deadline(world):
    world.enroll_all()
    task_row(world, "no deadline")
    world.advance(25 * 60)
    world.tick()
    assert world.messages_to("Ramesh")


def test_SCH004_update_after_nudge_stops_escalation(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    world.tg.sent.clear()
    world.advance((task.deadline - world.now()).total_seconds() / 60 + 2)
    world.tick()
    world.advance(1)
    world.script("kar raha hoon", intent="progress", progress="started")
    world.dm("Ramesh", "kar raha hoon")
    world.advance(10)
    world.tick()
    # The update itself reaches Vikram (question 17); no escalation follows it.
    assert world.messages_to("Vikram") == [msg.PROGRESS_UPDATE.format(assignee="Ramesh", title="job", text="kar raha hoon")]


def test_SCH005_repeated_ticks_one_nudge(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    world.tg.sent.clear()
    world.advance((task.deadline - world.now()).total_seconds() / 60 + 2)
    for _ in range(5):
        world.tick()
    assert len(world.messages_to("Ramesh")) == 1


@pytest.mark.parametrize("status", ["blocked", "closed", "done_pending"])
def test_SCH006_excluded_from_chain(world, status):
    world.enroll_all()
    task_row(world, "job", status=status, deadline=world.now() - timedelta(days=3))
    world.advance(60)
    world.tick()
    assert world.messages_to("Ramesh") == []


def test_SCH008_no_supervisor_escalates_to_owner(world):
    world.enroll_all()
    task_row(world, "qc job", assignee="Geeta", deadline=world.now() - timedelta(hours=2))
    world.tick()
    world.advance(3)
    world.tick()
    assert any("qc job" in m for m in world.messages_to("Anil Kapoor"))


def test_SCH010_rollup_uses_local_day(world):
    from app.scheduler import rollup
    world.enroll_all()
    local_now = world.now().astimezone(world.ctx().tz)
    midnight = local_now.replace(hour=0, minute=30)
    task_row(world, "late", status="closed", closed_at=midnight)
    assert rollup(world.ctx())["done"] == 1


def test_SCH011_rollup_once_a_day_across_ticks(world):
    world.enroll_all()
    policy(world, daily={"rollup_hour": 0})
    for _ in range(4):
        world.tick()
    assert len([m for m in world.messages_to("Anil Kapoor") if m.startswith("Aaj ka summary")]) == 1


def test_SCH012_digest_once_only_for_people_with_work(world):
    world.enroll_all()
    world.make_task("job", "Ramesh")
    hour = world.now().astimezone(world.ctx().tz).hour
    policy(world, daily={"morning_digest_hour": hour})
    world.tg.sent.clear()
    world.tick()
    world.tick()
    assert len(world.messages_to("Ramesh")) == 1 and world.messages_to("Suresh") == []


def test_SCH014_clock_off_returns_409(world, monkeypatch):
    monkeypatch.setattr(get_settings(), "demo_clock", False)
    assert TestClient(app).post("/admin/clock/advance?minutes=1", auth=AUTH).status_code == 409


# ---- knowledge ----

def upload(world, content, reading, who="Vikram"):
    world.ai.documents[content] = reading
    world.media(who, world.person(who).chat_id, "document", content)


def test_KNW003_KNW004_revision_order(world):
    world.enroll_all()
    upload(world, b"a", _doc())
    upload(world, b"b", _doc(text="Flange size is 12 mm"))
    a, b = world.s.scalars(select(Document).order_by(Document.version)).all()
    world.script("size?", intent="question", question_type="company")
    world.tap("Vikram", f"d:{a.id}:verify")
    world.dm("Ramesh", "size?")
    assert "10 mm" in world.messages_to("Ramesh")[-1]
    world.tap("Vikram", f"d:{b.id}:verify")
    world.dm("Ramesh", "size?")
    assert "12 mm" in world.messages_to("Ramesh")[-1]


def test_KNW004_verify_newest_first(world):
    world.enroll_all()
    upload(world, b"a", _doc())
    upload(world, b"b", _doc(text="Flange size is 12 mm"))
    a, b = world.s.scalars(select(Document).order_by(Document.version)).all()
    world.tap("Vikram", f"d:{b.id}:verify")
    world.tap("Vikram", f"d:{a.id}:verify")
    world.s.expire_all()
    assert world.s.get(Document, a.id).status == "superseded"
    assert world.s.get(Document, b.id).status == "verified"


def test_KNW005_identical_file_is_not_a_new_version(world):
    world.enroll_all()
    upload(world, b"a", _doc())
    upload(world, b"a", _doc())
    assert world.s.scalar(select(func.max(Document.version))) == 1


def test_KNW006_same_key_across_hidden_teams(world):
    world.enroll_all()
    upload(world, b"a", _doc())
    upload(world, b"b", _doc(text="Molding flange 20 mm"), who="Deepak")
    assert sorted(d.version for d in world.s.scalars(select(Document))) == [1, 1]


def test_KNW007_KNW008_worker_and_forwarded_upload(world):
    world.enroll_all()
    upload(world, b"w", _doc())
    assert world.s.scalar(select(func.count()).select_from(Document)) == 1
    world.s.query(Document)
    world.ai.documents[b"f"] = _doc(key="other")
    world.media("Vikram", world.person("Vikram").chat_id, "document", b"f", forward_origin={"type": "user"})
    assert world.s.scalar(select(func.count()).select_from(Document)) == 1


def test_KNW007_worker_document_not_in_knowledge(world):
    world.enroll_all()
    upload(world, b"w", _doc(), who="Ramesh")
    assert world.s.scalars(select(Document)).all() == []
    # Not filed: it waits for the supervisor's approval (app/doc_approval.py).
    assert world.s.scalars(select(PendingAction).where(PendingAction.kind == "doc_approval")).all()


def test_KNW014_repeat_from_a_hidden_team_stays_separate(world):
    world.enroll_all()
    world.script("claim", intent="knowledge_fact", fact_text="machine 4 uses oil B")
    world.group("Ramesh", TOOLROOM, "claim")
    world.group("Mohan", MOLDING, "claim")
    assert world.s.scalar(select(func.count()).select_from(KnowledgeItem).where(KnowledgeItem.kind == "learned")) == 2


def test_KNW017_document_with_no_verifier_is_visible(world):
    world.enroll("Vikram")
    company = world.s.get(Company, world.company.id)
    policy(world, authority={"verifiers": ["owner"]})
    upload(world, b"a", _doc())
    assert world.s.scalars(select(ReviewItem)).all()


def test_KNW018_long_paragraph_is_split():
    assert max(len(c) for c in knowledge.chunk("x" * 5000)) <= knowledge.CHUNK_CHARS


def test_KNW019_embedding_mismatch_raises(world):
    world.enroll_all()
    world.ai.embed = lambda texts: []
    upload(world, b"a", _doc())
    assert world.s.scalars(select(Document)).all() == []


# ---- access ----

def test_ACC002_refusal_is_identical_with_and_without_records(world):
    world.enroll_all()
    world.script("salary?", intent="question", question_type="company", question_category="finance")
    world.dm("Ramesh", "salary?")
    first = world.messages_to("Ramesh")[-1]
    world.add_knowledge("salary is 99", min_role="owner")
    world.dm("Ramesh", "salary?")
    assert first == world.messages_to("Ramesh")[-1] == msg.DENIED


def test_ACC004_citation_from_another_company_refused(world, session, tmp_path):
    world.enroll_all()
    world.add_knowledge("flange note")
    other = Company(name="Other", policy={})
    session.add(other)
    session.flush()
    foreign = KnowledgeItem(company_id=other.id, kind="reference", text="foreign", status="verified",
                            embedding=world.ai.embed(["foreign"])[0], access=access.label(), created_at=world.now())
    session.add(foreign)
    session.commit()
    original = world.ai.answer

    def rogue(question, records, style, *context):
        result = original(question, records, style, *context)
        result.value.used_ids = [foreign.id]
        return result

    world.ai.answer = rogue
    world.script("note?", intent="question", question_type="company")
    world.dm("Ramesh", "note?")
    assert world.messages_to("Ramesh")[-1] == msg.DENIED


def test_ACC007_task_question_is_scoped(world):
    world.enroll_all()
    world.make_task("my job", "Ramesh")
    world.make_task("hidden job", "Suresh")
    world.script("mere kaam?", intent="question", question_type="task")
    world.ai.context_seen.clear()
    world.dm("Ramesh", "mere kaam?")
    assert not any("hidden job" in seen for seen in world.ai.context_seen)


def test_QA_old_closed_tasks_answer_unless_capped(world):
    world.enroll_all()
    task_row(world, "old job", status="closed", closed_at=world.now() - timedelta(days=90))
    world.script("kitne kaam ho gaye?", intent="question", question_type="task")
    world.dm("Anil Kapoor", "kitne kaam ho gaye?")
    assert any("old job" in seen for seen in world.ai.context_seen)
    policy(world, closed_task_lookback_days=30)
    world.ai.context_seen.clear()
    world.dm("Anil Kapoor", "kitne kaam ho gaye?")
    assert not any("old job" in seen for seen in world.ai.context_seen)


def test_QA_task_dates_carry_the_year(world):
    """"3 Sept ko" must not match 3 Sept of another year."""
    world.enroll_all()
    row = task_row(world, "dated job", deadline=datetime(2025, 9, 4, 12, 30, tzinfo=timezone.utc))
    row.created_at = datetime(2025, 9, 3, 6, 0, tzinfo=timezone.utc)  # 11:30 AM IST
    world.s.commit()
    world.script("3 Sept ko konsa task assign hua tha?", intent="question", question_type="task")
    world.ai.context_seen.clear()
    world.dm("Vikram", "3 Sept ko konsa task assign hua tha?")
    seen = next(s for s in world.ai.context_seen if "dated job" in s)
    assert "on Wed 03 Sep 2025" in seen and "due Thu 04 Sep 2025" in seen


def test_QA_several_tasks_come_as_a_list_by_person(world, monkeypatch):
    """The model picks the tasks; the list is laid out by code, grouped by assignee."""
    from app.ai.base import AIResult, Answer
    world.enroll_all()
    later = task_row(world, "die polish", deadline=world.now() + timedelta(days=2))
    sooner = task_row(world, "blade grinding", status="in_progress", deadline=world.now() + timedelta(days=1))
    late = task_row(world, "jig repair", assignee="Suresh", deadline=world.now() - timedelta(hours=1))
    monkeypatch.setattr(world.ai, "answer", lambda *a, **k: AIResult(Answer(
        answer="3 kaam hain.", used_ids=[later.id, late.id, sooner.id], sufficient=True), "fake"))
    world.script("kisko kya kaam diya hai?", intent="question", question_type="task")
    world.dm("Vikram", "kisko kya kaam diya hai?")
    reply = world.messages_to("Vikram")[-1]
    assert reply.startswith("3 kaam hain.\n\nRamesh (2):")
    assert reply.index("Ramesh (2):") < reply.index("1. blade grinding") < reply.index("2. die polish") \
        < reply.index("Suresh (1):") < reply.index("3. jig repair")
    assert "Status: Chal raha hai" in reply and msg.TASK_LATE in reply.split("3. jig repair")[1]

    # One task: the direct answer, then its card.
    monkeypatch.setattr(world.ai, "answer", lambda *a, **k: AIResult(Answer(
        answer="Kal shaam 6 baje tak.", used_ids=[sooner.id], sufficient=True), "fake"))
    world.script("blade grinding kab tak?", intent="question", question_type="task")
    world.dm("Vikram", "blade grinding kab tak?")
    reply = world.messages_to("Vikram")[-1]
    assert reply.startswith("Kal shaam 6 baje tak.\n\nRamesh (1):\n1. blade grinding\n   Kab tak:")


def test_QA_task_records_name_the_team(world):
    """"molding mein kya chal raha hai" needs the team on each task."""
    world.enroll_all()
    task_row(world, "mould check", assignee="Mohan")
    world.script("molding mein kya chal raha hai?", intent="question", question_type="task")
    world.ai.context_seen.clear()
    world.dm("Anil Kapoor", "molding mein kya chal raha hai?")
    assert any("mould check" in s and "| team Molding |" in s for s in world.ai.context_seen)


def test_QA_untapped_assignment_shows_as_waiting_not_to_assignee(world):
    policy(world, confirmation={"assignment": "one_tap"})
    world.enroll_all()
    world.script("make x", intent="task_assignment", tasks=[TaskDraft(
        title="untapped job", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "make x")  # no Confirm tap
    world.script("kaun se kaam chal rahe?", intent="question", question_type="task")
    world.dm("Vikram", "kaun se kaam chal rahe?")
    assert any("untapped job" in seen and "tap Confirm" in seen for seen in world.ai.context_seen)
    world.ai.context_seen.clear()
    world.dm("Ramesh", "kaun se kaam chal rahe?")
    assert not any("untapped job" in seen for seen in world.ai.context_seen)


def test_ACC009_can_see_property():
    def person(pid, owner, teams, status="active"):
        return SimpleNamespace(id=pid, is_owner=owner, status=status,
                               memberships=[SimpleNamespace(team_id=t, role=r) for t, r in teams])

    people = [person("own", True, []), person("sup", False, [("a", "supervisor")]),
              person("wrk", False, [("a", "worker")]), person("out", False, [("b", "worker")])]
    for teams, role, allow, deny, restricted in itertools.product(
        [[], ["a"]], ["worker", "supervisor", "owner"], [[], ["wrk"]], [[], ["own", "wrk"]], [False, True]
    ):
        label = access.label(teams, role, allow, deny, restricted)
        for p in people:
            seen = access.can_see(p, label)
            if p.id in deny:
                assert not seen
            elif p.is_owner or p.id in allow:
                assert seen
            elif restricted:
                assert not seen
            elif teams and p.id == "out":
                assert not seen
    gone = person("wrk", False, [("a", "worker")], status="invited")
    assert not access.can_see(gone, access.label())


def test_ACC010_RULING_person_with_no_team_sees_company_wide_record(world):
    world.enroll("Harish")
    person = world.person("Harish")
    person.memberships.clear()
    world.s.commit()
    assert access.can_see(person, access.label())


def test_ACC014_group_of_another_company_cannot_be_remapped(world, session):
    other = Company(name="Other", policy={})
    session.add(other)
    session.commit()
    response = TestClient(app).post(f"/admin/{other.id}/groups", auth=AUTH,
                                    json={"chat_id": TOOLROOM, "team_names": []})
    assert response.status_code == 404


# ---- buttons ----

def test_BTN001_double_tap_each_type(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    world.tap("Ramesh", f"t:{task.id}:accept")
    world.tap("Ramesh", f"t:{task.id}:accept")
    assert world.history(task).count("worker_accepted") == 1
    world.tap("Anil Kapoor", f"t:{task.id}:flag")
    world.tap("Anil Kapoor", f"t:{task.id}:flag")
    assert world.history(task).count("owner_flagged") == 1
    assert world.tg.callback_answers[-1] == msg.ALREADY_HANDLED


@pytest.mark.parametrize("data", [
    "", ":", "p", "x:y:z", "p:missing:yes", "t:missing:close", "d:missing:verify", "k:missing:verify",
    "t::", "p:a:b:c", "t:" + "a" * 500 + ":close", "'; DROP TABLE tasks;--",
])
def test_BTN005_forged_callback_data(world, data):
    world.enroll_all()
    world.tap("Vikram", data)
    assert world.tg.callback_answers[-1] == msg.NOT_YOURS
    assert world.s.scalar(select(func.count()).select_from(Event).where(Event.state == "failed")) == 0


def test_BTN007_two_supervisors_tap_at_once(world):
    world.enroll_all()
    task = world.make_task("job", "Ramesh")
    world.script("ho gaya", intent="progress", progress="done")
    world.dm("Ramesh", "ho gaya")
    world.tap("Vikram", f"t:{task.id}:close")
    world.tap("Vikram", f"t:{task.id}:close")
    assert world.history(world.task("job")).count("completion_confirmed") == 1


def test_BTN008_all_buttons_within_limit(world):
    world.enroll_all()
    StrictTelegram(world)
    world.make_task("job", "Ramesh")
    assert all(len(b["data"].encode()) <= 64 for _, _, bs in world.tg.sent for r in bs or [] for b in r)
    assert world.s.scalar(select(func.count()).select_from(Outbox).where(Outbox.state == "failed")) == 0


def test_BTN009_answer_callback_failure_is_harmless(world):
    world.enroll_all()
    def boom(*_):
        raise TelegramError(400, "query is too old")
    world.tg.answer_callback = boom
    world.script("assign", intent="task_assignment", tasks=[TaskDraft(
        title="z", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "assign")
    world.tap_button("Vikram")
    assert len(world.tasks()) == 1


# ---- delivery and resilience ----

def test_DEL004_bad_gateway_is_retried(world):
    world.enroll("Ramesh")
    client = TelegramClient()
    client.http = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(502, text="<html>Bad Gateway</html>")))
    outbox.queue(world.s, world.company.id, world.person("Ramesh"), "hello", "gw")
    world.s.commit()
    outbox.drain(world.s, client)
    row = world.s.scalar(select(Outbox).where(Outbox.dedupe_key == "gw"))
    assert row.state == "pending" and row.attempts == 1


def test_DEL006_over_25_queued_all_sent(world):
    world.enroll("Ramesh")
    person = world.person("Ramesh")
    for i in range(60):
        outbox.queue(world.s, world.company.id, person, f"m{i}", f"d{i}")
    world.s.commit()
    for _ in range(3):
        outbox.drain(world.s, world.tg)
    assert len(world.messages_to("Ramesh")) == 60


def test_DEL007_long_rollup_is_delivered(world):
    from app.scheduler import rollup
    world.enroll_all()
    StrictTelegram(world)
    for i in range(80):
        task_row(world, f"task number {i} " + "x" * 60)
    rollup(world.ctx())
    world.s.commit()
    world.pump()
    assert world.messages_to("Anil Kapoor")


def exhaust_retries(world):
    for _ in range(harness.MAX_ATTEMPTS):
        world.advance(10)
        world.pump()


def test_DEL009_final_failure_is_visible_and_reaches_a_person(world):
    world.enroll_all()
    world.ai.fail_classify = RuntimeError("down")
    update = world.group("Mohan", MOLDING, "kuch bhi")
    exhaust_retries(world)
    assert world.event_for(update).state == "failed"
    assert world.s.scalars(select(ReviewItem).where(ReviewItem.kind == "processing_failed")).all()
    assert any("process nahi" in m and "kuch bhi" in m for m in world.messages_to("Deepak"))


def test_DM_failure_notice_never_quotes_private_text(world):
    world.enroll_all()
    world.ai.fail_classify = RuntimeError("down")
    world.dm("Mohan", "private baat")
    exhaust_retries(world)
    assert world.messages_to("Deepak") and not any("private baat" in m for m in world.messages_to("Deepak"))


def test_demo_keywords_do_not_fire_on_should_stay_silent_cases():
    import yaml
    from tests.world import CONFIG
    keywords = yaml.safe_load(open(CONFIG))["policy"]["safety"]["keywords"]
    cases = yaml.safe_load(open("tests/labelled/safety.yaml"))
    assert keywords
    for case in cases:
        if case["expect"]["safety"] is None:
            assert not any(k in case["text"].lower() for k in keywords), case["text"]


def test_long_message_with_buttons_keeps_them_on_the_last_part(world):
    world.enroll("Ramesh")
    StrictTelegram(world)
    outbox.queue(world.s, world.company.id, world.person("Ramesh"), "line\n" * 2000, "long",
                 [[{"text": "Ok", "data": "t:x:ack"}]])
    world.s.commit()
    outbox.drain(world.s, world.tg)
    sent = [row for row in world.tg.sent]
    assert len(sent) > 1 and sent[-1][2] and not any(buttons for _, _, buttons in sent[:-1])


def test_DEL011_outage_does_not_burn_retries_instantly(world):
    world.enroll_all()
    world.ai.fail_classify = RuntimeError("down")
    update = world.group("Mohan", MOLDING, "kuch bhi")
    assert world.event_for(update).state != "failed"


def test_DEL012_worker_crash_recovers_without_duplicates(world):
    world.enroll_all()
    world.script("assign", intent="task_assignment", tasks=[TaskDraft(
        title="z", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    update = world._update({"message": world._message("Vikram", TOOLROOM, "supergroup", text="assign")})
    ingest.save_update(world.s, update)
    event = world.event_for(update)
    event.state = "processing"
    world.s.commit()
    harness.recover_stale(world.s)
    world.pump()
    assert world.s.scalar(select(func.count()).select_from(PendingAction)) == 1


def test_DEL013_recover_does_not_grab_another_workers_live_event(world):
    world.enroll_all()
    update = world._update({"message": world._message("Vikram", TOOLROOM, "supergroup", text="x")})
    ingest.save_update(world.s, update)
    event = world.event_for(update)
    event.state, event.claimed_at = "processing", world.now()
    world.s.commit()
    harness.recover_stale(world.s)  # a second worker starting up
    world.s.refresh(event)
    assert event.state == "processing"


# ---- media ----

def test_MED003_worker_whiteboard_makes_no_task(world):
    world.enroll_all()
    world.ai.images[b"b"] = ImageReading(description="board", tasks=[TaskDraft(
        title="press repair", assignee_name="Suresh")])
    world.media("Ramesh", TOOLROOM, "photo", b"b")
    assert world.tasks() == []
    assert not world.s.scalars(select(PendingAction).where(PendingAction.state == "awaiting_tap")).all()


def test_MED006_too_big_without_file_size_gets_a_reply(world):
    world.enroll_all()
    def too_big(file_id):
        raise TelegramError(400, "file is too big")
    world.tg.download_file = too_big
    update = world._update({"message": world._message(
        "Vikram", world.person("Vikram").chat_id, "private", document={"file_id": "f", "file_name": "x.pdf"})})
    world.deliver(update)
    assert world.messages_to("Vikram")[-1] == msg.MEDIA_TOO_BIG


def test_MED007_download_failure_is_visible(world):
    world.enroll_all()
    def fail(file_id):
        raise httpx.ConnectError("down")
    world.tg.download_file = fail
    update = world._update({"message": world._message(
        "Vikram", world.person("Vikram").chat_id, "private", voice={"file_id": "f"})})
    world.deliver(update)
    exhaust_retries(world)
    assert world.s.scalars(select(ReviewItem).where(ReviewItem.kind == "processing_failed")).all()


@pytest.mark.parametrize("name", ["../../../etc/passwd", "a/b/c.pdf", "x.pdf/../../y", ".."])
def test_MED010_filename_stays_in_company_folder(world, name):
    base = os.path.realpath(os.path.join(get_settings().file_storage_dir, world.company.id))
    path, _ = knowledge.store_original(world.company.id, b"data", name)
    assert os.path.realpath(path).startswith(base + os.sep)


def test_MED011_same_file_in_two_companies(world):
    first, _ = knowledge.store_original("co-a", b"same", "x.pdf")
    second, _ = knowledge.store_original("co-b", b"same", "x.pdf")
    assert first != second


# ---- admin and config ----

def test_ADM004_ADM005_bad_ids(world, session):
    client = TestClient(app)
    other = Company(name="Other", policy={})
    session.add(other)
    session.commit()
    person = world.person("Ramesh").id
    assert client.post(f"/admin/{other.id}/people/{person}/link", auth=AUTH).status_code == 404
    assert client.post(f"/admin/{other.id}/people/{person}/approve", auth=AUTH).status_code == 404
    assert client.get("/admin/nope", auth=AUTH).status_code == 404
    assert client.post("/admin/nope/consent", auth=AUTH).status_code == 404
    assert client.get("/admin/nope/metrics", auth=AUTH).status_code == 404


def test_ADM002_default_key_is_rejected(world, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_api_key", "change-me")
    assert TestClient(app).get(f"/admin/{world.company.id}", auth=("admin", "change-me")).status_code == 401


def test_ADM007_script_is_escaped(world):
    world.enroll_all()
    world.make_task("<script>alert(1)</script>", "Ramesh")
    world.group("Ramesh", TOOLROOM, "<img src=x onerror=alert(1)>")
    page = TestClient(app).get(f"/admin/{world.company.id}", auth=AUTH).text
    assert "<script>alert" not in page and "<img src=x" not in page


def test_ADM008_upload_paths(world):
    world.enroll_all()
    client = TestClient(app)
    url = f"/admin/{world.company.id}/documents"
    worker = client.post(url, auth=AUTH, data={"uploader_id": world.person("Ramesh").id},
                         files={"file": ("a.pdf", b"x", "application/pdf")})
    assert worker.status_code == 403


def test_ADM009_metrics_with_no_events(world):
    response = TestClient(app).get(f"/admin/{world.company.id}/metrics", auth=AUTH)
    assert response.status_code == 200 and response.json()["cost_per_event_usd"] == 0


def test_ADM011_approval_trail(world):
    world.enroll_all()
    world.make_task("job", "Ramesh")
    world.script("shuru", intent="progress", progress="started")
    world.dm("Ramesh", "shuru")
    page = TestClient(app).get(f"/admin/{world.company.id}", auth=AUTH).text
    section = page.split("Approval trail")[1].split("<h2>")[0]
    assert "one tap" in section and "none" in section


@pytest.mark.parametrize("bad", [
    {"authority": {"supervisor_scope": "everyone"}},
    {"authority": {"verifiers": ["nobody"]}},
    {"restricted_question_categories": {"finance": "ceo"}},
    {"daily": {"rollup_hour": 99}},
])
def test_CFG002_CFG003_invalid_policy_rejected(bad):
    with pytest.raises(ValidationError):
        Policy.model_validate(bad)


def test_CFG007_migrations_match_models(session):
    admin = create_engine(os.environ["DATABASE_URL"], isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text("DROP DATABASE IF EXISTS sme_migrate"))
        conn.execute(text("CREATE DATABASE sme_migrate"))
    url = os.environ["DATABASE_URL"].rsplit("/", 1)[0] + "/sme_migrate"
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True,
                   env={**os.environ, "DATABASE_URL": url}, capture_output=True)
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    engine = create_engine(url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()
    assert diff == []


def test_same_work_said_twice_asks_before_a_second_task(world):
    policy(world, confirmation={"assignment": "auto"})
    world.enroll_all()
    for text, title in [("Ramesh ko press-3 cleaning", "cleaning of press-3"),
                        ("press-3 cleaning wala kaam Ramesh kal tak", "press-3 cleaning")]:
        world.script(text, intent="task_assignment", tasks=[TaskDraft(
            title=title, assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.ai.same_tasks["press-3 cleaning"] = "cleaning of press-3"
    world.group("Vikram", TOOLROOM, "Ramesh ko press-3 cleaning")
    world.group("Vikram", TOOLROOM, "press-3 cleaning wala kaam Ramesh kal tak")
    titles = [t.title for t in world.s.scalars(select(Task).where(Task.assignee_id == world.person("Ramesh").id))]
    assert titles == ["cleaning of press-3"]
    asked = [(text, buttons) for _, text, buttons in world.tg.sent if "pehle se hai" in text]
    assert len(asked) == 1 and buttons_of(asked)
    world.tap("Vikram", asked[0][1][0][0]["data"])  # Confirm: it really is new work
    world.s.expire_all()
    assert world.s.scalar(select(func.count()).select_from(Task).where(
        Task.assignee_id == world.person("Ramesh").id)) == 2


def buttons_of(asked):
    return asked[0][1] and asked[0][1][0][0]["text"] == "Confirm"


def _auto_changes(world):
    policy(world, confirmation={"assignment": "auto", "term_change": "auto"})
    world.enroll_all()
    world.script("Ramesh ko die repair kal tak", intent="task_assignment", tasks=[TaskDraft(
        title="die repair", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.group("Vikram", TOOLROOM, "Ramesh ko die repair kal tak")
    return world.task("die repair")


def test_hata_do_cancels_the_task_and_replies_with_what_happened(world):
    task = _auto_changes(world)
    world.script("Ramesh ko die repair mat do, hata do", intent="correction", correction_kind="terms",
                 cancel_task=True)
    world.group("Vikram", TOOLROOM, "Ramesh ko die repair mat do, hata do")
    world.s.refresh(task)
    assert task.status == "cancelled"
    assert any(text.startswith("Theek hai, yeh kaam hata diya gaya hai") for _, text, _ in world.tg.sent)
    told = world.messages_to("Ramesh")[-1]
    assert told.startswith(msg.TASK_CANCELLED) and "Kaam: die repair" in told and "Kisne hataya: Vikram" in told


def test_cant_do_it_talk_says_at_each_step_whether_the_task_changed(world):
    """Worker can't do it, supervisor asks why, worker answers, supervisor declines: every
    message says the task is unchanged until the decision, and the decline says so too."""
    from app.ai.base import SupervisorReply
    task = _auto_changes(world)
    world.script("mai ye kaam nahi kar paunga", intent="progress", progress="request")
    world.dm("Ramesh", "mai ye kaam nahi kar paunga")
    assert "koi badlaav nahi" in world.messages_to("Ramesh")[-1]
    asked = world.messages_to("Vikram")[-1]
    assert asked.startswith("Ramesh ne apne kaam par request bheji hai") and "koi badlaav nahi" in asked

    world.ai.supervisor_replies["kyu? kya problem hai"] = SupervisorReply(action="message",
                                                                         message_to_worker="kyu? kya problem hai")
    world.dm("Vikram", "kyu? kya problem hai")
    assert "koi badlaav nahi" in world.messages_to("Ramesh")[-1]
    assert "koi badlaav nahi" in world.messages_to("Vikram")[-1]

    world.dm("Ramesh", "machine kharab hai")
    assert "koi badlaav nahi" in world.messages_to("Ramesh")[-1]
    assert "machine kharab hai" in world.messages_to("Vikram")[-1]

    world.ai.supervisor_replies["nahi, karna padega"] = SupervisorReply(action="decline",
                                                                        message_to_worker="karna padega")
    world.dm("Vikram", "nahi, karna padega")
    world.s.refresh(task)
    assert task.status not in ("cancelled", "closed") and task.assignee_id == world.person("Ramesh").id
    declined = world.messages_to("Ramesh")[-1]
    assert "decline" in declined and "koi badlaav nahi" in declined and "Kaam: die repair" in declined
    assert "Kaaran: karna padega" in declined
    assert world.messages_to("Vikram")[-1].startswith("Decline ho gaya, kaam mein koi badlaav nahi hua")


def test_duplicate_check_buttons_go_to_the_assigners_dm_not_the_group(world):
    _auto_changes(world)
    world.ai.same_tasks["die ki repair"] = "die repair"
    world.script("Ramesh die ki repair kar dena", intent="task_assignment", tasks=[TaskDraft(
        title="die ki repair", assignee_name="Ramesh", deadline_iso=world.tomorrow())])
    world.tg.sent.clear()
    world.group("Vikram", TOOLROOM, "Ramesh die ki repair kar dena")
    assert not any(chat < 0 for chat, _, _ in world.tg.sent)  # nothing in the group
    chat, text, buttons = world.tg.sent[-1]
    assert chat == world.person("Vikram").chat_id and buttons and "pehle se hai" in text


def test_edit_needs_no_button(world):
    task = _auto_changes(world)
    new = (world.now() + timedelta(hours=3)).astimezone(world.ctx().tz).replace(tzinfo=None).isoformat()
    world.script("die repair 3hr baad", intent="correction", correction_kind="terms", new_deadline_iso=new,
                 confidence=0.5)
    world.tg.sent.clear()
    world.group("Vikram", TOOLROOM, "die repair 3hr baad")
    world.s.refresh(task)
    assert world.ctx().fmt_time(task.deadline) == world.ctx().fmt_time(world.ctx().parse_deadline(new))
    assert not any(buttons for _, _, buttons in world.tg.sent)


def test_every_task_message_carries_the_same_card(world):
    """Change, accept and cancel all show one fixed card, so they read alike and need no model."""
    task = _auto_changes(world)
    new = (world.now() + timedelta(hours=2)).astimezone(world.ctx().tz).replace(tzinfo=None).isoformat()
    world.script("die repair 2hr baad", intent="correction", correction_kind="terms", new_deadline_iso=new)
    world.group("Vikram", TOOLROOM, "die repair 2hr baad")
    world.s.refresh(task)
    updated = world.messages_to("Ramesh")[-1]
    reply = next(text for _, text, _ in world.tg.sent if text.startswith(msg.TASK_CHANGE_DONE))
    for text in (updated, reply):
        assert "Kya badla:\nKab tak:" in text
        assert "Kaam: die repair\nKisko: Ramesh\nKab tak:" in text and "\nStatus: " in text
        assert "\nKisne diya: Vikram" in text
    # "Kya badla" comes before the task as it now stands.
    assert reply.index("Kya badla") < reply.index("Kaam: die repair")


def test_deadline_change_replies_with_the_whole_task(world):
    task = _auto_changes(world)
    new = (world.now() + timedelta(hours=2)).astimezone(world.ctx().tz).replace(tzinfo=None).isoformat()
    world.script("die repair 2hr baad", intent="correction", correction_kind="terms", new_deadline_iso=new)
    world.group("Vikram", TOOLROOM, "die repair 2hr baad")
    replies = [text for _, text, _ in world.tg.sent if text.startswith("Theek hai, kaam update ho gaya")]
    assert len(replies) == 1 and "Kisko: Ramesh" in replies[0] and "Status:" in replies[0]


def test_unclear_change_is_asked_not_ignored(world):
    _auto_changes(world)
    world.script("die repair ka kuch karo", intent="correction", correction_kind="terms")
    world.group("Vikram", TOOLROOM, "die repair ka kuch karo")
    assert any("mein kya badalna hai" in text for _, text, _ in world.tg.sent)
