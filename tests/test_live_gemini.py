"""Real Gemini calls, run on demand: pytest -m live. Needs GEMINI_API_KEY in .env."""
import pytest

from app.ai.base import ClassifyInput
from app.ai.gemini import GeminiAI
from app.models import EMBEDDING_DIM

pytestmark = pytest.mark.live


def _input(text, role="supervisor"):
    return ClassifyInput(
        text=text, sender_role=role, chat_kind="group", today_iso="2026-10-30 (Friday)",
        team_names=["Toolroom", "Molding"], people_names=["Ramesh", "Suresh"],
        safety_categories=["injury", "fire or smoke", "machine hazard"],
        question_categories=["finance"],
    )


def test_assignment():
    value = GeminiAI().classify(_input("Ramesh, kal tak 500 blades")).value
    assert value.intent == "task_assignment"
    assert value.tasks[0].assignee_name == "Ramesh"
    assert value.tasks[0].deadline_iso.startswith("2026-10-31")


def test_unclear_assignment_is_not_guessed():
    value = GeminiAI().classify(_input("kisi ko bol do mould dekhne ko")).value
    assert value.intent == "task_assignment"
    assert not value.tasks[0].assignee_name and not value.tasks[0].deadline_iso


def test_safety_in_casual_chat():
    assert GeminiAI().classify(_input("press pe haath chhil gaya", "worker")).value.safety_category == "injury"


def test_chatter():
    assert GeminiAI().classify(_input("chai peelo", "worker")).value.intent == "chatter"


def test_restricted_category():
    assert GeminiAI().classify(_input("company ka profit kitna tha?", "worker")).value.question_category == "finance"


LEDGER = [
    {"id": "t2", "text": "wire cutting | assigned to Ramesh | assigned by Vikram on Wed 02 Sep 2026 10:00 AM "
                         "| status done and confirmed | due Thu 03 Sep 2026 06:00 PM"},
    {"id": "t3", "text": "blade grinding | assigned to Suresh | assigned by Vikram on Thu 03 Sep 2026 11:00 AM "
                         "| status done and confirmed | due Fri 04 Sep 2026 06:00 PM"},
    {"id": "t4", "text": "die polish | assigned to Ramesh | assigned by Vikram on Fri 04 Sep 2026 09:30 AM "
                         "| status done and confirmed | due Sat 05 Sep 2026 06:00 PM"},
    {"id": "old", "text": "jig repair | assigned to Suresh | assigned by Vikram on Wed 03 Sep 2025 10:00 AM "
                          "| status done and confirmed | due Thu 04 Sep 2025 06:00 PM"},
]


def _ledger_ids(question):
    value = GeminiAI().answer(question, LEDGER, "Hinglish", "Vikram", complete=True,
                              today_iso="2026-11-02 (Monday)").value
    assert value.sufficient
    return set(value.used_ids)


def test_assigned_on_a_day_means_that_day_only():
    assert _ledger_ids("3 Sept ko konsa task assign hua tha?") == {"t3"}


def test_due_on_a_day_is_the_deadline():
    assert _ledger_ids("3 Sept ke liye konsa task tha?") == {"t2"}


def test_assigned_since_a_day_is_a_range():
    assert _ledger_ids("3 Sept se ab tak kaun se task assign hue?") == {"t3", "t4"}


def test_embedding_dimension():
    assert len(GeminiAI().embed(["flange size"])[0]) == EMBEDDING_DIM
