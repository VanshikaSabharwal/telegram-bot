from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import ClockState


def now(session: Session) -> datetime:
    """All time goes through here so the demo clock can advance scheduler cases."""
    real = datetime.now(timezone.utc)
    if not get_settings().demo_clock:
        return real
    state = session.get(ClockState, 1)
    return real + timedelta(seconds=state.offset_seconds) if state else real


def advance(session: Session, minutes: float) -> datetime:
    if not get_settings().demo_clock:
        raise ValueError("demo clock is disabled")
    if minutes < 0:  # timers only move forward (question 16)
        raise ValueError("the demo clock cannot run backwards")
    state = session.get(ClockState, 1)
    if state is None:
        state = ClockState(id=1, offset_seconds=0.0)
        session.add(state)
    state.offset_seconds += minutes * 60
    session.flush()
    return now(session)
