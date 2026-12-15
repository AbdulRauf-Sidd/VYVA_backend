"""List the WhatsApp templates approved in Meta, for importing into the templates table."""

import logging
import re
import time

import httpx

from core.config import settings
from services.meta_whatsapp_service import META_LANGUAGE_MAP

logger = logging.getLogger(__name__)
CACHE_SECONDS = 600
_cache = {"expires": 0.0, "templates": []}

_REPO_LANGUAGE = {code: name for name, code in META_LANGUAGE_MAP.items()}


def repo_language(meta_code: str) -> str:
    """'es_ES' -> 'spanish', the value users' preferred language is matched against. Unknown codes are kept."""
    return _REPO_LANGUAGE.get(meta_code.split("_")[0].lower(), meta_code)


def _summarize(template: dict) -> dict:
    components = {c.get("type"): c for c in template.get("components") or []}
    body = (components.get("BODY") or {}).get("text") or ""
    return {
        "name": template["name"],
        "code": template["language"],
        "language": repo_language(template["language"]),
        "status": template.get("status"),
        "category": template.get("category"),
        "body": body,
        "variables": len(set(re.findall(r"\{\{\s*(\w+)\s*\}\}", body))),
        "buttons": [b.get("text") for b in (components.get("BUTTONS") or {}).get("buttons") or []],
    }


async def fetch_meta_templates() -> list:
    """Every template of the business account. Raises RuntimeError with a readable reason."""
    waba_id = settings.META_WHATSAPP_BUSINESS_ACCOUNT_ID
    if not waba_id or not settings.META_WHATSAPP_ACCESS_TOKEN:
        raise RuntimeError("Set META_WHATSAPP_BUSINESS_ACCOUNT_ID and META_WHATSAPP_ACCESS_TOKEN in .env, then restart.")

    url = f"https://graph.facebook.com/{settings.META_WHATSAPP_API_VERSION}/{waba_id}/message_templates"
    params = {"fields": "name,language,status,category,components", "limit": 100}
    headers = {"Authorization": f"Bearer {settings.META_WHATSAPP_ACCESS_TOKEN}"}
    templates = []
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            while url:
                response = await client.get(url, headers=headers, params=params)
                if response.status_code >= 400:
                    error = (response.json().get("error") or {}).get("message", response.text)
                    raise RuntimeError(f"Meta returned {response.status_code}: {error}")
                data = response.json()
                templates += [_summarize(t) for t in data.get("data", [])]
                # the "next" link already carries the query
                url, params = (data.get("paging") or {}).get("next"), None
    except (httpx.HTTPError, ValueError) as e:
        raise RuntimeError(f"Could not reach Meta: {type(e).__name__}")
    return sorted(templates, key=lambda t: (t["name"], t["code"]))


async def cached_meta_templates() -> list:
    """The template list, fetched at most every 10 minutes. If Meta is unreachable, the last known list."""
    if time.monotonic() >= _cache["expires"]:
        try:
            _cache["templates"] = await fetch_meta_templates()
            _cache["expires"] = time.monotonic() + CACHE_SECONDS
        except RuntimeError as e:
            logger.warning(f"Template texts unavailable: {e}")
            _cache["expires"] = time.monotonic() + 60
    return _cache["templates"]
