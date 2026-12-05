import asyncio
from typing import Literal

from core.database import get_async_session
from models.user import User
from services.whatsapp_call import make_whatsapp_call
from services.whatsapp_history import whatsapp_history_context

from .base import MCPBaseModel
from .mcp_instance import mcp


class WhatsappCallInput(MCPBaseModel):
    user_id: int
    agent_type: Literal["main_agent", "check_in", "brain_coach"]


@mcp.tool(
    name="make_whatsapp_call",
    description=(
        "Calls the user on WhatsApp. Use only when the user asks for a call or agrees to one, and only "
        "once per request. Input: user_id, and agent_type: 'check_in' for a check-up, 'brain_coach' for "
        "a brain coach session, or 'main_agent' for anything else. If the user has not allowed WhatsApp "
        "calls yet, they get a permission request first and the call starts after they accept."
    )
)
async def whatsapp_call(input: WhatsappCallInput) -> dict:
    async with get_async_session() as db:
        user = await db.get(User, input.user_id)
        history = await whatsapp_history_context(db, user.phone_number, user) if user else ""
    return await asyncio.to_thread(make_whatsapp_call, input.user_id, input.agent_type,
                                   {"whatsapp_history": history})
