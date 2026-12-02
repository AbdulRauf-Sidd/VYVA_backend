"""
Ad-hoc manual test functions. Not run via pytest - call these directly,
e.g.:

    python -c "from scripts.tests import test_send_weekly_brain_coach_report; test_send_weekly_brain_coach_report(1)"
    python -c "from scripts.tests import test_send_session_brain_coach_report; test_send_session_brain_coach_report(1)"
"""

import logging

from core.database import get_sync_session
from models.user import User
from models.brain_coach import BrainCoachQuestions, BrainCoachResponses, QuestionTranslations
from models.organization import TemplateTypeEnum, TwilioWhatsappTemplates
from scripts.utils import LANGUAGE_MAP, get_user_local_dt
from tasks.brain_coach_tasks import build_weekly_brain_coach_report
from services.helpers import construct_whatsapp_brain_coach_message
from services.whatsapp_service import whatsapp_service

logger = logging.getLogger(__name__)

TEST_WHATSAPP_NUMBER = "+923152526525"


def _send_whatsapp_report(db, user: User, template_type: str, whatsapp_content: dict):
    template = (
        db.query(TwilioWhatsappTemplates)
        .filter(
            TwilioWhatsappTemplates.template_type == template_type,
            TwilioWhatsappTemplates.language == user.preferred_consultation_language,
        )
        .first()
    )

    if not template:
        logger.error(
            f"No WhatsApp template found for type {template_type}, "
            f"language {user.preferred_consultation_language}"
        )
        return

    whatsapp_service.send_message_sync(
        to_phone=TEST_WHATSAPP_NUMBER,
        template_data=whatsapp_content,
        template_id=template.template_id,
        language=user.preferred_consultation_language,
    )

    logger.info(f"Sent {template_type} report for user {user.id} to {TEST_WHATSAPP_NUMBER}")


def test_send_weekly_brain_coach_report(user_id: int):
    """
    Builds the weekly brain coach report for the given user and sends it to
    a hardcoded WhatsApp number, regardless of the user's own phone number
    or preferred_reports_channel.
    """
    with get_sync_session() as db:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            logger.error(f"User {user_id} not found")
            return

        local_dt = get_user_local_dt(user.timezone)
        template_type, whatsapp_content, _report_content, _week_start, _week_end = (
            build_weekly_brain_coach_report(db, user, local_dt)
        )

        _send_whatsapp_report(db, user, template_type, whatsapp_content)


def test_send_session_brain_coach_report(user_id: int):
    """
    Builds the report for the user's most recent brain coach session and
    sends it to a hardcoded WhatsApp number, regardless of the user's own
    phone number or preferred_reports_channel.
    """
    with get_sync_session() as db:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            logger.error(f"User {user_id} not found")
            return

        latest_session_id = (
            db.query(BrainCoachResponses.session_id)
            .filter(BrainCoachResponses.user_id == user_id)
            .order_by(BrainCoachResponses.created.desc())
            .limit(1)
            .scalar()
        )

        if not latest_session_id:
            logger.error(f"No brain coach sessions found for user {user_id}")
            return

        responses = (
            db.query(BrainCoachResponses)
            .filter(
                BrainCoachResponses.user_id == user_id,
                BrainCoachResponses.session_id == latest_session_id,
            )
            .order_by(BrainCoachResponses.created.desc())
            .all()
        )

        question_ids = [response.question_id for response in responses]
        iso_language = LANGUAGE_MAP.get(
            (user.preferred_consultation_language or "english").lower(), "en"
        )

        questions = (
            db.query(BrainCoachQuestions, QuestionTranslations)
            .join(QuestionTranslations, BrainCoachQuestions.id == QuestionTranslations.question_id)
            .filter(
                BrainCoachQuestions.id.in_(question_ids),
                QuestionTranslations.language == iso_language,
            )
            .order_by(BrainCoachQuestions.id)
            .all()
        )

        report_content = []
        category = None
        for question, translation in questions:
            for response in responses:
                if question.id != response.question_id:
                    continue

                category = category or question.category
                report_content.append({
                    "question_text": translation.question_text,
                    "question_type": translation.question_type,
                    "theme": translation.theme,
                    "score": response.score,
                    "max_score": question.max_score,
                    "tier": question.tier,
                    "session": question.session,
                })

        whatsapp_content = construct_whatsapp_brain_coach_message(
            user.first_name,
            report_content,
            "Great job this session - keep it up!",
            category,
        )

        _send_whatsapp_report(db, user, TemplateTypeEnum.brain_coach.value, whatsapp_content)


def test_brain_coach_outbound_call(user_id: int):
    """
    Fires a brain coach outbound call for a user, bypassing check-in scheduling.
    Prints each step so you can see where it fails.

    python -c "from scripts.tests import test_brain_coach_outbound_call; test_brain_coach_outbound_call(1)"
    """
    from sqlalchemy.orm import selectinload
    from core.database import SessionLocal
    from models.organization import Organization, AgentTypeEnum
    from scripts.utils import generate_brain_coach_conversation_plan
    from services.elevenlabs_service import make_brain_coach_call
    from services.helpers import construct_user_dynamic_variables

    db = SessionLocal()
    try:
        user = (
            db.query(User)
            .options(selectinload(User.organization).selectinload(Organization.agents))
            .filter(User.id == user_id)
            .first()
        )
        if not user:
            print(f"User {user_id} not found")
            return

        agent_id = next(
            (a.agent_id for a in user.organization.agents if a.agent_type == AgentTypeEnum.brain_coach.value),
            None,
        )
        print(f"user={user.id} phone={user.phone_number} lang={user.preferred_consultation_language} "
              f"org={user.organization.id} phone_number_id={user.organization.phone_number_id} agent_id={agent_id}")
        if not agent_id:
            print("No brain coach agent found for this user's organization")
            return

        payload = {
            "user_id": user.id,
            "agent_id": agent_id,
            "first_name": user.first_name,
            "phone_number": user.phone_number,
            "language": user.preferred_consultation_language,
            "phone_number_id": user.organization.phone_number_id,
        }
        payload = {**construct_user_dynamic_variables(user), **payload}

        try:
            plan = generate_brain_coach_conversation_plan(user)
            if plan:
                payload["conversation_plan"] = plan
            print(f"conversation plan generated: {bool(plan)}")
        except Exception as e:
            print(f"conversation plan failed (continuing without): {e}")

        response = make_brain_coach_call(payload)
        print(f"ElevenLabs response: {response}")
        if response is None:
            print("Call failed - see logs / OutboundCallLog for the error")
    finally:
        db.close()


def test_send_onboarding_whatsapp(user_id: int, send_to_caregiver: bool = False):
    """
    Sends the onboarding magic link WhatsApp (via Meta) to a user. Creates a real
    temp token and sends to the user's real number. Caregiver SMS is not sent.

    python -c "from scripts.tests import test_send_onboarding_whatsapp; test_send_onboarding_whatsapp(1)"
    """
    from scripts.onboarding_utils import send_onboarding_sms

    with get_sync_session() as db:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            print(f"User {user_id} not found")
            return
        phone = user.phone_number
        print(f"user={user.id} phone={phone} lang={user.preferred_consultation_language} org={user.organization_id}")

    try:
        link = send_onboarding_sms(phone_number=phone, send_to_caregiver=send_to_caregiver)
        print(f"Sent. Base link: {link}")
    except Exception as e:
        print(f"Failed: {e}")


def test_elevenlabs_dial(agent_id: str, to_number: str, phone_number_id: str, language: str = "en"):
    """
    Minimal raw outbound call to isolate SIP/dial problems: no dynamic variables,
    no app logic. Swap agent_id to see if the agent is what changes the result.

    python -c "from scripts.tests import test_elevenlabs_dial; test_elevenlabs_dial('agent_...', '+34...', 'phnum_...')"
    """
    import requests
    from core.config import settings

    response = requests.post(
        settings.ELEVENLABS_OUTBOUND_CALL_URL,
        headers={"xi-api-key": settings.ELEVENLABS_API_KEY},
        json={
            "agent_id": agent_id,
            "agent_phone_number_id": phone_number_id,
            "to_number": to_number,
            "conversation_initiation_client_data": {
                "conversation_config_override": {"agent": {"language": language}},
            },
        },
    )
    print(response.status_code, response.text)


def test_inspect_call(call_sid: str, raw: bool = False):
    """
    Shows how ElevenLabs reports a call and how our normalizer classifies it.
    Pass raw=True to print the full JSON.

    python -c "from scripts.tests import test_inspect_call; test_inspect_call('conv_...')"
    """
    import json
    from scripts.inspect_calls import fetch, signature
    from services.elevenlabs_service import normalize_call_status

    conv = fetch(call_sid)
    if "_fetch_error" in conv:
        print(f"Fetch error: {conv['_fetch_error']}")
        return

    for key, value in signature(conv).items():
        print(f"{key}: {value}")
    print(f"phone_call: {json.dumps((conv.get('metadata') or {}).get('phone_call'), indent=2, default=str)}")
    print(f"normalized: {normalize_call_status(conv)}")
    if raw:
        print(json.dumps(conv, indent=2, default=str))


def test_send_medication_reminder(user_id: int, to_number: str = TEST_WHATSAPP_NUMBER):
    """
    Sends the WhatsApp medication reminder (template + Yes/No buttons) for the user's
    active medications, by running the real send_whatsapp_medication_reminder task.

    Sends to `to_number` (default TEST_WHATSAPP_NUMBER), not to the user. This creates real
    unconfirmed medication logs, which is what the Yes/No buttons update. Tapping a button
    is only handled if the replying number belongs to a user, so to test the buttons end to
    end pass the user's own number as to_number.

    python -c "from scripts.tests import test_send_medication_reminder; test_send_medication_reminder(1)"
    """
    from sqlalchemy.orm import selectinload
    from models.medication import Medication
    from scripts.medication_utils import build_medication_payload
    from tasks.medication_tasks import send_whatsapp_medication_reminder

    logging.basicConfig(level=logging.INFO)

    with get_sync_session() as db:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            print(f"User {user_id} not found")
            return

        medications = (
            db.query(Medication)
            .options(selectinload(Medication.times_of_day))
            .filter(Medication.user_id == user_id, Medication.is_active.is_(True))
            .all()
        )
        meds = [
            build_medication_payload(med, med.times_of_day[0])
            for med in medications
            if med.times_of_day
        ]
        if not meds:
            print(f"User {user_id} has no active medications with a time set")
            return

        payload = {
            "user_id": user.id,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "phone_number": to_number,
            "language": user.preferred_consultation_language,
            "medications": meds,
        }
        print(f"Sending reminder for {[m['medication_name'] for m in meds]} to {to_number} "
              f"(language={user.preferred_consultation_language})")

    # The task logs any error instead of raising, so watch the output for 'error in send_whatsapp_medication_reminder'
    send_whatsapp_medication_reminder.run(payload)


def test_engagement_flows(user_ids=None):
    """
    Dry run of all engagement funnels: prints what WOULD be sent or queued, writes and sends nothing.
    Only users with engagement_outreach = true are considered. Optional: a list of user ids.
        python -c "from scripts.tests import test_engagement_flows; test_engagement_flows([12])"
    """
    from tasks.engagement_tasks import run_flows

    actions = run_flows(dry_run=True, user_ids=user_ids)
    print("\n".join(actions) if actions else "Nothing would fire.")
