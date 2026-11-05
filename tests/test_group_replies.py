"""Group replies (question 5): task status lines and answers when the bot is addressed."""
from app import messages as msg
from tests.world import MOLDING, TOOLROOM


def _group_posts(world, chat_id):
    return [text for chat, text, _ in world.tg.sent if chat == chat_id]


def _policy(world, **group_replies):
    company = world.s.get(type(world.company), world.company.id)
    company.policy = {**company.policy, "group_replies": group_replies}
    world.s.commit()


def test_confirmed_task_is_posted_in_its_group_without_buttons(world):
    world.enroll_all()
    world.make_task("die polish", "Harish")
    posts = [(text, buttons) for chat, text, buttons in world.tg.sent if chat == TOOLROOM]
    assert len(posts) == 1
    assert "die polish" in posts[0][0] and "Harish" in posts[0][0] and not posts[0][1]
    assert _group_posts(world, MOLDING) == []


def test_nothing_is_posted_before_the_tap(world):
    world.enroll_all()
    world.script("Harish, kal tak polish", intent="task_assignment", tasks=[{
        "title": "polish", "assignee_name": "Harish", "deadline_iso": world.tomorrow()}])
    world.group("Vikram", TOOLROOM, "Harish, kal tak polish")
    assert _group_posts(world, TOOLROOM) == []


def test_task_given_by_dm_is_posted_in_the_assignees_team_group(world):
    """Deepak supervises Molding; from his DM he gives Mohan (Molding) a task."""
    world.enroll_all()
    world.script("dm job", intent="task_assignment", tasks=[{
        "title": "mould check", "assignee_name": "Mohan", "deadline_iso": world.tomorrow()}])
    world.dm("Deepak", "dm job")
    assert world.task("mould check")
    posts = _group_posts(world, MOLDING)
    assert len(posts) == 1 and "mould check" in posts[0] and "Kisne diya: Deepak" in posts[0]
    assert _group_posts(world, TOOLROOM) == []
    assert "mould check" in world.messages_to("Deepak")[-1] and "mould check" in world.messages_to("Mohan")[-1]

    # The group saw it, so a question there may answer about it.
    world.script("kya kaam hai?", intent="question", question_type="task")
    world.ai.context_seen.clear()
    world.group("Mohan", MOLDING, "@demo_bot kya kaam hai?")
    assert any("mould check" in seen for seen in world.ai.context_seen)


def test_supervisor_cannot_assign_or_see_another_teams_work(world):
    """Vikram supervises Toolroom only: no task for Mohan (Molding), and Molding's tasks
    stay out of his answers."""
    world.enroll_all()
    world.script("dm job", intent="task_assignment", tasks=[{
        "title": "mould check", "assignee_name": "Mohan", "deadline_iso": world.tomorrow()}])
    world.dm("Vikram", "dm job")
    assert world.tasks() == [] and world.messages_to("Mohan") == []

    world.script("molding job", intent="task_assignment", tasks=[{
        "title": "press setup", "assignee_name": "Mohan", "deadline_iso": world.tomorrow()}])
    world.dm("Deepak", "molding job")
    assert world.task("press setup")
    world.script("saare kaam batao", intent="question", question_type="task")
    world.ai.context_seen.clear()
    world.dm("Vikram", "saare kaam batao")
    assert not any("press setup" in seen for seen in world.ai.context_seen)


def test_task_given_by_dm_stays_private_when_dm_tasks_is_off(world):
    _policy(world, task_updates=True, dm_tasks=False)
    world.enroll_all()
    world.script("dm job", intent="task_assignment", tasks=[{
        "title": "private job", "assignee_name": "Harish", "deadline_iso": world.tomorrow()}])
    world.dm("Vikram", "dm job")
    assert world.task("private job")
    assert not any(chat < 0 for chat, _, _ in world.tg.sent)


def test_reassignment_and_completion_are_posted(world):
    world.enroll_all()
    task = world.make_task("press repair", "Ramesh")
    world.tg.sent.clear()
    world.script("Suresh ko do", intent="correction", correction_kind="terms", new_assignee_name="Suresh")
    world.ai.picks["suresh ko do"] = "press repair"
    world.group("Vikram", TOOLROOM, "Suresh ko do")
    world.tap_button("Vikram")
    assert any("Badlaav" in text and "Suresh" in text for text in _group_posts(world, TOOLROOM))

    world.script("ho gaya", intent="progress", progress="done")
    world.dm("Suresh", "ho gaya")
    world.tap_button("Vikram", "Confirm done")
    assert world.task(task.title).status == "closed"
    assert _group_posts(world, TOOLROOM)[-1] == msg.GROUP_TASK_CLOSED.format(title="press repair", assignee="Suresh")


def test_task_updates_off_keeps_the_group_silent(world):
    _policy(world, task_updates=False, answers=False)
    world.enroll_all()
    world.make_task("die polish", "Harish")
    assert _group_posts(world, TOOLROOM) == []


def test_mentioned_question_is_answered_in_the_group_when_everyone_there_may_see_it(world):
    world.enroll_all()
    world.add_knowledge("Flange size is 10 mm", team_ids=[world.person("Vikram").memberships[0].team_id])
    world.s.commit()
    world.script("flange ka size kya hai?", intent="question", question_type="company")
    world.group("Ramesh", TOOLROOM, "@demo_bot flange ka size kya hai?")
    posts = _group_posts(world, TOOLROOM)
    assert len(posts) == 1 and posts[0].startswith("Ramesh: Flange size is 10 mm")
    assert world.messages_to("Ramesh") == []


def test_reply_to_the_bot_counts_as_asking(world):
    world.enroll_all()
    world.add_knowledge("Shift starts at 9")
    world.s.commit()
    world.script("shift kab?", intent="question", question_type="company")
    world.group("Ramesh", TOOLROOM, "shift kab?",
                reply_to_message={"message_id": 1, "from": {"id": 9, "is_bot": True, "username": "demo_bot"}})
    assert _group_posts(world, TOOLROOM)[0].startswith("Ramesh: Shift starts at 9")


def test_unaddressed_question_stays_silent(world):
    _policy(world, task_updates=True, answers=True, answers_without_mention=False)
    world.enroll_all()
    world.add_knowledge("Shift starts at 9")
    world.s.commit()
    world.script("shift kab?", intent="question", question_type="company")
    world.group("Ramesh", TOOLROOM, "shift kab?")
    assert world.tg.sent == []


def test_unaddressed_question_is_answered_when_allowed(world):
    _policy(world, task_updates=True, answers=True, answers_without_mention=True)
    world.enroll_all()
    world.add_knowledge("Shift starts at 9")
    world.s.commit()
    world.script("shift kab?", intent="question", question_type="company")
    world.group("Ramesh", TOOLROOM, "shift kab?")
    assert _group_posts(world, TOOLROOM)[0].startswith("Ramesh: Shift starts at 9")


def test_answer_others_in_the_group_may_not_see_goes_by_dm(world):
    world.enroll_all()
    world.add_knowledge("Supplier rate is Rs 40 per kg", min_role="supervisor")
    world.s.commit()
    world.script("supplier rate?", intent="question", question_type="company")
    world.group("Vikram", TOOLROOM, "@demo_bot supplier rate?")
    assert _group_posts(world, TOOLROOM) == [msg.GROUP_SEE_DM.format(name="Vikram")]
    assert world.messages_to("Vikram")[-1].startswith("Supplier rate is Rs 40 per kg")


def test_refusal_and_no_answer_look_the_same_in_the_group(world):
    world.enroll_all()
    world.script("profit kitna?", intent="question", question_type="company", question_category="finance")
    world.group("Ramesh", TOOLROOM, "@demo_bot profit kitna?")
    world.script("paint ka rang?", intent="question", question_type="company")
    world.group("Ramesh", TOOLROOM, "@demo_bot paint ka rang?")
    note = msg.GROUP_SEE_DM.format(name="Ramesh")
    assert _group_posts(world, TOOLROOM) == [note, note]
    assert world.messages_to("Ramesh") == [msg.DENIED, msg.NO_KNOWLEDGE]
    assert "Rs 42 lakh" not in " ".join(text for _, text, _ in world.tg.sent)


def test_answers_off_keeps_the_group_silent(world):
    _policy(world, task_updates=True, answers=False)
    world.enroll_all()
    world.add_knowledge("Shift starts at 9")
    world.s.commit()
    world.script("shift kab?", intent="question", question_type="company")
    world.group("Ramesh", TOOLROOM, "@demo_bot shift kab?")
    assert world.tg.sent == []


def test_owner_assignment_tells_the_teams_supervisor(world):
    world.enroll_all()
    world.script("owner job", intent="task_assignment", tasks=[{
        "title": "mould check", "assignee_name": "Mohan", "deadline_iso": world.tomorrow()}])
    world.dm("Anil Kapoor", "owner job")
    assert world.task("mould check")
    notice = world.messages_to("Deepak")[-1]
    assert notice.startswith("Owner ne aapki team ko naya kaam diya hai")
    assert "Kaam: mould check" in notice and "Kisko: Mohan" in notice and "Team: Molding" in notice
    assert "Kisne diya: Anil Kapoor (Owner)" in notice
    assert not any("Owner ne" in text for text in world.messages_to("Vikram"))  # Toolroom's supervisor


def test_supervisor_assignment_sends_no_owner_notice(world):
    world.enroll_all()
    world.script("sup job", intent="task_assignment", tasks=[{
        "title": "press setup", "assignee_name": "Mohan", "deadline_iso": world.tomorrow()}])
    world.dm("Deepak", "sup job")
    assert not any(text.startswith("Owner ne") for _, text, _ in world.tg.sent)


def test_owner_sets_status_of_any_task(world):
    world.enroll_all()
    world.script("sup job", intent="task_assignment", tasks=[{
        "title": "press setup", "assignee_name": "Mohan", "deadline_iso": world.tomorrow()}])
    world.dm("Deepak", "sup job")

    world.script("Mohan ka press setup atak gaya", intent="progress", progress="stuck")
    world.ai.picks["mohan ka press setup atak gaya"] = "press setup"
    world.dm("Anil Kapoor", "Mohan ka press setup atak gaya")
    assert world.task("press setup").status == "blocked"
    assert "Status: Atka hua" in world.messages_to("Mohan")[-1]

    world.script("Mohan ka press setup ho gaya", intent="progress", progress="done")
    world.ai.picks["mohan ka press setup ho gaya"] = "press setup"
    world.dm("Anil Kapoor", "Mohan ka press setup ho gaya")
    assert world.task("press setup").status == "closed"
    ack = world.messages_to("Anil Kapoor")[-1]
    assert ack.startswith(msg.OWNER_STATUS_SET) and "Status: Poora ho gaya" in ack


def test_supervisor_cannot_set_another_persons_status(world):
    world.enroll_all()
    world.script("sup job", intent="task_assignment", tasks=[{
        "title": "press setup", "assignee_name": "Mohan", "deadline_iso": world.tomorrow()}])
    world.dm("Deepak", "sup job")
    world.script("press setup ho gaya", intent="progress", progress="done")
    world.ai.picks["press setup ho gaya"] = "press setup"
    world.dm("Deepak", "press setup ho gaya")
    assert world.task("press setup").status == "confirmed"


def test_new_task_reaches_only_the_assignee_owner_and_group(world):
    """No other worker hears of it by DM, not even one with the admin flag."""
    world.enroll_all()
    harish = world.person("Harish")  # a Toolroom worker who is also an admin
    harish.is_admin = True
    world.s.commit()
    world.script("Ramesh, kal tak blades", intent="task_assignment", tasks=[{
        "title": "blades", "assignee_name": "Ramesh", "deadline_iso": world.tomorrow()}])
    world.group("Vikram", TOOLROOM, "Ramesh, kal tak blades")
    assert world.task("blades")
    dms = {chat for chat, _, _ in world.tg.sent if chat > 0}
    # Vikram gave it, so he hears back personally too, with the "just tell me" line.
    assert dms == {world.person("Ramesh").chat_id, world.person("Anil Kapoor").chat_id,
                   world.person("Vikram").chat_id}
    assert world.messages_to("Vikram")[-1].endswith(msg.TASK_HELP)
    group = _group_posts(world, TOOLROOM)
    assert len(group) == 1 and msg.TASK_HELP not in group[0]
    assert not any(buttons for chat, _, buttons in world.tg.sent if chat < 0)

    world.tg.sent.clear()
    world.script("haan kar dunga", intent="progress", progress="accepted")
    world.dm("Ramesh", "haan kar dunga")
    told = {chat for chat, _, _ in world.tg.sent if chat > 0}
    workers = {world.person(n).chat_id for n in ("Harish", "Suresh", "Mohan", "Geeta")}
    assert world.person("Vikram").chat_id in told and not told & workers


def _toolroom_note(world):
    item = world.add_knowledge("Coolwave order: 100 fans by 15 Nov",
                               team_ids=[world.person("Vikram").memberships[0].team_id])
    world.s.commit()
    return item


def test_other_team_question_gets_a_clear_reply_that_reveals_nothing(world):
    """Mohan works only in Molding. In the Molding group he hears what this group gets,
    in the same words whether or not Toolroom holds such a record (brief 3.3)."""
    world.enroll_all()
    world.script("coolwave order?", intent="question", question_type="company")
    world.group("Mohan", MOLDING, "@demo_bot coolwave order?")
    without = _group_posts(world, MOLDING)[-1]
    _toolroom_note(world)
    world.group("Mohan", MOLDING, "@demo_bot coolwave order?")
    with_record = _group_posts(world, MOLDING)[-1]
    assert with_record == without == msg.GROUP_ANSWER.format(
        name="Mohan", answer=msg.NO_KNOWLEDGE_IN_GROUP.format(role="Molding ke worker", teams="Molding"))
    assert "100 fans" not in " ".join(t for _, t, _ in world.tg.sent)


def test_someone_with_access_is_sent_to_their_own_group(world):
    """Suresh works in Toolroom and Molding: he may see it, the Molding group may not."""
    world.enroll_all()
    _toolroom_note(world)
    world.script("coolwave order?", intent="question", question_type="company")
    world.group("Suresh", MOLDING, "@demo_bot coolwave order?")
    reply = _group_posts(world, MOLDING)[-1]
    assert reply == msg.GROUP_ANSWER.format(name="Suresh", answer=msg.ASK_IN_OWN_GROUP.format(teams="Toolroom"))
    assert "100 fans" not in reply

    world.group("Suresh", TOOLROOM, "@demo_bot coolwave order?")
    assert "100 fans" in _group_posts(world, TOOLROOM)[-1]


def _po(world, sender, caption):
    from app.models import Document
    from tests.test_demo import _doc
    world.ai.documents[b"po"] = _doc(key="po-1147", title="Coolwave PO", text="100 fans by 15 Nov")
    world.media(sender, world.person(sender).chat_id, "document", b"po", caption=caption)
    return world.s.query(Document).one()


def test_document_goes_only_to_teams_the_sender_may_share_into(world):
    """A Toolroom supervisor who is only a worker in Molding asks for both groups."""
    from app.models import Membership
    world.enroll_all()
    vikram = world.person("Vikram")
    molding = next(t for t in world.ctx().teams() if t.name == "Molding")
    world.s.add(Membership(company_id=world.company.id, person_id=vikram.id, team_id=molding.id, role="worker"))
    world.s.commit()
    world.s.expire_all()

    document = _po(world, "Vikram", "share it in both toolroom and modling group")
    stored = [t for t in world.messages_to("Vikram") if t.startswith("Document save ho gaya")][-1]
    assert "Kin teams ke liye: Toolroom" in stored and "Share nahi kiya: Molding" in stored
    assert "Aap Molding ke worker hain, supervisor nahi." in stored
    toolroom = next(t for t in world.ctx().teams() if t.name == "Toolroom")
    assert document.access["team_ids"] == [toolroom.id]

    world.tg.sent.clear()
    world.tap("Vikram", f"d:{document.id}:verify")
    assert any(t.startswith("Naya verified document") for t in _group_posts(world, TOOLROOM))
    assert _group_posts(world, MOLDING) == []
    assert "Toolroom group mein bata diya gaya hai" in world.messages_to("Vikram")[-1]


def test_owner_may_share_a_document_into_any_named_team(world):
    world.enroll_all()
    document = _po(world, "Anil Kapoor", "toolroom aur molding dono mein share karo")
    stored = [t for t in world.messages_to("Anil Kapoor") if t.startswith("Document save ho gaya")][-1]
    assert "Kin teams ke liye: Molding, Toolroom" in stored and "Share nahi kiya" not in stored
    assert len(document.access["team_ids"]) == 2
