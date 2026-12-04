"""Send a message about a user to their caretaker over WhatsApp. Protected by a header key."""

import logging
import secrets

from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.config import settings
from core.database import get_db
from models.organization import TemplateTypeEnum
from models.user import User
from services.meta_whatsapp_service import async_send_meta_whatsapp_template, find_template_async

logger = logging.getLogger(__name__)

router = APIRouter()

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(key: str = Security(api_key_header)):
    expected = settings.CARETAKER_ALERT_API_KEY
    if not expected:
        logger.error("CARETAKER_ALERT_API_KEY is not set, rejecting request")
        raise HTTPException(status_code=503, detail="API key is not configured")
    if not key or not secrets.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


class CaretakerAlertRequest(BaseModel):
    user_id: int
    message: str = Field(..., min_length=1, max_length=600)

    @field_validator("message", mode="before")
    @classmethod
    def single_line(cls, value):
        # Meta rejects template variables containing newlines, tabs or long runs of spaces.
        # Empty text is left to min_length: a raise here crashes the app's validation error handler.
        return " ".join(value.split()) if isinstance(value, str) else value


@router.post("/transfer", dependencies=[Depends(require_api_key)])
async def send_caretaker_transfer_alert(req: CaretakerAlertRequest, db: AsyncSession = Depends(get_db)):
    user = (
        await db.execute(select(User).options(selectinload(User.caretaker)).where(User.id == req.user_id))
    ).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    caretaker = user.caretaker
    if not caretaker or not (caretaker.phone_number or "").strip():
        raise HTTPException(status_code=404, detail="User has no caretaker with a phone number")

    language = user.preferred_consultation_language
    template = await find_template_async(
        db, TemplateTypeEnum.emergency_transfer_alert.value, language, user.organization_id
    )
    if not template:
        raise HTTPException(status_code=422, detail=f"No active template for language '{language or 'english'}'")

    try:
        response = await async_send_meta_whatsapp_template(
            to_phone=caretaker.phone_number,
            template_name=template.template_id,
            language=language,
            payload={1: caretaker.name, 2: user.full_name or user.first_name, 3: req.message},
        )
    except Exception as e:
        logger.error(f"Caretaker transfer alert for user {user.id} failed: {e}")
        raise HTTPException(status_code=502, detail="WhatsApp message could not be sent")

    message_id = ((response or {}).get("messages") or [{}])[0].get("id")
    return {"success": True, "message_id": message_id}
