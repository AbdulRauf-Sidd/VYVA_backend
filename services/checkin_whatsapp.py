"""
Check-up and brain coach sessions delivered over WhatsApp, for users whose preferred communication
channel is not the phone. A session is a template message with two buttons, handled here: start the call, or
"I'm good" (check-in) / "remind me later" (brain coach).
"""
import re
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select

from core.config import settings
from core.database import SessionLocal
from core.logging import get_logger
from models.brain_coach import BrainCoachResponses
from models.organization import AgentTypeEnum, TemplateTypeEnum
from models.user import User
from models.user_check_ins import (
    CheckInType, CheckinLogStatusEnum, ScheduledSession,
)
from services.checkin_log import record_checkin_response
from services import engagement as eng
from services.meta_whatsapp_service import send_meta_template_by_type

logger = get_logger(__name__)

BUTTON_PREFIX = "ci:"
# kind -> agent the start button calls
CALLS = {"checkin": AgentTypeEnum.check_in.value, "brain_coach": AgentTypeEnum.brain_coach.value}
def checkin_channel(user: User) -> str:
    """'phone' only if the user chose the phone; anything else, including nothing, is WhatsApp."""
    return "phone" if user.preferred_communication_channel == "phone" else "whatsapp"


def send_session_whatsapp(db, user: User, session: ScheduledSession, check_in_type: str) -> bool:
    """Send the WhatsApp version of a scheduled session and close the session. False if it could not be sent."""
    if not settings.WHATSAPP_INITIATION_ENABLED:
        # Paused: close the session as handled, so the caller does not fall back to a phone call.
        session.is_completed = True
        session.completed_at = datetime.now(timezone.utc)
        session.status = "whatsapp_paused"
        db.commit()
        return True
    if check_in_type == CheckInType.brain_coach.value:
        kind, template_type, actions = "brain_coach", TemplateTypeEnum.brain_coach_invite.value, ["start", "later"]
    else:
        kind, template_type, actions = "checkin", TemplateTypeEnum.checkin_whatsapp.value, ["start", "fine"]
    try:
        send_meta_template_by_type(
            db, template_type=template_type, to_phone=user.phone_number,
            language=user.preferred_consultation_language, organization_id=user.organization_id,
            payload={1: user.first_name or ""},
            button_payloads=[f"{BUTTON_PREFIX}{kind}:{a}:{session.id}" for a in actions],
        )
    except Exception as e:
        logger.error(f"WhatsApp {kind} for user {user.id} could not be sent: {e}")
        return False
    session.is_completed = True
    session.completed_at = datetime.now(timezone.utc)
    session.status = "whatsapp_sent"
    db.commit()
    return True


def resend_brain_coach_invite(session_id: int):
    """The "remind me later" follow-up. Skipped if they have done a session or been invited again since."""
    with SessionLocal() as db:
        session = db.get(ScheduledSession, session_id)
        if not session or session.status != "remind_later":
            return
        checkin = session.user_checkin
        user = checkin.user
        if not checkin.is_active or not user.is_active or checkin_channel(user) != "whatsapp":
            return
        invited_again = db.execute(
            select(ScheduledSession.id).where(
                ScheduledSession.user_checkin_id == checkin.id,
                ScheduledSession.scheduled_at > session.scheduled_at,
            ).limit(1)
        ).first()
        done = db.execute(
            select(BrainCoachResponses.id).where(
                BrainCoachResponses.user_id == user.id, BrainCoachResponses.created > session.completed_at,
            ).limit(1)
        ).first()
        if invited_again or done:
            return
        if send_session_whatsapp(db, user, session, CheckInType.brain_coach.value):
            session.status = "reminded"
            db.commit()


def handle_button(payload: str, phone_digits: str) -> Optional[str]:
    """Handle 'ci:<kind>:<action>:<session_id>'. Returns text to reply with, or None."""
    try:
        _, kind, action, session_id = payload.split(":")
        session_id = int(session_id)
    except ValueError:
        logger.warning(f"Bad check-in button payload: {payload}")
        return None

    with SessionLocal() as db:
        session = db.get(ScheduledSession, session_id)
        user = session.user_checkin.user if session and session.user_checkin else None
        if not user or re.sub(r"\D", "", user.phone_number or "") != phone_digits:
            logger.warning(f"Check-in button {payload} from {phone_digits} does not match a user")
            return None
        lang = user.preferred_consultation_language

        if action == "start" and kind in CALLS:
            from services.whatsapp_call import make_whatsapp_call
            result = make_whatsapp_call(user.id, CALLS[kind])
            return eng.text("call_soon" if result["success"] else "call_failed", lang)

        # "help" is only on check-in messages sent earlier
        if kind == "checkin":
            if action == "fine":
                record_checkin_response(
                    db, user.id, session.user_checkin_id, CheckinLogStatusEnum.reported_okay.value, overwrite=False
                )
                db.commit()
                return eng.text("checkin_fine", lang)
            if action == "help":
                record_checkin_response(
                    db, user.id, session.user_checkin_id, CheckinLogStatusEnum.reported_issue.value, overwrite=False
                )
                db.commit()
                sent = eng.alert_caretaker(
                    db, user, TemplateTypeEnum.engagement_caretaker_help.value,
                    {1: user.caretaker.name if user.caretaker else "", 2: user.full_name or user.first_name or ""},
                    require_consent=False,  # the user asked for this themselves
                )
                return eng.text("help_sent" if sent else "help_unreachable", lang)

        elif kind == "brain_coach":
            if action == "later":
                if session.status == "reminded":  # already reminded once about this one
                    return eng.text("snooze_ok", lang)
                # On a daily schedule, tomorrow's invite is the reminder
                if session.status == "whatsapp_sent" and (session.user_checkin.check_in_frequency_days or 1) > 1:
                    session.status = "remind_later"
                    db.commit()
                    from tasks.management_tasks import remind_brain_coach
                    remind_brain_coach.apply_async(args=[session.id], countdown=eng.REMIND_AFTER.total_seconds())
                return eng.text("remind_tomorrow", lang)
    return None
