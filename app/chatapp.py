"""Our own chat app, where this bot is the built-in assistant. The app speaks Telegram's Bot
API, so this is the Telegram client pointed at the app, plus what only the app offers:
a typing indicator while the bot works, and listing a group's members and admins, which is
where people's team roles come from (see roster.py). The assistant may message anyone first."""
from app.config import get_settings
from app.telegram import TelegramClient


class ChatAppClient(TelegramClient):
    def __init__(self) -> None:
        super().__init__()
        self.base = get_settings().chat_app_url.rstrip("/")

    def send_chat_action(self, chat_id: str, action: str = "typing") -> None:
        self._call("sendChatAction", chat_id=chat_id, action=action)

    def get_chat_members(self, chat_id: str) -> list[dict]:
        """A group's people: [{"user": {...}, "status": "administrator" | "member"}]."""
        return self._call("getChatMembers", chat_id=chat_id)

    def resolve_username(self, username: str) -> dict:
        """{"id", "first_name", "username", ...} for a person's account. A 400 TelegramError
        means there is no such person."""
        return self._call("resolveUsername", username=username)
