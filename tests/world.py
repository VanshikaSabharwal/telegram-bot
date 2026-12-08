"""A small factory: real database and real pipeline, with a fake Telegram and scripted AI."""
import os
from datetime import datetime, timedelta

from sqlalchemy import select

from app import clock, enrollment, harness, ingest, outbox, scheduler
from app.ai.base import Extraction, TaskDraft
from app.ai.fake import FakeAI, _key
from app.context import Ctx
from app.models import (
    Company, DecisionLog, Event, KnowledgeItem, Outbox, Person, Task, TaskHistory,
)
from app.setup import load_company
from app.telegram import TelegramError

CONFIG = os.path.join(os.path.dirname(__file__), "..", "config", "demo_company.yaml")
TOOLROOM, MOLDING, QC, DISPATCH = -1001, -1002, -1003, -1004


def num(chat_id):
    """Telegram's chat ids are numbers; the code keeps them as text (WhatsApp's are not).
    The fake records numbers, so tests can say `chat < 0` for a group."""
    text = str(chat_id)
    return int(text) if text.lstrip("-").isdigit() else chat_id


class FakeTelegram:
    def __init__(self):
        self.sent: list[tuple[int, str, list | None]] = []
        self.direct_only_failures: dict[int, TelegramError] = {}
        self.callback_answers: list[str] = []
        self.files: dict[str, bytes] = {}
        self.actions: list[tuple[str, str]] = []  # chat app typing indicators
        self.accounts: dict[str, int] = {}  # chat app usernames -> user ids
        self.members: dict[str, list[dict]] = {}  # chat app groups' people, by chat id

    def get_chat_members(self, chat_id):
        if str(chat_id) not in self.members:
            raise TelegramError(400, "Bad Request: chat not found")
        return self.members[str(chat_id)]

    def send_chat_action(self, chat_id, action="typing"):
        self.actions.append((num(chat_id), action))

    def resolve_username(self, username):
        if username.lower() not in self.accounts:
            raise TelegramError(400, "Bad Request: user not found")
        return {"id": self.accounts[username.lower()], "is_bot": False, "username": username.lower()}

    def send_message(self, chat_id, text, buttons=None):
        chat_id = num(chat_id)
        failure = self.direct_only_failures.get(chat_id) or self.direct_only_failures.get(str(chat_id))
        if failure:
            raise failure
        self.sent.append((chat_id, text, buttons))

    def answer_callback(self, callback_id, text=""):
        self.callback_answers.append(text)

    def download_file(self, file_id):
        return self.files[file_id]


class World:
    def __init__(self, session, ai=None):
        self.s = session
        self.ai = ai or FakeAI()
        self.tg = FakeTelegram()
        self.company = load_company(session, CONFIG, self.ai)
        # The replay cases are written for the brief's one-tap confirmation; the demo config
        # has since moved assignments and term changes to auto. Tests that want auto set it.
        policy = dict(self.company.policy)
        policy["confirmation"] = {**policy["confirmation"], "assignment": "one_tap", "term_change": "one_tap"}
        self.company.policy = policy
        session.commit()
        self.next_update = 1000
        self.next_message = 1
        self.user_ids: dict[str, int] = {}

    # roster
    def person(self, name: str) -> Person:
        return self.s.scalar(select(Person).where(
            Person.company_id == self.company.id, Person.name == name
        ))

    def uid(self, name: str) -> int:
        return self.user_ids.setdefault(name, 500 + len(self.user_ids))

    def enroll(self, *names: str) -> None:
        for name in names:
            person = self.person(name)
            link = enrollment.create_link(self.s, person)
            self.s.commit()
            self.dm(name, f"/start {link.split('start=')[1]}", raw=True)
            enrollment.approve(self.s, self.person(name))
            self.s.commit()
        self.pump()
        self.tg.sent.clear()

    def enroll_all(self) -> None:
        self.enroll("Anil Kapoor", "Vikram", "Deepak", "Ramesh", "Suresh", "Mohan", "Geeta", "Harish")

    # inputs
    def _update(self, body: dict) -> dict:
        self.next_update += 1
        return {"update_id": self.next_update, **body}

    def _message(self, name, chat_id, chat_type, **extra) -> dict:
        self.next_message += 1
        return {"message_id": self.next_message, "from": {"id": self.uid(name)},
                "chat": {"id": chat_id, "type": chat_type}, **extra}

    def deliver(self, update: dict, times: int = 1) -> None:
        for _ in range(times):
            ingest.save_update(self.s, update)
        self.pump()

    def dm(self, name, text, raw=False, **extra) -> dict:
        uid = self.uid(name)
        update = self._update({"message": self._message(name, uid, "private", text=text, **extra)})
        self.deliver(update)
        return update

    def group(self, name, chat_id, text, **extra) -> dict:
        update = self._update({"message": self._message(name, chat_id, "supergroup", text=text, **extra)})
        self.deliver(update)
        return update

    def media(self, name, chat_id, kind, content: bytes, times=1, **extra) -> dict:
        file_id = f"file-{self.next_update}"
        self.tg.files[file_id] = content
        field = {"voice": {"voice": {"file_id": file_id, "file_size": len(content), "mime_type": "audio/ogg"}},
                 "photo": {"photo": [{"file_id": file_id, "file_size": len(content)}]},
                 "video": {"video": {"file_id": file_id, "file_size": extra.pop("file_size", len(content)),
                                     "mime_type": "video/mp4"}},
                 "document": {"document": {"file_id": file_id, "file_size": len(content),
                                           "file_name": extra.pop("file_name", "drawing.pdf"),
                                           "mime_type": extra.pop("mime_type", "application/pdf")}}}[kind]
        chat_id = num(chat_id)
        chat_type = "private" if chat_id > 0 else "supergroup"
        update = self._update({"message": self._message(name, chat_id, chat_type, **field, **extra)})
        self.deliver(update, times)
        return update

    def tap(self, name, button_data: str) -> None:
        update = self._update({"callback_query": {
            "id": f"cb{self.next_update}", "from": {"id": self.uid(name)}, "data": button_data,
            "message": {"message_id": 1, "chat": {"id": self.uid(name), "type": "private"}},
        }})
        self.deliver(update)

    def tap_button(self, name, label: str = "Confirm") -> None:
        """Press the newest button with this label in the person's DMs."""
        chat = num(self.person(name).chat_id)
        for chat_id, _, buttons in reversed(self.tg.sent):
            if chat_id == chat and buttons:
                for row in buttons:
                    for button in row:
                        if button["text"] == label:
                            return self.tap(name, button["data"])
        raise AssertionError(f"no {label} button for {name}")

    # scripts
    def script(self, text: str, **fields) -> None:
        self.ai.classifications[_key(text)] = Extraction(**fields)

    def tomorrow(self, hour=18) -> str:
        return (self.now() + timedelta(days=1)).replace(hour=hour, minute=0, tzinfo=None).isoformat()

    def now(self) -> datetime:
        return clock.now(self.s)

    def pump(self) -> None:
        harness.process_pending(self.s, self.ai, self.tg)
        outbox.drain(self.s, self.tg)

    def tick(self) -> None:
        scheduler.tick(self.s, self.ai)
        outbox.drain(self.s, self.tg)

    def advance(self, minutes: float) -> None:
        clock.advance(self.s, minutes)
        self.s.commit()

    def ctx(self) -> Ctx:
        return Ctx(self.s, self.ai, self.s.get(Company, self.company.id))

    # outputs
    def messages_to(self, name) -> list[str]:
        chat = num(self.person(name).chat_id)
        return [text for chat_id, text, _ in self.tg.sent if chat_id == chat]

    def tasks(self) -> list[Task]:
        self.s.expire_all()
        return list(self.s.scalars(select(Task).where(Task.company_id == self.company.id)))

    def task(self, title: str) -> Task:
        return next(t for t in self.tasks() if t.title == title)

    def history(self, task: Task) -> list[str]:
        return [h.event_type for h in self.s.scalars(
            select(TaskHistory).where(TaskHistory.task_id == task.id).order_by(TaskHistory.at)
        )]

    def event_for(self, update: dict) -> Event:
        return self.s.scalar(select(Event).where(Event.update_id == str(update["update_id"])))

    def logs(self, step: str) -> list[DecisionLog]:
        return list(self.s.scalars(select(DecisionLog).where(DecisionLog.step == step)))

    def make_task(self, title, assignee, assigner="Vikram", deadline=None) -> Task:
        """A confirmed, delivered task created through the real flow."""
        text = f"make {title}"
        self.script(text, intent="task_assignment", tasks=[TaskDraft(
            title=title, assignee_name=assignee, deadline_iso=deadline or self.tomorrow())])
        self.group(assigner, TOOLROOM, text)
        self.tap_button(assigner)
        return self.task(title)

    def add_knowledge(self, text: str, status="verified", **access) -> KnowledgeItem:
        from app.access import label
        item = KnowledgeItem(
            company_id=self.company.id, kind="reference", text=text, status=status,
            embedding=self.ai.embed([text])[0], access=label(**access), created_at=self.now(),
        )
        self.s.add(item)
        self.s.commit()
        return item
