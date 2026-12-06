"""
The after-session brain coach report for Red Cross users with a caregiver: both get a template with a
link that logs the caregiver's page in without a password.
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from core.config import settings
from models.authentication import CaretakerTempToken
from models.organization import Organization

logger = logging.getLogger(__name__)

ORGANIZATION_NAME = "red cross"
BASE_URL = "https://care-zamora.vyva.io"


async def caretaker_login_link(db, user) -> str | None:
    """A new login link for the user's caregiver, or None if this report does not apply to the user.
    `user.caretaker` must already be loaded. Anyone holding the link is logged in as the caregiver."""
    caretaker = user.caretaker
    if not caretaker or caretaker.is_active is False or not user.organization_id:
        return None
    name = (await db.execute(
        select(Organization.name).where(Organization.id == user.organization_id)
    )).scalar_one_or_none()
    if (name or "").strip().lower() != ORGANIZATION_NAME:
        return None
    token = CaretakerTempToken(
        caretaker_id=caretaker.id,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=settings.SESSION_DURATION),
        used=False,
    )
    db.add(token)
    await db.commit()
    return f"{BASE_URL}/magic-login?token={token.token}"
