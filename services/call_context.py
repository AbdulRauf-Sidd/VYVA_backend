"""
Background for an inbound call: what we recently called this number about, so the agent can
answer "why did you call me?". Passed to ElevenLabs as the `recent_calls` dynamic variable.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from models.eleven_labs_sessions import ElevenLabsSessions
from scripts.utils import get_zoneinfo_safe

logger = logging.getLogger(__name__)

LOOKBACK = timedelta(hours=48)
MAX_CALLS = 5

# agent_type -> what the call was for. Safe to tell whoever answers that number.
PURPOSES = {
    "check_in": "a daily check-in",
    "brain_coach": "a brain coach session",
    "medication_reminder": "a medication reminder",
    "general_reminder": "a reminder",
    "main_agent": "a chat",
    "emergency_responder": "an urgent safety alert",
    "onboarding_agent": "setting up their Vyva account",
    "fall_detector": "a fall alert",
}
OUTCOMES = {"answered": "answered", "failed": "could not be connected"}


def build_reason(agent_type: str, payload: dict | None, first_message: str | None = None) -> str | None:
    """The specifics of a call, stored when it is dialled. May hold health details."""
    payload = payload or {}
    reason = None
    if first_message:
        reason = f'opened with: "{first_message}"'
    elif agent_type == "medication_reminder":
        names = [
            " ".join(str(m[k]) for k in ("medication_name", "medication_dosage") if m.get(k))
            for m in payload.get("medications") or [] if isinstance(m, dict)
        ]
        reason = ", ".join(n for n in names if n)
    elif agent_type == "general_reminder":
        reason = payload.get("purpose")
    return str(reason)[:500] if reason else None


def recent_calls_stmt(phone_number: str):
    digits = phone_number.lstrip("+")
    return (
        select(ElevenLabsSessions)
        .where(
            # the number we dialled, which for an emergency call is not the user's own
            ElevenLabsSessions.phone_number.in_([digits, f"+{digits}"]),
            ElevenLabsSessions.direction == "outbound",
            ElevenLabsSessions.created >= datetime.now(timezone.utc) - LOOKBACK,
        )
        .order_by(ElevenLabsSessions.created.desc())
        .limit(MAX_CALLS)
    )


def format_recent_calls(calls, user=None) -> str:
    """One line per call, newest first. Specifics only for the registered user's own calls."""
    zone = get_zoneinfo_safe(user.timezone if user else None)
    lines = []
    for call in calls:
        created = call.created if call.created.tzinfo else call.created.replace(tzinfo=timezone.utc)
        when = created.astimezone(zone).strftime("%d %b %H:%M") + ("" if user and user.timezone else " UTC")
        line = f"- {when}: call about {PURPOSES.get(call.agent_type, 'a Vyva matter')}"
        if call.reason and user and call.user_id == user.id:
            line += f" ({call.reason})"
        lines.append(f"{line}. {OUTCOMES.get(call.status, 'not answered')}.")
    return "\n".join(lines)


async def recent_calls_context(db, phone_number: str | None, user=None) -> str:
    """Never raises: a failure here must not stop the inbound call being set up."""
    if not phone_number or not phone_number.strip("+"):
        return ""
    try:
        calls = (await db.execute(recent_calls_stmt(phone_number.strip()))).scalars().all()
        return format_recent_calls(calls, user)
    except Exception as e:
        logger.error(f"Failed to build recent call context: {e}")
        return ""
