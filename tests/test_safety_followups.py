"""Hazards always reach someone and the reporter hears who; images sent as files are read
like photos; task answers know who is asking and what was just said."""
from sqlalchemy import select

from app import messages as msg
from app.ai.base import ImageReading
from app.models import Group, ReviewItem
from tests.world import MOLDING, TOOLROOM


def _alerts(world, name):
    return [m for m in world.messages_to(name) if "SAFETY" in m]


def _group_posts(world, chat_id):
    return [text for chat, text, _ in world.tg.sent if chat == chat_id]


def _make_worker(world, name):
    for membership in world.person(name).memberships:
        membership.role = "worker"
    world.s.commit()


# ---- safety ----

def test_team_without_supervisor_falls_back_to_anyone_in_charge(world):
    world.enroll("Vikram", "Deepak", "Ramesh")  # owner not enrolled
    _make_worker(world, "Vikram")
    world.script("press se dhuan", intent="chatter", safety_category="fire or smoke")
    world.group("Ramesh", TOOLROOM, "press se dhuan")
    assert _alerts(world, "Deepak")
    assert _group_posts(world, TOOLROOM)[-1].endswith(msg.SAFETY_TOLD.format(names="Deepak"))


def test_nobody_reachable_tells_the_room_and_the_admin(world):
    world.enroll("Vikram")
    _make_worker(world, "Vikram")
    world.script("blast hua hai", intent="chatter", safety_category="fire or smoke")
    world.group("Vikram", TOOLROOM, "blast hua hai")
    post = _group_posts(world, TOOLROOM)[-1]
    assert "SAFETY" in post and post.endswith(msg.SAFETY_NOBODY)
    assert world.s.scalars(select(ReviewItem).where(ReviewItem.kind == "safety_unrouted")).all()


def test_reporter_is_not_counted_as_told(world):
    world.enroll("Vikram", "Deepak")  # Vikram supervises Toolroom, owner absent
    world.script("aag lagi hai", intent="chatter", safety_category="fire or smoke")
    world.group("Vikram", TOOLROOM, "aag lagi hai")
    assert _alerts(world, "Deepak")
    assert _group_posts(world, TOOLROOM)[-1].endswith(msg.SAFETY_TOLD.format(names="Deepak"))


def test_dm_reporter_hears_who_was_told(world):
    world.enroll_all()
    world.script("haath kat gaya", intent="chatter", safety_category="injury")
    world.dm("Mohan", "haath kat gaya")
    assert msg.SAFETY_TOLD.format(names="Anil Kapoor, Deepak") in world.messages_to("Mohan")


def test_configured_recipients_unchanged_when_reachable(world):
    world.enroll_all()
    world.script("press pe haath chhil gaya", intent="chatter", safety_category="injury")
    world.group("Mohan", MOLDING, "press pe haath chhil gaya")
    assert _alerts(world, "Deepak") and _alerts(world, "Anil Kapoor")
    assert world.messages_to("Vikram") == []


def test_image_sent_as_file_is_safety_checked(world):
    world.enroll_all()
    world.ai.images[b"blood"] = ImageReading(description="finger bleeding at a sewing machine")
    world.script("finger bleeding at a sewing machine", intent="chatter", safety_category="injury")
    world.media("Ramesh", TOOLROOM, "document", b"blood", file_name="image.png", mime_type="image/png")
    assert _alerts(world, "Vikram")
    assert msg.UPLOAD_NOT_ALLOWED not in world.messages_to("Ramesh")


def test_pdf_from_worker_still_needs_a_supervisor(world):
    world.enroll_all()
    world.media("Ramesh", TOOLROOM, "document", b"%PDF")
    assert msg.UPLOAD_NOT_ALLOWED in world.messages_to("Ramesh")


# ---- task answers ----

def test_answer_knows_the_asker_and_recent_lines(world):
    world.enroll_all()
    world.make_task("blades", "Ramesh")
    world.script("Koi kaam hai kya", intent="question", question_type="task")
    world.script("Mujhe ?", intent="question", question_type="task")
    world.dm("Ramesh", "Koi kaam hai kya")
    world.dm("Ramesh", "Mujhe ?")
    call = world.ai.answer_calls[-1]
    assert call["asker"] == "Ramesh"
    assert "Ramesh: Koi kaam hai kya" in call["history"]
    assert any(line.startswith("Bot: ") for line in call["history"])
    assert "Mujhe ?" not in " ".join(call["history"])


def test_task_records_use_words_not_status_codes(world):
    world.enroll_all()
    world.make_task("blades", "Ramesh")
    world.script("mera kaam?", intent="question", question_type="task")
    world.dm("Ramesh", "mera kaam?")
    records = world.ai.context_seen[-1]
    assert "status not started yet" in records and "confirmed" not in records


def test_group_question_gets_no_history(world):
    world.enroll_all()
    world.make_task("blades", "Ramesh")
    world.group("Suresh", TOOLROOM, "chai peelo")
    world.script("kaam kya hai", intent="question", question_type="task")
    world.group("Ramesh", TOOLROOM, "@demo_bot kaam kya hai")
    assert world.ai.answer_calls and world.ai.answer_calls[-1]["history"] == []


def test_fire_reaches_every_group_and_asks_nothing_more(world):
    """"aag lag gayi, sabko batao": one alert to people and to every group, no second ask."""
    world.enroll_all()
    world.script("aag lag gayi hai toolroom or sare room ko batao", intent="cross_team_info",
                 info_text="aag lag gayi hai")
    world.dm("Vikram", "aag lag gayi hai toolroom or sare room ko batao")
    groups = {chat for chat, _, _ in world.tg.sent if chat < 0}
    assert groups == {g.chat_id for g in world.s.query(Group).all()}
    assert not any(buttons for _, _, buttons in world.tg.sent)
