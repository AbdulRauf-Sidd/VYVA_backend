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


def test_checkin_escalation(user_id: int = 1, emergency_to: str = None, attempts: int = 3, gap_seconds: int = 120):
    """
    PLACES REAL CALLS. Calls the user with the check-up agent; if unanswered after `attempts`
    tries, calls the organization's "check-in misses" emergency number with the emergency agent.
    Pass emergency_to (your own phone) to dial that instead of the organization's number.

    Runs in the foreground and needs no Celery. It creates no scheduled session, so the automatic
    retries and escalation do not also fire. Ignores the user's channel and emergency settings.
    The caretaker is not contacted.

    python -c "from scripts.tests import test_checkin_escalation; test_checkin_escalation(1, emergency_to='+...')"
    """
    import time
    from sqlalchemy.orm import selectinload
    from models.organization import Organization, AgentTypeEnum
    from models.emergency_numbers import EmergencyNumber, EmergencyNumberTypeEnum
    from scripts.utils import generate_check_up_conversation_plan, get_iso_language
    from services.elevenlabs_service import call_agent, get_call_status_from_elevenlabs, make_check_up_call
    from services.helpers import construct_user_dynamic_variables, construct_user_not_picked_up_message

    with get_sync_session() as db:
        user = (
            db.query(User)
            .options(selectinload(User.organization).selectinload(Organization.agents))
            .filter(User.id == user_id)
            .first()
        )
        if not user or not user.organization:
            print(f"User {user_id} not found or has no organization")
            return

        agents = {a.agent_type: a.agent_id for a in user.organization.agents if a.is_active}
        check_in_agent = agents.get(AgentTypeEnum.check_in.value)
        emergency_agent = agents.get(AgentTypeEnum.emergency_responder.value)
        number = emergency_to
        if not number:
            record = db.query(EmergencyNumber).filter(
                EmergencyNumber.organization_id == user.organization.id,
                EmergencyNumber.type == EmergencyNumberTypeEnum.check_in_misses,
            ).first()
            number = record.phone_number if record else None

        if not check_in_agent or not emergency_agent:
            print(f"Missing active agent: check_in={check_in_agent} emergency_responder={emergency_agent}")
            return
        if not number or number.strip() in ("0", "+0"):
            print(f"No usable emergency number: {number!r}")
            return

        base = {
            "user_id": user.id,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "phone_number": user.phone_number,
            "language": user.preferred_consultation_language or "spanish",
            "address": user.full_address,
            "phone_number_id": user.organization.phone_number_id,
        }
        check_in_payload = {**construct_user_dynamic_variables(user), **base, "agent_id": check_in_agent}
        try:
            plan = generate_check_up_conversation_plan(user)
            if plan:
                check_in_payload["conversation_plan"] = plan
        except Exception as e:
            print(f"Conversation plan failed, continuing without: {e}")
        emergency_payload = {
            "full_name": user.full_name,
            "address": user.full_address,
            "phone_number": user.phone_number,
            "emergency": construct_user_not_picked_up_message(get_iso_language(user.preferred_consultation_language)),
            "language": base["language"],
            "phone_number_id": user.organization.phone_number_id,
        }
        user_phone = user.phone_number

    source = "your override" if emergency_to else "the ORGANIZATION'S REAL emergency number"
    print(f"Check-in calls go to {user_phone} (up to {attempts}).\nIf unanswered, {number} is called ({source}).")

    for attempt in range(1, attempts + 1):
        response = make_check_up_call(check_in_payload)
        conversation_id = (response or {}).get("conversation_id")
        status = "failed"
        if conversation_id:
            print(f"Attempt {attempt}: dialled ({conversation_id}), waiting for the outcome...")
            deadline = time.time() + 900
            while True:
                time.sleep(15)
                result = get_call_status_from_elevenlabs(conversation_id)
                if result.get("is_final"):
                    status = result["status"]
                    break
                if time.time() > deadline:
                    print("No outcome after 15 minutes. Stopping without calling the emergency number.")
                    return
        print(f"Attempt {attempt}: {status}")

        # Same rule as the real flow: only no_answer and failed count as a miss
        if status not in ("no_answer", "failed"):
            print("Not a miss, no emergency call.")
            return
        if attempt < attempts:
            print(f"Retrying in {gap_seconds} seconds...")
            time.sleep(gap_seconds)

    response = call_agent(
        agent_id=emergency_agent, phone_number=number, payload=emergency_payload,
        agent_type=AgentTypeEnum.emergency_responder.value, user_id=user_id,
    )
    print(f"Emergency call placed: {response}")


def test_whatsapp_call_permission(user_id=1):
    """
    REAL: asks ElevenLabs to call the user on WhatsApp with the brain coach agent. If they have not
    allowed calls yet, they get the permission request first and the call starts once they accept.
        python -c "from scripts.tests import test_whatsapp_call_permission; test_whatsapp_call_permission(1)"
    """
    from sqlalchemy import select
    from core.database import get_sync_session
    from models.outbound_call_logs import OutboundCallLog
    from services.whatsapp_call import make_whatsapp_call

    result = make_whatsapp_call(user_id, "brain_coach")
    print(f"Result: {result}")

    # the exact request and ElevenLabs reply (only logged if the request got as far as ElevenLabs)
    with get_sync_session() as db:
        log = db.execute(select(OutboundCallLog).order_by(OutboundCallLog.id.desc()).limit(1)).scalars().first()
        if log and (log.params or {}).get("whatsapp_user_id"):
            sent = {k: v for k, v in log.params.items() if k != "conversation_initiation_client_data"}
            print(f"Sent: {sent}")
            print(f"ElevenLabs response: {log.response}")


def test_caretaker_magic_link(phone_number):
    """
    Prints a caregiver login link to open in the browser. Sends nothing, but saves a real login token.
        python -c "from scripts.tests import test_caretaker_magic_link; test_caretaker_magic_link('+34600000000')"
    """
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import select
    from core.config import settings
    from core.database import get_sync_session
    from models.authentication import CaretakerTempToken
    from models.user import Caretaker
    from services.brain_coach_report_link import BASE_URL

    with get_sync_session() as db:
        caretaker = db.execute(
            select(Caretaker).where(Caretaker.phone_number == phone_number)
        ).scalars().first()
        if not caretaker:
            print(f"No caregiver with phone number {phone_number}")
            return
        token = CaretakerTempToken(
            caretaker_id=caretaker.id,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=settings.SESSION_DURATION),
            used=False,
        )
        db.add(token)
        db.commit()
        print(f"Caregiver: {caretaker.full_name} (id {caretaker.id})")
        print(f"{BASE_URL}/magic-login?token={token.token}")


CALL_PERMISSION_TEMPLATE = "vyva_welcome_call_offer_v2"


def test_send_call_offer_template(user_id: int = 1):
    """
    REAL send: the call permission template to the user, directly through Meta. No call is placed.
        python -c "from scripts.tests import test_send_call_offer_template; test_send_call_offer_template(1)"
    """
    import asyncio
    import re
    from services.meta_templates import fetch_meta_templates
    from services.meta_whatsapp_service import send_meta_whatsapp_template

    with get_sync_session() as db:
        user = db.get(User, user_id)
        phone, first_name = user.phone_number, user.first_name or ""

    template = next((t for t in asyncio.run(fetch_meta_templates())
                     if t["name"] == CALL_PERMISSION_TEMPLATE and t["code"] == "en"), None)
    if not template:
        print(f"Meta has no {CALL_PERMISSION_TEMPLATE} template in 'en'")
        return
    print(f"Template ({template['status']}): {template['body']}")
    # any numbered variable in the body gets the user's first name
    payload = {n: first_name for n in re.findall(r"\{\{\s*(\d+)\s*\}\}", template["body"])}
    print(send_meta_whatsapp_template(phone, CALL_PERMISSION_TEMPLATE, "en", payload=payload or None))


def test_elevenlabs_whatsapp_call(user_id: int = 1, agent_type: str = "main_agent"):
    """
    REAL call through ElevenLabs' WhatsApp calling API, printing its raw answer. Rings at once if the user
    has already allowed calls; otherwise ElevenLabs sends the permission template first.
        python -c "from scripts.tests import test_elevenlabs_whatsapp_call; test_elevenlabs_whatsapp_call(1)"
    """
    import requests
    from sqlalchemy import select
    from core.config import settings
    from models.organization import OrganizationAgents
    from services.helpers import construct_user_dynamic_variables
    from services.meta_whatsapp_service import normalize_phone
    from services.whatsapp_call import URL

    with get_sync_session() as db:
        user = db.get(User, user_id)
        agent_id = db.execute(
            select(OrganizationAgents.agent_id).where(
                OrganizationAgents.organization_id == user.organization_id,
                OrganizationAgents.agent_type == agent_type,
                OrganizationAgents.is_active.is_(True),
            )
        ).scalars().first()
        if not agent_id:
            print(f"No active {agent_type} agent for organization {user.organization_id}")
            return
        variables = {**construct_user_dynamic_variables(user), "last_name": user.last_name}
        phone = normalize_phone(user.phone_number)

    response = requests.post(URL, headers={"xi-api-key": settings.ELEVENLABS_API_KEY}, timeout=30, json={
        "whatsapp_phone_number_id": settings.META_WHATSAPP_PHONE_NUMBER_ID,
        "whatsapp_user_id": phone,
        "whatsapp_call_permission_request_template_name": "call_permission_test",
        "whatsapp_call_permission_request_template_language_code": "en",
        "agent_id": agent_id,
        "conversation_initiation_client_data": {
            "dynamic_variables": {k: "" if v is None else v for k, v in variables.items()},
        },
    })
    print(response.status_code, response.text)


def test_send_session_whatsapp(user_id: int = 1, kind: str = "check_up_call"):
    """
    REAL send: the scheduled check-in (kind 'check_up_call') or brain coach invite (kind 'brain_coach') WhatsApp
    message, to the user's own number so the buttons work. Creates a session row for the buttons to point at.
        python -c "from scripts.tests import test_send_session_whatsapp; test_send_session_whatsapp(1, 'check_up_call')"
        python -c "from scripts.tests import test_send_session_whatsapp; test_send_session_whatsapp(1, 'brain_coach')"
    """
    from datetime import datetime, timezone
    from sqlalchemy import select
    from core.config import settings
    from models.user_check_ins import ScheduledSession, UserCheckin
    from services.checkin_whatsapp import send_session_whatsapp

    if not settings.WHATSAPP_INITIATION_ENABLED:
        print("WHATSAPP_INITIATION_ENABLED is false: nothing would be sent")
        return
    with get_sync_session() as db:
        user = db.get(User, user_id)
        checkin = db.execute(
            select(UserCheckin).where(UserCheckin.user_id == user_id, UserCheckin.check_in_type == kind)
        ).scalars().first()
        if not checkin:
            print(f"User {user_id} has no {kind} check-in set up")
            return
        session = ScheduledSession(session_type=kind, scheduled_at=datetime.now(timezone.utc),
                                   user_checkin_id=checkin.id, is_completed=False)
        db.add(session)
        db.commit()
        sent = send_session_whatsapp(db, user, session, kind)
        print(f"Sent to {user.phone_number}: {sent} (session {session.id}, status {session.status})")


def test_ai_agent(user_id: int, messages):
    """
    Runs one message, or a list of them in order, through the WhatsApp AI agent as if the user had sent them,
    and prints what it did. Uses OpenAI for real. Nothing is sent to WhatsApp and no change is applied (a
    confirmed change is only reported). The rows it creates are removed afterwards.
        python -c "from scripts.tests import test_ai_agent; test_ai_agent(1, ['what medications do I take?'])"
        python -c "from scripts.tests import test_ai_agent; test_ai_agent(1, ['add aspirin 100mg at 8am', 'yes'])"
    """
    import asyncio
    import re
    import uuid
    from sqlalchemy import delete, func, select
    from core.database import AsyncSessionLocal
    from models.ai_agent import AiAgentMessage, AiAgentPendingAction, AiAgentState
    from models.whatsapp_messages import WhatsappMessage
    from services.ai_agent.agent import answer_whatsapp_message

    messages = [messages] if isinstance(messages, str) else messages

    async def run():
        async with AsyncSessionLocal() as db:
            user = await db.get(User, user_id)
            digits = re.sub(r"\D", "", user.phone_number or "")
            top = lambda column: select(func.coalesce(func.max(column), 0))
            before_ai = (await db.execute(top(AiAgentMessage.id))).scalar_one()
            before_pending = (await db.execute(top(AiAgentPendingAction.id))).scalar_one()
            state = await db.get(AiAgentState, user_id)
            before_state = state.last_message_id if state else None
        seen = before_ai
        try:
            for text in messages:
                async with AsyncSessionLocal() as db:
                    db.add(WhatsappMessage(direction="in", phone_number=digits, user_id=user_id, message_type="text",
                                           wa_message_id=f"test-{uuid.uuid4()}", body=text, status="received"))
                    await db.commit()
                print(f"\nUser: {text}")
                await answer_whatsapp_message(digits, dry_run=True)
                async with AsyncSessionLocal() as db:
                    rows = (await db.execute(select(AiAgentMessage).where(
                        AiAgentMessage.user_id == user_id, AiAgentMessage.id > seen, AiAgentMessage.role != "user"
                    ).order_by(AiAgentMessage.id))).scalars().all()
                for row in rows:
                    seen = max(seen, row.id)
                    if row.role == "tool":
                        print(f"   {row.tool_name} [{row.status}, {row.duration_ms} ms] -> {row.content['content'][:200]}")
                    elif row.content.get("tool_calls"):
                        for call in row.content["tool_calls"]:
                            print(f"   calls {call['function']['name']}({call['function']['arguments']})")
                    else:
                        print(f"Agent: {row.content['content']}")
        finally:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(AiAgentMessage).where(AiAgentMessage.user_id == user_id, AiAgentMessage.id > before_ai))
                await db.execute(delete(AiAgentPendingAction).where(
                    AiAgentPendingAction.user_id == user_id, AiAgentPendingAction.id > before_pending))
                await db.execute(delete(WhatsappMessage).where(
                    WhatsappMessage.user_id == user_id, WhatsappMessage.wa_message_id.like("test-%")))
                state = await db.get(AiAgentState, user_id)
                if state and before_state is None:
                    await db.delete(state)
                elif state:
                    state.last_message_id = before_state
                await db.commit()

    asyncio.run(run())


def test_transcribe_voice_note(path: str, language_code: str = None):
    """
    Transcribes an audio file with OpenAI exactly as voice notes are, to check the format is accepted. Real call.
    WhatsApp voice notes are .ogg (Opus): save one from the chat and pass its path.
        python -c "from scripts.tests import test_transcribe_voice_note; test_transcribe_voice_note('/tmp/note.ogg', 'es')"
    """
    import asyncio
    import mimetypes
    from services.ai_agent.voice_notes import transcribe_audio

    mime_type = mimetypes.guess_type(path)[0] or "audio/ogg"
    with open(path, "rb") as audio_file:
        print(asyncio.run(transcribe_audio(audio_file.read(), mime_type, language_code)))


def test_list_mem0_memories(user_count: int = 15):
    """Prints the mem0 memories of the most recently created users. Read-only."""
    from sqlalchemy import select
    from core.database import SessionLocal
    from models.user import User
    from services.mem0 import get_mem0_client

    with SessionLocal() as db:
        users = db.execute(select(User).order_by(User.id.desc()).limit(user_count)).scalars().all()
        users = [(user.id, user.full_name or user.first_name) for user in users]

    client = get_mem0_client()
    for user_id, name in users:
        memories = client.get_all(filters={"user_id": str(user_id)}).get("results", [])
        print(f"\n=== User {user_id} ({name}): {len(memories)} memories ===")
        for memory in memories:
            print(f"  {(memory.get('created_at') or '')[:10]}  {memory.get('memory')}")


def test_generate_call_plan(user_id: int = 1, kind: str = "check_in"):
    """Generates a real call plan with the configured model and prints it. kind: check_in | brain_coach | medication_reminder.
    The plan is saved to the user's plan history, like a real one."""
    from core.config import settings
    from core.database import SessionLocal
    from models.user import User
    from scripts.utils import (
        generate_brain_coach_conversation_plan, generate_check_up_conversation_plan,
        generate_medication_reminder_conversation_plan,
    )
    from services.openai_service import openai_service

    generators = {
        "check_in": generate_check_up_conversation_plan,
        "brain_coach": generate_brain_coach_conversation_plan,
        "medication_reminder": generate_medication_reminder_conversation_plan,
    }
    with SessionLocal() as db:
        user = db.get(User, user_id)
        db.expunge(user)
    print(f"Model: {openai_service.model} (OPENAI_MODEL={settings.OPENAI_MODEL!r}; a model on the Prompts row overrides both)")
    plan = generators[kind](user)
    print(plan if plan else "No plan returned. The error is in the log lines above.")
