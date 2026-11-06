"""The chat platform this deployment talks to, chosen by the PLATFORM setting."""
from app.config import get_settings


def get_client():
    if get_settings().platform == "whatsapp":
        from app.whatsapp import WhatsAppClient
        return WhatsAppClient()
    from app.telegram import TelegramClient
    return TelegramClient()


def is_whatsapp() -> bool:
    return get_settings().platform == "whatsapp"
