"""Background process: harness, send queue and scheduler. Run with
`python -m app.worker`; add --poll in local dev to read Telegram by getUpdates. WhatsApp
(PLATFORM=whatsapp) only arrives by webhook, so --poll does nothing there."""
import logging
import sys
import threading
import time

import httpx

from app import harness, ingest, outbox, scheduler
from app.ai import get_ai
from app.config import get_settings
from app.db import SessionLocal
from app.messenger import get_client, is_whatsapp
from app.telegram import TelegramClient

log = logging.getLogger("worker")


def poll_telegram(client: TelegramClient) -> None:
    client.delete_webhook()
    offset = None
    while True:
        try:
            for update in client.get_updates(offset):
                offset = update["update_id"] + 1
                with SessionLocal() as session:
                    ingest.save_update(session, update)
        except httpx.TimeoutException:
            # Telegram did not answer in time; unread updates wait for the next call.
            log.warning("polling timed out, retrying")
        except Exception:
            log.exception("polling failed")
            time.sleep(3)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its URLs contain the bot token
    settings = get_settings()
    ai, telegram = get_ai(), get_client()  # "telegram" is whichever chat platform is set
    with SessionLocal() as session:
        harness.recover_stale(session)
    if "--poll" in sys.argv:
        if is_whatsapp():
            log.info("PLATFORM=whatsapp: messages come by webhook (/webhook/whatsapp), not polling")
        else:
            threading.Thread(target=poll_telegram, args=(TelegramClient(),), daemon=True).start()
    last_tick = 0.0
    while True:
        try:
            with SessionLocal() as session:
                harness.process_pending(session, ai, telegram)
                outbox.drain(session, telegram)
                if time.monotonic() - last_tick >= settings.scheduler_interval_seconds:
                    scheduler.tick(session, ai)
                    harness.recover_stale(session)
                    last_tick = time.monotonic()
        except Exception:
            log.exception("worker loop failed")
        time.sleep(settings.worker_poll_seconds)


if __name__ == "__main__":
    main()
