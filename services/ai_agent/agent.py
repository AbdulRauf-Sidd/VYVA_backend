"""
The AI agent that answers users' WhatsApp messages (text and voice notes).

The webhook calls answer_whatsapp_message for each message. After a short wait (a burst of messages becomes one
turn) and under a per-user lock, the agent answers every message it has not yet handled: it asks the model, runs
the tools the model calls, and sends the final text. If the user wrote again while it was working, the stale reply
is dropped and it answers once more, to everything. It runs inside the API process because the tools use the
async database engine, which belongs to this process's event loop.
"""
import asyncio
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select

from core.config import settings
from core.database import AsyncSessionLocal
from core.logging import get_logger
from models.ai_agent import AiAgentMessage, AiAgentState
from models.user import User
from models.whatsapp_messages import WhatsappMessage
from services.ai_agent import conversation, responses_api
from services.ai_agent.clients import get_openai_client, get_redis_client
from services.ai_agent.tools import AgentTools, get_tool_definitions, run_tool_call
from services.ai_agent.voice_notes import transcribe_waiting_voice_notes
from services.whatsapp_service import whatsapp_service

logger = get_logger(__name__)

LOCK_SECONDS = 180
MAX_MESSAGE_AGE = timedelta(minutes=15)  # older unanswered messages are left alone, e.g. from before the agent was switched on
MAX_REPLY_CHARACTERS = 4000  # WhatsApp allows 4096
MAX_RECHECKS_FOR_NEWER_MESSAGES = 5
APOLOGY_FOR_FAILURE = {
    "en": "Sorry, I couldn't answer that just now. Please try again in a moment.",
    "es": "Lo siento, no he podido responder ahora. Inténtalo de nuevo en un momento.",
    "de": "Entschuldigung, ich konnte gerade nicht antworten. Bitte versuch es gleich noch einmal.",
}

background_tasks: set = set()


def run_in_background(coroutine):
    """Starts it and keeps a reference, so it is not garbage collected before it finishes."""
    task = asyncio.create_task(coroutine)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)


def language_code_of(user: User) -> str:
    return {"spanish": "es", "german": "de"}.get((user.preferred_consultation_language or "").lower(), "en")


async def answer_whatsapp_message(phone_digits: str, dry_run: bool = False):
    """Entry point from the webhook. Never raises. With dry_run: no wait, no lock, no sending."""
    try:
        if not dry_run:
            if not settings.AI_AGENT_ENABLED:
                return
            await asyncio.sleep(settings.AI_AGENT_DEBOUNCE_SECONDS)
        async with AsyncSessionLocal() as db:
            user = (await db.execute(select(User).where(User.phone_number == f"+{phone_digits}"))).scalars().first()
        if not user or not user.is_active:
            return

        lock_name = f"ai_agent:lock:{user.id}"
        for _ in range(MAX_RECHECKS_FOR_NEWER_MESSAGES):
            # whoever holds the lock answers everything, including what arrives meanwhile
            if not dry_run and not await get_redis_client().set(lock_name, "1", nx=True, ex=LOCK_SECONDS):
                return
            try:
                while await answer_unanswered_messages(user.id, send=not dry_run):
                    pass
            finally:
                if not dry_run:
                    await get_redis_client().delete(lock_name)
            if dry_run or not await has_unanswered_messages(user.id):
                return
    except Exception as e:
        logger.error(f"AI agent failed for {phone_digits}: {e}", exc_info=True)


async def find_unanswered_messages(db, user_id: int, after_message_id: int) -> list[WhatsappMessage]:
    """The user's recent text messages and voice notes that came after the last one the agent handled."""
    return (await db.execute(
        select(WhatsappMessage).where(
            WhatsappMessage.user_id == user_id, WhatsappMessage.direction == "in",
            WhatsappMessage.message_type.in_(("text", "audio")), WhatsappMessage.status == "received",
            WhatsappMessage.id > after_message_id,
            WhatsappMessage.created_at > datetime.now(timezone.utc) - MAX_MESSAGE_AGE,
        ).order_by(WhatsappMessage.id)
    )).scalars().all()


async def has_unanswered_messages(user_id: int) -> bool:
    async with AsyncSessionLocal() as db:
        state = await db.get(AiAgentState, user_id)
        if state and state.paused:
            return False
        return bool(await find_unanswered_messages(db, user_id, state.last_message_id if state else 0))


async def answer_unanswered_messages(user_id: int, send: bool = True) -> bool:
    """Answers what the user has written since the last time. True if there was something to answer."""
    async with AsyncSessionLocal() as db:
        user = await db.get(User, user_id)
        state = await db.get(AiAgentState, user_id)
        if state and state.paused:
            return False
    await transcribe_waiting_voice_notes(user, send_apology=send)

    async with AsyncSessionLocal() as db:
        state = await db.get(AiAgentState, user_id)
        if not state:
            state = AiAgentState(user_id=user_id, last_message_id=0, paused=False)
            db.add(state)
        messages = [m for m in await find_unanswered_messages(db, user_id, state.last_message_id) if m.body]
        if not messages:
            return False

        state.last_message_id = messages[-1].id  # taken now: a crash must not make us answer twice
        replies_in_last_hour = (await db.execute(
            select(func.count(func.distinct(AiAgentMessage.run_id)))
            .where(AiAgentMessage.user_id == user_id, AiAgentMessage.role == "assistant",
                   AiAgentMessage.created_at > datetime.now(timezone.utc) - timedelta(hours=1))
        )).scalar_one()
        if replies_in_last_hour >= settings.AI_AGENT_RUNS_PER_HOUR:
            logger.warning(f"AI agent: user {user_id} reached {settings.AI_AGENT_RUNS_PER_HOUR} replies an hour, skipping")
            await db.commit()
            return False

        run_id = str(uuid.uuid4())
        for message in messages:
            text = message.body if message.message_type == "text" else f"(voice note) {message.body}"
            db.add(AiAgentMessage(
                user_id=user_id, run_id=run_id, role="user", content={"role": "user", "content": text},
                wa_message_id=message.wa_message_id, created_at=message.created_at,
            ))
        await db.commit()
        newest_handled_id = messages[-1].id

    reply = await ask_model_until_it_answers(user, run_id, dry_run=not send)

    async with AsyncSessionLocal() as db:
        if await find_unanswered_messages(db, user_id, newest_handled_id):
            return True  # they wrote again while we worked: drop this reply, answer everything at once
    await send_reply(user, run_id, reply, send)
    return True


async def ask_model_until_it_answers(user: User, run_id: str, dry_run: bool = False) -> str:
    """Asks the model, runs the tools it calls and asks again, until it answers. Saves each step; returns the answer."""
    tools = AgentTools(user, dry_run)
    apology = APOLOGY_FOR_FAILURE[language_code_of(user)]
    for _ in range(settings.AI_AGENT_MAX_ROUNDS):
        async with AsyncSessionLocal() as db:
            system_prompt = await conversation.build_system_prompt(db, user)
            messages = await conversation.build_conversation(db, user)
        try:
            response = await get_openai_client().responses.create(
                model=settings.AI_AGENT_MODEL, instructions=system_prompt,
                input=responses_api.to_input_items(messages),
                tools=responses_api.to_tools(await get_tool_definitions()),
                reasoning={"effort": settings.AI_AGENT_REASONING_EFFORT},
                max_output_tokens=settings.AI_AGENT_MAX_TOKENS,  # includes the tokens spent reasoning
                store=False,  # we keep the conversation ourselves
            )
        except Exception as e:
            logger.error(f"AI agent model call failed for user {user.id}: {e}", exc_info=True)
            return apology
        tool_calls = [item for item in response.output if item.type == "function_call"]
        reply = (response.output_text or "").strip()
        if not tool_calls:
            if not reply:
                logger.warning(f"AI agent: empty answer for user {user.id} (response status {response.status})")
            return reply or apology

        await save_transcript_entry(user.id, run_id, "assistant", {
            "role": "assistant", "content": reply or None,
            "tool_calls": [{"id": call.call_id, "type": "function",
                            "function": {"name": call.name, "arguments": call.arguments}}
                           for call in tool_calls],
        })
        for call in tool_calls:
            started_at = datetime.now(timezone.utc)
            outcome = await run_tool_call(tools, call.name, call.arguments)
            await save_transcript_entry(
                user.id, run_id, "tool", {"role": "tool", "tool_call_id": call.call_id, "content": outcome.output_json},
                tool_name=call.name, status=outcome.status, error=outcome.error,
                duration_ms=int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000),
            )
    logger.warning(f"AI agent: user {user.id} used all {settings.AI_AGENT_MAX_ROUNDS} model rounds")
    return apology


async def save_transcript_entry(user_id: int, run_id: str, role: str, content: dict,
                                wa_message_id: Optional[str] = None, **tool_details):
    async with AsyncSessionLocal() as db:
        db.add(AiAgentMessage(user_id=user_id, run_id=run_id, role=role, content=content,
                              wa_message_id=wa_message_id, created_at=datetime.now(timezone.utc), **tool_details))
        await db.commit()


async def send_reply(user: User, run_id: str, reply: str, send: bool):
    """Sends the reply (unless a dry run) and records it in the transcript, linked to the WhatsApp message."""
    reply = re.sub(r"\n{3,}", "\n\n", reply)[:MAX_REPLY_CHARACTERS]
    whatsapp_message_id = None
    if send:
        try:
            result = await whatsapp_service.send_text(user.phone_number, reply)
            whatsapp_message_id = ((result or {}).get("messages") or [{}])[0].get("id")
        except Exception as e:
            logger.error(f"AI agent could not send its reply to user {user.id}: {e}", exc_info=True)
            return
    await save_transcript_entry(user.id, run_id, "assistant", {"role": "assistant", "content": reply},
                                wa_message_id=whatsapp_message_id)
