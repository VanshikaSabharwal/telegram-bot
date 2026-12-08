"""Company Knowledge & Memory (brief section 4). Captured automatically, believed only
after authorized verification. Labels are set at write time and inherited by everything
derived; text inside a file is stored and searched, and never drives an action."""
import difflib
import hashlib
import re
from pathlib import Path

from sqlalchemy import select

from app import access, messages as msg, outbox
from app.ai.base import Extraction
from app.config import get_settings
from app.context import Ctx
from app.messenger import is_chat_app
from sqlalchemy import or_

from app.models import (Discrepancy, Document, Event, Group, KnowledgeItem, PendingAction, Person, ReviewItem,
                        Task, Team)
from app.tasks import OPEN, ask_in_place, group_team, history

CHUNK_CHARS = 900
SIMILAR_DISTANCE = 0.15


def store_original(company_id: str, content: bytes, filename: str) -> tuple[str, str]:
    """Content-addressed, so the original is never overwritten."""
    digest = hashlib.sha256(content).hexdigest()
    directory = Path(get_settings().file_storage_dir) / company_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{digest}{Path(filename).suffix[:10]}"
    if not path.exists():
        path.write_bytes(content)
    return str(path), digest


def chunk(text: str) -> list[str]:
    chunks, current = [], ""
    pieces = [p[i:i + CHUNK_CHARS] for p in text.split("\n") for i in range(0, max(len(p), 1), CHUNK_CHARS)]
    for paragraph in pieces:
        if current and len(current) + len(paragraph) > CHUNK_CHARS:
            chunks.append(current.strip())
            current = ""
        current += paragraph + "\n"
    if current.strip():
        chunks.append(current.strip())
    return chunks


def verifiers(ctx: Ctx, owner_team_id: str | None, item_access: dict) -> list[Person]:
    """People allowed to verify who may also see the item."""
    return [p for p in ctx.active_people()
            if access.can_verify(ctx.policy, p, owner_team_id) and access.can_see(p, item_access)]


def _earlier_version(ctx: Ctx, key: str, reading, uploader: Person) -> Document | None:
    """The model may name a part differently on each read, so an exact key match is
    tried first, then a match against documents the uploader can see."""
    documents = [d for d in ctx.session.scalars(select(Document).where(
        Document.company_id == ctx.company.id).order_by(Document.version.desc()))
        if access.can_see(uploader, d.access)]
    exact = next((d for d in documents if d.document_key == key), None)
    if exact or not documents:
        return exact
    latest = {d.document_key: d for d in reversed(documents)}
    result = ctx.ai.pick(f"{reading.title}\n{reading.text[:500]}",
                         [{"id": d.id, "title": d.title} for d in latest.values()])
    ctx.log("match_document", "matched" if result.value.id else "new", result=result)
    return next((d for d in latest.values() if d.id == result.value.id), None)


def teams_named(ctx: Ctx, text: str | None) -> list[Team]:
    """Teams a caption names ("toolroom aur molding group mein share karo"), allowing a
    misspelling ("modling")."""
    words = re.findall(r"[a-z]+", (text or "").lower())
    return [team for team in ctx.teams()
            if team.name.lower() in (text or "").lower()
            or difflib.get_close_matches(team.name.lower(), words, n=1, cutoff=0.75)]


def share_teams(ctx: Ctx, uploader: Person, named: list[Team], default: str | None) -> tuple[list[str], list[Team]]:
    """Which named teams this upload may go to, and which it may not. Upload is not publishing
    (brief 4.3): a supervisor shares into teams they supervise, the owner into any."""
    if not named:
        return ([default] if default else []), []
    allowed = {t.id for t in ctx.teams()} if uploader.is_owner else access.supervised_team_ids(uploader)
    shared = [t.id for t in named if t.id in allowed]
    return (shared or ([default] if default else [])), [t for t in named if t.id not in allowed]


def _refusal(uploader: Person, team: Team) -> str:
    role = next((m.role for m in uploader.memberships if m.team_id == team.id), None)
    why = (msg.DOC_REFUSED_WHY.format(team=team.name, role=role) if role
           else msg.DOC_REFUSED_NOT_MEMBER.format(team=team.name))
    return msg.DOC_REFUSED.format(team=team.name, why=why)


def _team_names(ctx: Ctx, label: dict) -> str:
    ids = set(label.get("team_ids") or [])
    return ", ".join(sorted(t.name for t in ctx.teams() if t.id in ids)) or msg.DOC_NO_TEAM


def intake_document(ctx: Ctx, content: bytes, mime_type: str, filename: str, uploader: Person,
                    owner_team_id: str | None, doc_access: dict | None = None,
                    refused: list[Team] = ()) -> Document | None:
    digest = hashlib.sha256(content).hexdigest()
    same_file = next((d for d in ctx.session.scalars(select(Document).where(
        Document.company_id == ctx.company.id, Document.sha256 == digest, Document.status != "superseded",
    )) if access.can_see(uploader, d.access)), None)
    if same_file:
        outbox.queue(ctx.session, ctx.company.id, uploader,
                     msg.DOC_DUPLICATE.format(title=same_file.title, version=same_file.version),
                     f"doc-dup:{same_file.id}:{ctx.event.id if ctx.event else digest}")
        return same_file
    result = ctx.ai.read_document(content, mime_type, filename)
    ctx.log("read_document", "read" if result.value.readable else "unreadable", result=result)
    reading = result.value
    if not reading.readable or not reading.text.strip():
        return None
    file_ref, digest = store_original(ctx.company.id, content, filename)
    key = (reading.document_key or Path(filename).stem).strip().lower()
    previous = _earlier_version(ctx, key, reading, uploader)
    if previous:
        key = previous.document_key
    label = doc_access or access.label([owner_team_id] if owner_team_id else [])
    document = Document(
        company_id=ctx.company.id, title=reading.title or filename, document_key=key,
        file_ref=file_ref, sha256=digest, mime_type=mime_type,
        version=previous.version + 1 if previous else 1, revision_label=reading.revision,
        uploader_id=uploader.id, owner_team_id=owner_team_id, access=label, status="reported",
        supersedes_id=previous.id if previous else None,
        source_event_id=ctx.event.id if ctx.event else None, created_at=ctx.now,
    )
    ctx.session.add(document)
    ctx.session.flush()
    chunks = chunk(reading.text)
    vectors = ctx.ai.embed(chunks)
    for text, vector in zip(chunks, vectors, strict=True):
        ctx.session.add(KnowledgeItem(
            company_id=ctx.company.id, kind="reference", text=text, embedding=vector,
            status="reported", access=label, document_id=document.id,
            source_event_ids=ctx.sources, created_at=ctx.now,
        ))
    if ctx.person is uploader or (ctx.person and ctx.person.id == uploader.id):
        outbox.queue(ctx.session, ctx.company.id, uploader,
                     msg.DOC_STORED.format(title=document.title, version=document.version,
                                           teams=_team_names(ctx, label),
                                           refused="".join(_refusal(uploader, t) for t in refused)),
                     f"doc-stored:{document.id}")
    text = msg.DOC_VERIFY_PROMPT.format(title=document.title, version=document.version)
    people = verifiers(ctx, owner_team_id, label)
    if not people:
        ctx.session.add(ReviewItem(
            company_id=ctx.company.id, kind="no_verifier", person_id=uploader.id, access=label,
            text=f"No one can verify {document.title}", created_at=ctx.now,
        ))
    for person in people:
        outbox.queue(ctx.session, ctx.company.id, person, text, f"doc-verify:{document.id}:{person.id}",
                     [[{"text": "Verify", "data": f"d:{document.id}:verify"}]], "confirm")
    return document


DOC_TEXT_LIMIT = 15000  # characters of the document the notice model reads


def _document_text(ctx: Ctx, document: Document) -> str:
    items = ctx.session.scalars(select(KnowledgeItem).where(KnowledgeItem.document_id == document.id)
                                .order_by(KnowledgeItem.created_at))
    return "\n".join(i.text for i in items)[:DOC_TEXT_LIMIT]


def document_text(ctx: Ctx, document: Document) -> str:
    return _document_text(ctx, document)


def replied_document(ctx: Ctx) -> Document | None:
    """The filed document a message replies to ("is file mein kya important hai?" sent as a
    reply to the file), or None."""
    reply = ((ctx.event.raw.get("message") or {}).get("reply_to_message") or {}) if ctx.event else {}
    file_id = (reply.get("document") or {}).get("file_id")
    if not file_id:
        return None
    source = ctx.session.scalar(select(Event).where(
        Event.company_id == ctx.company.id, Event.file_id == str(file_id),
    ).order_by(Event.received_at.desc()).limit(1))
    if source is None:
        return None
    conditions = [Document.source_event_id == source.id]
    if source.file_ref:
        conditions.append(Document.file_ref == source.file_ref)
    return ctx.session.scalar(select(Document).where(Document.company_id == ctx.company.id, or_(*conditions))
                              .order_by(Document.created_at.desc()).limit(1))


def in_company_group(ctx: Ctx) -> bool:
    """Chat app: the message is in the company's own group (mapped, with no team). There
    are no roles there: everyone is equal, and everything posted is for the whole company."""
    event = ctx.event
    if not is_chat_app() or event is None or event.chat_type not in ("group", "supergroup"):
        return False
    group = ctx.session.scalar(select(Group).where(Group.chat_id == event.chat_id))
    return group is not None and group.company_id == ctx.company.id and not group.team_ids


def _shareable_teams(ctx: Ctx, person: Person) -> list[Team]:
    """Where this person may post a document: the owner anywhere, a supervisor their teams."""
    allowed = None if person.is_owner else access.supervised_team_ids(person)
    return [t for t in ctx.teams() if allowed is None or t.id in allowed]


def handle_caption(ctx: Ctx, document: Document, caption: str, file_id: str | None,
                   company_wide: bool = False) -> bool:
    """What the caption asks done with the file: "toolroom group mein bata do", "group pe is
    pdf ki important dates daal do". No team named: the one team they supervise, or the
    group it was sent in; with a choice, ask which group and what to say. Returns False
    when the words ask nothing of the file, so they can be handled as a normal message.
    company_wide: sent in the company's own group, where it is already everyone's: with no
    team named it is posted in the company group itself, with no approval. A team's group is
    that team's: unless the sender may post there, its supervisor approves first."""
    if not caption:
        return False
    result = ctx.ai.document_notice(caption, _document_text(ctx, document), [t.name for t in ctx.teams()],
                                    ctx.today_iso)
    notice = result.value
    ctx.log("document_notice", "post" if notice.post else "keep", result=result)
    if not notice.post:
        return False
    allowed = _shareable_teams(ctx, ctx.person)
    named = [t for name in notice.team_names for t in teams_named(ctx, name)] or teams_named(ctx, caption)
    if named and company_wide:
        from app import doc_approval  # it uses this module
        for team in dict.fromkeys(t for t in named if t not in allowed):
            doc_approval.request_share(ctx, document, team, file_id, caption, notice)
        teams = [t for t in dict.fromkeys(named) if t in allowed]
    elif named:
        refused = [t for t in named if t not in allowed]
        just_stored = ctx.event is not None and document.source_event_id == ctx.event.id
        if refused and not just_stored:  # a new file's "saved" message already said so
            outbox.queue(ctx.session, ctx.company.id, ctx.person, msg.DOC_SHARE_REFUSED.format(
                reasons="".join(_refusal(ctx.person, t) for t in refused)), f"doc-refused:{ctx.event.id}")
        teams = [t for t in named if t in allowed]
    elif company_wide:  # "sabke pass bhej do": the company group is everyone
        share_document(ctx, document, [], file_id, caption, notice, extra_chat_ids=[ctx.event.chat_id])
        return True
    elif (here := group_team(ctx)) and any(t.id == here for t in allowed):
        teams = [t for t in allowed if t.id == here]
    elif len(allowed) == 1:
        teams = allowed
    elif not allowed:
        outbox.queue(ctx.session, ctx.company.id, ctx.person, msg.DOC_SHARE_NO_TEAM, f"doc-noteam:{ctx.event.id}")
        return True
    else:
        _ask_which_group(ctx, document, caption, file_id, allowed)
        return True
    if teams:
        share_document(ctx, document, [t.id for t in teams], file_id, caption, notice)
    return True


def _ask_which_group(ctx: Ctx, document: Document, caption: str, file_id: str | None, options: list[Team]) -> None:
    pending = PendingAction(
        company_id=ctx.company.id, kind="doc_share", state="clarifying", requester_id=ctx.person.id,
        payload={"document_id": document.id, "file_id": file_id, "caption": caption,
                 "options": [t.name for t in options]},
        source_event_ids=ctx.sources, created_at=ctx.now,
    )
    ctx.session.add(pending)
    ctx.session.flush()
    question = msg.ASK_WHICH_GROUP.format(title=document.title, options=", ".join(t.name for t in options))
    chat_id = ask_in_place(ctx, question, f"ask-group:{pending.id}")
    pending.payload = {**pending.payload, "question": question, "ask_chat_id": chat_id}
    ctx.log("clarify", "asked", "which group for document")


def continue_doc_share(ctx: Ctx, pending: PendingAction, text: str) -> bool:
    """The answer to "kis group mein bhejna hai": its teams, and anything more to say,
    which joins the original instruction. False if no group is named, so the message is
    handled as anything else."""
    allowed = _shareable_teams(ctx, ctx.person)
    teams = [t for t in teams_named(ctx, text) if t in allowed]
    if not teams:
        return False
    document = ctx.session.get(Document, pending.payload["document_id"])
    pending.state = "applied"
    if document is None:
        return True
    instruction = f"{pending.payload.get('caption', '')}\n{text}".strip()
    result = ctx.ai.document_notice(instruction, _document_text(ctx, document), [t.name for t in ctx.teams()],
                                    ctx.today_iso)
    ctx.log("document_notice", "post", result=result)
    share_document(ctx, document, [t.id for t in teams], pending.payload.get("file_id"), instruction, result.value)
    return True


def share_document(ctx: Ctx, document: Document, team_ids: list[str], file_id: str | None,
                   caption: str, notice=None, extra_chat_ids: list[str] = (),
                   sender: Person | None = None) -> None:
    """Posts to each team's group: a notice drawn from the document when one was asked for
    (heading, points, source), and the file itself unless only its content was wanted. A
    file saved earlier is opened to the team too, so later questions there can use it.
    sender: who the posts name, when not ctx.person (a worker's file a supervisor approved)."""
    sender_name = (sender or ctx.person).name
    label = dict(document.access or {})
    teams = set(label.get("team_ids") or [])
    if teams and not set(team_ids) <= teams:  # empty means company-wide already
        label["team_ids"] = sorted(teams | set(team_ids))
        document.access = label
        for item in ctx.session.scalars(select(KnowledgeItem).where(KnowledgeItem.document_id == document.id)):
            item.access = {**(item.access or {}), "team_ids": label["team_ids"]}
    status = msg.DOC_STATUS_VERIFIED if document.status == "verified" else msg.DOC_STATUS_UNVERIFIED
    card = msg.DOC_SHARED_CARD.format(title=document.title, version=document.version, sender=sender_name,
                                      status=status)
    points = [re.sub(r"^\s*(?:[-•*]|\d+[.)])\s+", "", p).strip() for p in (notice.points if notice else [])]
    points = [p for p in points if p]
    text = None
    if points:
        text = msg.DOC_NOTICE.format(heading=(notice.heading or document.title).strip(),
                                     points="\n".join(msg.ANSWER_POINT.format(point=p) for p in points),
                                     sender=sender_name, title=document.title, version=document.version,
                                     status=status)
    elif caption:
        card += "\n\n" + msg.DOC_SHARED_SAID.format(sender=sender_name, text=caption)
    attach = file_id and (not points or notice.attach_file)
    posted = []
    event_id = ctx.event.id if ctx.event else ""
    for group in ctx.session.scalars(select(Group).where(Group.company_id == ctx.company.id)):
        if not set(group.team_ids or []) & set(team_ids) and group.chat_id not in extra_chat_ids:
            continue
        key = f"doc-share:{document.id}:{group.chat_id}:{event_id}"
        if text:
            outbox.queue_group(ctx.session, ctx.company.id, group.chat_id, text, f"{key}:notice")
        if attach:
            outbox.queue_group_document(ctx.session, ctx.company.id, group.chat_id, file_id, card, key)
        elif not text:
            outbox.queue_group(ctx.session, ctx.company.id, group.chat_id, card, key)
        posted.append(group.title or str(group.chat_id))
    if posted:
        done = msg.DOC_SHARED_DONE.format(title=document.title, groups=", ".join(dict.fromkeys(posted)))
        outbox.queue(ctx.session, ctx.company.id, ctx.person, f"{done}\n\n{text}" if text else done,
                     f"doc-shared:{document.id}:{event_id}")
    ctx.log("document", "shared" if posted else "no_group", ", ".join(posted))


def verify_document(ctx: Ctx, document: Document, actor: Person) -> None:
    """Authority is checked by the caller. Marks earlier versions superseded, closes any
    discrepancy they carried, and flags open tasks that mention the document."""
    document.status = "verified"
    items = list(ctx.session.scalars(select(KnowledgeItem).where(KnowledgeItem.document_id == document.id)))
    for item in items:
        item.status, item.verified_by, item.verified_at = "verified", actor.id, ctx.now

    earlier = list(ctx.session.scalars(select(Document).where(
        Document.company_id == ctx.company.id, Document.document_key == document.document_key,
        Document.id != document.id, Document.version < document.version,
        Document.status != "superseded",
    )))
    for old in earlier:
        old.status = "superseded"
        old_items = list(ctx.session.scalars(select(KnowledgeItem).where(KnowledgeItem.document_id == old.id)))
        for item in old_items:
            item.status = "superseded"
        discrepancies = ctx.session.scalars(select(Discrepancy).where(
            Discrepancy.company_id == ctx.company.id, Discrepancy.resolution.is_(None),
            Discrepancy.verified_item_id.in_([i.id for i in old_items] or [""]),
        ))
        for discrepancy in discrepancies:
            discrepancy.resolution = "superseded_by_document"
            report = ctx.session.get(KnowledgeItem, discrepancy.report_item_id)
            report.status = "superseded"  # the file is the evidence, not the chat remark

    if earlier:
        old_text = "\n".join(i.text for i in ctx.session.scalars(select(KnowledgeItem).where(
            KnowledgeItem.document_id.in_([d.id for d in earlier]))))
        _flag_tasks(ctx, document, actor, old_text, "\n".join(i.text for i in items))
    ctx.log("verify", "verified", document.title)
    groups = _announce_document(ctx, document)
    outbox.queue(ctx.session, ctx.company.id, actor, msg.DOC_VERIFIED.format(
        title=document.title, version=document.version, teams=_team_names(ctx, document.access),
        groups=msg.DOC_VERIFIED_GROUPS.format(groups=", ".join(groups)) if groups else ""),
        f"doc-verified:{document.id}")


def _announce_document(ctx: Ctx, document: Document) -> list[str]:
    """Each group of the teams it was shared with hears it is there to ask about. Only when
    every member there may see it: a role-restricted file is not announced."""
    label = document.access or {}
    teams = set(label.get("team_ids") or [])
    if not teams or label.get("restricted") or label.get("min_role", "worker") != "worker" \
            or not ctx.policy.group_replies.task_updates:
        return []
    uploader = ctx.session.get(Person, document.uploader_id)
    text = msg.DOC_GROUP_NOTICE.format(title=document.title, version=document.version,
                                       uploader=uploader.name if uploader else "-")
    posted = []
    for group in ctx.session.scalars(select(Group).where(Group.company_id == ctx.company.id)):
        if set(group.team_ids or []) and set(group.team_ids) <= teams:
            outbox.queue_group(ctx.session, ctx.company.id, group.chat_id, text,
                               f"doc-group:{document.id}:{group.chat_id}")
            posted.append(group.title or str(group.chat_id))
    return list(dict.fromkeys(posted))


def _flag_tasks(ctx: Ctx, document: Document, actor: Person, old_text: str, new_text: str) -> None:
    """Flags open tasks affected by the revision. The model only proposes ids; each is
    checked against this company's open tasks."""
    tasks = list(ctx.session.scalars(select(Task).where(Task.company_id == ctx.company.id, Task.status.in_(OPEN))))
    if not tasks:
        return
    result = ctx.ai.affected_tasks(old_text, new_text, [{"id": t.id, "title": f"{t.title} {t.description}"} for t in tasks])
    ctx.log("flag_tasks", f"{len(result.value.ids)} flagged", result=result)
    for task in tasks:
        if task.id not in result.value.ids:
            continue
        task.flagged = True
        history(ctx, task, "flagged_by_document", after={"document_id": document.id}, actor=actor)
        notice = msg.TASK_FLAGGED_BY_DOC.format(doc=document.title, title=task.title)
        people = {p.id: p for p in ctx.supervisors_of(task.team_id)}
        people[task.assignee_id] = ctx.session.get(Person, task.assignee_id)
        for person in people.values():
            if access.can_see_task(person, task) and access.can_see(person, document.access):
                outbox.queue(ctx.session, ctx.company.id, person, notice, f"docflag:{document.id}:{task.id}:{person.id}")


def _source_label(ctx: Ctx) -> dict:
    """A learned item inherits its source: the group's team, or a private DM."""
    team = group_team(ctx)
    if team:
        return access.label([team])
    return access.label(sorted(access.team_ids(ctx.person)), "supervisor", allow_people=[ctx.person.id])


def record_fact(ctx: Ctx, ext: Extraction) -> KnowledgeItem:
    text = ext.fact_text or ctx.event.text or ""
    vector = ctx.ai.embed([text])[0]
    label = _source_label(ctx)
    similar = next((i for i in ctx.session.scalars(
        select(KnowledgeItem).where(
            KnowledgeItem.company_id == ctx.company.id, KnowledgeItem.kind == "learned",
            KnowledgeItem.status.in_(("reported", "disputed")),
            KnowledgeItem.embedding.cosine_distance(vector) < SIMILAR_DISTANCE,
        )
    ) if i.access == label), None)  # a claim only counts as a repeat within its own audience
    if similar:
        # Repetition flags a candidate for review. It never verifies one.
        similar.repeat_count += 1
        similar.source_event_ids = [*similar.source_event_ids, *ctx.sources]
        ctx.log("learned", "repeat", f"count {similar.repeat_count}")
        return similar
    item = KnowledgeItem(
        company_id=ctx.company.id, kind="learned", text=text, embedding=vector, status="reported",
        access=label, source_event_ids=ctx.sources, created_at=ctx.now,
    )
    ctx.session.add(item)
    ctx.session.flush()
    _check_conflict(ctx, item, vector)
    ctx.log("learned", item.status)
    return item


def _check_conflict(ctx: Ctx, item: KnowledgeItem, vector: list[float]) -> None:
    candidates = list(ctx.session.scalars(
        select(KnowledgeItem).where(
            KnowledgeItem.company_id == ctx.company.id, KnowledgeItem.status == "verified",
        ).order_by(KnowledgeItem.embedding.cosine_distance(vector)).limit(5)
    ))
    if not candidates:
        return
    result = ctx.ai.detect_conflict(item.text, [{"id": c.id, "text": c.text} for c in candidates])
    ctx.log("conflict_check", "conflict" if result.value.conflicts else "none", result=result)
    target = next((c for c in candidates if c.id == result.value.item_id), None)
    if not result.value.conflicts or target is None:
        return
    item.status = "disputed"
    document = ctx.session.get(Document, target.document_id) if target.document_id else None
    owner_team = document.owner_team_id if document else group_team(ctx)
    people = verifiers(ctx, owner_team, target.access)
    discrepancy = Discrepancy(
        company_id=ctx.company.id, verified_item_id=target.id, report_item_id=item.id,
        raised_to=[p.id for p in people], created_at=ctx.now,
    )
    ctx.session.add(discrepancy)
    ctx.session.flush()
    source = f"{document.title} v{document.version}" if document else "verified item"
    notice = msg.DISCREPANCY.format(name=ctx.person.name, claim=item.text, verified=target.text[:300], source=source)
    for person in people:
        outbox.queue(ctx.session, ctx.company.id, person, notice, f"disc:{discrepancy.id}:{person.id}", category="review")


def pending_for(ctx: Ctx, person: Person) -> list[KnowledgeItem]:
    """Review list: reported learned items this person may see and verify. Disputed ones
    are excluded; those resolve through a verified document."""
    rows = ctx.session.scalars(select(KnowledgeItem).where(
        KnowledgeItem.company_id == ctx.company.id, KnowledgeItem.kind == "learned",
        KnowledgeItem.status == "reported",
    ).order_by(KnowledgeItem.repeat_count.desc(), KnowledgeItem.created_at))
    return [i for i in rows if access.can_see(person, i.access) and any(
        access.can_verify(ctx.policy, person, team) for team in (i.access.get("team_ids") or [None])
    )]


def verify_learned(ctx: Ctx, item: KnowledgeItem, actor: Person) -> None:
    item.status, item.verified_by, item.verified_at = "verified", actor.id, ctx.now
    ctx.log("verify", "verified", item.id)


def search(ctx: Ctx, person: Person, query: str, limit: int = 6) -> list[KnowledgeItem]:
    """Gate 1. Permitted ids are computed in code first, and only those are ranked, so
    a forbidden record cannot reach a model context. Verified only (POC boundary 4.2)."""
    rows = ctx.session.execute(select(KnowledgeItem.id, KnowledgeItem.access).where(
        KnowledgeItem.company_id == ctx.company.id, KnowledgeItem.status == "verified",
    )).all()
    permitted = [row.id for row in rows if access.can_see(person, row.access)]
    if not permitted:
        return []
    vector = ctx.ai.embed([query])[0]
    return list(ctx.session.scalars(
        select(KnowledgeItem).where(KnowledgeItem.id.in_(permitted))
        .order_by(KnowledgeItem.embedding.cosine_distance(vector)).limit(limit)
    ))
