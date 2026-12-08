"""Background process: harness, send queue and scheduler. Run with
`python -m app.worker`; add --poll in local dev to read Telegram by getUpdates. WhatsApp
(PLATFORM=whatsapp) only arrives by webhook, so --poll does nothing there."""
import logging
import sys
import threading
import time

import httpx

from app import harness, ingest, outbox, roster, scheduler
from app.ai import get_ai
from app.config import get_settings
from app.db import SessionLocal
from app.messenger import get_client, is_whatsapp
from app.telegram import TelegramClient

log = logging.getLogger("worker")


def poll_telegram(client: TelegramClient) -> None:
    offset = None
    webhook_cleared = False
    while True:
        try:
            # Inside the retry: if the chat app (or Telegram) is down when the worker starts,
            # this thread must wait for it, not die and leave the worker deaf.
            if not webhook_cleared:
                client.delete_webhook()
                webhook_cleared = True
            for update in client.get_updates(offset):
                offset = update["update_id"] + 1
                with SessionLocal() as session:
                    ingest.save_update(session, update)
        except httpx.TimeoutException:
            # Telegram did not answer in time; unread updates wait for the next call.
            log.warning("polling timed out, retrying")
        except httpx.ConnectError:
            # The chat app (or Telegram) is not up yet, or restarting: one line, not a traceback.
            log.warning("can't reach %s yet, retrying in 3s", getattr(client, "base", "the chat platform"))
            time.sleep(3)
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
            # Telegram, or the chat app (which answers getUpdates the same way).
            threading.Thread(target=poll_telegram, args=(get_client(),), daemon=True).start()
    last_tick = 0.0
    while True:
        try:
            with SessionLocal() as session:
                harness.process_pending(session, ai, telegram)
                outbox.drain(session, telegram)
                if time.monotonic() - last_tick >= settings.scheduler_interval_seconds:
                    scheduler.tick(session, ai)
                    harness.recover_stale(session)
                    roster.sync_all(session, telegram)  # chat app: roles from groups
                    last_tick = time.monotonic()
        except httpx.ConnectError:
            log.warning("can't reach the chat platform; work waits and is retried")
            time.sleep(3)
        except Exception:
            log.exception("worker loop failed")
        time.sleep(settings.worker_poll_seconds)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.info("worker stopped")  # Ctrl+C: a normal stop, not an error
