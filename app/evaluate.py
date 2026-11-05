"""Replay a labelled set through the model and report accuracy per field. The numbers
are measurements, not targets (decision 7). Run: python -m app.evaluate <yaml>"""
import sys
from datetime import date, timedelta
from pathlib import Path

import yaml

from app.ai import get_ai
from app.ai.base import ClassifyInput

PEOPLE = ["Ramesh", "Suresh", "Harish", "Mohan", "Vikram", "Deepak", "Geeta"]
TEAMS = ["Toolroom", "Molding", "QC", "Dispatch"]
SAFETY = ["injury", "fire or smoke", "machine hazard", "gas or electrical problem"]


def run(path: str) -> int:
    ai = get_ai()
    today = date.today()
    cases = yaml.safe_load(Path(path).read_text())
    failures = 0
    for case in cases:
        text = case.get("text")
        if "audio" in case:
            text = ai.transcribe(Path(case["audio"]).read_bytes(), "audio/ogg", PEOPLE).value
        got = ai.classify(ClassifyInput(
            text=text, sender_role=case.get("role", "worker"), chat_kind="group",
            today_iso=today.strftime("%Y-%m-%d (%A)"), team_names=TEAMS, people_names=PEOPLE,
            safety_categories=SAFETY, question_categories=["finance"],
        )).value
        task = got.tasks[0] if got.tasks else None
        deadline = None
        if task and task.deadline_iso:
            deadline = (date.fromisoformat(task.deadline_iso[:10]) - today).days
        actual = {"intent": got.intent, "assignee": task.assignee_name if task else None, "deadline": deadline,
                  "safety": got.safety_category, "category": got.question_category}
        wrong = {k: (v, actual[k]) for k, v in case["expect"].items() if actual[k] != v}
        failures += bool(wrong)
        print(f"{'ok  ' if not wrong else 'MISS'} {text!r} {wrong or ''}")
    print(f"{len(cases) - failures}/{len(cases)} correct")
    return failures


if __name__ == "__main__":
    sys.exit(1 if run(sys.argv[1]) else 0)
