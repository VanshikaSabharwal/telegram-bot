from app.ai.base import AIProvider, AIResult
from app.config import get_settings


def get_ai() -> AIProvider:
    if get_settings().ai_provider == "fake":
        from app.ai.fake import FakeAI
        return FakeAI()
    from app.ai.gemini import GeminiAI
    return GeminiAI()
