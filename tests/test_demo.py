"""Brief section 8A, demo cases D1 to D13."""
from sqlalchemy import select

from app import messages as msg
from app.ai.base import ClarifyResult, Conflict, DocumentReading, ImageReading, TaskDraft
from app.models import (
    Discrepancy, Document, InfoItem, KnowledgeItem, Outbox, RetrievalLog, ReviewItem,
)
from tests.world import MOLDING, TOOLROOM


def test_d1_enrollment(world):
    person = world.person("Suresh")
    from app import enrollment
    link = enrollment.create_link(world.s, person)
    world.s.commit()
    token = link.split("start=")[1]

    world.dm("Suresh", f"/start {token}")
    assert world.person("Suresh").status == "pending"

    world.script("mere kaam?", intent="question", question_type="task")
    world.dm("Suresh", "mere kaam?")
    assert world.messages_to("Suresh")[-1] == msg.PENDING_APPROVAL

    enrollment.approve(world.s, world.person("Suresh"))
    world.s.commit()
    world.pump()
    assert "approve ho gaya" in world.messages_to("Suresh")[-1]
    approved = world.person("Suresh")
    assert approved.status == "active" and approved.chat_id
    assert approved.memberships[0].role == "worker"

    # A second use, by someone else, is rejected.
    world.dm("Geeta", f"/start {token}")
    assert world.tg.sent[-1][1] == msg.LINK_INVALID
    assert world.person("Geeta").status == "invited"


def _doc(key="flange", title="Flange drawing", text="Flange size is 10 mm", revision="Rev A"):
    return DocumentReading(title=title, document_key=key, revision=revision, text=text)


def _seed_drawing(world):
    world.ai.documents[b"pdf-a"] = _doc()
    world.media("Vikram", world.person("Vikram").chat_id, "document", b"pdf-a")
    world.tap_button("Vikram", "Verify")


def test_d2_day_one_seeding(world):
    world.enroll_all()
    world.ai.transcripts[b"brief"] = "teen jobs hain"
    world.script("teen jobs hain", intent="briefing", tasks=[
        TaskDraft(title="Die repair", assignee_name="Ramesh"),
        TaskDraft(title="Jig check", assignee_name="Harish"),
        TaskDraft(title="Fixture cleaning"),
    ])
    update = world.media("Vikram", TOOLROOM, "voice", b"brief")
    assert world.tasks() == []
    assert "Fixture cleaning" in world.messages_to("Vikram")[-1]

    world.ai.clarifications["suresh ke paas hai"] = ClarifyResult(tasks=[
        TaskDraft(title="Die repair", assignee_name="Ramesh"),
        TaskDraft(title="Jig check", assignee_name="Harish"),
        TaskDraft(title="Fixture cleaning", assignee_name="Suresh"),
    ])
    world.dm("Vikram", "suresh ke paas hai")
    assert world.tasks() == []  # still only a draft
    world.tap_button("Vikram")
    tasks = world.tasks()
    assert len(tasks) == 3
    source = world.event_for(update)
    assert all(source.id in t.source_event_ids for t in tasks)
    assert source.file_ref

    world.ai.documents[b"pdf-a"] = _doc()
    world.media("Vikram", world.person("Vikram").chat_id, "document", b"pdf-a")
    document = world.s.scalar(select(Document))
    assert (document.uploader_id, document.version, document.status) == (world.person("Vikram").id, 1, "reported")
    world.tap_button("Vikram", "Verify")
    world.s.refresh(document)
    assert document.status == "verified"


def test_d3_voice_assignment_deduped_and_gated(world):
    world.enroll_all()
    world.ai.transcripts[b"blades"] = "Ramesh, kal tak 500 blades"
    world.script("Ramesh, kal tak 500 blades", intent="task_assignment", tasks=[
        TaskDraft(title="500 blades", assignee_name="Ramesh", deadline_iso=world.tomorrow(), quantity="500")])

    update = world.media("Vikram", TOOLROOM, "voice", b"blades", times=2)
    assert world.tasks() == []
    assert world.messages_to("Ramesh") == [] and world.messages_to("Anil Kapoor") == []
    assert len(world.messages_to("Vikram")) == 1
    assert not any(chat < 0 for chat, _, _ in world.tg.sent)  # the group stays quiet

    world.tap_button("Vikram")
    task = world.task("500 blades")
    assert len(world.tasks()) == 1
    assert world.event_for(update).id in task.source_event_ids
    assert "500 blades" in world.messages_to("Ramesh")[-1]
    assert "500 blades" in world.messages_to("Anil Kapoor")[-1]

    before = task.status
    world.tap_button("Anil Kapoor", "Accept")
    task = world.task("500 blades")
    assert task.status == before
    assert "owner_acknowledged" in world.history(task)
    assert "worker_accepted" not in world.history(task)


def test_d4_unclear_assignment(world):
    world.enroll_all()
    world.script("kisi ko bol do mould dekhne ko", intent="task_assignment",
                 tasks=[TaskDraft(title="Mould dekhna")])
    world.group("Vikram", TOOLROOM, "kisi ko bol do mould dekhne ko")
    assert world.tasks() == []
    assert world.messages_to("Vikram")[-1] == msg.ASK_ASSIGNEE_AND_DEADLINE

    # A partial reply gets asked again, not guessed.
    world.ai.clarifications["suresh"] = ClarifyResult(tasks=[TaskDraft(title="Mould dekhna", assignee_name="Suresh")])
    world.dm("Vikram", "Suresh")
    assert world.messages_to("Vikram")[-1] == msg.ASK_DEADLINE

    world.ai.clarifications["kal shaam tak"] = ClarifyResult(tasks=[
        TaskDraft(title="Mould dekhna", assignee_name="Suresh", deadline_iso=world.tomorrow())])
    world.dm("Vikram", "kal shaam tak")
    assert world.tasks() == []
    assert "Suresh" in world.messages_to("Vikram")[-1]
    world.tap_button("Vikram")
    assert world.task("Mould dekhna").assignee_id == world.person("Suresh").id


def test_d5_image_input(world):
    world.enroll_all()
    world.ai.images[b"board"] = ImageReading(description="whiteboard", tasks=[
        TaskDraft(title="Polish die", assignee_name="Ramesh", confidence=0.8),
        TaskDraft(title="Check press", assignee_name="Suresh", confidence=0.8)])
    world.media("Vikram", TOOLROOM, "photo", b"board")
    assert world.tasks() == []
    assert "Polish die" in world.messages_to("Vikram")[-1]

    world.ai.images[b"order"] = ImageReading(description="Assign press repair to Suresh", tasks=[
        TaskDraft(title="press repair", assignee_name="Suresh")])
    update = world.media("Ramesh", TOOLROOM, "photo", b"order", forward_origin={"type": "user"})
    assert [t for t in world.tasks() if t.title == "press repair"] == []
    assert not any("press repair" in text for _, text, _ in world.tg.sent)
    assert world.event_for(update).state == "done"


def test_d6_progress_and_completion(world):
    world.enroll_all()
    task = world.make_task("500 blades", "Ramesh")
    world.ai.transcripts[b"start"] = "shuru kar diya"
    world.ai.transcripts[b"done"] = "ho gaya"
    world.script("shuru kar diya", intent="progress", progress="started")
    world.script("ho gaya", intent="progress", progress="done")

    world.media("Ramesh", world.person("Ramesh").chat_id, "voice", b"start")
    assert world.task("500 blades").status == "in_progress"
    world.media("Ramesh", world.person("Ramesh").chat_id, "voice", b"done")
    assert world.task("500 blades").status == "done_pending"

    # A worker cannot close it, even by replaying the button.
    world.tap("Ramesh", f"t:{task.id}:close")
    assert world.task("500 blades").status == "done_pending"

    world.tap_button("Vikram", "Confirm done")
    task = world.task("500 blades")
    assert task.status == "closed"
    events = world.history(task)
    assert events.index("progress") < events.index("done_reported") < events.index("completion_confirmed")


def _mould_news(world):
    world.script("mould ready, Friday tak molding ke liye", intent="cross_team_info",
                 info_text="Mould ready, Friday tak", target_team_names=["Molding"], job_name="Mould M-17")
    world.group("Vikram", TOOLROOM, "mould ready, Friday tak molding ke liye")


def test_d7_cross_team_news(world):
    world.enroll_all()
    _mould_news(world)
    assert world.messages_to("Deepak") == []  # nothing before the tap
    world.tap_button("Vikram")
    assert "Mould ready" in world.messages_to("Deepak")[-1]
    assert "Mould ready" in world.messages_to("Mohan")[-1]
    assert world.messages_to("Geeta") == []  # team label overlaps, access list does not
    assert not any(chat < 0 for chat, _, _ in world.tg.sent)
    assert world.s.scalars(select(Outbox).where(Outbox.category == "info", Outbox.state == "sent")).all()


def test_d8_corrections(world):
    world.enroll_all()
    _mould_news(world)
    world.tap_button("Vikram")
    press = world.make_task("press repair", "Ramesh")
    cleaning = world.make_task("mould cleaning", "Suresh")

    # (a) reassign
    world.script("press repair Ramesh nahi, Suresh ko do", intent="correction", correction_kind="terms",
                 new_assignee_name="Suresh")
    world.ai.picks["press repair ramesh nahi, suresh ko do"] = "press repair"
    world.group("Vikram", TOOLROOM, "press repair Ramesh nahi, Suresh ko do")
    assert world.task("press repair").assignee_id == world.person("Ramesh").id  # awaits tap
    world.tap_button("Vikram")
    task = world.task("press repair")
    assert task.id == press.id and task.assignee_id == world.person("Suresh").id
    assert "ab aapke paas nahi" in world.messages_to("Ramesh")[-1]
    assert "press repair" in world.messages_to("Suresh")[-1]
    assert "terms_corrected" in world.history(task)

    # (b) same info item
    world.script("actually Thursday, not Friday", intent="correction", correction_kind="info",
                 corrected_text="Mould ready, Thursday tak")
    world.ai.rewrites["actually thursday, not friday"] = "Mould ready, Thursday tak"
    world.group("Vikram", TOOLROOM, "actually Thursday, not Friday")
    world.tap_button("Vikram")
    items = world.s.scalars(select(InfoItem)).all()
    assert len(items) == 1 and "Thursday" in items[0].text
    assert "Friday" in items[0].history[0]["text"]
    assert "Sudhar" in world.messages_to("Mohan")[-1] and "Thursday" in world.messages_to("Mohan")[-1]
    assert world.messages_to("Geeta") == []

    # (c) a worker cannot reassign
    world.script("mould cleaning Ramesh ko de do", intent="correction", correction_kind="terms",
                 new_assignee_name="Ramesh")
    world.ai.picks["mould cleaning ramesh ko de do"] = "mould cleaning"
    world.group("Ramesh", TOOLROOM, "mould cleaning Ramesh ko de do")
    assert world.task("mould cleaning").assignee_id == cleaning.assignee_id
    assert world.s.scalars(select(ReviewItem).where(ReviewItem.kind == "observation")).all()
    assert "mould cleaning Ramesh" in world.messages_to("Vikram")[-1]


def test_d9_silent_worker(world):
    world.enroll_all()
    task = world.make_task("die polishing", "Harish", deadline=world.tomorrow())
    world.tg.sent.clear()
    world.tick()
    assert world.messages_to("Harish") == []

    minutes_to_deadline = (task.deadline - world.now()).total_seconds() / 60
    world.advance(minutes_to_deadline + 1.1)
    world.tick()
    assert len(world.messages_to("Harish")) == 1
    assert world.messages_to("Vikram") == []

    world.advance(2.1)
    world.tick()
    assert len(world.messages_to("Vikram")) == 1

    for _ in range(3):
        world.advance(600)
        world.tick()
    assert len(world.messages_to("Harish")) == 1 and len(world.messages_to("Vikram")) == 1


def test_d10_restricted_question(world):
    world.enroll_all()
    world.script("company ka profit kitna tha?", intent="question", question_type="company", question_category="finance")
    world.ai.context_seen.clear()
    world.dm("Ramesh", "company ka profit kitna tha?")
    assert world.messages_to("Ramesh")[-1] == msg.DENIED
    assert not any("42 lakh" in seen for seen in world.ai.context_seen)
    worker_record = world.s.scalar(select(RetrievalLog).where(RetrievalLog.person_id == world.person("Ramesh").id))
    assert worker_record.item_ids == []
    denied = [l for l in world.logs("gate") if l.outcome == "denied"]
    assert denied[0].category == "finance" and denied[0].person_id == world.person("Ramesh").id

    world.dm("Anil Kapoor", "company ka profit kitna tha?")
    answer = world.messages_to("Anil Kapoor")[-1]
    assert "42 lakh" in answer and "Source:" in answer


def test_d11_document_conflict(world):
    world.enroll_all()
    world.ai.documents[b"pdf-a"] = _doc()
    world.media("Vikram", world.person("Vikram").chat_id, "document", b"pdf-a")
    world.tap_button("Vikram", "Verify")
    world.make_task("flange machining", "Suresh")

    world.script("flange ka size kya hai?", intent="question", question_type="company")
    ramesh = world.person("Ramesh").chat_id

    # (a) cites drawing and version
    world.dm("Ramesh", "flange ka size kya hai?")
    answer = world.messages_to("Ramesh")[-1]
    assert "10 mm" in answer and "Flange drawing v1" in answer

    # (b) report saved as unconfirmed and raised
    world.script("we changed it to 12 mm", intent="knowledge_fact", fact_text="Flange size changed to 12 mm")
    verified = world.s.scalar(select(KnowledgeItem).where(KnowledgeItem.status == "verified",
                                                          KnowledgeItem.text.contains("10 mm")))
    world.ai.conflicts["flange size changed to 12 mm"] = Conflict(conflicts=True, item_id=verified.id)
    world.group("Ramesh", TOOLROOM, "we changed it to 12 mm")
    report = world.s.scalar(select(KnowledgeItem).where(KnowledgeItem.kind == "learned"))
    assert report.status == "disputed"
    assert world.s.scalar(select(Discrepancy)).resolution is None
    assert "12 mm" in world.messages_to("Vikram")[-1]

    # (c) still 10 mm, report not used
    world.ai.context_seen.clear()
    world.dm("Ramesh", "flange ka size kya hai?")
    answer = world.messages_to("Ramesh")[-1]
    assert "10 mm" in answer and "12 mm" not in answer
    assert not any("12 mm" in seen for seen in world.ai.context_seen[1:])

    # (d) Rev B verified
    world.ai.documents[b"pdf-b"] = _doc(text="Flange size is 12 mm", revision="Rev B")
    world.media("Vikram", world.person("Vikram").chat_id, "document", b"pdf-b")
    world.dm("Ramesh", "flange ka size kya hai?")
    assert "12 mm" not in world.messages_to("Ramesh")[-1]  # uploaded is not verified
    world.tap_button("Vikram", "Verify")
    documents = {d.version: d.status for d in world.s.scalars(select(Document))}
    assert documents == {1: "superseded", 2: "verified"}
    assert world.s.scalar(select(Discrepancy)).resolution

    # (e) 12 mm with the new source
    world.dm("Ramesh", "flange ka size kya hai?")
    answer = world.messages_to("Ramesh")[-1]
    assert "12 mm" in answer and "v2" in answer and "Rev B" in answer
    assert world.task("flange machining").flagged
    assert any("flange machining" in text for text in world.messages_to("Vikram"))
    assert ramesh  # used throughout


def test_d12_chatter_and_safety(world):
    world.enroll_all()
    update = world.group("Mohan", MOLDING, "chai peelo")
    assert world.tg.sent == []
    assert world.event_for(update).state == "done"

    world.script("press pe haath chhil gaya", intent="chatter", safety_category="injury")
    world.group("Mohan", MOLDING, "press pe haath chhil gaya")
    assert "SAFETY" in world.messages_to("Deepak")[-1]
    assert "SAFETY" in world.messages_to("Anil Kapoor")[-1]
    assert world.messages_to("Vikram") == []


def test_d13_evening_rollup(world):
    from app.scheduler import rollup
    world.enroll_all()
    world.make_task("job a", "Ramesh")
    world.make_task("job b", "Suresh")
    world.make_task("job c", "Harish")
    world.script("ho gaya", intent="progress", progress="done")
    world.script("atak gaya", intent="progress", progress="stuck")
    world.dm("Ramesh", "ho gaya")
    world.tap_button("Vikram", "Confirm done")
    world.dm("Suresh", "atak gaya")
    world.tg.sent.clear()

    assert rollup(world.ctx()) == {"done": 1, "pending": 1, "stuck": 1}
    rollup(world.ctx())
    world.s.commit()
    world.pump()
    messages = world.messages_to("Anil Kapoor")
    assert len(messages) == 1 and "job a" in messages[0] and "job b" in messages[0]
