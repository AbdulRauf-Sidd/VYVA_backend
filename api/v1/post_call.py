from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from datetime import datetime, timezone
from fastapi import Request
import logging, json
from models.organization import Organization, OrganizationAgents
from repositories.symptom_checker import SymptomCheckerRepository
from api.v1.symptom_checker import (
    _build_ai_summary_source,
    _derive_fallback_summaries,
    _extract_ai_summaries,
)
from schemas.symptom_checker import SymptomCheckerInteractionCreate
from core.config import settings
from services.mem0 import add_conversation
from models import User
from models.eleven_labs_sessions import ElevenLabsSessions
from services.session_fields import extract_session_fields
from services.call_records import find_call_stmt
from services.elevenlabs_service import call_status_from_webhook


logger = logging.getLogger(__name__)


from core.database import get_db

router = APIRouter()


def _parse_event_timestamp(value):
    if not value:
        return None
    try:
        if isinstance(value, (int, float)):
            timestamp = value / 1000 if value > 10_000_000_000 else value
            return datetime.fromtimestamp(timestamp, tz=timezone.utc)
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                timestamp = float(value)
                timestamp = timestamp / 1000 if timestamp > 10_000_000_000 else timestamp
                return datetime.fromtimestamp(timestamp, tz=timezone.utc)
    except (TypeError, ValueError):
        logger.warning(f"Unable to parse ElevenLabs event timestamp: {value}")
    return None


def _normalize_elevenlabs_transcript(transcript):
    conversation = []
    if not isinstance(transcript, list):
        return conversation

    for message in transcript:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        content = message.get("message")
        if not content:
            continue
        if role == "agent":
            role = "assistant"
        conversation.append({
            "role": role,
            "content": content
        })
    return conversation


def _parse_optional_float(value):
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        logger.warning(f"Unable to parse ElevenLabs cost: {value}")
        return None


@router.post("/", status_code=200)
async def receive_message(request: Request, db: AsyncSession = Depends(get_db)):

    try:
        # --- Read and decode payload ---
        raw_payload = await request.body()
        try:
            payload = json.loads(raw_payload.decode("utf-8"))
        except Exception as e:
            logger.error(f"Invalid JSON payload: {e}, raw: {raw_payload}")
            return {"status": "error", "reason": "invalid_json"}

        # --- Signature verification (optional if secret provided) ---
        # if secret:
        #     try:
        #         headers = request.headers.get("elevenlabs-signature")
        #         if not headers:
        #             logger.warning("Missing signature header")
        #             return {"status": "error", "reason": "missing_signature"}

        #         timestamp, hmac_signature = headers.split(",")
        #         timestamp = timestamp[2:]  # remove `t=`
        #         hmac_signature = hmac_signature.strip()

        #         # Check tolerance (30 minutes)
        #         tolerance = int(time.time()) - 30 * 60
        #         if int(timestamp) < tolerance:
        #             logger.warning("Expired signature timestamp")
        #             return {"status": "error", "reason": "expired_signature"}

        #         full_payload_to_sign = f"{timestamp}.{raw_payload.decode('utf-8')}"
        #         mac = hmac.new(
        #             key=secret.encode("utf-8"),
        #             msg=full_payload_to_sign.encode("utf-8"),
        #             digestmod=sha256,
        #         )
        #         digest = "v0=" + mac.hexdigest()
        #         if hmac_signature != digest:
        #             logger.warning("Invalid signature")
        #             return {"status": "error", "reason": "invalid_signature"}
        #     except Exception as e:
        #         logger.error(f"Error validating signature: {e}")
        #         return {"status": "error", "reason": "signature_validation_failed"}

        # --- Extract payload fields safely ---

        # logger.info(f"POST CALL PAYLOAD ==>>: {payload}")
        type = payload.get("type")
        data = payload.get("data", {})
        conversation_id = data.get("conversation_id")
        event_timestamp = payload.get("event_timestamp")
        stmt = select(Organization.onboarding_agent_id)
        result = (
            await db.execute(stmt)
        ).scalars().all()
        
        agent_id = data.get("agent_id")
        transcript = data.get("transcript") or []
        metadata = data.get("metadata") or {}
        analysis = data.get("analysis", {})
        conversation_initiation_client_data = data.get("conversation_initiation_client_data", {})
        
        if type == "post_call_audio":
            return {"success": True}  # audio only: nothing to store, and it must not blank the call's row

        # Onboarding calls are saved too, but not added to memory: the caller is not a user yet.
        onboarding_agent_ids = result
        add_to_mem0 = agent_id not in onboarding_agent_ids

        user_id = conversation_initiation_client_data.get("dynamic_variables", {}).get("user_id")
        phone_number = conversation_initiation_client_data.get("dynamic_variables", {}).get("phone_number")
        call_duration = metadata.get("call_duration_secs")
        cost = _parse_optional_float(metadata.get("cost"))
        termination_reason = metadata.get("termination_reason")
        summary = analysis.get("transcript_summary") or data.get("summary")
        call_successful = analysis.get("call_successful")
        dynamic_variables = conversation_initiation_client_data.get("dynamic_variables", {})
        call_sid = metadata.get("call_sid") or metadata.get("callSid") or data.get("call_sid") or data.get("callSid")
            
        if agent_id in onboarding_agent_ids:
            # For onboarding calls, the 'user_id' variable is the OnboardingUser id, not a users.id.
            # The OnboardingUser id stays in dynamic_variables. user_id is set only if the phone matches a real user.
            user_id = None
        if phone_number:
            result = await db.execute(select(User.id).where(User.phone_number == phone_number))
            user_id = result.scalar_one_or_none() or user_id
        if user_id:
            try:
                user_id = int(user_id)
            except (TypeError, ValueError):
                logger.warning(f"Invalid user_id in ElevenLabs webhook: {user_id}")
                user_id = None

        agent_type_result = await db.execute(
            select(OrganizationAgents.agent_type).where(
                OrganizationAgents.agent_id == agent_id
            )
        )
        agent_type = agent_type_result.scalars().first()
        if agent_id in onboarding_agent_ids:
            agent_type = "onboarding_agent"

        conversation = _normalize_elevenlabs_transcript(transcript)

        if user_id and add_to_mem0:
            try:
                add_conversation(
                    user_id=user_id,
                    conversation=conversation
                )
            except Exception as e:
                logger.error(f"Mem0 add_conversation failed: {e}")
        
        try:
            session_record = None
            if conversation_id:
                session_record = (await db.execute(find_call_stmt(conversation_id))).scalars().first()

            if session_record is None:
                session_record = ElevenLabsSessions()
                db.add(session_record)

            session_record.conversation_id = conversation_id
            session_record.call_sid = conversation_id or call_sid
            session_record.call_successful = (
                str(call_successful) if call_successful is not None else None
            )
            # Keep what was recorded at dial time when the webhook does not know it
            session_record.user_id = user_id or session_record.user_id
            session_record.agent_id = agent_id or session_record.agent_id
            session_record.agent_type = session_record.agent_type or agent_type
            session_record.phone_number = session_record.phone_number or phone_number
            session_record.event_type = type
            session_record.event_timestamp = _parse_event_timestamp(event_timestamp)
            session_record.payload = payload
            session_record.call_metadata = metadata
            session_record.analysis = analysis
            for column, value in extract_session_fields(analysis, metadata, payload).items():
                setattr(session_record, column, value)
            session_record.dynamic_variables = dynamic_variables
            session_record.duration = call_duration
            session_record.cost = cost
            session_record.status = call_status_from_webhook(type, data, session_record.status)
            # the column is 100 characters; ElevenLabs error messages can be longer (full text stays in metadata)
            reason_text = termination_reason or data.get("failure_reason")
            session_record.termination_reason = str(reason_text)[:100] if reason_text else None
            session_record.summary = summary
            session_record.transcription = {
                "conversation": conversation
            }

            await db.commit()
            await db.refresh(session_record)
            logger.info(
                f"Saved ElevenLabs session {session_record.id} for conversation_id={conversation_id}"
            )
        except Exception as e:
            await db.rollback()
            logger.error(f"DB insert failed: {e}")
            return {"status": "error", "reason": "db_insert_failed"}
            
        return {"success": True}
                
    except Exception as e:
        logger.exception(f"Unexpected error in handle_elevenlabs_post_call: {e}")
        return {"status": "error", "reason": "unexpected_error"}


@router.post("/symptom-checker")
async def receive_symptom_checker_message(request: Request, db: AsyncSession = Depends(get_db)):
    """
    Webhook endpoint for ElevenLabs symptom checker agent.
    Receives call completion data including vitals (heart rate, respiratory rate) and saves to database.
    """
    try:
        # --- Read and decode payload ---
        raw_payload = await request.body()
        try:
            payload = json.loads(raw_payload.decode("utf-8"))
            logger.info(f"Received payload keys: {list(payload.keys())}")
            logger.info(f"Payload sample: {json.dumps({k: str(v)[:100] if isinstance(v, (dict, list)) else v for k, v in list(payload.items())[:5]}, default=str)}")
        except Exception as e:
            logger.error(f"Invalid JSON payload: {e}, raw: {raw_payload}")
            return {"status": "error", "reason": "invalid_json"}

        # --- Extract payload fields safely ---
        # Check if this is a direct frontend format (has conversation_id) or ElevenLabs webhook format (has type/data)
        # More robust detection: check for direct format indicators
        has_conversation_id = "conversation_id" in payload
        has_user_id = "user_id" in payload
        has_type = "type" in payload
        has_data = "data" in payload
        
        is_direct_format = has_conversation_id and has_user_id and not (has_type and has_data)
        
        # logger.info(
        #     f"Payload format detection: "
        #     f"has_conversation_id={has_conversation_id}, "
        #     f"has_user_id={has_user_id}, "
        #     f"has_type={has_type}, "
        #     f"has_data={has_data}, "
        #     f"is_direct_format={is_direct_format}"
        # )
        
        try:
            if is_direct_format:
                # Direct frontend format - extract fields directly
                logger.info("Processing direct frontend format payload")
                user_id = payload.get("user_id")
                conversation_id = payload.get("conversation_id")
                call_duration_secs = payload.get("call_duration_secs")
                heart_rate = payload.get("heart_rate")
                respiratory_rate = payload.get("respiratory_rate")
                vitals_data = payload.get("vitals_data") or {}
                vitals_ai_summary = payload.get("vitals_ai_summary")
                symptoms_ai_summary = payload.get("symptoms_ai_summary")
                symptoms = payload.get("symptoms")
                status = payload.get("status", "success")
                
                # Parse call_timestamp
                call_timestamp = None
                call_timestamp_str = payload.get("call_timestamp")
                if call_timestamp_str:
                    try:
                        # Try parsing ISO format timestamp
                        call_timestamp = datetime.fromisoformat(call_timestamp_str.replace('Z', '+00:00'))
                    except (ValueError, AttributeError):
                        try:
                            # Try parsing Unix timestamp
                            call_timestamp = datetime.fromtimestamp(float(call_timestamp_str))
                        except (ValueError, TypeError):
                            call_timestamp = datetime.utcnow()
                else:
                    call_timestamp = datetime.utcnow()
                
                # Set defaults for ElevenLabs-specific fields (not used in direct format)
                event_type = None
                agent_id = None
                call_status = status
                call_successful = status == "success"
                
                # Build vitals_data if only scalar vitals are provided
                if heart_rate is not None:
                    vitals_data["heart_rate"] = {
                        "value": heart_rate,
                        "unit": "bpm"
                    }
                if respiratory_rate is not None:
                    vitals_data["respiratory_rate"] = {
                        "value": respiratory_rate,
                        "unit": "breaths/min"
                    }

                # Normalize vitals_data - convert empty dict to None
                if vitals_data == {}:
                    vitals_data = None

                heart_rate_value = str(heart_rate) if heart_rate is not None else None
                respiratory_rate_value = str(respiratory_rate) if respiratory_rate is not None else None
                summary_source_text = symptoms
                
            else:
                # ElevenLabs webhook format - extract from nested structure
                logger.info("Processing ElevenLabs webhook format payload")
                event_type = payload.get("type")
                data = payload.get("data", {})
                event_timestamp = payload.get("event_timestamp")

                agent_id = data.get("agent_id")
                call_status = data.get("status")
                transcript = data.get("transcript", "")
                metadata = data.get("metadata", {})
                analysis = data.get("analysis", {})
                conversation_initiation_client_data = data.get("conversation_initiation_client_data", {})
                
                # Extract user_id from dynamic variables
                dynamic_variables = conversation_initiation_client_data.get("dynamic_variables", {})
                user_id = dynamic_variables.get("user_id")
                
                # Extract call metadata
                call_duration_secs = metadata.get("call_duration_secs")
                termination_reason = metadata.get("termination_reason")
                
                # Extract AI summaries
                transcript_summary = analysis.get("transcript_summary")
                call_successful = analysis.get("call_successful", False)
                
                # Extract vitals from data_collection_results
                data_collection_results = analysis.get("data_collection_results", {})
                
                # Parse vitals data (heart_rate and respiratory_rate)
                vitals_data = {}
                heart_rate_value = None
                respiratory_rate_value = None
                vitals_ai_summary = None
                symptoms_ai_summary = None
                
                # Extract heart_rate if available
                heart_rate_data = data_collection_results.get("heart_rate", {})
                if heart_rate_data and "value" in heart_rate_data:
                    heart_rate_value = heart_rate_data.get("value")
                    vitals_data["heart_rate"] = {
                        "value": heart_rate_data.get("value"),
                        "unit": heart_rate_data.get("unit", "bpm"),
                        "confidence": heart_rate_data.get("confidence"),
                        "timestamp": heart_rate_data.get("timestamp")
                    }
                
                # Extract respiratory_rate if available
                respiratory_rate_data = data_collection_results.get("respiratory_rate", {})
                if respiratory_rate_data and "value" in respiratory_rate_data:
                    respiratory_rate_value = respiratory_rate_data.get("value")
                    vitals_data["respiratory_rate"] = {
                        "value": respiratory_rate_data.get("value"),
                        "unit": respiratory_rate_data.get("unit", "breaths/min"),
                        "confidence": respiratory_rate_data.get("confidence"),
                        "timestamp": respiratory_rate_data.get("timestamp")
                    }
                
                # Extract AI summaries if available
                vitals_ai_summary = data_collection_results.get("vitals_summary") or analysis.get("vitals_ai_summary")
                symptoms_ai_summary = analysis.get("symptoms_ai_summary") or transcript_summary
                
                # Normalize vitals_data - convert empty dict to None
                if vitals_data == {}:
                    vitals_data = None
                
                # Generate conversation_id from call_id or use event_timestamp
                call_id = metadata.get("call_id") or data.get("call_id")
                conversation_id = call_id if call_id else f"symptom_check_{event_timestamp}"
                
                # Use transcript as symptoms if available
                symptoms = transcript[:500] if transcript else "Symptom checker call completed"
                status = "success" if call_successful else "error"
                
                summary_source_text = transcript_summary or symptoms

                # Parse call_timestamp
                call_timestamp = None
                if event_timestamp:
                    try:
                        # Try parsing ISO format timestamp
                        call_timestamp = datetime.fromisoformat(event_timestamp.replace('Z', '+00:00'))
                    except (ValueError, AttributeError):
                        try:
                            # Try parsing Unix timestamp
                            call_timestamp = datetime.fromtimestamp(float(event_timestamp))
                        except (ValueError, TypeError):
                            call_timestamp = datetime.utcnow()
                else:
                    call_timestamp = datetime.utcnow()

        except Exception as e:
            logger.error(f"Error extracting fields: {e}, payload={payload}")
            return {"status": "error", "reason": "field_extraction_failed"}

        # --- Verify agent_id is symptom checker agent ---
        if settings.ELEVENLABS_SYMPTOM_CHECKER_AGENT_ID and agent_id != settings.ELEVENLABS_SYMPTOM_CHECKER_AGENT_ID:
            logger.warning(f"Agent ID {agent_id} does not match symptom checker agent ID {settings.ELEVENLABS_SYMPTOM_CHECKER_AGENT_ID}")
            # Continue anyway - might be useful for debugging

        # logger.info(
        #     f"Symptom Checker Webhook Received: "
        #     f"Format={'Direct' if is_direct_format else 'ElevenLabs'}, "
        #     f"Type={event_type if not is_direct_format else 'N/A'}, "
        #     f"AgentID={agent_id if not is_direct_format else 'N/A'}, "
        #     f"Status={status}, "
        #     f"UserID={user_id}, "
        #     f"ConversationID={conversation_id}, "
        #     f"Duration={call_duration_secs if call_duration_secs else 'N/A'}, "
        #     f"CallTimestamp={call_timestamp}, "
        #     f"VitalsData={bool(vitals_data)}, "
        #     f"VitalsAISummary={bool(vitals_ai_summary)}, "
        #     f"SymptomsAISummary={bool(symptoms_ai_summary)}"
        # )

        # --- Backfill AI summaries if missing ---
        if not vitals_ai_summary or not symptoms_ai_summary:
            ai_summary_source = _build_ai_summary_source(
                summary_text=summary_source_text,
                symptoms=symptoms,
                additional_notes=None,
                vitals_data=vitals_data,
                heart_rate=heart_rate_value,
                respiratory_rate=respiratory_rate_value,
            )
            fallback_summaries = _derive_fallback_summaries(
                symptoms=symptoms,
                vitals_data=vitals_data,
                heart_rate=heart_rate_value,
                respiratory_rate=respiratory_rate_value,
            )
            ai_summaries = await _extract_ai_summaries(
                ai_summary_source,
                fallback=fallback_summaries
            )
            if not vitals_ai_summary:
                vitals_ai_summary = ai_summaries.get("vitals_ai_summary")
            if not symptoms_ai_summary:
                symptoms_ai_summary = ai_summaries.get("symptoms_ai_summary")

        # --- Save to SymptomCheckerResponse table using repository ---
        try:
            repo = SymptomCheckerRepository(db)
            
            # Ensure symptoms field is not None (required field)
            symptoms_text = symptoms if symptoms else "Symptom checker call completed"
            
            # Create interaction data schema
            interaction_data = SymptomCheckerInteractionCreate(
                user_id=user_id,
                conversation_id=conversation_id,
                call_duration_secs=call_duration_secs,
                call_timestamp=call_timestamp,
                vitals_data=vitals_data if vitals_data else None,
                vitals_ai_summary=vitals_ai_summary,
                symptoms_ai_summary=symptoms_ai_summary,
                symptoms=symptoms_text,
                heart_rate=heart_rate_value,
                respiratory_rate=respiratory_rate_value,
                status=status
            )
            
            # Repository handles create/update logic
            saved_interaction = await repo.create_interaction(interaction_data)
            logger.info(f"Symptom checker interaction saved with ID {saved_interaction.id}")
            
        except Exception as e:
            logger.error(f"DB insert/update failed: {e}", exc_info=True)
            symptoms_len = len(symptoms) if symptoms else 0
            logger.error(f"Error details - conversation_id: {conversation_id}, user_id: {user_id}, symptoms length: {symptoms_len}")
            return {"status": "error", "reason": "db_insert_failed", "error_details": str(e)}

        return {"status": "received", "conversation_id": conversation_id}

    except Exception as e:
        logger.exception(f"Unexpected error in symptom checker webhook: {e}")
        return {"status": "error", "reason": "unexpected_error"}
    

#wsec_199aa858211b8d40b792510a46885579a8c7986056bb21e476e0dfcd5d9be3aa
