"""Admin page: each opted-in user's stage in the engagement funnels and what is coming next."""

import asyncio

from sqladmin import BaseView, expose
from starlette.requests import Request

from core.config import settings
from core.database import SessionLocal
from services.engagement_status import engagement_status


def _load():
    with SessionLocal() as db:
        return engagement_status(db)


class EngagementStatusView(BaseView):
    name = "Engagement Status"
    icon = "fa-solid fa-timeline"

    @expose("/engagement-status", identity="engagement-status", methods=["GET"])
    async def page(self, request: Request):
        return await self.templates.TemplateResponse(request, "engagement_status.html", {
            "rows": await asyncio.to_thread(_load),
            "paused": not settings.WHATSAPP_INITIATION_ENABLED,
        })
