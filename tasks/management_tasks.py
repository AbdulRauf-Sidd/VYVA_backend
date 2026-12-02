import asyncio

from core.database import SessionLocal, get_sync_session
from celery_app import celery_app
from models import user
from services.elevenlabs_service import make_onboarding_call, make_medication_reminder_call, make_brain_coach_call, make_check_up_call, call_agent, get_call_status_from_elevenlabs, track_agent_call
from models.user import User
from models.onboarding import OnboardingUser, OnboardingLogs
from models.organization import Organization, OrganizationAgents, AgentTypeEnum, TwilioWhatsappTemplates, TemplateTypeEnum
from models.emergency_numbers import EmergencyNumber, EmergencyNumberTypeEnum
import logging
from sqlalchemy.orm import selectinload
from datetime import datetime, timedelta
from sqlalchemy.orm import Session
from datetime import datetime, date, timezone
from zoneinfo import ZoneInfo
from models.medication import MedicationStatus
from sqlalchemy import or_, select
from models.eleven_labs_sessions import ElevenLabsSessions
from models.user_check_ins import ScheduledSession, CheckinLog, CheckinLogStatusEnum
from scripts.medication_utils import schedule_medication_reminders_for_hour
from models.user_check_ins import UserCheckin, CheckInType
from tasks.utils import schedule_celery_task_for_call_status_check, schedule_check_in_calls_for_hour, schedule_celery_task_for_scheduled_session_status_check

from scripts.onboarding_utils import construct_onboarding_user_payload
from scripts.utils import date_now_in_timezone, get_iso_language, convert_local_time_to_utc_time
from services.helpers import construct_user_dynamic_variables, construct_user_not_picked_up_message

from core.config import settings
from services.whatsapp_service import whatsapp_service
from services.checkin_whatsapp import checkin_channel, send_session_whatsapp
from services.meta_whatsapp_service import send_meta_template_by_type
from scripts.medication_utils import create_medication_logs
from services.openai_service import CallPlanContext, openai_service
from scripts.utils import generate_medication_reminder_conversation_plan, generate_check_up_conversation_plan, generate_brain_coach_conversation_plan 

logger = logging.getLogger(__name__)

@celery_app.task(name="initiate_onboarding_call", max_retries=0)
def initiate_onboarding_call(payload: dict):
    try:
        db = SessionLocal()
        response = make_onboarding_call(payload)
        onboarding_record = db.query(OnboardingUser).filter(OnboardingUser.id == payload.get("user_id")).first()
        onboarding_record.onboarding_call_scheduled = False
        onboarding_record.call_attempts += 1
        onboarding_record.called_at = datetime.now(timezone.utc)
        if not response:
            logger.error(f"Failed to initiate onboarding call for payload: {payload}")
            db.add(onboarding_record)
            db.commit()
            return

        onboarding_log = OnboardingLogs(
            call_at=datetime.now(timezone.utc),
            call_id=response.get('conversation_id'),
            onboarding_user_id=onboarding_record.id,
            status="in_progress",
        )
        db.add(onboarding_record)
        db.add(onboarding_log)
        db.commit()
        schedule_celery_task_for_call_status_check(onboarding=True)
    except Exception as e:
        logger.error(f"Error initiating onboarding call: {e}")
    finally:
        db.close()

    
@celery_app.task(name="process_pending_onboarding_users", max_retries=0)
def process_pending_onboarding_users():
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        hour_start = now.replace(minute=0, second=0, microsecond=0)
        hour_end = hour_start + timedelta(hours=1)
        hour_start = hour_start.time()
        hour_end = hour_end.time()
        count = 0
        pending_users = (
            db.query(OnboardingUser)
            .options(selectinload(OnboardingUser.organization))
            .filter(OnboardingUser.onboarding_status == False, 
                    OnboardingUser.onboarding_call_scheduled == False, 
                    OnboardingUser.call_attempts < 3, 
                    OnboardingUser.consent_given.is_not(False))
            .all()
        )
        for user in pending_users:
            dt_today_utc = None
            call_back_date_time = user.call_back_date_time
            if call_back_date_time: #check if the user has call back time that is later than today 
                user_today = date_now_in_timezone(user.timezone)
                callback_local_date = call_back_date_time.astimezone(
                    ZoneInfo(user.timezone)
                ).date()

                if callback_local_date > user_today:
                    continue

                if callback_local_date == user_today:
                    call_back_time = call_back_date_time.time()
                    if call_back_time.hour == hour_start.hour:
                        dt_today_utc = call_back_date_time

            # Retries only happen in the hour of the user's preferred time (stored in local time)
            if not dt_today_utc:
                if not user.preferred_time or not user.timezone:
                    continue
                preferred_time_utc = convert_local_time_to_utc_time(user.preferred_time, user.timezone)
                # compare hours, since hour_end wraps to 00:00 for the 23:00 scan
                if preferred_time_utc.hour != hour_start.hour:
                    continue

                dt_today_utc = datetime.combine(now.date(), preferred_time_utc, tzinfo=timezone.utc)

            payload = construct_onboarding_user_payload(user, user.organization.onboarding_agent_id)

            task = celery_app.send_task(
                "initiate_onboarding_call",
                args=[payload,],
                eta=dt_today_utc
            )

            user.onboarding_call_scheduled = True
            user.onboarding_call_task_id = task.id
            db.add(user)
            db.commit()
            count += 1

        return {"status": 200, "count": count}

    except Exception as e:
        db.rollback()
        logger.error(f"Error processing pending onboarding users: {e}")
    finally:
        db.close()


@celery_app.task(name="schedule_calls_for_hour", max_retries=3)
def schedule_calls_for_hour():
    try:
        db = SessionLocal()
        now = datetime.now(timezone.utc)
        today = now.date()
        hour_start = now.replace(minute=0, second=0, microsecond=0)
        hour_end = hour_start + timedelta(hours=1)
        hour_start = hour_start.time()
        hour_end = hour_end.time()
        schedule_medication_reminders_for_hour(db, today, hour_start, hour_end)
        schedule_check_in_calls_for_hour(db, today, hour_start, hour_end)

    except Exception as e:
        logger.error(f"Error scheduling calls for the hour: {e}")
    finally:
        db.close()

@celery_app.task(name="initiate_medication_reminder_call")
def initiate_medication_reminder_call(payload):
    create_medication_logs(payload.get("user_id"), payload.get("medications"))

    user_id = payload.get("user_id")
    db = SessionLocal()
    try:
        user = (
            db.query(User)
            .options(
                selectinload(User.organization)
                .selectinload(Organization.agents)
            )
            .filter(User.id == user_id)
            .first()
        )
        if user:
            
            payload = {**construct_user_dynamic_variables(user), **payload}
            try:
                conversation_plan = generate_medication_reminder_conversation_plan(user)
            except Exception as e:
                logger.error(f"Failed to generate medication reminder conversation plan for user {user_id}: {e}")
                conversation_plan = None
            if conversation_plan:
                payload["conversation_plan"] = conversation_plan
        else:
            raise ValueError(f"User with ID {user_id} not found for medication reminder call.")
    except Exception as e:
        logger.error(f"Failed to generate medication reminder plan for user {user_id}: {e}")
    finally:
        db.close()

    response = make_medication_reminder_call(payload)
    with SessionLocal() as db:
        if response:
            call_sid = response.get('conversation_id')
            session_record = ElevenLabsSessions(
                user_id=payload.get('user_id'),
                agent_id=payload.get("agent_id"),
                agent_type=AgentTypeEnum.medication_reminder.value,
                payload=payload,
                call_sid=call_sid,
                status="ringing"
            )
            db.add(session_record)
            db.commit()
            schedule_celery_task_for_call_status_check()
        else:
            logger.error(f"Failed to initiate medication reminder call for payload: {payload}")


@celery_app.task(name="update_call_status", bind=True)
def update_call_status(self):
    db: Session = SessionLocal()
    try:
        excluded_statuses = ["answered", "declined", "no_answer", "failed"]
        query = (
            select(ElevenLabsSessions)
            .where(
                ElevenLabsSessions.call_sid.isnot(None),
                ElevenLabsSessions.status.notin_(excluded_statuses)
            )
        )

        result = db.execute(query)
        sessions = result.scalars().all()

        for session in sessions:
            status = get_call_status_from_elevenlabs(session.call_sid)
            status = status.get('status', None)
            if not status:
                continue  # could not fetch; keep the previous status and retry next run
            # if status in excluded_statuses: #call completed
            #     if status in ["declined", "no_answer", "failed"]:
            #         # Mark medication as unconfirmed
            #         if session.agent_type == AgentTypeEnum.medication_reminder.value and session.payload:
            #             update_medication_status(session.payload, MedicationStatus.unconfirmed.value)
            session.status = status
        db.commit()
    except Exception as e:
        logger.error(f"error updating call status: {e}")
    finally:
        db.close()


def _escalate_missed_checkins(db, user_id: int):
    """Alert the caretaker / emergency services after 3 missed check-up calls, if the user allows it."""
    logger.info(f"User {user_id} has missed 3 check-up calls.")
    user = db.query(User).filter(User.id == user_id).first()
    # NULL flags count as enabled, matching the column defaults
    if (
        user
        and user.emergency_protocol_status is not False
        and user.emergency_protocol_after_3_missed_checkins is not False
    ):
        send_emergency_alert_whatsapp.apply_async(args=[user_id])
        call_emergency_outbound_agent.apply_async(args=[user_id])
    else:
        logger.info(f"Emergency protocol is disabled for user {user_id}, skipping escalation.")


@celery_app.task(name="update_scheduled_call_status", bind=True)
def update_scheduled_call_status(self):
    db: Session = SessionLocal()
    try:
        excluded_statuses = ["answered"]
        query = (
            select(ScheduledSession).where(
                or_(
                    ScheduledSession.status.is_(None),
                    ScheduledSession.status.notin_(excluded_statuses),
                ),
                ScheduledSession.is_completed.is_(False),
                ScheduledSession.call_sid.isnot(None),
            )
        )

        result = db.execute(query)
        sessions = result.scalars().all()

        for session in sessions:
            status_data = get_call_status_from_elevenlabs(session.call_sid)
            status = status_data.get('status', None)
            if not status_data.get('is_final'):
                # Still in progress, or the status could not be fetched: check again next run.
                if status:
                    session.status = status
                continue
            logger.info(f"Updating status for ScheduledSession {session.id} with Call SID {session.call_sid}: {status}")
            session.status = status
            session_type = session.session_type
            # A declined call means the user actively rejected it: don't retry or escalate.
            if status in ["no_answer", "failed"] and settings.CHECKIN_RETRIES_ENABLED: #call completed without the user answering
                if session_type == CheckInType.check_up_call.value:
                    if session.attempts >= 3:
                        _escalate_missed_checkins(db, session.user_checkin.user_id)
                        session.is_completed = True
                        session.completed_at = datetime.now(timezone.utc)
                    else:
                        initiate_check_up_call.apply_async(args=[session.user_checkin_id], countdown=60) #reschedule call after 1 minute
                else:
                    session.is_completed = True
                    session.completed_at = datetime.now(timezone.utc)
            else:
                session.is_completed = True
                session.completed_at = datetime.now(timezone.utc)

        db.commit()
    except Exception as e:
        logger.error(f"error updating scheduled call status: {e}")
    finally:
        db.close()


@celery_app.task(name="send_emergency_alert_whatsapp")
def send_emergency_alert_whatsapp(user_id):
    with get_sync_session() as db:
        user = db.query(User).options(selectinload(User.caretaker)).filter(User.id == user_id).first()
        if not user:
            logger.error(f"User not found for emergency alert: {user_id}")
            return

        if user.emergency_call_to_caretaker is False:
            logger.info(f"Caretaker alerts disabled for user {user_id}, skipping emergency WhatsApp.")
            return

        if not user.caretaker:
            logger.error(f"Caretaker not found for user {user_id}, cannot send emergency alert")
            return

        iso_language = get_iso_language(user.preferred_consultation_language)
        message = construct_user_not_picked_up_message(iso_language)

        try:
            response = send_meta_template_by_type(
                db,
                template_type=TemplateTypeEnum.emergency_contact_alert.value,
                to_phone=user.caretaker.phone_number,
                language=user.preferred_consultation_language,
                organization_id=user.organization_id,
                payload={1: user.first_name, 2: message},
            )
            logger.info(f"Emergency alert WhatsApp response: {response}")
        except Exception as e:
            logger.error(f"Failed to send emergency alert WhatsApp for user {user_id}: {e}")


@celery_app.task(name="call_emergency_outbound_agent")
def call_emergency_outbound_agent(user_id):
    with get_sync_session() as db:
        user = (
            db.query(User)
            .options(selectinload(User.caretaker), selectinload(User.organization))
            .filter(User.id == user_id)
            .first()
        )
        if not user:
            logger.error(f"User not found for emergency call: {user_id}")
            return
        if not user.organization:
            logger.error(f"User {user_id} has no organization, cannot call emergency outbound agent")
            return

        agent_result = db.query(OrganizationAgents).filter(
            OrganizationAgents.organization_id == user.organization.id,
            OrganizationAgents.agent_type == AgentTypeEnum.emergency_responder.value,
            OrganizationAgents.is_active == True
        ).first()
        if not agent_result:
            logger.error(f"No active emergency responder agent for organization {user.organization.id}")
            return
        agent_id = agent_result.agent_id

        message = construct_user_not_picked_up_message(get_iso_language(user.preferred_consultation_language))
        payload = {
            "full_name": user.full_name,
            "address": user.full_address,
            "phone_number": user.phone_number,
            "emergency": message,
            "language": user.preferred_consultation_language or "spanish",
            "phone_number_id": user.organization.phone_number_id
        }

        targets = []
        # NULL flags count as enabled, matching the column defaults
        if user.emergency_call_to_caretaker is not False:
            if user.caretaker:
                targets.append(("caretaker", user.caretaker.phone_number))
            else:
                logger.warning(f"Caretaker alerts enabled but no caretaker assigned for user {user_id}, skipping caretaker call.")

        if user.emergency_call_to_government_services is not False:
            emergency_number_record = db.query(EmergencyNumber).filter(
                EmergencyNumber.organization_id == user.organization.id,
                EmergencyNumber.type == EmergencyNumberTypeEnum.check_in_misses
            ).first()
            if emergency_number_record and emergency_number_record.phone_number:
                targets.append(("emergency services", emergency_number_record.phone_number))
            else:
                logger.error(f"No emergency phone number found for organization {user.organization.id}")

        # Each call is isolated so one failure doesn't stop the others
        for label, phone in targets:
            if not phone or phone.strip() in ("0", "+0"):
                logger.warning(f"Skipping emergency call to {label} for user {user_id}: invalid number '{phone}'")
                continue
            try:
                response = call_agent(agent_id=agent_id, phone_number=phone, payload=payload)
                track_agent_call(user.id, agent_id, AgentTypeEnum.emergency_responder.value, payload, response)
                schedule_celery_task_for_call_status_check()
            except Exception as e:
                logger.error(f"Emergency call to {label} failed for user {user_id}: {e}")


@celery_app.task(name="check_onboarding_call_status")
def check_onboarding_call_status():
    db = SessionLocal()
    try:
        pending_logs = (
            db.query(OnboardingLogs)
            .filter(
                or_(
                    OnboardingLogs.status.is_(None),
                    OnboardingLogs.status == "in_progress",
                )
            )
            .all()
        )
        updated = False
        for log in pending_logs:
            call_sid = log.call_id
            
            status_data = get_call_status_from_elevenlabs(call_sid)
            status = status_data.get("status", None)

            if status:
                log.status = status
                updated = True

                db.add(log)

        if updated:
            db.commit()
                
    except Exception as e:
        db.rollback()
        logger.error(f"Error checking onboarding call status: {e}")

    finally:
        db.close()


@celery_app.task(name="initiate_brain_coach_session")
def initiate_brain_coach_session(check_in_id: int, force_call: bool = False):
    db = SessionLocal()
    try:
        user_checkin = (
            db.query(UserCheckin)
            .options(
                selectinload(UserCheckin.scheduled_sessions),
                selectinload(UserCheckin.user)
                .selectinload(User.organization)
                .selectinload(Organization.agents),
            )
            .filter(UserCheckin.id == check_in_id)
            .first()
        )
        if not user_checkin:
            logger.error(f"UserCheckin not found for check_in_id {check_in_id}")
            return
        user = user_checkin.user
        last_pending_session = max(
            (s for s in user_checkin.scheduled_sessions if not s.is_completed and s.session_type == CheckInType.brain_coach.value),
            key=lambda s: s.scheduled_at,
            default=None
        )

        # Users who do not prefer the phone get a WhatsApp message instead of a call.
        if not force_call and checkin_channel(user) == "whatsapp":
            if last_pending_session:
                if not send_session_whatsapp(db, user, last_pending_session, CheckInType.brain_coach.value):
                    last_pending_session.is_completed = True
                    last_pending_session.completed_at = datetime.now(timezone.utc)
                    last_pending_session.status = "failed"
                    db.commit()
            else:
                logger.warning(f"No pending session found for brain coach check in {check_in_id}")
            return

        brain_coach_agent_id = None
        agents = user.organization.agents
        for agent in agents:
            logger.info(agent.agent_type)
            if agent.agent_type == AgentTypeEnum.brain_coach.value:
                brain_coach_agent_id = agent.agent_id
                break

        if not brain_coach_agent_id:
            logger.error(f"No brain coach agent found for organization {user.organization.id}")
            return

        payload = {
            "user_id": user.id,
            "agent_id": brain_coach_agent_id,
            "first_name": user.first_name,
            "phone_number": user.phone_number,
            "language": user.preferred_consultation_language,
            "phone_number_id": user.organization.phone_number_id
        }
        payload = {**construct_user_dynamic_variables(user), **payload}

        try:
            conversation_plan = generate_brain_coach_conversation_plan(user)
            
        except Exception as e:
            logger.error(f"Failed to generate brain coach conversation plan for user {user.id}: {e}")
            conversation_plan = None
        if conversation_plan:
            payload["conversation_plan"] = conversation_plan
            
        response = make_brain_coach_call(payload)
        if not last_pending_session:
            logger.warning(f"No pending session found for check in {check_in_id}")
            return
        
        if response:
            call_sid = response.get('conversation_id')
            if call_sid:
                last_pending_session.call_sid = call_sid
                call_log = CheckinLog(
                    user_id=user.id,
                    status=CheckinLogStatusEnum.unconfirmed.value,
                    checkin_id=check_in_id,
                    date=datetime.now(timezone.utc),
                )
                db.add(call_log)
                db.commit()
                schedule_celery_task_for_scheduled_session_status_check()
            else:
                logger.error(f"Brain coach call initiated but no conversation_id returned for check_in_id {check_in_id}")
                db.commit()
    except Exception as e:
        logger.error(f"Error initiating brain coach session for check ID {check_in_id}: {e}")
    finally:
        db.close()

@celery_app.task(name="initiate_check_up_call")
def initiate_check_up_call(check_in_id: int, force_call: bool = False):
    db = SessionLocal()
    try:
        user_checkin = (
            db.query(UserCheckin)
            .options(
                selectinload(UserCheckin.scheduled_sessions),
                selectinload(UserCheckin.checkin_logs),
                selectinload(UserCheckin.user)
                .selectinload(User.organization)
                .selectinload(Organization.agents),
            )
            .filter(UserCheckin.id == check_in_id)
            .first()
        )
        if not user_checkin:
            logger.error(f"UserCheckin not found for check_in_id {check_in_id}")
            return

        latest_log = sorted(user_checkin.checkin_logs, key=lambda x: x.date, reverse=True)[0] if user_checkin.checkin_logs else None
        if latest_log and latest_log.status != CheckinLogStatusEnum.unconfirmed.value:
            logger.info(f"Check-in {check_in_id} already has a reported status of {latest_log.status}. Skipping call initiation.")
            return

        user = user_checkin.user
        last_pending_session = max(
            (s for s in user_checkin.scheduled_sessions if not s.is_completed and s.session_type == CheckInType.check_up_call.value),
            key=lambda s: s.scheduled_at,
            default=None,
        )

        if not last_pending_session:
            logger.warning(f"No pending session found for check in {check_in_id}")
            return

        # Users who do not prefer the phone get a WhatsApp message instead of a call.
        # If that cannot be sent (e.g. no template yet), fall back to calling: a check-in must not be silently dropped.
        if not force_call and checkin_channel(user) == "whatsapp":
            if send_session_whatsapp(db, user, last_pending_session, CheckInType.check_up_call.value):
                return
            logger.warning(f"WhatsApp check-in failed for user {user.id}, calling instead.")

        check_up_agent_id = None
        agents = user.organization.agents
        for agent in agents:
            if agent.agent_type == AgentTypeEnum.check_in.value:
                check_up_agent_id = agent.agent_id
                break
        if not check_up_agent_id:
            logger.error(f"No check-up agent found for organization {user.organization.id}")
            return

        payload = {
            "user_id": user.id,
            "agent_id": check_up_agent_id,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "phone_number": user.phone_number,
            "language": user.preferred_consultation_language,
            "address": user.full_address,
            "phone_number_id": user.organization.phone_number_id
        }

        payload = {**construct_user_dynamic_variables(user), **payload}
        try:
            conversation_plan = generate_check_up_conversation_plan(user)
        except Exception as e:
            logger.error(f"Failed to generate check-up conversation plan for user {user.id}: {e}")
            conversation_plan = None

        if conversation_plan:
            payload["conversation_plan"] = conversation_plan
        
        response = make_check_up_call(payload)

        if response:
            last_pending_session.attempts += 1
            call_sid = response.get('conversation_id')
            last_pending_session.call_sid = call_sid
            db.commit()
            schedule_celery_task_for_scheduled_session_status_check()
        else:
            # The call could not be started. Count it as an attempt so the retry cap
            # and the 3-miss escalation still apply instead of silently stalling.
            last_pending_session.attempts += 1
            if not settings.CHECKIN_RETRIES_ENABLED:
                last_pending_session.is_completed = True
                last_pending_session.completed_at = datetime.now(timezone.utc)
                db.commit()
            elif last_pending_session.attempts >= 3:
                _escalate_missed_checkins(db, user.id)
                last_pending_session.is_completed = True
                last_pending_session.completed_at = datetime.now(timezone.utc)
                db.commit()
            else:
                db.commit()
                initiate_check_up_call.apply_async(args=[check_in_id], countdown=60)

    except Exception as e:
        logger.error(f"Error initiating check-up call for check ID {check_in_id}: {e}")
    finally:
        db.close()
