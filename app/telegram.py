"""Thin Bot API client. Tests swap in a fake with the same methods."""
import httpx

from app.config import get_settings


class TelegramError(Exception):
    def __init__(self, status: int, description: str, retry_after: float | None = None):
        super().__init__(f"{status}: {description}")
        self.status = status
        self.retry_after = retry_after

    @property
    def permanent(self) -> bool:
        # 403: blocked or never started the bot. 400: bad chat.
        return self.status in (400, 403)


class TelegramClient:
    def __init__(self) -> None:
        settings = get_settings()
        self.token = settings.telegram_bot_token
        # Telegram itself, or any server with the same Bot API (such as our chat app).
        self.base = settings.telegram_api_base.rstrip("/")
        self.http = httpx.Client(timeout=40)

    def _call(self, method: str, **params) -> dict:
        response = self.http.post(f"{self.base}/bot{self.token}/{method}", json=params)
        body = response.json()
        if not body.get("ok"):
            retry_after = (body.get("parameters") or {}).get("retry_after")
            raise TelegramError(body.get("error_code", response.status_code),
                                body.get("description", ""), retry_after)
        return body["result"]

    def send_message(self, chat_id: int, text: str, buttons: list | None = None) -> None:
        params: dict = {"chat_id": chat_id, "text": text}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [
                [{"text": b["text"], "callback_data": b["data"]} for b in row] for row in buttons
            ]}
        self._call("sendMessage", **params)

    def send_document(self, chat_id: int, file_id: str, caption: str = "") -> None:
        """Re-send a file the bot already received, by its Telegram file_id (no upload)."""
        self._call("sendDocument", chat_id=chat_id, document=file_id, caption=caption[:1024])

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self._call("answerCallbackQuery", callback_query_id=callback_id, text=text)

    def download_file(self, file_id: str) -> bytes:
        info = self._call("getFile", file_id=file_id)
        url = f"{self.base}/file/bot{self.token}/{info['file_path']}"
        response = self.http.get(url)
        response.raise_for_status()
        return response.content

    def get_updates(self, offset: int | None, timeout: int = 25) -> list[dict]:
        return self._call("getUpdates", offset=offset, timeout=timeout)

    def delete_webhook(self) -> None:
        self._call("deleteWebhook")

    def set_webhook(self, url: str, secret: str) -> None:
        self._call("setWebhook", url=url, secret_token=secret)
