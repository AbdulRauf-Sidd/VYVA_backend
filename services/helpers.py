import random
import string
import logging
from datetime import datetime, timezone

from scripts.utils import get_user_local_dt
# from passlib.context import CryptContext

logger = logging.getLogger(__name__)

MEDICATION_REMINDER_MESSAGE_MAP = {
    'en': "hello {first_name}, this is a reminder to take your medication.",
    'es': "hola {first_name}, este es un recordatorio para tomar su medicamento.",
    'de': "Hallo {first_name}, dies ist eine Erinnerung, Ihr Medikament einzunehmen."
}


ONBOARDING_MESSAGE_MAP = {
    'en': "Hello {first_name}, welcome to VYVA!",
    'es': "Hola {first_name}, ¡bienvenido a VYVA!",
    'de': "Hallo {first_name}, willkommen bei VYVA!"
}

GENERAL_MESSAGE_MAP = {
    'en': "Hello {first_name}, How can I help you?",
    'es': "Hola {first_name}. En qué le puedo ayudar?",
    'de': "Hallo {first_name}, wie kann ich Ihnen helfen?"
}

MAIN_AGENT_INITITAL_FIRST_MESSAGE_MAP = {
    'en': "Hello, {first_name}. I'm VYVA."
          "I'm here to support you and help with your well-being, reminders, and daily life. How can I help you today?",
    'es': "Hola, {first_name}. Soy VYVA."
          "Estoy aquí para acompañarle y ayudarle con su bienestar, recordatorios y apoyo en su día a día."
          "¿En qué le puedo ayudar hoy?",
    'de': "Hallo, {first_name}. Ich bin VYVA."
          "Ich bin hier, um Sie zu unterstützen und Ihnen bei Ihrem Wohlbefinden, Erinnerungen und Alltag zu helfen. Wie kann ich Ihnen heute helfen?"
}

USER_NOT_PICKED_UP_MESSAGE_MAP = {
    'en': "Did not answer our check-in call.",
    'es': "no respondió nuestra llamada de verificación.",
    'de': "Anruf nicht beantwortet."
}


def generate_random_string(length=8):
    return ''.join(random.choices(string.ascii_uppercase + string.digits, k=length))

def construct_whatsapp_sms_message(user):
    meds = user['medications']
    medication_detail_string = "- "
    length = len(meds)
    for i, med in enumerate(meds):
        if i == length - 1:
            medication_detail_string += med['medication_name'] + ", " + med['medication_dosage']
        else:        
            medication_detail_string += med['medication_name'] + ", " + med['medication_dosage'] + "\n- "

    content = {1: user['first_name'], 2: medication_detail_string}
    logger.info(f"Whatsapp Message Generated for User {user['user_id']}: {content}")
    return content

def construct_sms_body_from_template_for_reminders(content, language='en'):
    if language == 'en':
        return f"Hello {content[1]}, \nPlease remember to take the following medications:\n{content[2]} \n\n- VYVA"
    if language == 'es':
        return f"Hola {content[1]}, \nes hora de tus medicamentos:\n{content[2]} \n\n- VYVA"

BRAIN_COACH_TYPE_LABELS = {
    "trivia": "Trivia",
    "cognitive_assessment": "Cognitive Assessment",
    "chess": "Chess",
    "memory": "Memory",
    "games": "Games",
}


def construct_whatsapp_brain_coach_message(
    first_name,
    report_content,
    suggestions,
    question_type=None,
):
    current_date = datetime.now(timezone.utc).strftime("%A, %B %d, %Y")

    user_score = sum(rep.get("score", 0) for rep in report_content)
    total_max_score = sum(rep.get("max_score", 0) for rep in report_content)
    percentage = round((user_score / total_max_score) * 100) if total_max_score else 0

    session_type = f"Brain Coach - {BRAIN_COACH_TYPE_LABELS.get(question_type, "")}"

    content = {
        1: first_name,
        2: current_date,
        3: session_type,
        4: f"{percentage}%",
        5: suggestions
    }

    return content


def construct_whatsapp_weekly_brain_coach_message(
    first_name,
    week_start,
    week_end,
    category_breakdown,
):
    """
    category_breakdown: list of {"category": <raw QuestionType value>, "score": int, "max_score": int, "sessions": int}
    """
    week_range = f"{week_start.strftime('%b %d')} - {week_end.strftime('%b %d, %Y')}"

    total_score = sum(cat["score"] for cat in category_breakdown)
    total_max_score = sum(cat["max_score"] for cat in category_breakdown)
    percentage = round((total_score / total_max_score) * 100) if total_max_score else 0

    breakdown_lines = [
        f"{BRAIN_COACH_TYPE_LABELS.get(cat['category'], cat['category'])}: "
        f"{cat['score']}/{cat['max_score']} "
        f"({round((cat['score'] / cat['max_score']) * 100) if cat['max_score'] else 0}%) "
        f"- {cat['sessions']} session{'s' if cat['sessions'] != 1 else ''}"
        for cat in category_breakdown
    ]
    breakdown_text = "\n".join(breakdown_lines)

    content = {
        1: first_name,
        2: week_range,
        3: breakdown_text,
        4: f"{total_score}/{total_max_score}",
        5: f"{percentage}%",
    }

    return content


def construct_whatsapp_weekly_no_activity_message(
    first_name,
    week_start,
    week_end,
):
    week_range = f"{week_start.strftime('%b %d')} - {week_end.strftime('%b %d, %Y')}"

    content = {
        1: first_name,
        2: week_range,
    }

    return content



def construct_general_welcome_message(first_name, iso_language='en'):
    return GENERAL_MESSAGE_MAP.get(iso_language).format(first_name=first_name)

def construct_initial_agent_message_for_reminders(first_name, iso_language='en'):
    return MEDICATION_REMINDER_MESSAGE_MAP.get(iso_language).format(first_name=first_name)

def constuct_initial_agent_message_for_onboarding(first_name, iso_language='en'):
    return ONBOARDING_MESSAGE_MAP.get(iso_language).format(first_name=first_name)


def construct_user_not_picked_up_message(iso_language: str) -> str:
    message_template = USER_NOT_PICKED_UP_MESSAGE_MAP.get(iso_language, USER_NOT_PICKED_UP_MESSAGE_MAP['en'])
    return message_template

def construct_welcome_message_for_main_agent(first_name, iso_language='en', first_time=False):
    if first_time:
        return MAIN_AGENT_INITITAL_FIRST_MESSAGE_MAP.get(iso_language).format(first_name=first_name)
    else:
        return construct_general_welcome_message(first_name, iso_language)
    

def construct_user_dynamic_variables(user):
    if not user:
        return {
            "user_id": "",
            "address": "",
            "first_name": "",
            "name": "",
            'email': "",
            "phone_number": "",
            "local_time": "",
            "timezone": "",
            'preferred_reports_channel': "",
            'health_conditions': "",
            'mobility_issues': "",
            'recent_calls': "",
            'whatsapp_history': "",
        }
    
    local_time = get_user_local_dt(user.timezone) if user and user.timezone else ""
    dynamic_variables = {
        "user_id": user.id if user else "",
        "address": user.full_address if user else user.address if user else "",
        "first_name": user.first_name if user else "",
        "name": user.full_name if user else "",
        "phone_number": user.phone_number if user else "",
        'email': user.email if user else "",
        "local_time": local_time.time().strftime("%H:%M") if local_time else "",
        "timezone": user.timezone if user else "",
        'preferred_reports_channel': user.preferred_reports_channel if user else "",
        'health_conditions': user.health_conditions if user else "",
        'mobility_issues': user.mobility if user else "",
        'recent_calls': "",  # filled for inbound calls only
        'whatsapp_history': "",  # same
    }
    return dynamic_variables


def construct_dynamic_variables_from_payload(payload):

    return {
        "user_id": payload.get("user_id", ""),
        "first_name": payload.get("first_name", ""),
        "phone_number": payload.get("phone_number", ""),
        "address": payload.get("address", ""),
        "local_time": payload.get("local_time", ""),
        "health_conditions": payload.get("health_conditions", ""),
        "mobility_issues": payload.get("mobility_issues", ""),
        "name": payload.get("name", ""),
        "email": payload.get("email", ""),
        "timezone": payload.get("timezone", ""),
        "preferred_reports_channel": payload.get("preferred_reports_channel", "")
    }