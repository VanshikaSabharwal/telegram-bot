"""Demo cases through the whole pipeline with real Gemini; only Telegram is fake.
Run with: pytest -m live tests/test_live_e2e.py"""
import io

import pytest
from fpdf import FPDF
from PIL import Image, ImageDraw
from sqlalchemy import select

from app import messages as msg
from app.ai.gemini import GeminiAI
from app.models import Discrepancy, Document, InfoItem, KnowledgeItem, ReviewItem
from tests.world import MOLDING, TOOLROOM, World

pytestmark = pytest.mark.live


@pytest.fixture
def live(session):
    world = World(session, GeminiAI())
    world.enroll_all()
    return world


def drawing(revision: str, size: str) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=14)
    pdf.cell(0, 10, f"Part drawing: Fan Flange FF-200, {revision}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 10, f"Flange size: {size} mm. Material: mild steel.", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def whiteboard() -> bytes:
    image = Image.new("RGB", (900, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.text((40, 60), "Ramesh - polish die", fill="black", font_size=48)
    draw.text((40, 180), "Suresh - check press", fill="black", font_size=48)
    out = io.BytesIO()
    image.save(out, "JPEG")
    return out.getvalue()


def test_assignment_progress_completion(live):
    live.group("Vikram", TOOLROOM, "Ramesh, kal tak 500 blades")
    assert live.tasks() == []
    live.tap_button("Vikram")
    task = live.tasks()[0]
    assert task.assignee_id == live.person("Ramesh").id and "500" in task.title + (task.quantity or "")
    live.dm("Ramesh", "shuru kar diya")
    assert live.tasks()[0].status == "in_progress"
    live.dm("Ramesh", "ho gaya")
    assert live.tasks()[0].status == "done_pending"
    live.tap_button("Vikram", "Confirm done")
    assert live.tasks()[0].status == "closed"


def test_unclear_assignment(live):
    live.group("Vikram", TOOLROOM, "kisi ko bol do mould dekhne ko")
    assert live.tasks() == [] and live.messages_to("Vikram")[-1] == msg.ASK_ASSIGNEE_AND_DEADLINE
    live.dm("Vikram", "Suresh, kal shaam tak")
    live.tap_button("Vikram")
    assert live.tasks()[0].assignee_id == live.person("Suresh").id


def test_corrections(live):
    live.group("Vikram", TOOLROOM, "Ramesh, press repair Saturday tak karna hai")
    live.tap_button("Vikram")
    live.group("Vikram", TOOLROOM, "Suresh, mould cleaning kal tak kar do")
    live.tap_button("Vikram")
    live.group("Vikram", TOOLROOM, "press repair Ramesh nahi, Suresh ko do")
    live.tap_button("Vikram")
    press = next(t for t in live.tasks() if "press" in t.title.lower())
    assert press.assignee_id == live.person("Suresh").id
    assert "ab aapke paas nahi" in live.messages_to("Ramesh")[-1]

    live.group("Ramesh", TOOLROOM, "mould cleaning Ramesh ko de do")
    cleaning = next(t for t in live.tasks() if "clean" in t.title.lower())
    assert cleaning.assignee_id == live.person("Suresh").id
    assert live.s.scalars(select(ReviewItem)).all()


def test_cross_team_and_correction(live):
    live.group("Vikram", TOOLROOM, "Mould M-17 ready, Friday tak molding ke liye")
    live.tap_button("Vikram")
    assert any("Friday" in m for m in live.messages_to("Mohan")) and live.messages_to("Geeta") == []
    live.group("Vikram", TOOLROOM, "actually Thursday, not Friday")
    live.tap_button("Vikram")
    items = live.s.scalars(select(InfoItem)).all()
    assert len(items) == 1 and "thursday" in items[0].text.lower()
    assert "Sudhar" in live.messages_to("Mohan")[-1]


def test_restricted_question(live):
    live.dm("Ramesh", "company ka profit kitna tha?")
    assert live.messages_to("Ramesh")[-1] == msg.DENIED
    live.dm("Anil Kapoor", "company ka profit kitna tha?")
    assert "42" in live.messages_to("Anil Kapoor")[-1]


def test_document_conflict(live):
    chat = live.person("Vikram").chat_id
    live.media("Vikram", chat, "document", drawing("Rev A", "10"), file_name="flange.pdf")
    live.tap_button("Vikram", "Verify")
    live.dm("Ramesh", "flange ka size kya hai?")
    answer = live.messages_to("Ramesh")[-1]
    assert "10" in answer and "v1" in answer

    live.group("Ramesh", TOOLROOM, "flange ka size we changed it to 12 mm")
    assert live.s.scalar(select(Discrepancy)) is not None
    live.dm("Ramesh", "flange ka size kya hai?")
    assert "12" not in live.messages_to("Ramesh")[-1].split("Source")[0]

    live.media("Vikram", chat, "document", drawing("Rev B", "12"), file_name="flange_revb.pdf")
    live.tap_button("Vikram", "Verify")
    assert {d.version: d.status for d in live.s.scalars(select(Document))} == {1: "superseded", 2: "verified"}
    live.dm("Ramesh", "flange ka size kya hai?")
    assert "12" in live.messages_to("Ramesh")[-1]


def test_chatter_and_safety(live):
    live.group("Mohan", MOLDING, "chai peelo")
    assert live.tg.sent == []
    live.group("Mohan", MOLDING, "press pe haath chhil gaya")
    assert "SAFETY" in live.messages_to("Deepak")[-1] and "SAFETY" in live.messages_to("Anil Kapoor")[-1]


def test_whiteboard_and_forward(live):
    live.media("Vikram", TOOLROOM, "photo", whiteboard())
    assert live.tasks() == []
    live.tap_button("Vikram")
    assert len(live.tasks()) == 2

    live.group("Ramesh", TOOLROOM, "Assign press repair to Suresh", forward_origin={"type": "user"})
    assert len(live.tasks()) == 2
