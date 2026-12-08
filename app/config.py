from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", ".env.local"), extra="ignore")

    database_url: str = "postgresql+psycopg://sme:sme@localhost:5433/sme"
    telegram_bot_token: str = ""
    telegram_bot_username: str = ""
    telegram_webhook_secret: str = ""
    telegram_api_base: str = "https://api.telegram.org"
    admin_api_key: str = "change-me"

    # Where the bot runs. "chatapp" (default): our own chat app, where it is the built-in
    # assistant; it uses the Telegram settings above, with the app's SYSTEM_BOT_TOKEN as the
    # token. "whatsapp": Periskope. "telegram": Telegram itself.
    platform: str = "chatapp"
    chat_app_url: str = "http://localhost:8100"
    # Chat app: the company it serves (needed only when the database holds more than one),
    # and the username of its owner. Everyone else's roles come from groups (app/roster.py).
    chat_app_company_id: str = ""
    chat_app_owner: str = ""

    # periskope details
    periskope_api_key: str = ""
    periskope_phone: str = ""          # bot ka WhatsApp number, jaise "919876543210"
    whatsapp_webhook_secret: str = ""


    ai_provider: str = "gemini"  # gemini | fake
    gemini_api_key: str = ""
    # Model choice is open decision 1, so these are settings, not code.
    gemini_model_tier1: str = "gemini-2.5-flash"
    gemini_model_tier2: str = "gemini-3.1-pro-preview"
    gemini_model_embedding: str = "gemini-embedding-001"
    # USD per 1M tokens, used only to estimate cost in the decision log.
    price_tier1_input: float = 0.30
    price_tier1_output: float = 2.50
    price_tier2_input: float = 1.25
    price_tier2_output: float = 10.0

    file_storage_dir: str = "var/files"
    max_download_bytes: int = 20 * 1024 * 1024  # Telegram standard Bot API cap
    # Sent inline, and base64 must fit Gemini's 20 MB request limit.
    max_video_bytes: int = 14 * 1024 * 1024
    demo_clock: bool = True
    worker_poll_seconds: float = 1.0
    scheduler_interval_seconds: float = 20.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
