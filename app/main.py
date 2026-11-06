import hashlib
import hmac
import json

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app import admin, ingest, whatsapp_adapter
from app.config import get_settings
from app.db import get_session

app = FastAPI(title="SME Operations Agent")
app.include_router(admin.router)


@app.post("/webhook/telegram")
async def telegram_webhook(
    request: Request,
    session: Session = Depends(get_session),
    secret: str | None = Header(None, alias="X-Telegram-Bot-Api-Secret-Token"),
):
    """Save once, answer fast. The worker does everything else."""
    expected = get_settings().telegram_webhook_secret
    if not expected or secret != expected:
        raise HTTPException(status_code=401)
    try:
        ingest.save_update(session, await request.json())
    except (ValueError, KeyError, TypeError, AttributeError):
        # Not a Telegram update. A 500 would only invite a redelivery.
        session.rollback()
        raise HTTPException(status_code=400)
    return {"ok": True}


@app.post("/webhook/whatsapp")
async def whatsapp_webhook(
    request: Request,
    session: Session = Depends(get_session),
    signature: str | None = Header(None, alias="x-periskope-signature"),
):
    """Periskope's message.created deliveries. Verified with the workspace signing key
    (HMAC-SHA256 of the body, hex), then saved like a Telegram update."""
    secret = get_settings().whatsapp_webhook_secret
    raw = await request.body()
    if not secret or not signature or not _signed(secret, raw, signature):
        raise HTTPException(status_code=401)
    try:
        body = json.loads(raw)
        message = whatsapp_adapter.message_of(body)
        if message is not None:
            ingest.save_update(session, whatsapp_adapter.to_update(message, session))
    except (ValueError, KeyError, TypeError, AttributeError):
        session.rollback()
        raise HTTPException(status_code=400)
    return {"ok": True}


def _signed(secret: str, raw: bytes, signature: str) -> bool:
    """Periskope's example signs JSON.stringify(body); the raw bytes are checked too."""
    def digest(data: bytes) -> str:
        return hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()
    candidates = [raw]
    try:
        compact = json.dumps(json.loads(raw), separators=(",", ":"), ensure_ascii=False).encode()
        candidates.append(compact)
    except ValueError:
        pass
    return any(hmac.compare_digest(digest(c), signature.strip()) for c in candidates)


@app.get("/health")
def health():
    return {"ok": True}
