from fastapi import Depends, FastAPI, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app import admin, ingest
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


@app.get("/health")
def health():
    return {"ok": True}
