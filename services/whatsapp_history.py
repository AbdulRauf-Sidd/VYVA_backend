"""
A user's WhatsApp messages, for the agent: the `whatsapp_history` dynamic variable and the MCP tool
that reads further back.

Two sources are merged:
- whatsapp_messages: what this backend sent, and what Meta posted to our webhook.
- eleven_labs_sessions: transcripts of WhatsApp chats with the agent. The agent's replies are only
  here, and only once ElevenLabs has closed the chat and called the post-call webhook.
"""
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select

from models.eleven_labs_sessions import ElevenLabsSessions
from models.organization import TwilioWhatsappTemplates
from models.user import User
from models.whatsapp_messages import WhatsappMessage
from scripts.utils import get_zoneinfo_safe

logger = logging.getLogger(__name__)

LOOKBACK = timedelta(hours=24)
MAX_MESSAGES = 16
MAX_TEXT = 500
MAX_SESSIONS = 200
DUPLICATE_WINDOW = timedelta(minutes=5)
SECRET_TEMPLATE_TYPES = ("otp", "magic_link", "caretaker_magic_link")  # codes and login links


def _digits(phone: str | None) -> str:
    return re.sub(r"\D", "", phone or "")


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _table_text(row, secret_names) -> str | None:
    if row.message_type == "template":
        if row.template_name in secret_names:
            return None
        params = ((row.payload or {}).get("params") or {}).values()
        text = f"[template message '{row.template_name}'"
        return text + (f" with: {', '.join(str(p) for p in params)}]" if params else "]")
    return row.body or (f"[{row.message_type}]" if row.message_type else None)


def _is_whatsapp_chat(session) -> bool:
    metadata = session.call_metadata or {}
    return bool(metadata.get("whatsapp")) or metadata.get("conversation_initiation_source") == "whatsapp"


def _chat_messages(session) -> list[tuple]:
    """(time, sender, text) for each turn of one WhatsApp transcript."""
    start = (session.call_metadata or {}).get("start_time_unix_secs")
    start = (datetime.fromtimestamp(start, tz=timezone.utc) if start
             else _aware(session.event_timestamp or session.created))
    turns = ((session.payload or {}).get("data") or {}).get("transcript") or []
    return [
        (start + timedelta(seconds=turn.get("time_in_call_secs") or 0),
         "User" if turn.get("role") == "user" else "Vyva",
         turn["message"])
        for turn in turns if isinstance(turn, dict) and turn.get("message")
    ]


async def whatsapp_messages_for(db, phone_number: str, user=None, since: datetime | None = None,
                                before: datetime | None = None) -> list[tuple]:
    """The newest MAX_MESSAGES (time, sender, text) in the window, oldest first."""
    digits = _digits(phone_number)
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
    rows = (await db.execute(query.order_by(table.created_at.desc()).limit(MAX_MESSAGES * 2))).scalars().all()
    messages = [
        (_aware(row.created_at), "User" if row.direction == "in" else "Vyva", _table_text(row, secret_names))
        for row in rows
    ]
    messages = [m for m in messages if m[2]]

    sessions = ElevenLabsSessions
    owner = sessions.phone_number.in_([digits, f"+{digits}"])
    if user:
        owner = or_(owner, sessions.user_id == user.id)
    query = select(sessions).where(owner)
    if since:
        query = query.where(sessions.created >= since)  # the row is written when the chat ends
    chats = (await db.execute(query.order_by(sessions.created.desc()).limit(MAX_SESSIONS))).scalars().all()

    # What the user typed can be in both sources
    logged = [(when, text) for when, sender, text in messages if sender == "User"]
    for chat in filter(_is_whatsapp_chat, chats):
        for when, sender, text in _chat_messages(chat):
            if (since and when < since) or (before and when >= before):
                continue
            if sender == "User" and any(t == text and abs(when - w) <= DUPLICATE_WINDOW for w, t in logged):
                continue
            messages.append((when, sender, text))

    return sorted(messages, key=lambda m: m[0])[-MAX_MESSAGES:]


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
        return format_messages(await whatsapp_messages_for(db, phone_number, user, since=since), user)
    except Exception as e:
        logger.error(f"Failed to build WhatsApp history: {e}")
        return ""


async def older_whatsapp_messages(db, phone_number: str, before: str | None = None) -> dict:
    """A page of messages older than `before` (ISO date or date-time, user's timezone unless it says otherwise)."""
    digits = _digits(phone_number)
    user = (await db.execute(select(User).where(User.phone_number == f"+{digits}"))).scalars().first()
    cutoff = None
    if before:
        try:
            cutoff = datetime.fromisoformat(before.strip().replace("Z", "+00:00"))
        except ValueError:
            return {"error": "before must look like 2026-12-04 or 2026-12-04T15:30:00"}
        if not cutoff.tzinfo:
            cutoff = cutoff.replace(tzinfo=get_zoneinfo_safe(user.timezone if user else None))
    messages = await whatsapp_messages_for(db, digits, user, before=cutoff)
    return {
        "messages": format_messages(messages, user) or "No messages found.",
        # pass this back as `before` to read further
        "next_before": messages[0][0].isoformat() if len(messages) == MAX_MESSAGES else None,
    }
