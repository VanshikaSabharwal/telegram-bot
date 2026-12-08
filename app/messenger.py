"""The chat platform this deployment talks to, chosen by the PLATFORM setting: our own chat
app by default, or WhatsApp (Periskope) or Telegram."""
from app.config import get_settings


def get_client():
    platform = get_settings().platform
    if platform == "whatsapp":
        from app.whatsapp import WhatsAppClient
        return WhatsAppClient()
    if platform == "telegram":
        from app.telegram import TelegramClient
        return TelegramClient()
    from app.chatapp import ChatAppClient
    return ChatAppClient()


def is_whatsapp() -> bool:
    return get_settings().platform == "whatsapp"


def is_chat_app() -> bool:
    return get_settings().platform not in ("whatsapp", "telegram")
