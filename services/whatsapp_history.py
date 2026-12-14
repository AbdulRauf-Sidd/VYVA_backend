"""
A user's WhatsApp messages, for the agent: the `whatsapp_history` dynamic variable and the MCP tool
that reads further back.

Only the whatsapp_messages table is read: what this backend sent, and what Meta posted to our webhook.
"""
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select

from models.organization import TwilioWhatsappTemplates
from models.user import User
from models.whatsapp_messages import WhatsappMessage
from scripts.utils import get_zoneinfo_safe

logger = logging.getLogger(__name__)

LOOKBACK = timedelta(hours=24)
MAX_MESSAGES = 16
MAX_TEXT = 500
SECRET_TEMPLATE_TYPES = (  # codes and login links
    "otp", "magic_link", "caretaker_magic_link", "brain_coach_report_user", "brain_coach_report_caretaker",
)


def digits_only(phone: str | None) -> str:
    return re.sub(r"\D", "", phone or "")


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def describe_whatsapp_row(row, secret_names) -> str | None:
    if row.message_type == "template":
        if row.template_name in secret_names:
            return None
        params = ((row.payload or {}).get("params") or {}).values()
        text = f"[template message '{row.template_name}'"
        return text + (f" with: {', '.join(str(p) for p in params)}]" if params else "]")
    if row.message_type == "audio" and row.body:
        return f"[voice note] {row.body}"
    return row.body or (f"[{row.message_type}]" if row.message_type else None)


async def whatsapp_messages_for(db, phone_number: str, since: datetime | None = None,
                                before: datetime | None = None) -> list[tuple]:
    """The newest MAX_MESSAGES (time, sender, text) in the window, oldest first."""
    digits = digits_only(phone_number)
    if not digits:
        return []
    secret_names = set((await db.execute(
        select(TwilioWhatsappTemplates.template_id)
        .where(TwilioWhatsappTemplates.template_type.in_(SECRET_TEMPLATE_TYPES))
    )).scalars().all())

    table = WhatsappMessage
    query = select(table).where(table.phone_number == digits,
                                or_(table.status.is_(None), table.status != "failed"))
    if since:
        query = query.where(table.created_at >= since)
    if before:
        query = query.where(table.created_at < before)
    rows = (await db.execute(query.order_by(table.created_at.desc()).limit(MAX_MESSAGES))).scalars().all()
    messages = [
        (_aware(row.created_at), "User" if row.direction == "in" else "Vyva", describe_whatsapp_row(row, secret_names))
        for row in rows
    ]
    return sorted((m for m in messages if m[2]), key=lambda m: m[0])


def format_messages(messages: list[tuple], user=None) -> str:
    """One line per message, oldest first, in the user's timezone (UTC if unknown)."""
    zone = get_zoneinfo_safe(user.timezone if user else None)
    suffix = "" if user and user.timezone else " UTC"
    return "\n".join(
        f"- {when.astimezone(zone):%d %b %Y %H:%M}{suffix}, {sender}: {' '.join(str(text).split())[:MAX_TEXT]}"
        for when, sender, text in messages
    )


async def whatsapp_history_context(db, phone_number: str | None, user=None) -> str:
    """The last 24 hours. Never raises: a failure here must not stop the conversation being set up."""
    try:
        since = datetime.now(timezone.utc) - LOOKBACK
        return format_messages(await whatsapp_messages_for(db, phone_number, since=since), user)
    except Exception as e:
        logger.error(f"Failed to build WhatsApp history: {e}")
        return ""


async def older_whatsapp_messages(db, phone_number: str, before: str | None = None) -> dict:
    """A page of messages older than `before` (ISO date or date-time, user's timezone unless it says otherwise)."""
    digits = digits_only(phone_number)
    user = (await db.execute(select(User).where(User.phone_number == f"+{digits}"))).scalars().first()
    cutoff = None
    if before:
        try:
            cutoff = datetime.fromisoformat(before.strip().replace("Z", "+00:00"))
        except ValueError:
            return {"error": "before must look like 2026-12-04 or 2026-12-04T15:30:00"}
        if not cutoff.tzinfo:
            cutoff = cutoff.replace(tzinfo=get_zoneinfo_safe(user.timezone if user else None))
    messages = await whatsapp_messages_for(db, digits, before=cutoff)
    return {
        "messages": format_messages(messages, user) or "No messages found.",
        # pass this back as `before` to read further
        "next_before": messages[0][0].isoformat() if messages else None,
    }
