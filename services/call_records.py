"""
One eleven_labs_sessions row per call.

The row is created when the call is dialled (record_call), the post-call webhook fills in the
conversation, and the status poller sets the outcome. All three find it by the ElevenLabs
conversation id.
"""

import logging
from typing import Optional

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from core.database import get_sync_session
from models.eleven_labs_sessions import ElevenLabsSessions
from services.call_context import build_reason

logger = logging.getLogger(__name__)

# status values: ringing -> in_progress -> one of these
FINAL_STATUSES = ("answered", "declined", "no_answer", "failed", "unknown")
PENDING_STATUSES = ("ringing", "in_progress")


def find_call_stmt(conversation_id: str):
    """The call's row. call_sid is matched too for rows created before conversation_id was set at dial time."""
    return (
        select(ElevenLabsSessions)
        .where(or_(
            ElevenLabsSessions.conversation_id == conversation_id,
            ElevenLabsSessions.call_sid == conversation_id,
        ))
        # prefer the row that owns the (unique) conversation_id
        .order_by(ElevenLabsSessions.conversation_id.is_(None), ElevenLabsSessions.id)
        .limit(1)
    )


def _as_user_id(value) -> Optional[int]:
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def record_call(*, agent_id, agent_type, phone_number, user_id, payload, response, success, first_message=None):
    """Create the row for an outbound call attempt, including one that could not be placed."""
    response = response or {}
    conversation_id = response.get("conversation_id") or None
    placed = success and response.get("success") is not False and conversation_id is not None
    if success and response.get("success") is not False and not conversation_id and (payload or {}).get("whatsapp_user_id"):
        return  # WhatsApp call awaiting permission: the post-call webhook will create the row
    try:
        with get_sync_session() as db:
            if conversation_id and db.execute(find_call_stmt(conversation_id)).scalars().first():
                return  # the webhook got there first
            db.add(ElevenLabsSessions(
                conversation_id=conversation_id,
                call_sid=conversation_id,
                user_id=_as_user_id(user_id),
                agent_id=agent_id or None,
                agent_type=agent_type,
                phone_number=phone_number,
                payload=payload,
                direction="outbound",
                reason=build_reason(agent_type, payload, first_message),
                status="ringing" if placed else "failed",
            ))
            db.commit()
    except IntegrityError:
        logger.info(f"Call {conversation_id} was already recorded")
    except Exception as e:
        logger.error(f"Failed to record call for user {user_id}: {e}")
