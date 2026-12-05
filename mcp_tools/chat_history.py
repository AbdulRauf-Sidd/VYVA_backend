from typing import Optional

from core.database import get_async_session
from services.whatsapp_history import older_whatsapp_messages

from .base import MCPBaseModel
from .mcp_instance import mcp


class WhatsappHistoryInput(MCPBaseModel):
    phone_number: str
    before: Optional[str] = None


@mcp.tool(
    name="get_whatsapp_history",
    description=(
        "Reads the user's earlier WhatsApp messages with Vyva, 16 at a time. "
        "The last 24 hours are already provided in the whatsapp_history variable; use this only when "
        "you need older context. Input: phone_number (the user's), and before, an ISO date or "
        "date-time (e.g. 2026-12-04T15:30:00) to get messages older than that. Omit before for the "
        "latest ones. To go further back, call again with before set to the returned next_before."
    )
)
async def get_whatsapp_history(input: WhatsappHistoryInput) -> dict:
    async with get_async_session() as db:
        return await older_whatsapp_messages(db, input.phone_number, input.before)
