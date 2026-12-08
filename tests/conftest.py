import os
import tempfile

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://sme:sme@localhost:5433/sme_test"
)
os.environ["FILE_STORAGE_DIR"] = tempfile.mkdtemp()
os.environ["DEMO_CLOCK"] = "true"
os.environ["TELEGRAM_BOT_USERNAME"] = "demo_bot"
os.environ["ADMIN_API_KEY"] = "test-key"
os.environ["TELEGRAM_WEBHOOK_SECRET"] = "hook-secret"
# The replay tests speak Telegram (start links, ids); a local .env must not change that.
os.environ["PLATFORM"] = "telegram"
os.environ["CHAT_APP_COMPANY_ID"] = ""
os.environ["CHAT_APP_OWNER"] = ""

import pytest
from sqlalchemy import text

from app.db import Base, SessionLocal, engine, ensure_extensions
from tests.world import World


@pytest.fixture(scope="session", autouse=True)
def schema():
    ensure_extensions()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def session():
    with engine.begin() as conn:
        names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
        conn.execute(text(f"TRUNCATE {names} CASCADE"))
    with SessionLocal() as s:
        yield s


@pytest.fixture
def world(session):
    return World(session)
