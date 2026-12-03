"""
Engagement funnels: shared helpers, copy and the handler for funnel button taps.
The flows themselves live in tasks/engagement_tasks.py.
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from core.config import settings
from core.database import SessionLocal
from core.logging import get_logger
from models.eleven_labs_sessions import ElevenLabsSessions
from models.engagement import EngagementOutreach
from models.manual_calls import ManualCall
from models.organization import TemplateTypeEnum
from models.user import User
from models.user_check_ins import CheckInType, CheckinLog, CheckinLogStatusEnum, ScheduledSession, UserCheckin
from services.checkin_log import latest_log_stmt, record_response
from models.whatsapp_messages import WhatsappMessage
from scripts.utils import get_zoneinfo_safe
from services.meta_whatsapp_service import send_meta_template_by_type

logger = get_logger(__name__)

BUTTON_PREFIX = "eng:"

# Copy for follow-up replies and call openings. Spanish and English; other languages fall back to English.
COPY: Dict[str, Dict[str, str]] = {
    "call_soon": {"en": "Great, I'll call you in a moment.", "es": "Perfecto, te llamo en un momento."},
    "call_later": {"en": "Sure, I'll call you a little later today.", "es": "Claro, te llamo un poco más tarde hoy."},
    "call_tomorrow": {"en": "Sure, I'll call you tomorrow morning.", "es": "Claro, te llamo mañana por la mañana."},
    "snooze_ok": {"en": "No problem. I'm here whenever you want to chat.", "es": "Sin problema. Aquí estoy cuando quieras charlar."},
    "remind_tomorrow": {"en": "Of course, I'll remind you tomorrow.", "es": "Claro, te lo recuerdo mañana."},
    "thanks": {"en": "Wonderful, thank you for letting me know.", "es": "Estupendo, gracias por avisarme."},
    "checkin_fine": {"en": "Glad to hear it, thank you!", "es": "¡Me alegra saberlo, gracias!"},
    "help_sent": {"en": "I've let your contact know you need help.", "es": "He avisado a tu contacto de que necesitas ayuda."},
    "help_unreachable": {"en": "I couldn't reach your contact. If it's urgent, please call your local emergency number.", "es": "No he podido avisar a tu contacto. Si es urgente, llama a tu número de emergencias."},
    "first_general": {"en": "Hi {name}, it's Vyva. I wanted to check in, how have you been?", "es": "Hola {name}, soy Vyva. Quería saber cómo has estado, ¿cómo te encuentras?"},
    "first_new_user": {"en": "Hi {name}, I'm Vyva, I wanted to say hello and show you what I can help you with.", "es": "Hola {name}, soy Vyva. Quería saludarte y enseñarte en qué puedo ayudarte."},
    "first_med_times": {"en": "Hi {name}, it's Vyva. I'd like to help you adjust your medication reminder times. When would suit you best?", "es": "Hola {name}, soy Vyva. Quería ayudarte a cambiar los horarios de tus recordatorios de medicación. ¿Cuándo te viene mejor?"},
}


def lang_key(language: Optional[str]) -> str:
    return "es" if (language or "").lower() in ("spanish", "es") else "en"


def text(key: str, language: Optional[str], **kwargs) -> str:
    return COPY[key][lang_key(language)].format(**kwargs)


# ---------- time helpers ----------

def in_waking_hours(tz: Optional[str], now: datetime) -> bool:
    local = now.astimezone(get_zoneinfo_safe(tz))
    return settings.ENGAGEMENT_WAKING_START <= local.hour < settings.ENGAGEMENT_WAKING_END


def local_day_start_utc(tz: Optional[str], now: datetime) -> datetime:
    local = now.astimezone(get_zoneinfo_safe(tz))
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def clamp_to_waking(dt: datetime, tz: Optional[str]) -> datetime:
    """Move a time that falls outside waking hours to the start of the next waking window."""
    zone = get_zoneinfo_safe(tz)
    local = dt.astimezone(zone)
    start, end = settings.ENGAGEMENT_WAKING_START, settings.ENGAGEMENT_WAKING_END
    if local.hour < start:
        local = local.replace(hour=start, minute=0, second=0, microsecond=0)
    elif local.hour >= end:
        local = (local + timedelta(days=1)).replace(hour=start, minute=0, second=0, microsecond=0)
    return local.astimezone(timezone.utc)


def tomorrow_morning_utc(tz: Optional[str], now: datetime) -> datetime:
    zone = get_zoneinfo_safe(tz)
    local = (now.astimezone(zone) + timedelta(days=1)).replace(hour=settings.ENGAGEMENT_WAKING_START, minute=0, second=0, microsecond=0)
    return local.astimezone(timezone.utc)


# ---------- engagement signal ----------

def last_engaged_map(db, user_ids) -> Dict[int, datetime]:
    """Latest engagement per user: an answered call of some length, or an incoming WhatsApp message."""
    result: Dict[int, datetime] = {}
    if not user_ids:
        return result
    calls = db.execute(
        select(ElevenLabsSessions.user_id, func.max(ElevenLabsSessions.created))
        .where(
            ElevenLabsSessions.user_id.in_(user_ids),
            ElevenLabsSessions.duration >= settings.ENGAGEMENT_MIN_CALL_SECONDS,
        )
        .group_by(ElevenLabsSessions.user_id)
    ).all()
    replies = db.execute(
        select(WhatsappMessage.user_id, func.max(WhatsappMessage.created_at))
        .where(WhatsappMessage.user_id.in_(user_ids), WhatsappMessage.direction == "in")
        .group_by(WhatsappMessage.user_id)
    ).all()
    for user_id, at in list(calls) + list(replies):
        if at and (user_id not in result or at > result[user_id]):
            result[user_id] = at
    return result


# ---------- outreach rows ----------

def flow_rows(db, user_id: int, flow: str, since: Optional[datetime] = None):
    stmt = select(EngagementOutreach).where(EngagementOutreach.user_id == user_id, EngagementOutreach.flow == flow)
    if since is not None:
        stmt = stmt.where(EngagementOutreach.sent_at > since)
    return db.execute(stmt.order_by(EngagementOutreach.sent_at)).scalars().all()


def is_snoozed(db, user_id: int, flow: str, now: datetime) -> bool:
    return db.execute(
        select(EngagementOutreach.id).where(
            EngagementOutreach.user_id == user_id,
            EngagementOutreach.flow == flow,
            EngagementOutreach.snooze_until > now,
        ).limit(1)
    ).first() is not None


def cap_used(db, user_id: int, tz: Optional[str], now: datetime) -> bool:
    """True if this user already got a proactive contact today (their local day)."""
    return db.execute(
        select(EngagementOutreach.id).where(
            EngagementOutreach.user_id == user_id,
            EngagementOutreach.counts_toward_cap.is_(True),
            EngagementOutreach.channel != "none",
            EngagementOutreach.sent_at >= local_day_start_utc(tz, now),
        ).limit(1)
    ).first() is not None


# ---------- actions ----------

def queue_call(db, user: User, flow: str, scheduled_at: datetime, first_message: Optional[str] = None) -> bool:
    """Queue a main-agent call through manual_calls (the dispatcher places it within a minute of scheduled_at)."""
    from tasks.manual_call_tasks import find_main_agent_id

    agent_id = find_main_agent_id(db, user.organization_id)
    if not agent_id:
        logger.warning(f"Engagement call for user {user.id}: organization {user.organization_id} has no main_agent")
        return False
    db.add(ManualCall(
        batch_id=f"eng:{flow}"[:36],
        user_id=user.id,
        organization_id=user.organization_id,
        agent_id=agent_id,
        phone_number=user.phone_number,
        override_first_message=first_message,
        scheduled_at=scheduled_at,
        status="scheduled",
    ))
    return True


def start_checkin_session(db, user: User, check_in_type: str) -> bool:
    """Start a check-up or brain coach call now through the normal tasks (they build the conversation plan)."""
    checkin = db.execute(
        select(UserCheckin).where(
            UserCheckin.user_id == user.id, UserCheckin.check_in_type == check_in_type, UserCheckin.is_active.is_(True)
        )
    ).scalars().first()
    if not checkin:
        return False
    now = datetime.now(timezone.utc)
    db.add(CheckinLog(user_id=user.id, status=CheckinLogStatusEnum.unconfirmed.value, checkin_id=checkin.id, date=now))
    db.add(ScheduledSession(session_type=check_in_type, scheduled_at=now, user_checkin_id=checkin.id, is_completed=False))
    db.commit()

    from tasks.management_tasks import initiate_brain_coach_session, initiate_check_up_call
    task = initiate_brain_coach_session if check_in_type == CheckInType.brain_coach.value else initiate_check_up_call
    task.apply_async(args=[checkin.id, True])  # True: place a call even if the user prefers WhatsApp, they just asked for it
    return True


def alert_caretaker(db, user: User, template_type: str, variables: dict, require_consent: bool) -> bool:
    caretaker = user.caretaker
    if not caretaker or not caretaker.phone_number or caretaker.is_active is False:
        return False
    if require_consent and user.caretaker_consent is not True:
        return False
    try:
        send_meta_template_by_type(
            db, template_type=template_type, to_phone=caretaker.phone_number,
            language=caretaker.language, organization_id=user.organization_id, payload=variables,
        )
        return True
    except Exception as e:
        logger.error(f"Engagement caretaker alert for user {user.id} failed: {e}")
        return False


# ---------- button handling ----------

def handle_button(payload: str, phone_digits: str) -> Optional[str]:
    """
    Handle a funnel quick-reply, payload 'eng:<flow>:<action>:<outreach_id>'.
    Returns text to send back to the user, or None.
    """
    try:
        _, flow, action, outreach_id = payload.split(":")
        outreach_id = int(outreach_id)
    except ValueError:
        logger.warning(f"Bad engagement button payload: {payload}")
        return None

    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        row = db.get(EngagementOutreach, outreach_id)
        user = db.get(User, row.user_id) if row else None
        if not row or not user or re.sub(r"\D", "", user.phone_number or "") != phone_digits:
            logger.warning(f"Engagement button {payload} from {phone_digits} does not match a user")
            return None
        lang = user.preferred_consultation_language
        row.outcome = action
        name = user.first_name or ""

        reply = None
        if flow == "general":
            if action == "call_now":
                reply = text("call_soon", lang) if queue_call(db, user, flow, now) else None
            elif action == "later":
                when = clamp_to_waking(now + timedelta(hours=4), user.timezone)
                reply = text("call_later", lang) if queue_call(db, user, flow, when) else None
            elif action == "not_today":
                row.snooze_until = now + timedelta(days=3)
                reply = text("snooze_ok", lang)

        elif flow == "new_user":
            if action == "call_now":
                reply = text("call_soon", lang) if queue_call(db, user, flow, now) else None
            elif action == "tomorrow":
                reply = text("call_tomorrow", lang) if queue_call(db, user, flow, tomorrow_morning_utc(user.timezone, now)) else None
            elif action == "not_now":
                row.snooze_until = now + timedelta(days=1)
                reply = text("snooze_ok", lang)

        elif flow == "brain_coach":
            if action == "start":
                reply = text("call_soon", lang) if start_checkin_session(db, user, CheckInType.brain_coach.value) else None
            elif action == "remind":
                already = any(r.step == "reminder" for r in flow_rows(db, user.id, flow, now - timedelta(days=19)))
                row.snooze_until = now + (timedelta(days=14) if already else timedelta(days=1))
                reply = text("snooze_ok" if already else "remind_tomorrow", lang)

        elif flow == "medication":
            if action == "all_good":
                reply = text("thanks", lang)
            elif action == "change_times":
                msg = text("first_med_times", lang, name=name)
                reply = text("call_soon", lang) if queue_call(db, user, flow, now, msg) else None
            elif action == "need_help":
                sent = alert_caretaker(
                    db, user, TemplateTypeEnum.engagement_caretaker_help.value,
                    {1: user.caretaker.name if user.caretaker else "", 2: user.full_name or name},
                    require_consent=False,  # the user asked for this themselves
                )
                reply = text("help_sent" if sent else "help_unreachable", lang)

        elif flow == "checkin":
            if action == "call_now":
                reply = text("call_soon", lang) if start_checkin_session(db, user, CheckInType.check_up_call.value) else None
            elif action == "im_fine":
                checkin = db.execute(
                    select(UserCheckin).where(
                        UserCheckin.user_id == user.id, UserCheckin.check_in_type == CheckInType.check_up_call.value
                    )
                ).scalars().first()
                if checkin:
                    latest = db.execute(latest_log_stmt(checkin.id)).scalars().first()
                    record_response(
                        db, latest, user_id=user.id, checkin_id=checkin.id,
                        status=CheckinLogStatusEnum.reported_okay.value, overwrite=False,
                    )
                reply = text("checkin_fine", lang)

        db.commit()
        return reply
