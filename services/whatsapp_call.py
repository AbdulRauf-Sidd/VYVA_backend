"""
A WhatsApp voice call from an agent to a user, through ElevenLabs.

If the user has not yet allowed calls, ElevenLabs first sends them the call permission request
template and places the call once they accept.
"""
import json
import logging

import requests
from sqlalchemy import select

from core.config import settings
from core.database import SessionLocal
from models.organization import AgentTypeEnum, OrganizationAgents, TemplateTypeEnum
from models.user import User
from scripts.utils import (
    LANGUAGE_MAP, generate_brain_coach_conversation_plan, generate_check_up_conversation_plan,
)
from services.elevenlabs_service import save_outbound_call_log
from services.helpers import construct_user_dynamic_variables
from services.meta_whatsapp_service import find_template, meta_language, normalize_phone

logger = logging.getLogger(__name__)

URL = "https://api.elevenlabs.io/v1/convai/whatsapp/outbound-call"

# agent type -> conversation plan generator
AGENTS = {
    AgentTypeEnum.main_agent.value: None,
    AgentTypeEnum.check_in.value: generate_check_up_conversation_plan,
    AgentTypeEnum.brain_coach.value: generate_brain_coach_conversation_plan,
    AgentTypeEnum.medication_manager.value: None,
}


def make_whatsapp_call(user_id: int, agent_type: str, extra_variables: dict | None = None,
                       first_message: str | None = None) -> dict:
    """Blocking. Returns {"success": bool, "message": str} and, when ElevenLabs gives one, "conversation_id"."""
    def failed(message):
        logger.error(f"WhatsApp {agent_type} call for user {user_id} failed: {message}")
        return {"success": False, "message": message}

    if agent_type not in AGENTS:
        return failed(f"agent_type must be one of: {', '.join(AGENTS)}")
    if not settings.META_WHATSAPP_PHONE_NUMBER_ID:
        return failed("META_WHATSAPP_PHONE_NUMBER_ID is not configured")

    with SessionLocal() as db:
        user = db.get(User, user_id)
        if not user or not user.phone_number:
            return failed("User or phone number not found")
        agent_id = db.execute(
            select(OrganizationAgents.agent_id).where(
                OrganizationAgents.organization_id == user.organization_id,
                OrganizationAgents.agent_type == agent_type,
                OrganizationAgents.is_active.is_(True),
            )
        ).scalars().first()
        if not agent_id:
            return failed(f"The user's organization has no active {agent_type} agent")
        template = find_template(db, TemplateTypeEnum.general_permission.value,
                                 user.preferred_consultation_language, user.organization_id)
        if not template:
            return failed("No active general_permission template for the user's language")

        language = user.preferred_consultation_language or "english"
        variables = {**construct_user_dynamic_variables(user), "last_name": user.last_name,
                     **(extra_variables or {})}
        plan_for = AGENTS[agent_type]
        if plan_for:
            try:
                plan = plan_for(user)
                if plan:
                    variables["conversation_plan"] = plan if isinstance(plan, str) else json.dumps(plan)
            except Exception as e:
                logger.error(f"Failed to generate {agent_type} conversation plan for user {user_id}: {e}")
        phone_number = user.phone_number
        template_name = template.template_id
        template_language_code = meta_language(template.meta_language or language)  # from the row actually chosen

    variables = {k: "" if v is None else v for k, v in variables.items()}
    agent_override = {"language": LANGUAGE_MAP.get(language.lower(), "en")}
    if first_message:  # the agent must allow this override in its ElevenLabs security settings
        agent_override["first_message"] = first_message
    body = {
        "whatsapp_phone_number_id": settings.META_WHATSAPP_PHONE_NUMBER_ID,
        "whatsapp_user_id": normalize_phone(phone_number),
        "whatsapp_call_permission_request_template_name": template_name,
        "whatsapp_call_permission_request_template_language_code": template_language_code,
        "agent_id": agent_id,
        "conversation_initiation_client_data": {
            "conversation_config_override": {"agent": agent_override},
            "dynamic_variables": variables,
        },
    }

    data, success, error = None, False, None
    try:
        response = requests.post(URL, headers={"xi-api-key": settings.ELEVENLABS_API_KEY}, json=body, timeout=30)
        if response.status_code >= 400:
            error = f"ElevenLabs returned {response.status_code}: {response.text[:700]}"
        else:
            data = response.json()
            success = data.get("success") is not False
            if not success:
                error = str(data.get("message") or data)[:300]
    except Exception as e:
        error = str(e)[:300]
    save_outbound_call_log(agent_id, phone_number, body, data, success, agent_type=agent_type, user_id=user_id)
    if not success:
        return failed(error)
    result = {"success": True, "message": data.get("message") or
              "Call requested. If the user has not allowed calls yet, it starts after they accept the request."}
    if data.get("conversation_id"):
        result["conversation_id"] = data["conversation_id"]
    return result
