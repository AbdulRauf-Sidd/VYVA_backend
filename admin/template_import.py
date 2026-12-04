"""Admin page: pick a template from Meta and save it to the templates table."""

from sqladmin import BaseView, expose
from sqlalchemy import select
from starlette.requests import Request

from core.database import AsyncSessionLocal
from models.organization import Organization, TemplateTypeEnum, TwilioWhatsappTemplates as Template
from services.meta_templates import fetch_meta_templates

TYPES = [t.value for t in TemplateTypeEnum]


class TemplateImportView(BaseView):
    name = "Import from Meta"
    icon = "fa-solid fa-cloud-arrow-down"

    async def _render(self, request: Request, errors=None, message=None):
        errors = list(errors or [])
        try:
            templates = await fetch_meta_templates()
        except RuntimeError as e:
            templates, errors = [], errors + [str(e)]
        async with AsyncSessionLocal() as db:
            orgs = (await db.execute(select(Organization).order_by(Organization.name))).scalars().all()
            rows = (await db.execute(select(Template))).scalars().all()
        used = {}
        for row in rows:
            used.setdefault((row.template_id, row.language), []).append(row.template_type)
        for template in templates:
            template["used_as"] = ", ".join(used.get((template["name"], template["language"]), []))
        return await self.templates.TemplateResponse(request, "template_import.html", {
            "templates_list": templates, "orgs": orgs, "types": TYPES, "errors": errors, "message": message,
        })

    @expose("/whatsapp-templates/import", identity="template-import", methods=["GET"])
    async def page(self, request: Request):
        return await self._render(request)

    @expose("/whatsapp-templates/import", identity="template-import-save", methods=["POST"])
    async def save(self, request: Request):
        form = await request.form()
        name, _, code = (form.get("selected") or "").partition("|")
        template_type = form.get("template_type")
        language = (form.get("language") or "").strip().lower()
        org_id = int(form["organization_id"]) if form.get("organization_id") else None

        # Re-read from Meta so only a real, approved template can be saved
        try:
            templates = await fetch_meta_templates()
        except RuntimeError:
            return await self._render(request)
        match = next((t for t in templates if t["name"] == name and t["code"] == code), None)

        errors = []
        if not match:
            errors.append("Select a template.")
        elif match["status"] != "APPROVED":
            errors.append(f"{name} ({code}) is {match['status']}, only approved templates can be imported.")
        if template_type not in TYPES:
            errors.append("Select a template type.")
        if errors:
            return await self._render(request, errors)
        language = language or match["language"]

        async with AsyncSessionLocal() as db:
            # One row per type, language and organization: otherwise which one gets sent is arbitrary
            org_filter = Template.organization_id.is_(None) if org_id is None else Template.organization_id == org_id
            existing = (await db.execute(
                select(Template).where(Template.template_type == template_type, Template.language == language, org_filter)
            )).scalars().all()
            row = existing[0] if existing else Template(
                template_type=template_type, language=language, organization_id=org_id
            )
            previous = row.template_id
            row.name = name[:100]
            row.template_id = name
            row.meta_language = code
            row.is_active = True
            db.add(row)
            for duplicate in existing[1:]:
                duplicate.is_active = False
            await db.commit()

        message = f"Saved {name} ({code}) as {template_type} / {language}."
        if previous and previous != name:
            message += f" It replaced {previous}."
        return await self._render(request, message=message)
