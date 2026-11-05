"""Deterministic provider for tests and for running without a key. Tests script the
answers; unscripted text is chatter."""
import hashlib
import math
import re

from app.ai.base import (
    AIResult, Answer, ClarifyResult, ClassifyInput, Conflict, DocumentReading, Extraction,
    DocNotice, ImageReading, Pick, Rewrite, SupervisorReply, TaskDraft, TaskIds, VideoReading,
)
from app.models import EMBEDDING_DIM


def _key(text: str) -> str:
    return " ".join(text.lower().split())


class FakeAI:
    def __init__(self) -> None:
        self.classifications: dict[str, Extraction] = {}
        self.transcripts: dict[bytes, str] = {}
        self.images: dict[bytes, ImageReading] = {}
        self.videos: dict[bytes, VideoReading] = {}
        self.documents: dict[bytes, DocumentReading] = {}
        self.clarifications: dict[str, ClarifyResult] = {}
        self.picks: dict[str, str] = {}
        self.same_tasks: dict[str, str] = {}  # new task title -> title of the open task it repeats
        self.conflicts: dict[str, Conflict] = {}
        self.rewrites: dict[str, str] = {}
        self.supervisor_replies: dict[str, SupervisorReply] = {}
        self.doc_notices: dict[str, DocNotice] = {}
        self.fail_classify: Exception | None = None
        # Everything that entered a model's context, for leak tests.
        self.context_seen: list[str] = []
        self.answer_calls: list[dict] = []

    def classify(self, data: ClassifyInput, tier: int = 1) -> AIResult[Extraction]:
        if self.fail_classify:
            raise self.fail_classify
        self.context_seen.append(data.text)
        value = self.classifications.get(_key(data.text), Extraction(intent="chatter"))
        return AIResult(value, "fake", tier, 1, 0.0)

    def transcribe(self, audio: bytes, mime_type: str, names: list[str]) -> AIResult[str]:
        return AIResult(self.transcripts.get(audio, ""), "fake")

    def read_image(self, image: bytes, mime_type: str, today_iso: str) -> AIResult[ImageReading]:
        return AIResult(self.images.get(image, ImageReading(readable=False)), "fake")

    def read_video(
        self, video: bytes, mime_type: str, names: list[str], today_iso: str
    ) -> AIResult[VideoReading]:
        return AIResult(self.videos.get(video, VideoReading(readable=False)), "fake")

    def read_document(self, content: bytes, mime_type: str, filename: str) -> AIResult[DocumentReading]:
        return AIResult(self.documents.get(content, DocumentReading(readable=False)), "fake")

    def resolve_clarification(
        self, drafts: list[TaskDraft], question: str, reply: str, today_iso: str
    ) -> AIResult[ClarifyResult]:
        return AIResult(self.clarifications.get(_key(reply), ClarifyResult(related=False)), "fake")

    def pick(self, text: str, options: list[dict]) -> AIResult[Pick]:
        self.context_seen.append(str(options))
        ids = {o["id"] for o in options}
        scripted = self.picks.get(_key(text))
        # A scripted title selects by title, so tests need not know generated ids.
        for option in options:
            if scripted and scripted.lower() in str(option).lower():
                return AIResult(Pick(id=option["id"]), "fake")
        if len(ids) == 1 and scripted is None:
            return AIResult(Pick(id=next(iter(ids))), "fake")
        return AIResult(Pick(id=None), "fake")

    def same_task(self, new_task: str, tasks: list[dict]) -> AIResult[Pick]:
        self.context_seen.append(str(tasks))
        scripted = self.same_tasks.get(_key(new_task))
        match = next((t["id"] for t in tasks if scripted and scripted.lower() == t["title"].lower()), None)
        return AIResult(Pick(id=match), "fake")

    def rewrite_info(self, old_text: str, correction: str) -> AIResult[Rewrite]:
        return AIResult(Rewrite(text=self.rewrites.get(_key(correction), correction)), "fake")

    def document_notice(
        self, instruction: str, document_text: str, team_names: list[str], today_iso: str
    ) -> AIResult[DocNotice]:
        scripted = self.doc_notices.get(_key(instruction))
        if scripted:
            return AIResult(scripted, "fake")
        lowered = instruction.lower()
        named = [t for t in team_names if t.lower() in lowered]
        return AIResult(DocNotice(post=bool(named) or "group" in lowered, team_names=named), "fake")

    def read_supervisor_reply(self, request: str, reply: str) -> AIResult[SupervisorReply]:
        return AIResult(self.supervisor_replies.get(_key(reply), SupervisorReply()), "fake")

    def detect_conflict(self, claim: str, items: list[dict]) -> AIResult[Conflict]:
        self.context_seen.append(str(items))
        return AIResult(self.conflicts.get(_key(claim), Conflict()), "fake", 2)

    def affected_tasks(self, old_text: str, new_text: str, tasks: list[dict]) -> AIResult[TaskIds]:
        words = set(re.findall(r"\w{3,}", f"{old_text} {new_text}".lower()))
        ids = [t["id"] for t in tasks if words & set(re.findall(r"\w{3,}", t["title"].lower()))]
        return AIResult(TaskIds(ids=ids), "fake")

    def answer(
        self, question: str, records: list[dict], style: str, asker: str = "", history: list[str] = (),
        complete: bool = False, today_iso: str = "",
    ) -> AIResult[Answer]:
        self.context_seen.append(str(records))
        self.answer_calls.append({"question": question, "asker": asker, "history": list(history)})
        if not records:
            return AIResult(Answer(sufficient=False), "fake")
        best = records[0]
        return AIResult(Answer(answer=best["text"], used_ids=[best["id"]], sufficient=True), "fake")

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    @staticmethod
    def _vector(text: str) -> list[float]:
        """Bag-of-words hashing, so shared words score as similar."""
        vector = [0.0] * EMBEDDING_DIM
        for word in re.findall(r"\w+", text.lower()):
            vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % EMBEDDING_DIM] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]
