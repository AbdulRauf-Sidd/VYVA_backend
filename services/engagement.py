"""
Engagement funnels: shared helpers, copy and the handler for funnel button taps.
The flows themselves live in tasks/engagement_tasks.py.
"""
import re
from datetime import datetime, time, timedelta, timezone
from typing import Dict, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select

from core.config import settings
from core.database import SessionLocal
from core.logging import get_logger
from models.eleven_labs_sessions import ElevenLabsSessions
from models.engagement import EngagementOutreach
from models.manual_calls import ManualCall
from models.manual_whatsapp import ManualWhatsapp
from models.medication import Medication, MedicationTime
from models.organization import TemplateTypeEnum
from models.user import User
from models.user_check_ins import CheckInType, CheckinLog, CheckinLogStatusEnum, ScheduledSession, UserCheckin
from services.checkin_log import record_checkin_response
from models.whatsapp_messages import WhatsappMessage
from scripts.utils import get_zoneinfo_safe
from services.meta_whatsapp_service import send_meta_template_by_type

logger = get_logger(__name__)

BUTTON_PREFIX = "eng:"
# "Remind me later" sends again the next day. Under 24h, so the hourly run lands at about the same time.
REMIND_AFTER = timedelta(hours=23)
MEDICATION_UNCONFIRMED_BEFORE_MESSAGE = 5    # reminders in a row nobody confirmed
MEDICATION_UNCONFIRMED_BEFORE_CARETAKER = 8
BRAIN_COACH_QUIET_DAYS = 10                  # days without a session before the nudge
BRAIN_COACH_TRACK_DAYS = BRAIN_COACH_QUIET_DAYS + 14  # a finished track (nudge, reminder, 14-day pause) stays closed

# Copy for follow-up replies and call openings. English, Spanish and German; others fall back to English.
COPY: Dict[str, Dict[str, str]] = {
    "call_soon": {
        "en": "Great, I'll call you in a moment. If you're asked to allow calls, just tap Allow.",
        "es": "Perfecto, te llamo en un momento. Si te pide permiso para llamadas, pulsa Permitir.",
        "de": "Super, ich rufe dich gleich an. Falls du gefragt wirst, ob Anrufe erlaubt sind, tippe einfach auf Erlauben.",
    },
    "call_failed": {
        "en": "Sorry, I couldn't start the call just now. Please try again a little later.",
        "es": "Lo siento, no he podido iniciar la llamada. Inténtalo de nuevo un poco más tarde.",
        "de": "Entschuldige, ich konnte den Anruf gerade nicht starten. Bitte versuch es später noch einmal.",
    },
    "snooze_ok": {
        "en": "No problem. I'm here whenever you want to chat.",
        "es": "Sin problema. Aquí estoy cuando quieras charlar.",
        "de": "Kein Problem. Ich bin da, wann immer du reden möchtest.",
    },
    "remind_tomorrow": {
        "en": "Of course, I'll remind you tomorrow.",
        "es": "Claro, te lo recuerdo mañana.",
        "de": "Natürlich, ich erinnere dich morgen.",
    },
    "thanks": {
        "en": "Wonderful, thank you for letting me know.",
        "es": "Estupendo, gracias por avisarme.",
        "de": "Wunderbar, danke für die Rückmeldung.",
    },
    "checkin_fine": {
        "en": "Glad to hear it, thank you!",
        "es": "¡Me alegra saberlo, gracias!",
        "de": "Das freut mich, danke!",
    },
    "help_sent": {
        "en": "I've let your contact know you need help.",
        "es": "He avisado a tu contacto de que necesitas ayuda.",
        "de": "Ich habe deine Kontaktperson informiert, dass du Hilfe brauchst.",
    },
    "help_unreachable": {
        "en": "I couldn't reach your contact. If it's urgent, please call your local emergency number.",
        "es": "No he podido avisar a tu contacto. Si es urgente, llama a tu número de emergencias.",
        "de": "Ich konnte deine Kontaktperson nicht erreichen. Wenn es dringend ist, ruf bitte den Notruf an.",
    },
    "first_general": {
        "en": "Hi {name}, it's Vyva. I wanted to check in, how have you been?",
        "es": "Hola {name}, soy Vyva. Quería saber cómo has estado, ¿cómo te encuentras?",
        "de": "Hallo {name}, hier ist Vyva. Ich wollte mal nachfragen, wie geht es dir?",
    },
    "first_new_user": {
        "en": "Hi {name}, I'm Vyva, I wanted to say hello and show you what I can help you with.",
        "es": "Hola {name}, soy Vyva. Quería saludarte y enseñarte en qué puedo ayudarte.",
        "de": "Hallo {name}, ich bin Vyva. Ich wollte Hallo sagen und dir zeigen, wobei ich dir helfen kann.",
    },
    "first_med_times": {
        "en": "Hi {name}, it's Vyva. I'd like to help you adjust your medication reminder times. When would suit you best?",
        "es": "Hola {name}, soy Vyva. Quería ayudarte a cambiar los horarios de tus recordatorios de medicación. ¿Cuándo te viene mejor?",
        "de": "Hallo {name}, hier ist Vyva. Ich möchte dir helfen, die Zeiten deiner Medikamentenerinnerungen anzupassen. Wann passt es dir am besten?",
    },
}


def lang_key(language: Optional[str]) -> str:
    value = (language or "").lower()
    if value in ("spanish", "es"):
        return "es"
    return "de" if value in ("german", "de") else "en"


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


# ---------- clashes ----------

CLASH_WINDOW = timedelta(minutes=30)


def has_clash(db, user: User, now: datetime) -> bool:
    """True if something else reaches this user within 30 minutes of now: a medication reminder, check-in
    or brain coach session, scheduled call or message, a recent call, or another engagement message."""
    start, end = now - CLASH_WINDOW, now + CLASH_WINDOW
    zone = get_zoneinfo_safe(user.timezone)
    today = now.astimezone(zone).date()

    def near(local_time) -> bool:
        return local_time is not None and start <= datetime.combine(today, local_time, tzinfo=zone) <= end

    medication_times = db.execute(
        select(MedicationTime.time_of_day, MedicationTime.days_of_week)
        .join(Medication, Medication.id == MedicationTime.medication_id)
        .where(
            Medication.user_id == user.id, Medication.is_active.is_(True),
            or_(Medication.start_date.is_(None), Medication.start_date <= today),
            or_(Medication.end_date.is_(None), Medication.end_date >= today),
        )
    ).all()
    if any(near(at) and (not days or today.weekday() in days) for at, days in medication_times):
        return True

    # check-in and brain coach, by their daily time (a day they are not due only costs a short delay)
    checkins = db.execute(
        select(UserCheckin).where(UserCheckin.user_id == user.id, UserCheckin.is_active.is_(True))
    ).scalars().all()
    default_times = {CheckInType.check_up_call.value: time(10, 0), CheckInType.brain_coach.value: time(15, 0)}
    if any(near(c.check_in_time or default_times.get(c.check_in_type)) for c in checkins):
        return True

    queries = [
        # general reminders and sessions started on demand
        select(ScheduledSession.id)
        .outerjoin(UserCheckin, UserCheckin.id == ScheduledSession.user_checkin_id)
        .where(
            or_(ScheduledSession.user_id == user.id, UserCheckin.user_id == user.id),
            ScheduledSession.scheduled_at.between(start, end),
            or_(ScheduledSession.is_cancelled.is_(None), ScheduledSession.is_cancelled.is_(False)),
        ),
        select(ManualCall.id).where(
            ManualCall.user_id == user.id, ManualCall.scheduled_at.between(start, end),
            ManualCall.status.not_in(("cancelled", "failed")),
        ),
        select(ManualWhatsapp.id).where(
            ManualWhatsapp.user_id == user.id, ManualWhatsapp.scheduled_at.between(start, end),
            ManualWhatsapp.status.not_in(("cancelled", "failed")),
        ),
        select(ElevenLabsSessions.id).where(
            ElevenLabsSessions.user_id == user.id, ElevenLabsSessions.created >= start,
        ),
        select(EngagementOutreach.id).where(
            EngagementOutreach.user_id == user.id, EngagementOutreach.channel != "none",
            EngagementOutreach.sent_at >= start,
        ),
    ]
    return any(db.execute(query.limit(1)).first() is not None for query in queries)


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
        db.commit()

        def call(agent_type: str, first_message: Optional[str] = None) -> str:
            from services.whatsapp_call import make_whatsapp_call
            result = make_whatsapp_call(user.id, agent_type, first_message=first_message)
            return text("call_soon" if result["success"] else "call_failed", lang)

        reply = None
        if flow in ("general", "new_user") and action == "call_now":
            reply = call("main_agent")

        elif flow == "brain_coach" and action == "start":
            reply = call("brain_coach")

        elif flow in ("general", "brain_coach") and action == "remind":
            # Once: the next day. Asked again on the reminder itself: leave them for two weeks.
            already = any(r.step == "reminder" for r in flow_rows(db, user.id, flow, now - timedelta(days=19)))
            row.snooze_until = now + (timedelta(days=14) if already else REMIND_AFTER)
            reply = text("snooze_ok" if already else "remind_tomorrow", lang)

        elif flow == "medication":
            if action == "all_good":
                reply = text("thanks", lang)
            elif action == "change_times":
                reply = call("medication_manager", text("first_med_times", lang, name=name))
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
                    record_checkin_response(
                        db, user.id, checkin.id, CheckinLogStatusEnum.reported_okay.value, overwrite=False
                    )
                reply = text("checkin_fine", lang)

        db.commit()
        return reply
