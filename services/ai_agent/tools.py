"""
The tools the WhatsApp agent can use. They are the existing MCP tools (mcp_tools/), called as plain functions, so
their logic, names and descriptions are shared with the voice agents. AGENT_TOOL_RULES below says which ones the
agent may use and how:

- The user is never chosen by the model: user_id and phone_number are filled in here and removed from what the
  model sees.
- A tool that changes something is only proposed at first. It is saved as a pending action and carried out when the
  model calls confirm_action, which only works once the user has replied to the proposal.
- Medication ids from the model are checked to belong to the user.
"""
import asyncio
import copy
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import jsonschema
from sqlalchemy import func, select

from core.database import AsyncSessionLocal
from core.logging import get_logger
from mcp_tools import chat_history, general_features, medication, user, whatsapp_call  # noqa: F401  (registers the tools used here)
from mcp_tools.mcp_instance import mcp
from models.ai_agent import AiAgentPendingAction
from models.eleven_labs_sessions import ElevenLabsSessions
from models.medication import Medication, MedicationTime
from models.user import User
from models.whatsapp_messages import WhatsappMessage
from scripts.utils import get_zoneinfo_safe

logger = get_logger(__name__)

PROPOSAL_LIFETIME = timedelta(minutes=30)
PROPOSAL_NOTE = (
    " This only proposes the change: nothing happens yet. Tell the user exactly what you will do and ask them to "
    "confirm. After they reply yes, call confirm_action with the action_id."
)


class ToolError(Exception):
    """A mistake the model can correct, or explain to the user. The message goes back to the model."""


@dataclass
class ToolRule:
    inject: tuple = ()  # arguments our code supplies with the current user's own "user_id" / "phone_number"; the model never sees or sets them
    wrapper: Optional[str] = None  # the tool takes its fields inside one argument with this name, e.g. "input"
    kind: str = "read"  # read | act (does something at once) | propose (needs the user's confirmation first)
    read_when: dict = field(default_factory=dict)  # a propose tool is only a read when its arguments match these
    checks_medication_ids: bool = False  # medication_id / time_id arguments must belong to the user


AGENT_TOOL_RULES = {
    "web_search": ToolRule(inject=("user_id",)),  # user_id only picks the search country
    "retrieve_user_medications": ToolRule(inject=("user_id",)),
    "retrieve_user_profile": ToolRule(inject=("phone_number",), wrapper="input"),
    "retrieve_user_health_profile": ToolRule(inject=("user_id",), wrapper="input"),
    "get_whatsapp_history": ToolRule(inject=("phone_number",), wrapper="input"),
    "medication_log": ToolRule(inject=("user_id",), wrapper="input", kind="act", checks_medication_ids=True),
    "make_whatsapp_call": ToolRule(inject=("user_id",), wrapper="input", kind="act"),
    "add_user_medication": ToolRule(inject=("user_id",), kind="propose"),
    "update_user_medication": ToolRule(kind="propose", checks_medication_ids=True),
    "end_user_medication": ToolRule(kind="propose", checks_medication_ids=True),
    "update_user_profile": ToolRule(inject=("user_id",), wrapper="input", kind="propose"),
    "update_reminder_channel": ToolRule(inject=("user_id",), wrapper="channel_input", kind="propose"),
    "manage_user_checkin": ToolRule(inject=("user_id",), wrapper="input", kind="propose",
                                    read_when={"operation": "retrieve"}),
    "emergency_responder": ToolRule(inject=("user_id",), wrapper="req", kind="propose"),
}

# Tools that exist only for the agent
CONFIRMATION_TOOLS = [
    {"type": "function", "function": {
        "name": "confirm_action",
        "description": "Carry out a proposed change. Only after the user has said yes in a message sent after the proposal.",
        "parameters": {"type": "object", "properties": {"action_id": {"type": "integer"}}, "required": ["action_id"]}}},
    {"type": "function", "function": {
        "name": "cancel_action",
        "description": "Drop a proposed change the user does not want.",
        "parameters": {"type": "object", "properties": {"action_id": {"type": "integer"}}, "required": ["action_id"]}}},
    {"type": "function", "function": {
        "name": "get_memories",
        "description": "Things remembered about the user from earlier conversations.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "get_recent_calls",
        "description": "Summaries of the user's recent phone and WhatsApp calls with Vyva (check-ins, brain coach, "
                       "general chats), newest first, each with its date. Use it when the user refers to something "
                       "they said or did on a call, or asks what was discussed.",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "description": "How many calls, 1-10. Default 5."},
            "days": {"type": "integer", "description": "How far back, in days. Default 30."}}}}},
]
OWN_TOOL_NAMES = {tool["function"]["name"] for tool in CONFIRMATION_TOOLS}

mcp_tools_by_name: dict = {}
tool_definitions_for_model: list = []


async def get_tool_definitions() -> list:
    """The tools in OpenAI's format, built once from the MCP tools."""
    if not tool_definitions_for_model:
        mcp_tools_by_name.update(await mcp.get_tools())
        for name, rule in AGENT_TOOL_RULES.items():
            description = mcp_tools_by_name[name].description + (PROPOSAL_NOTE if rule.kind == "propose" else "")
            tool_definitions_for_model.append({"type": "function", "function": {
                "name": name, "description": description, "parameters": schema_for_model(mcp_tools_by_name[name], rule)}})
        tool_definitions_for_model.extend(CONFIRMATION_TOOLS)
    return tool_definitions_for_model


def schema_for_model(mcp_tool, rule: ToolRule) -> dict:
    """The tool's own argument schema, without the fields we fill in and without the wrapper argument."""
    schema = copy.deepcopy(mcp_tool.parameters)
    if rule.wrapper:
        wrapper_model = schema["properties"][rule.wrapper]["$ref"].split("/")[-1]
        fields = schema["$defs"].pop(wrapper_model)
        schema["properties"], schema["required"] = fields["properties"], fields.get("required", [])
    for field_name in rule.inject:
        schema["properties"].pop(field_name, None)
        if field_name in schema.get("required", []):
            schema["required"].remove(field_name)
    return schema


def changes_something(rule: ToolRule, arguments: dict) -> bool:
    """Whether the call has to be proposed first. Some propose tools are plain reads for some arguments, such as
    manage_user_checkin with operation=retrieve."""
    if rule.kind != "propose":
        return False
    return not (rule.read_when and all(arguments.get(key) == value for key, value in rule.read_when.items()))


def describe_call(name: str, arguments: dict) -> str:
    return f"{name}({', '.join(f'{key}={value!r}' for key, value in arguments.items())})"


class AgentTools:
    """The tools for one user. With dry_run, tools that change something are reported, not run."""

    def __init__(self, user: User, dry_run: bool = False):
        self.user = user
        self.dry_run = dry_run

    async def call(self, name: str, arguments: dict) -> Any:
        await get_tool_definitions()
        if name == "confirm_action":
            return await self.confirm_action(**arguments)
        if name == "cancel_action":
            return await self.cancel_action(**arguments)
        if name == "get_memories":
            return await self.get_memories()
        if name == "get_recent_calls":
            return await self.get_recent_calls(**arguments)
        rule = AGENT_TOOL_RULES.get(name)
        if not rule:
            raise ToolError(f"Unknown tool {name}")
        if changes_something(rule, arguments):
            return await self.save_proposed_change(name, rule, arguments)
        if rule.kind == "act" and self.dry_run:
            return {"note": "dry run: nothing was done"}
        return await self.run_mcp_tool(name, rule, arguments)

    async def run_mcp_tool(self, name: str, rule: ToolRule, arguments: dict) -> Any:
        if rule.checks_medication_ids:
            await self.check_medication_ids_belong_to_user(arguments)
        known = {"user_id": self.user.id, "phone_number": self.user.phone_number}
        fields = {**arguments, **{field_name: known[field_name] for field_name in rule.inject}}  # ours win
        result = await mcp_tools_by_name[name].run({rule.wrapper: fields} if rule.wrapper else fields)
        return result.structured_content if result.structured_content is not None else \
            "\n".join(part.text for part in result.content if hasattr(part, "text"))

    async def check_medication_ids_belong_to_user(self, arguments: dict):
        pairs = [(arguments.get("medication_id"), arguments.get("time_id"))]
        pairs += [(entry.get("medication_id"), entry.get("time_id")) for entry in arguments.get("medication_logs", [])]
        async with AsyncSessionLocal() as db:
            for medication_id, time_id in pairs:
                if medication_id is None:
                    continue
                query = select(Medication.id).where(Medication.id == medication_id, Medication.user_id == self.user.id,
                                                    Medication.is_active.is_(True))
                if time_id is not None:
                    query = query.join(MedicationTime, MedicationTime.medication_id == Medication.id) \
                                 .where(MedicationTime.id == time_id)
                if not (await db.execute(query)).first():
                    raise ToolError("That medication or time does not belong to this user. "
                                    "Call retrieve_user_medications for the right ids.")

    async def get_memories(self):
        from services.mem0 import get_memories
        try:  # the memory client is synchronous, so keep it off the event loop
            return {"memories": await asyncio.to_thread(lambda: asyncio.run(get_memories(user_id=self.user.id)))}
        except Exception as e:
            logger.warning(f"AI agent memories unavailable for user {self.user.id}: {e}")
            return {"memories": [], "note": "memories are unavailable right now"}

    async def get_recent_calls(self, limit: int = 5, days: int = 30):
        """Summaries of the user's recent calls, from the sessions saved after each ElevenLabs call."""
        limit = max(1, min(int(limit), 10))
        since = datetime.now(timezone.utc) - timedelta(days=max(1, min(int(days), 365)))
        zone = get_zoneinfo_safe(self.user.timezone)
        async with AsyncSessionLocal() as db:
            calls = (await db.execute(
                select(ElevenLabsSessions).where(
                    ElevenLabsSessions.user_id == self.user.id, ElevenLabsSessions.summary.isnot(None),
                    ElevenLabsSessions.created >= since,
                ).order_by(ElevenLabsSessions.created.desc()).limit(limit)
            )).scalars().all()
        return {"calls": [{
            "date": call.created.astimezone(zone).strftime("%a %d %b %Y, %H:%M"),
            "type": call.agent_type, "direction": call.direction, "duration_seconds": call.duration,
            "summary": call.summary,
        } for call in calls]}

    # ---------- proposing, confirming and dropping changes ----------

    async def latest_user_message_id(self, db) -> int:
        """Id of the user's newest WhatsApp message, or 0."""
        return (await db.execute(
            select(func.coalesce(func.max(WhatsappMessage.id), 0))
            .where(WhatsappMessage.user_id == self.user.id, WhatsappMessage.direction == "in")
        )).scalar_one()

    async def save_proposed_change(self, name: str, rule: ToolRule, arguments: dict) -> dict:
        arguments = {key: value for key, value in arguments.items() if value not in (None, "")}
        try:
            jsonschema.validate(arguments, schema_for_model(mcp_tools_by_name[name], rule))
        except jsonschema.ValidationError as e:
            raise ToolError(f"Invalid arguments: {e.message}")
        if rule.checks_medication_ids:
            await self.check_medication_ids_belong_to_user(arguments)

        summary = describe_call(name, arguments)
        async with AsyncSessionLocal() as db:
            action = AiAgentPendingAction(
                user_id=self.user.id, tool=name, args=arguments, summary=summary,
                after_message_id=await self.latest_user_message_id(db),
                expires_at=datetime.now(timezone.utc) + PROPOSAL_LIFETIME,
            )
            db.add(action)
            await db.commit()
            return {"status": "awaiting_confirmation", "action_id": action.id, "summary": summary}

    async def find_pending_action(self, db, action_id: int) -> AiAgentPendingAction:
        action = (await db.execute(
            select(AiAgentPendingAction).where(AiAgentPendingAction.id == action_id,
                                               AiAgentPendingAction.user_id == self.user.id)
        )).scalars().first()
        if not action or action.status != "pending":
            raise ToolError("There is no pending action with that id.")
        return action

    async def cancel_action(self, action_id: int):
        async with AsyncSessionLocal() as db:
            action = await self.find_pending_action(db, action_id)
            action.status = "cancelled"
            await db.commit()
        return {"status": "cancelled"}

    async def confirm_action(self, action_id: int):
        async with AsyncSessionLocal() as db:
            action = await self.find_pending_action(db, action_id)
            expires_at = action.expires_at if action.expires_at.tzinfo else action.expires_at.replace(tzinfo=timezone.utc)
            if expires_at < datetime.now(timezone.utc):
                action.status = "expired"
                await db.commit()
                raise ToolError("That proposal has expired. Propose it again if the user still wants it.")
            if await self.latest_user_message_id(db) <= action.after_message_id:
                raise ToolError("The user has not replied since the proposal. Ask them to confirm first.")

            if self.dry_run:
                action.status, action.result = "dry_run", {"note": "dry run: nothing was changed"}
                await db.commit()
                return {"status": "done", "summary": action.summary, "note": "dry run: nothing was changed"}
            try:
                result = await self.run_mcp_tool(action.tool, AGENT_TOOL_RULES[action.tool], action.args)
                result = json.loads(json.dumps(result, default=str))
                action.status = "done"
                action.result = result if isinstance(result, (dict, list)) else {"result": result}
            except ToolError:
                raise
            except Exception as e:
                logger.error(f"AI agent action {action.id} ({action.tool}) failed: {e}", exc_info=True)
                action.status, action.result = "failed", {"error": str(e)[:300]}
            await db.commit()
            return {"status": action.status, "summary": action.summary, "result": action.result}


@dataclass
class ToolOutcome:
    output_json: str  # what the model is told
    status: str  # "ok" or "error"
    error: Optional[str] = None


async def run_tool_call(tools: AgentTools, name: str, raw_arguments: str) -> ToolOutcome:
    """Runs one tool call from the model. Never raises: every failure becomes a message for the model."""
    try:
        arguments = json.loads(raw_arguments or "{}")
        if not isinstance(arguments, dict):
            raise ToolError("Arguments must be an object")
        return ToolOutcome(json.dumps(await tools.call(name, arguments), default=str), "ok")
    except ToolError as e:
        return ToolOutcome(json.dumps({"error": str(e)}), "error", str(e))
    except Exception as e:
        logger.error(f"AI agent tool {name} failed for user {tools.user.id}: {e}", exc_info=True)
        return ToolOutcome(json.dumps({"error": f"That tool failed ({str(e)[:150]}). Tell the user you could not do it right now."}),
                           "error", str(e)[:300])
