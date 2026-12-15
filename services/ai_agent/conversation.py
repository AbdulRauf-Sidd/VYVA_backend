"""What the model is shown: the system prompt, and the recent conversation."""
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import or_, select

from core.config import settings
from models.ai_agent import AiAgentMessage
from models.organization import TwilioWhatsappTemplates
from models.prompt import Prompt, PromptTypeEnum
from models.user import User
from models.whatsapp_messages import WhatsappMessage
from scripts.utils import get_zoneinfo_safe
from services.meta_templates import cached_meta_templates
from services.whatsapp_history import SECRET_TEMPLATE_TYPES, digits_only, describe_whatsapp_row

MAX_ENTRIES = 80

# Added to whatever prompt is set in admin
FIXED_RULES = (
    "Never say you have done, requested or started something unless you called the tool for it while answering the "
    "latest message and it succeeded. Earlier requests in the history do not count: if the user asks or agrees "
    "again, call the tool again. When the latest message answers something Vyva sent, respond to what it said."
)

async def build_system_prompt(db, user: User) -> str:
    prompts = (await db.execute(
        select(Prompt).where(
            Prompt.prompt_type == PromptTypeEnum.whatsapp_agent.value, Prompt.is_active.is_(True),
            or_(Prompt.organization_id == user.organization_id, Prompt.organization_id.is_(None)),
        )
    )).scalars().all()
    prompts.sort(key=lambda prompt: prompt.organization_id is None)  # the user's own organization first
    prompt_text = prompts[0].prompt
    local_now = datetime.now(timezone.utc).astimezone(get_zoneinfo_safe(user.timezone))
    return (
        f"{prompt_text}\n\n{FIXED_RULES}\n\n"
        f"The user: {user.full_name or user.first_name}. Preferred language: {user.preferred_consultation_language or 'english'}.\n"
        f"Their local time now: {local_now:%A %d %B %Y, %H:%M} ({user.timezone or 'timezone unknown'})."
    )


def template_text(row: WhatsappMessage, templates: list) -> Optional[str]:
    """What a template we sent actually said: its Meta body with the values filled in, and its button labels."""
    payload = row.payload or {}
    same_name = [template for template in templates if template["name"] == row.template_name]
    if not same_name:
        return None
    template = next((t for t in same_name if t["language"] == payload.get("language")), same_name[0])
    text = template["body"]
    for key, value in (payload.get("params") or {}).items():
        text = re.sub(r"\{\{\s*" + re.escape(key) + r"\s*\}\}", lambda _: str(value), text)
    if template["buttons"]:
        text += f" (buttons: {', '.join(template['buttons'])})"
    return text


def describe_message_sent_outside_agent(row: WhatsappMessage, secret_template_names: set, zone,
                                        templates: list) -> Optional[dict]:
    """A WhatsApp row the agent did not write: a reminder or nudge we sent, or a button the user tapped."""
    text = describe_whatsapp_row(row, secret_template_names)
    if not text:
        return None
    if row.message_type == "template":
        text = template_text(row, templates) or text
    if row.direction == "in":
        sent_at = as_utc(row.created_at).astimezone(zone)
        return {"role": "user", "content": f"[{sent_at:%a %d %b, %H:%M}] " + (text if row.message_type == "text" else f"[{text}]")}
    sent_at = row.created_at.astimezone(zone)
    return {"role": "assistant", "content": f"[Sent automatically by Vyva at {sent_at:%d %b %H:%M}: {text}]"}


def with_send_time(entry: AiAgentMessage, zone) -> dict:
    """The stored message, with a user's message starting with when it was sent, e.g. "[Mon 15 Dec, 09:12] ..."."""
    message = entry.content
    if message.get("role") != "user" or not isinstance(message.get("content"), str):
        return message
    sent_at = as_utc(entry.created_at).astimezone(zone)
    return {**message, "content": f"[{sent_at:%a %d %b, %H:%M}] {message['content']}"}


def as_utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


async def build_conversation(db, user: User) -> list[dict]:
    """Recent turns, oldest first: the agent's own transcript merged with the WhatsApp messages around it."""
    since = datetime.now(timezone.utc) - timedelta(hours=settings.AI_AGENT_HISTORY_HOURS)
    zone = get_zoneinfo_safe(user.timezone)

    transcript = (await db.execute(
        select(AiAgentMessage).where(AiAgentMessage.user_id == user.id, AiAgentMessage.created_at >= since)
        .order_by(AiAgentMessage.created_at.desc(), AiAgentMessage.id.desc()).limit(MAX_ENTRIES)
    )).scalars().all()
    ids_in_transcript = {entry.wa_message_id for entry in transcript if entry.wa_message_id}

    secret_template_names = set((await db.execute(
        select(TwilioWhatsappTemplates.template_id)
        .where(TwilioWhatsappTemplates.template_type.in_(SECRET_TEMPLATE_TYPES))
    )).scalars().all())
    whatsapp_rows = (await db.execute(
        select(WhatsappMessage).where(
            WhatsappMessage.phone_number == digits_only(user.phone_number), WhatsappMessage.created_at >= since,
            or_(WhatsappMessage.status.is_(None), WhatsappMessage.status != "failed"),
        ).order_by(WhatsappMessage.id.desc()).limit(MAX_ENTRIES)
    )).scalars().all()

    templates = await cached_meta_templates() if any(row.message_type == "template" for row in whatsapp_rows) else []
    timeline = [(entry.created_at, entry.id, with_send_time(entry, zone)) for entry in transcript]
    for row in whatsapp_rows:
        if row.wa_message_id in ids_in_transcript:
            continue
        message = describe_message_sent_outside_agent(row, secret_template_names, zone, templates)
        if message:
            timeline.append((row.created_at, row.id, message))
    timeline.sort(key=lambda item: (as_utc(item[0]), item[1]))
    messages = [message for _, _, message in timeline][-MAX_ENTRIES:]

    # A tool result whose call was cut off is rejected by the API. Anything else may start the history, so that a
    # message we sent to someone who had not written recently is still seen.
    while messages and messages[0].get("role") == "tool":
        messages.pop(0)
    return messages
