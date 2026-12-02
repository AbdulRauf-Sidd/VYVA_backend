import logging
from datetime import datetime, timezone
from typing import List
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from repositories import user
from sqlalchemy import select

from datetime import date
from typing import Optional

from celery_app import celery_app
from core.database import get_async_session
from models.user import User
from models.user_check_ins import CheckInType, ScheduledSession
from models.outbound_call_logs import OutboundCallLog
from models.organization import OrganizationAgents
from scripts.utils import convert_to_utc_datetime, get_zoneinfo_safe
from scripts.onboarding_utils import send_onboarding_sms
from services.searxng import web_search
from .mcp_instance import mcp
from sqlalchemy.orm import selectinload
from .base import MCPBaseModel

logger = logging.getLogger(__name__)

SESSION_TYPE = CheckInType.general_reminders.value


# ── Pydantic models ────────────────────────────────────────────────────────────

class CreateGeneralReminderInput(MCPBaseModel):
    user_id: int
    purpose: str
    datetime_str: str


class GetGeneralRemindersInput(MCPBaseModel):
    user_id: int
    status: str  # "pending" | "cancelled" | "completed"


class UpdateGeneralReminderInput(MCPBaseModel):
    user_id: int
    scheduled_session_id: int
    datetime_str: str


class DeleteGeneralReminderInput(MCPBaseModel):
    user_id: int
    scheduled_session_id: int


# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse_local_dt(datetime_str: str) -> datetime:
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(datetime_str.strip(), fmt)
        except ValueError:
            continue
    raise ValueError(
        f"Cannot parse datetime '{datetime_str}'. Expected format: YYYY-MM-DD HH:MM"
    )


def _session_to_dict(session: ScheduledSession) -> dict:
    metadata = session.metadata_ or {}
    return {
        "id": session.id,
        "purpose": metadata.get("purpose"),
        "scheduled_at_utc": session.scheduled_at.isoformat() if session.scheduled_at else None,
        "is_completed": session.is_completed,
        "is_cancelled": session.is_cancelled,
        "created_at": session.created_at.isoformat() if session.created_at else None,
    }


# ── Tools ─────────────────────────────────────────────────────────────────────

# @mcp.tool(
#     name="create_general_reminder",
#     description=(
#         "Schedule a one-time reminder for a user about anything they want. "
#         "Do not use this tool for medication reminders or check-up calls, as there are separate tools for those. "
#         "Provide the reminder date and time in the user's local timezone "
#         "using a format like '2025-06-01 14:30'. "
#         "The scheduled time must be in the future. "
#         "Returns the reminder ID on success."
#     ),
# )
# async def create_general_reminder(input: CreateGeneralReminderInput) -> dict:
#     try:
#         async with get_async_session() as db:
#             result = await db.execute(select(User.timezone).where(User.id == input.user_id))
#             user_tz_str = result.scalars().first()
#             if user_tz_str is None:
#                 return {"success": False, "message": f"User {input.user_id} not found."}

#             naive_local = _parse_local_dt(input.datetime_str)

#             utc_dt = convert_to_utc_datetime(tz_name=user_tz_str, dt=naive_local)
#             if utc_dt is None:
#                 return {"success": False, "message": "Failed to convert datetime to UTC."}

#             now_utc = datetime.now(timezone.utc)
#             if utc_dt <= now_utc:
#                 return {
#                     "success": False,
#                     "message": (
#                         f"The reminder time '{input.datetime_str}' is in the past. "
#                         "Please choose a future date and time."
#                     ),
#                 }

#             session_record = ScheduledSession(
#                 session_type=SESSION_TYPE,
#                 scheduled_at=utc_dt,
#                 user_id=input.user_id,
#                 user_checkin_id=None,
#                 is_completed=False,
#                 is_cancelled=False,
#                 metadata_={"purpose": input.purpose},
#             )
#             db.add(session_record)
#             await db.flush()

#             task = celery_app.send_task("fire_general_reminder", args=[session_record.id], eta=utc_dt)
#             session_record.task_id = task.id
#             await db.commit()

#             return {
#                 "success": True,
#                 "scheduled_session_id": session_record.id,
#                 "scheduled_at_utc": utc_dt.isoformat(),
#             }

#     except ValueError as e:
#         return {"success": False, "message": str(e)}
#     except Exception as e:
#         logger.error(f"[create_general_reminder] Error for user {input.user_id}: {e}")
#         return {"success": False, "message": "An unexpected error occurred."}


# @mcp.tool(
#     name="get_general_reminders",
#     description=(
#         "Retrieve a user's general reminders by status. "
#         "Status must be one of: 'pending', 'cancelled', or 'completed'. "
#         "'pending' returns upcoming active reminders, "
#         "'cancelled' returns recently cancelled reminders, "
#         "and 'completed' returns reminders that have already occurred."
#     ),
# )
# async def get_general_reminders(input: GetGeneralRemindersInput) -> List[dict]:
#     try:
#         status = input.status.strip().lower()
#         if status not in ("pending", "cancelled", "completed"):
#             return [{"error": f"Invalid status '{status}'. Must be: pending, cancelled, or completed."}]

#         async with get_async_session() as db:
#             now_utc = datetime.now(timezone.utc)

#             base = select(ScheduledSession).where(
#                 ScheduledSession.user_id == input.user_id,
#                 ScheduledSession.session_type == SESSION_TYPE,
#             )

#             if status == "pending":
#                 stmt = (
#                     base
#                     .where(ScheduledSession.is_cancelled == False, ScheduledSession.scheduled_at > now_utc)  # noqa: E712
#                     .order_by(ScheduledSession.scheduled_at.asc())
#                 )
#             elif status == "cancelled":
#                 stmt = (
#                     base
#                     .where(ScheduledSession.is_cancelled == True)  # noqa: E712
#                     .order_by(ScheduledSession.scheduled_at.desc())
#                     .limit(5)
#                 )
#             else:
#                 stmt = (
#                     base
#                     .where(ScheduledSession.is_cancelled == False, ScheduledSession.scheduled_at < now_utc)  # noqa: E712
#                     .order_by(ScheduledSession.scheduled_at.desc())
#                     .limit(5)
#                 )

#             result = await db.execute(stmt)
#             return [_session_to_dict(s) for s in result.scalars().all()]

#     except Exception as e:
#         logger.error(f"[get_general_reminders] Error for user {input.user_id}: {e}")
#         return [{"error": "An unexpected error occurred."}]


# @mcp.tool(
#     name="update_general_reminder",
#     description=(
#         "Reschedule an existing general reminder to a new future date and time. "
#         "Provide the new date and time in the user's local timezone "
#         "using a format like '2025-06-01 14:30'. "
#         "Returns the updated scheduled UTC time on success."
#     ),
# )
# async def update_general_reminder(input: UpdateGeneralReminderInput) -> dict:
#     try:
#         async with get_async_session() as db:
#             result = await db.execute(
#                 select(ScheduledSession).where(ScheduledSession.id == input.scheduled_session_id)
#             )
#             session_record = result.scalars().first()

#             if not session_record:
#                 return {"success": False, "message": f"Reminder {input.scheduled_session_id} not found."}
#             if session_record.session_type != SESSION_TYPE:
#                 return {"success": False, "message": "This session is not a general reminder."}
#             if session_record.user_id != input.user_id:
#                 return {"success": False, "message": "Permission denied: reminder does not belong to this user."}
#             if session_record.is_cancelled:
#                 return {"success": False, "message": "Cannot reschedule a cancelled reminder."}
#             if session_record.is_completed:
#                 return {"success": False, "message": "Cannot reschedule a reminder that has already fired."}

#             tz_result = await db.execute(select(User.timezone).where(User.id == input.user_id))
#             user_tz_str = tz_result.scalars().first()

#             naive_local = _parse_local_dt(input.datetime_str)
#             new_utc_dt = convert_to_utc_datetime(tz_name=user_tz_str, dt=naive_local)
#             if new_utc_dt is None:
#                 return {"success": False, "message": "Failed to convert datetime to UTC."}

#             now_utc = datetime.now(timezone.utc)
#             if new_utc_dt <= now_utc:
#                 return {
#                     "success": False,
#                     "message": (
#                         f"The new time '{input.datetime_str}' is in the past "
#                         "Please choose a future date and time."
#                     ),
#                 }

#             if session_record.task_id:
#                 try:
#                     celery_app.control.revoke(session_record.task_id, terminate=True)
#                 except Exception as exc:
#                     logger.warning(f"Could not revoke task {session_record.task_id}: {exc}")

#             new_task = celery_app.send_task("fire_general_reminder", args=[session_record.id], eta=new_utc_dt)
#             session_record.scheduled_at = new_utc_dt
#             session_record.task_id = new_task.id
#             await db.commit()

#             return {
#                 "success": True,
#                 "scheduled_session_id": session_record.id,
#                 "new_scheduled_at_utc": new_utc_dt.isoformat(),
#             }

#     except ValueError as e:
#         return {"success": False, "message": str(e)}
#     except Exception as e:
#         logger.error(f"[update_general_reminder] Error for session {input.scheduled_session_id}: {e}")
#         return {"success": False, "message": "An unexpected error occurred."}


# @mcp.tool(
#     name="delete_general_reminder",
#     description=(
#         "Cancel an existing pending general reminder for a user. "
#         "Cancelled reminders are retained for history and can still be retrieved later."
#     ),
# )
# async def delete_general_reminder(input: DeleteGeneralReminderInput) -> dict:
#     try:
#         async with get_async_session() as db:
#             result = await db.execute(
#                 select(ScheduledSession).where(ScheduledSession.id == input.scheduled_session_id)
#             )
#             session_record = result.scalars().first()

#             if not session_record:
#                 return {"success": False, "message": f"Reminder {input.scheduled_session_id} not found."}
#             if session_record.session_type != SESSION_TYPE:
#                 return {"success": False, "message": "This session is not a general reminder."}
#             if session_record.user_id != input.user_id:
#                 return {"success": False, "message": "Permission denied: reminder does not belong to this user."}
#             if session_record.is_cancelled:
#                 return {"success": False, "message": "Reminder is already cancelled."}
#             if session_record.is_completed:
#                 return {"success": False, "message": "Cannot cancel a reminder that has already fired."}

#             if session_record.task_id:
#                 try:
#                     celery_app.control.revoke(session_record.task_id, terminate=True)
#                 except Exception as exc:
#                     logger.warning(f"Could not revoke task {session_record.task_id}: {exc}")

#             session_record.is_cancelled = True
#             await db.commit()

#             return {"success": True, "message": "Reminder cancelled successfully.", "scheduled_session_id": input.scheduled_session_id}

#     except Exception as e:
#         logger.error(f"[delete_general_reminder] Error for session {input.scheduled_session_id}: {e}")
#         return {"success": False, "message": "An unexpected error occurred."}


class GetOutboundCallLogsInput(MCPBaseModel):
    user_id: int
    start_date: Optional[str] = None  # "YYYY-MM-DD"
    end_date: Optional[str] = None    # "YYYY-MM-DD"


@mcp.tool(
    name="get_outbound_call_logs",
    description=(
        "Retrieve outbound call logs for a user. "
        "Use this tool when you need to check if the user recieved any calls from the system. "
        "Always pass the user_id. "
        "Optionally filter by start_date and end_date (YYYY-MM-DD). "
        "Returns a list of {agent_type, datetime} in the user's local timezone."
    )
)
async def get_outbound_call_logs(user_id: int, start_date: Optional[str] = None, end_date: Optional[str] = None) -> list[dict]:
    try:
        async with get_async_session() as db:
            user_result = await db.execute(select(User).where(User.id == user_id))
            user = user_result.scalars().first()
            if not user:
                return []

            tz = get_zoneinfo_safe(user.timezone)

            stmt = (
                select(OutboundCallLog, OrganizationAgents.agent_type)
                .outerjoin(OrganizationAgents, OrganizationAgents.agent_id == OutboundCallLog.agent_id)
                .where(
                    OutboundCallLog.phone_number == user.phone_number,
                    OutboundCallLog.success == True,
                )
            )

            if start_date:
                stmt = stmt.where(OutboundCallLog.created_at >= datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=timezone.utc))
            if end_date:
                end_dt = datetime.strptime(end_date, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
                stmt = stmt.where(OutboundCallLog.created_at <= end_dt)

            stmt = stmt.order_by(OutboundCallLog.created_at.desc())

            result = await db.execute(stmt)
            rows = result.all()

            logs = []
            for log, agent_type in rows:
                local_dt = log.created_at.astimezone(tz) if log.created_at else None
                entry = {
                    "agent_type": agent_type or log.agent_id,
                    "datetime": local_dt.strftime("%Y-%m-%d %H:%M") if local_dt else None,
                }
                if agent_type == "medication_reminder":
                    entry["medications"] = (log.params or {}).get("medications")
                logs.append(entry)

            return logs

    except Exception as e:
        logger.error(f"[get_outbound_call_logs] Error for user {user_id}: {e}")
        return []


class GotoPageInput(MCPBaseModel):
    url: str


@mcp.tool(
    name="goto_page",
    description=(
        "Open a web page by URL and return its readable text content plus all links found on the page. "
        "Use this when the user wants to visit a specific URL, read an article, or follow a link from search results. "
        "Returns the cleaned page text and a grouped list of links (navigation, content, external)."
    )
)
async def goto_page(input: GotoPageInput) -> dict:
    url = input.url.strip()
    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (compatible; VYVABot/1.0; +https://api.vyva.io)"
            )
        }
        async with httpx.AsyncClient(timeout=5, follow_redirects=True) as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            if "text/html" not in content_type:
                return {"success": False, "message": f"URL returned non-HTML content ({content_type})."}

        soup = BeautifulSoup(response.text, "lxml")

        # Remove noise tags
        for tag in soup(["script", "style", "noscript", "iframe", "head",
                          "nav", "footer", "aside", "form", "button"]):
            tag.decompose()

        # Extract and clean main text
        text = soup.get_text(separator="\n")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        # Deduplicate consecutive identical lines
        cleaned_lines = [lines[0]] if lines else []
        for line in lines[1:]:
            if line != cleaned_lines[-1]:
                cleaned_lines.append(line)
        page_text = "\n".join(cleaned_lines)

        # Cap at ~4000 chars so the voice agent isn't overwhelmed
        if len(page_text) > 4000:
            page_text = page_text[:4000] + "\n… [content truncated]"

        # Extract and group links
        base = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
        internal_links = []
        external_links = []
        seen_hrefs: set[str] = set()

        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            label = a.get_text(strip=True) or href
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            absolute = urljoin(url, href)
            if absolute in seen_hrefs:
                continue
            seen_hrefs.add(absolute)
            entry = {"label": label[:100], "url": absolute}
            if urlparse(absolute).netloc == urlparse(url).netloc:
                internal_links.append(entry)
            else:
                external_links.append(entry)

        return {
            "success": True,
            "url": str(response.url),
            "title": (soup.find("title") or "").get_text(strip=True) if soup.find("title") else "",
            "text": page_text,
            "links": {
                "internal": internal_links[:20],
                "external": external_links[:10],
            },
        }

    except httpx.HTTPStatusError as e:
        logger.error(f"[goto_page] HTTP error for {url}: {e.response.status_code}")
        return {"success": False, "message": f"Page returned HTTP {e.response.status_code}."}
    except Exception as e:
        logger.error(f"[goto_page] Error for {url}: {e}")
        return {"success": False, "message": "Failed to load page."}


@mcp.tool(
    name="web_search",
    description=(
        "Search the web for any topic. Use this when the user asks a question that requires "
        "up-to-date or external information, such as news, events, health topics, local services, sports, etc. "
        "Returns formatted search results with titles, URLs, and descriptions. "
        "Always pass user_id so results are localised to the user's country. "
        "num_results can be 1 to 20."
    )
)
async def search_web(query: str, num_results: int = 5, user_id: Optional[int] = None) -> list | None:
    try:
        country = None
        if user_id is not None:
            try:
                async with get_async_session() as db:
                    country = await db.scalar(select(User.country).where(User.id == user_id))
            except Exception as e:
                logger.warning(f"[web_search] Country lookup failed for user {user_id}: {e}")
        return await web_search(query, num_results, country)
    except Exception as e:
        logger.error(f"[web_search] Error for query '{query}': {e}")
        return None

@mcp.tool(
    name="send_vyva_link",
    description=(
        "Send a VYVA link to the user. Use this when the user asks for the VYVA link." \
        "The user can sometimes lose the link they received in the onboarding SMS, so this tool allows you to send it again. " \
        "use send_to_caregiver=True to send the link to the caregiver as well if the user asks." \
    )
)
async def send_vyva_link(user_id: int, send_to_caregiver: bool = False) -> dict:
    try:
        async with get_async_session() as db:
            user_result = await db.execute(
                select(User)
                .options(selectinload(User.organization))
                .where(User.id == user_id)
            )
            user = user_result.scalar_one_or_none()
            if not user:
                return []

            link = send_onboarding_sms(user=user, send_to_caregiver=send_to_caregiver)

            return {
                "success": True,
                "link": link
            }
    except Exception as e:
        logger.error(f"Error for sending vyva link for user {user_id}: {e}")
        return {
            "success": False,
            "message": "Tell the user to try again later."
        }


