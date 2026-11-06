"""WhatsApp through Periskope, with the same methods as TelegramClient so the outbox and
harness need not know which platform they talk to. https://docs.periskope.app

Periskope sends asynchronously (POST /message/send queues it). WhatsApp has no inline
buttons, so supports_buttons is False and the outbox turns buttons into numbered lines
(see app/choices.py)."""
import logging
import mimetypes
from urllib.parse import urlparse

import httpx

from app.config import get_settings
from app.telegram import TelegramError

log = logging.getLogger("whatsapp")

API = "https://api.periskope.app/v1"
CAPTION_LIMIT = 4000


def to_chat_id(value: str) -> str:
    """Periskope wants "<digits>@c.us" for a person and "<id>@g.us" for a group."""
    value = str(value).strip().lstrip("+")
    return value if "@" in value else f"{value}@c.us"


class WhatsAppClient:
    supports_buttons = False

    def __init__(self) -> None:
        settings = get_settings()
        self.phone = settings.periskope_phone.lstrip("+")
        self.http = httpx.Client(timeout=40, headers={
            "Authorization": f"Bearer {settings.periskope_api_key}", "x-phone": self.phone,
        })
        self.media = httpx.Client(timeout=60, follow_redirects=True)  # never carries the API key

    def _post(self, path: str, **body) -> dict:
        response = self.http.post(API + path, json=body)
        if response.status_code >= 400:
            retry_after = response.headers.get("retry-after")
            raise TelegramError(response.status_code, response.text[:300],
                                float(retry_after) if retry_after and retry_after.isdigit() else None)
        return response.json() if response.content else {}

    def send_message(self, chat_id: str, text: str, buttons: list | None = None) -> None:
        # Buttons were already turned into numbered lines by the outbox.
        self._post("/message/send", chat_id=to_chat_id(chat_id), message=text[:CAPTION_LIMIT])

    def send_document(self, chat_id: str, file_id: str, caption: str = "") -> None:
        """file_id is the media URL Periskope gave for the file when it came in."""
        path = urlparse(file_id).path
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        kind = "image" if mime.startswith("image/") else "video" if mime.startswith("video/") else "document"
        self._post("/message/send", chat_id=to_chat_id(chat_id), message=caption[:CAPTION_LIMIT],
                   media={"type": kind, "url": file_id, "mimetype": mime,
                          "filename": path.rsplit("/", 1)[-1] or "file"})

    def download_file(self, file_id: str) -> bytes:
        """Incoming media is a URL (media.path). With Media Privacy on, it carries its own
        signed token; Periskope's own host also gets the API key."""
        client = self.http if urlparse(file_id).hostname == "api.periskope.app" else self.media
        response = client.get(file_id)
        if response.status_code >= 400:
            raise TelegramError(response.status_code, f"media download failed: {response.text[:200]}")
        return response.content

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        """No popups on WhatsApp: the tap's result is said in the chat instead. The adapter
        puts the chat id in front of the callback id."""
        chat_id = callback_id.split("|", 1)[0]
        if text and chat_id:
            self.send_message(chat_id, text)

    # Telegram-only calls, kept so shared code never breaks.
    def get_updates(self, offset=None, timeout: int = 25) -> list[dict]:
        return []

    def delete_webhook(self) -> None:
        pass
