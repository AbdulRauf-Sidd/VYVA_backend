from datetime import datetime, date, time, timedelta
import random
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, selectinload
from models.user import Caretaker, User
from models.organization import Organization, AgentTypeEnum
from core.database import AsyncSessionLocal, SessionLocal, engine, get_sync_session
import logging
from typing import Optional
from services.mem0 import get_memories
from services.openai_service import CallPlanContext, openai_service
import asyncio
from models.prompt import PromptTypeEnum, UserConversationPlan
from models.medication import MedicationLog
from typing import Any, Dict
from models.brain_coach import BrainCoachResponses
from collections import defaultdict

logger = logging.getLogger(__name__)

TZ_MAP = {
    "cet": "Europe/Berlin",
    "est": "America/New_York",
    "utc": "UTC",
}

LANGUAGE_MAP = {
    "english": "en",
    "spanish": "es",
    "german": "de",
    "french": "fr",
}

MEDICATION_MESSAGES_MAP = {
      "english": {
        "taken": [
          "That’s great. Well done taking your medication today.",
          "Good job taking your medication.",
          "Thank you for taking your medication.",
          "Excellent. You are taking good care of your health.",
          "Glad to hear it. Every dose matters."
        ],
        "missed": [
          "That’s okay. Please try to take it when you can.",
          "No problem. You can still take it if it is not too late.",
          "Thank you for letting me know. We will try again next time.",
          "That is alright. Let us stay on track together.",
          "No worries. Tomorrow is another chance."
        ]
      },
    
      "spanish": {
        "taken": [
          "Excelente. Ha hecho muy bien en tomar su medicamento hoy.",
          "Buen trabajo tomando su medicamento.",
          "Gracias por tomar su medicamento.",
          "Excelente. Está cuidando bien su salud.",
          "Me alegra saberlo. Cada dosis es importante."
        ],
        "missed": [
          "Está bien. Por favor tómelo cuando pueda.",
          "No hay problema. Aún puede tomarlo si no es demasiado tarde.",
          "Gracias por avisar. Lo intentaremos de nuevo la próxima vez.",
          "No se preocupe. Seguiremos manteniendo el control.",
          "No pasa nada. Mañana es una nueva oportunidad."
        ]
      },
    
      "german": {
        "taken": [
          "Sehr gut. Sie haben Ihr Medikament heute richtig eingenommen.",
          "Gut gemacht beim Einnehmen Ihres Medikaments.",
          "Vielen Dank, dass Sie Ihr Medikament eingenommen haben.",
          "Ausgezeichnet. Sie kümmern sich gut um Ihre Gesundheit.",
          "Das freut mich zu hören. Jede Dosis ist wichtig."
        ],
        "missed": [
          "Das ist in Ordnung. Bitte nehmen Sie es ein, wenn Sie können.",
          "Kein Problem. Sie können es noch einnehmen, wenn es nicht zu spät ist.",
          "Danke für die Rückmeldung. Beim nächsten Mal klappt es wieder.",
          "Alles gut. Wir bleiben gemeinsam dran.",
          "Keine Sorge. Morgen ist eine neue Gelegenheit."
        ]
      }
    }

REMINDER_LATER_MESSAGES_MAP = {
    "english": {
        "yes": [
            "Okay. I will remind you again a little later.",
            "Got it. I will send you another reminder shortly.",
            "No problem. I will check back with you soon.",
            "Alright. I will remind you again in a little while.",
            "Understood. Expect another reminder soon."
        ],
        "no": [
            "That’s okay. Please try to take it when you can.",
          "No problem. You can still take it if it is not too late.",
          "Thank you for letting me know. We will try again next time.",
          "That is alright. Let us stay on track together.",
          "No worries. Tomorrow is another chance."
        ]
    },

    "spanish": {
        "yes": [
            "Está bien. Le recordaré nuevamente un poco más tarde.",
            "Entendido. Le enviaré otro recordatorio pronto.",
            "No hay problema. Volveré a recordarle en breve.",
            "De acuerdo. Le recordaré otra vez en un momento.",
            "Perfecto. Espere otro recordatorio pronto."
        ],
        "no": [
            "Está bien. Por favor tómelo cuando pueda.",
          "No hay problema. Aún puede tomarlo si no es demasiado tarde.",
          "Gracias por avisar. Lo intentaremos de nuevo la próxima vez.",
          "No se preocupe. Seguiremos manteniendo el control.",
          "No pasa nada. Mañana es una nueva oportunidad."
        ]
    },

    "german": {
        "yes": [
            "In Ordnung. Ich erinnere Sie gleich noch einmal.",
            "Verstanden. Ich schicke Ihnen in Kürze eine weitere Erinnerung.",
            "Kein Problem. Ich melde mich bald wieder.",
            "Alles klar. Ich erinnere Sie in einer kleinen Weile noch einmal.",
            "Gut. Die nächste Erinnerung kommt bald."
        ],
        "no": [
            "Das ist in Ordnung. Bitte nehmen Sie es ein, wenn Sie können.",
            "Kein Problem. Sie können es noch einnehmen, wenn es nicht zu spät ist.",
            "Danke für die Rückmeldung. Beim nächsten Mal klappt es wieder.",
            "Alles gut. Wir bleiben gemeinsam dran.",
            "Keine Sorge. Morgen ist eine neue Gelegenheit."
        ]
    }
}

def date_time_to_utc(dt: datetime, tz_name: str | None = None) -> datetime:
    if dt.tzinfo is None:
        if tz_name:
            dt = dt.replace(tzinfo=ZoneInfo(tz_name))
    return dt.astimezone(ZoneInfo("UTC"))


def time_to_utc(preferred_time: datetime, tz_abbr: str) -> time:
    # local_time = datetime.strptime(preferred_time, "%H:%M").time()
    tz_name = TZ_MAP.get(tz_abbr.lower(), "UTC")
    today = date.today()
    local_dt = datetime.combine(today, preferred_time, tzinfo=ZoneInfo(tz_name))
    return local_dt.astimezone(ZoneInfo("UTC")).time()

def add_one_day(dt: datetime) -> datetime:
    return dt + timedelta(days=1)


async def get_or_create_caregiver(db: AsyncSession, phone: str, name: str):

    result = await db.execute(
        select(Caretaker).where(Caretaker.phone_number == phone)
    )
    caregiver = result.scalar_one_or_none()

    if caregiver:
        return caregiver, False

    # Create a new one
    caregiver = Caretaker(phone_number=phone, name=name)
    db.add(caregiver)
    await db.flush()
    return caregiver, True


def construct_mem0_memory_onboarding(message, message_type):
    if message_type == "mobility":
        return [
            {"role": "system", "content": "Do you have need any assistance moving around, or are you fully independant?"},
            {"role": "user", "content": message},
        ]
    elif message_type == "health_conditions":
        return [
            {"role": "system", "content": "Do you have any health conditions we should be aware of?"},
            {"role": "user", "content": message},
        ]
    elif message_type == "preferences":
        return [
            {"role": "system", "content": "What is your preferred communication channel?"},
            {"role": "user", "content": message},
        ]
    else:
        return [
            {"role": "system", "content": "Do you have any other information you'd like to share?"},
            {"role": "user", "content": message},
        ]
    

def generate_medication_whatsapp_response_message(language, taken: bool) -> str:
    lang_messages = MEDICATION_MESSAGES_MAP.get(language.lower(), MEDICATION_MESSAGES_MAP["english"])
    if taken:
        return random.choice(lang_messages["taken"])
    else:
        return random.choice(lang_messages["missed"])
    

def generate_reminder_later_whatsapp_response_message(
    language: str,
    answer: str
) -> str:
    # normalize language with safe fallback
    lang_messages = REMINDER_LATER_MESSAGES_MAP.get((language).lower(), REMINDER_LATER_MESSAGES_MAP["english"])

    # normalize answer
    normalized_answer = (answer or "").strip().lower()

    if normalized_answer not in ("yes", "no"):
        # safe fallback — treat unknown as no
        normalized_answer = "no"

    return random.choice(lang_messages[normalized_answer])
    

def calculate_streak(dates: list[date]) -> int:
    if not dates:
        return 0

    today = date.today()
    dates_set = set(dates)

    # Must have activity today or yesterday
    if today not in dates_set and (today - timedelta(days=1)) not in dates_set:
        return 0

    streak = 0
    check_day = today

    # If no session today, start from yesterday
    if check_day not in dates_set:
        check_day = today - timedelta(days=1)

    while check_day in dates_set:
        streak += 1
        check_day -= timedelta(days=1)

    return streak


def get_zoneinfo_safe(tz_name: str | None) -> ZoneInfo:
    """
    Return ZoneInfo or fallback to UTC if invalid/null.
    """
    try:
        if not tz_name:
            logger.warning("No timezone provided, defaulting to UTC.")
            return ZoneInfo("UTC")
        
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        logger.warning(f"Invalid timezone name: {tz_name}, defaulting to UTC.")
        return ZoneInfo("UTC")


def get_user_local_dt(timezone: str | None) -> datetime:
    return datetime.now(get_zoneinfo_safe(timezone))


def is_doctor_available(timezone: str | None) -> bool:
    """
    Doctors are available 10am-10pm local time, every day except Sunday.
    """
    local_dt = get_user_local_dt(timezone)
    if local_dt.weekday() == 6:  # Sunday
        return False
    return 10 <= local_dt.hour < 22


def convert_to_utc_datetime(tz_name: str, date: date | None = None, time: time | None = None, dt: datetime | None = None, normalize_seconds: bool = True) -> datetime:
    """
    Convert a local date+time OR datetime into UTC.

    Rules:
    - If dt is provided → use it
    - Else require both d and t
    - If dt is naive → attach tz_name
    - If dt already has tz → convert from it
    - Raises ValueError if insufficient inputs
    """

    try:
        tz = get_zoneinfo_safe(tz_name)

        # --- choose source datetime ---
        if dt is not None:
            local_dt = dt
        elif date is not None and time is not None:
            local_dt = datetime.combine(date, time)
        else:
            raise ValueError("Provide either dt OR both date and time")

        local_dt = local_dt.replace(tzinfo=tz)

        # --- convert to UTC ---
        dt_utc = local_dt.astimezone(ZoneInfo("UTC"))

        if normalize_seconds:
            dt_utc = dt_utc.replace(second=0, microsecond=0)

        return dt_utc
    except Exception as e:
        logger.error(f"Error in to_utc_datetime: {e}")
        return None


def convert_utc_time_to_local_time(
    utc_time: time,
    timezone_str: str,
    reference_date: date | None = None
) -> Optional[time]:
    if not utc_time or not timezone_str:
        return None
    
    if reference_date is None:
        reference_date = datetime.now(ZoneInfo("UTC")).date()

    utc_datetime = datetime.combine(
        reference_date,
        utc_time,
        tzinfo=ZoneInfo("UTC")
    )

    local_datetime = utc_datetime.astimezone(ZoneInfo(timezone_str))
    return local_datetime.time()


def convert_local_time_to_utc_time(
    local_time: time,
    timezone_str: str,
    reference_date: date | None = None
) -> Optional[time]:
    if not local_time or not timezone_str:
        return None
    
    if reference_date is None:
        reference_date = dt_now_in_timezone(timezone_str).date()

    local_datetime = datetime.combine(
        reference_date,
        local_time,
        tzinfo=ZoneInfo(timezone_str)
    )
    utc_datetime = local_datetime.astimezone(ZoneInfo("UTC"))
    return utc_datetime.time()


def get_iso_language(language):
    iso_language = LANGUAGE_MAP.get(language, None)
    if not iso_language:
        logger.error('iso language returned None')
        iso_language = 'es'
    return iso_language
    
def dt_now_in_timezone(tz_name: str) -> datetime:
    return datetime.now(ZoneInfo(tz_name))

def date_now_in_timezone(tz_name: str) -> date:
    return dt_now_in_timezone(tz_name).date()


def parse_time_string(time_str: str) -> time:
    try:
        if not time_str:
            return None
        hours, minutes = map(int, time_str.split(':'))
        return time(hour=hours, minute=minutes)
    except (ValueError, AttributeError):
        logger.error(f"Invalid time format: {time_str}. Expected format: 'HH:MM'")
        return None


def get_user_organization(user_id: int) -> Organization:
    from sqlalchemy.orm import joinedload, selectinload
    
    with SessionLocal() as db:
        user = db.query(User).options(
            joinedload(User.organization).selectinload(Organization.agents)
        ).filter(User.id == user_id).first()
        
        if not user:
            raise ValueError(f"User {user_id} not found")
        
        if not user.organization:
            raise ValueError(f"No organization found for user {user_id}")
        
        return user.organization
    
def get_recent_plans(db, user_id: int, plan_type: str, limit: int = 5) -> list[dict]:
    records = (
        db.execute(
            select(UserConversationPlan)
            .where(UserConversationPlan.user_id == user_id, UserConversationPlan.plan_type == plan_type)
            .order_by(UserConversationPlan.created_at.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return [r.plan for r in records]

def get_brain_coach_session_context(db, user_id: int, limit: int = 5) -> list[dict[str, Any]]:
        responses = (
            db.execute(
                select(BrainCoachResponses)
                .where(BrainCoachResponses.user_id == user_id)
                .options(selectinload(BrainCoachResponses.question))
                .order_by(BrainCoachResponses.created.asc())
            )
            .scalars()
            .all()
        )
        if not responses:
            return []

        sessions: Dict[str, list] = defaultdict(list)
        for r in responses:
            sessions[r.session_id].append(r)

        summaries = []
        for session_id, items in sessions.items():
            total = sum(r.score for r in items)
            max_s = sum((r.question.max_score or 1) for r in items)
            percent = round((total / max_s) * 100) if max_s else 0
            created_at = min((r.created for r in items if r.created), default=None)
            summaries.append({
                "session_id": session_id,
                "total_score": total,
                "max_score": max_s,
                "percent": percent,
                "question_count": len(items),
                "created": created_at.isoformat() if created_at else None,
            })

        summaries.sort(key=lambda x: x["created"] or "")
        return summaries[-limit:]
    
def get_medication_logs(db: Session, user_id: int, limit: int = 30) -> list[dict]:
    records = (
        db.execute(
            select(MedicationLog)
            .where(MedicationLog.user_id == user_id)
            .options(selectinload(MedicationLog.medication))
            .order_by(MedicationLog.created_at.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return [
        {
            "status": r.status,
            "medication_name": r.medication.name if r.medication else None,
            "dosage": r.medication.dosage if r.medication else None,
            "taken_at": r.taken_at.isoformat() if r.taken_at else None,
            "notes": r.notes,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in records
    ]


def generate_medication_reminder_conversation_plan(user: User) -> str | None:
    try:
        categories = [
            "health & conditions",
            "medication & treatment",
            "Flags & Alerts"
        ]
        with get_sync_session() as db:
            
            memories = asyncio.run(get_memories(user_id=user.id, categories=categories))
            medication_logs = get_medication_logs(db=db, user_id=user.id)
            recent_plans = get_recent_plans(db=db, user_id=user.id, plan_type=PromptTypeEnum.brain_coach_plan.value)
            plan = openai_service.generate_med_reminder_call_plan(
                db=db,
                context=CallPlanContext(
                    user=user,
                    agent_type=AgentTypeEnum.medication_reminder.value,
                    prompt_type=PromptTypeEnum.medication_reminder_plan.value,
                    recent_plans=recent_plans,
                    memories=memories,
                    required_task="generate a call plan for a medication reminder call with an older adult.",
                    medication_logs=medication_logs,
                ),
            )
            return plan.get("dynamic_variable")
    except Exception as e:
        logger.error(f"Failed to generate medication reminder conversation plan for user {user.id}: {e}")
        return None


def generate_brain_coach_conversation_plan(user: User) -> str | None:
    try:
        categories = [
            "cognitive & mood",
            "Mood & Emotional Patterns",
            "Cognitive Performance"
        ]
        with get_sync_session() as db:
            recent_plans = get_recent_plans(db=db, user_id=user.id, plan_type=PromptTypeEnum.brain_coach_plan.value)
            memories = asyncio.run(get_memories(user_id=user.id, categories=categories))
            brain_coach_sessions = get_brain_coach_session_context(db=db, user_id=user.id)

            plan = openai_service.generate_brain_coach_call_plan(
                db=db,
                context=CallPlanContext(
                    user=user,
                    agent_type=AgentTypeEnum.brain_coach.value,
                    prompt_type=PromptTypeEnum.brain_coach_plan.value,
                    recent_plans=recent_plans,
                    memories=memories,
                    brain_coach_sessions=brain_coach_sessions,
                    required_task="generate a call plan for a brain coach session with an older adult.",
                ),
            )
            return plan.get("dynamic_variable")
    except Exception as e:
        logger.error(f"Failed to generate brain coach conversation plan for user {user.id}: {e}")
        return None


def generate_check_up_conversation_plan(user: User) -> str | None:
    try:
        categories = [
            "routine & environment",
            "social life & companionship",
            "values, faith & life story",
            "Recent Events & Life Moments",
            "Mood & Emotional Patterns",
            "Conversation History Patterns"
        ]
        
        with get_sync_session() as db:
            memories = asyncio.run(get_memories(user_id=user.id, categories=categories))
            recent_plans = get_recent_plans(db=db, user_id=user.id, plan_type=PromptTypeEnum.conversation_plan.value) 
            plan = openai_service.generate_call_plan(
                db = db,
                context=CallPlanContext(
                    user=user,
                    agent_type=AgentTypeEnum.check_in.value,
                    prompt_type=PromptTypeEnum.conversation_plan.value,
                    recent_plans=recent_plans,
                    memories=memories,
                    required_task=(
                        "generate a call plan for a check-up call with an older adult. "
                    ),
                ),
            )
            return plan.get("dynamic_variable")
    except Exception as e:
        logger.error(f"Failed to generate check-up conversation plan for user {user.id}: {e}")
        return None