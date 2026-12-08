"""A file sent with no caption, then what to do with it as its own message: read together,
as a person means it, within the window the bot reads back for context."""
import pytest

from app.ai.base import DocumentReading
from app.models import Document
from tests.world import TOOLROOM

PO = DocumentReading(title="Purchase order PO-77 from Coolwave", document_key="po-77",
                     text="500 fans, delivery 20 Nov")


def _send_file(world, name="Vikram", content=b"po-77"):
    world.ai.documents[content] = PO
    world.media(name, TOOLROOM, "document", content, file_name="coolwave_po.pdf")


def _file_posts(world):
    return [text for chat, text, _ in world.tg.sent if chat == TOOLROOM and "PO-77" in text]


def test_the_next_message_is_read_as_the_files_instruction(world):
    world.enroll_all()
    _send_file(world)
    assert _file_posts(world) == []  # filed, nothing asked of it yet
    world.group("Vikram", TOOLROOM, "iski important details toolroom group mein bhej do, file ke saath")
    assert len(_file_posts(world)) == 1
    assert any(log.outcome == "file_instruction" for log in world.logs("route"))


def test_an_unrelated_next_message_is_handled_as_usual(world):
    world.enroll_all()
    _send_file(world)
    world.group("Vikram", TOOLROOM, "chai break ke baad milte hain")
    assert _file_posts(world) == []
    assert not any(log.outcome == "file_instruction" for log in world.logs("route"))


def test_only_when_the_file_was_their_last_message(world):
    world.enroll_all()
    _send_file(world)
    world.group("Vikram", TOOLROOM, "chai break ke baad milte hain")
    world.group("Vikram", TOOLROOM, "toolroom group mein bhej do")
    assert _file_posts(world) == []


def test_not_after_the_context_window(world):
    world.enroll_all()
    _send_file(world)
    world.advance(31)
    world.group("Vikram", TOOLROOM, "toolroom group mein bhej do")
    assert _file_posts(world) == []


def test_a_workers_file_goes_to_the_supervisor_with_the_file_to_approve(world):
    world.enroll_all()
    _send_file(world, name="Ramesh")  # Toolroom worker: needs approval
    to_vikram = world.messages_to("Vikram")
    assert any("Ramesh ki file: coolwave_po.pdf" in t for t in to_vikram)  # the file itself (its caption)
    assert any(t.startswith("Approval chahiye: Ramesh ne file bheji") for t in to_vikram)
    assert "approval ke liye" in world.messages_to("Ramesh")[-1]
    assert _file_posts(world) == []  # nothing shared before approval

    # What to do with it, as the next message: kept with the request, supervisor told.
    world.group("Ramesh", TOOLROOM, "iski details toolroom group mein bhej do")
    assert 'kaha: "iski details toolroom group mein bhej do"' in world.messages_to("Vikram")[-1]
    assert _file_posts(world) == []

    world.tap_button("Vikram", "Approve")
    assert len(_file_posts(world)) == 1  # filed and posted, with Vikram's rights
    assert "approve kar di" in world.messages_to("Ramesh")[-1]


def test_a_declined_file_goes_nowhere(world):
    world.enroll_all()
    _send_file(world, name="Ramesh")
    world.tap_button("Vikram", "Decline")
    assert _file_posts(world) == []
    assert "approve nahi ki" in world.messages_to("Ramesh")[-1]
    assert world.ctx().session.scalar(__import__("sqlalchemy").select(__import__("app.models", fromlist=["Document"]).Document)) is None


def test_a_supervisors_own_file_needs_no_approval(world):
    world.enroll_all()
    _send_file(world)  # Vikram, Toolroom supervisor
    assert not any(t.startswith("Approval chahiye") for t in world.messages_to("Anil Kapoor") + world.messages_to("Vikram"))


# ---- the company's own group (chat app): no roles, no approval ----

COMPANY = -2000


@pytest.fixture
def company_group(world, monkeypatch):
    from app.config import get_settings
    from app.models import Group
    world.enroll_all()  # with Telegram-style start links, as everywhere in these tests
    monkeypatch.setattr(get_settings(), "platform", "chatapp")
    world.s.add(Group(company_id=world.company.id, chat_id=str(COMPANY), title="Elza International", team_ids=[]))
    world.s.commit()


def _send_to_company(world, name, caption=None, content=b"po-77"):
    world.ai.documents[content] = PO
    extra = {"caption": caption} if caption else {}
    world.media(name, COMPANY, "document", content, file_name="coolwave_po.pdf", **extra)


def _posts_in(world, chat):
    return [text for c, text, _ in world.tg.sent if c == chat and "PO-77" in text]


def test_a_workers_file_in_the_company_group_needs_no_approval(world, company_group):
    _send_to_company(world, "Ramesh", caption="sabke pass ye file bhej do group mein")
    assert len(_posts_in(world, COMPANY)) == 1  # posted for everyone, at once
    assert not any(t.startswith("Approval chahiye") for t in world.messages_to("Vikram"))
    doc = world.s.scalar(__import__("sqlalchemy").select(Document))
    assert doc.access["team_ids"] == []  # the whole company's


def test_a_workers_file_for_a_team_group_waits_for_that_supervisor(world, company_group):
    _send_to_company(world, "Ramesh")
    world.group("Ramesh", COMPANY, "iski details toolroom group mein bhej do")
    assert _posts_in(world, TOOLROOM) == [] and _posts_in(world, COMPANY) == []  # not before approval
    to_vikram = world.messages_to("Vikram")
    assert any("Ramesh ki file" in t for t in to_vikram)  # the file itself
    assert any(t.startswith("Approval chahiye: Ramesh file") and "Toolroom group" in t for t in to_vikram)
    # Told where they asked: in the company group, by name.
    assert _said_in(world, COMPANY, "Ramesh", "Vikram ka approval maanga hai")

    world.tap_button("Vikram", "Approve")
    posts = _posts_in(world, TOOLROOM)
    assert len(posts) == 1 and "Ramesh" in posts[0]  # names who sent it
    assert _said_in(world, COMPANY, "Ramesh", "approve kar diya")


def _said_in(world, chat, name, words):
    return any(c == chat and t.startswith(name) and words in t for c, t, _ in world.tg.sent)


def test_a_declined_company_group_file_stays_out_of_the_team_group(world, company_group):
    _send_to_company(world, "Ramesh", caption="iski details toolroom group mein bhej do")
    world.tap_button("Vikram", "Decline")
    assert _posts_in(world, TOOLROOM) == []
    assert _said_in(world, COMPANY, "Ramesh", "approve nahi kiya")


def test_a_team_with_nobody_to_approve_is_said_in_the_group(world, company_group):
    from app.models import Membership, Person
    vikram = world.s.scalar(__import__("sqlalchemy").select(Person).where(Person.name == "Vikram"))
    world.s.execute(__import__("sqlalchemy").delete(Membership).where(Membership.person_id == vikram.id))
    anil = world.s.scalar(__import__("sqlalchemy").select(Person).where(Person.is_owner.is_(True)))
    anil.status = "inactive"
    world.s.commit()
    _send_to_company(world, "Ramesh", caption="iski details toolroom group mein bhej do")
    assert _said_in(world, COMPANY, "Ramesh", "koi supervisor nahi mila")
    assert _posts_in(world, TOOLROOM) == []


def test_the_teams_own_supervisor_posts_from_the_company_group_at_once(world, company_group):
    _send_to_company(world, "Vikram", caption="iski details toolroom group mein bhej do")
    assert len(_posts_in(world, TOOLROOM)) == 1
    assert not any(t.startswith("Approval chahiye") for t in world.messages_to("Anil Kapoor"))


def _roleless(world, name="Zara", uid=777):
    from app.models import Person
    world.s.add(Person(company_id=world.company.id, name=name, status="active", telegram_user_id=str(uid),
                       chat_id=str(uid), memberships=[]))
    world.s.commit()
    world.user_ids[name] = uid


def _file_id(world):
    from app.models import Event
    return world.s.scalar(__import__("sqlalchemy").select(Event.file_id).where(Event.kind == "document")
                          .order_by(Event.received_at.desc()).limit(1))


def test_no_role_is_needed_in_the_company_group(world, company_group):
    from app import messages as msg
    _roleless(world)
    world.script("aaj canteen kab khulegi", intent="question", question_type="company")
    world.group("Zara", COMPANY, "aaj canteen kab khulegi")
    assert not any(msg.NO_ROLE in text for _, text, _ in world.tg.sent)


def test_a_question_replying_to_a_file_is_answered_from_it(world, company_group):
    _roleless(world)
    _send_to_company(world, "Ramesh", caption="sabke pass bhej do group mein")
    question = "important details kya hai is file ki"
    world.script(question, intent="question", question_type="company")
    world.group("Zara", COMPANY, question, reply_to_message={"message_id": 1, "document": {"file_id": _file_id(world)}})
    answer = [text for chat, text, _ in world.tg.sent if chat == COMPANY and "500 fans" in text and "Source:" in text]
    assert answer and "abhi verify nahi hua" in answer[-1]


def test_a_team_only_file_is_answered_privately_in_the_company_group(world, company_group):
    _send_file(world)  # Vikram's file in Toolroom: Toolroom only
    world.ai.documents  # (already filed above)
    question = "is file mein kitne fans hain"
    world.script(question, intent="question", question_type="company")
    world.group("Vikram", COMPANY, question, reply_to_message={"message_id": 1, "document": {"file_id": _file_id(world)}})
    assert not [t for c, t, _ in world.tg.sent if c == COMPANY and "Source:" in t]  # not in front of everyone
    assert any("500 fans" in t and "Source:" in t for t in world.messages_to("Vikram"))
