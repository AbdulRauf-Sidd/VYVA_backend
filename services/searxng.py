import requests
from core.config import settings
from functools import lru_cache
import time
import httpx
import logging

logger = logging.getLogger(__name__)

MAX_RESULTS = 20

# User.country is free text, so accept ISO codes as well as English and local names.
_COUNTRY_LOCALES = {
    ("es", "spain", "españa"): "es-ES",
    ("de", "germany", "deutschland"): "de-DE",
    ("fr", "france"): "fr-FR",
    ("gb", "uk", "united kingdom", "england", "scotland", "wales"): "en-GB",
    ("us", "usa", "united states", "united states of america"): "en-US",
    ("at", "austria", "österreich"): "de-AT",
    ("ch", "switzerland", "schweiz", "suisse"): "de-CH",
    ("be", "belgium", "belgië", "belgique"): "nl-BE",
    ("ie", "ireland"): "en-IE",
    ("it", "italy", "italia"): "it-IT",
    ("pt", "portugal"): "pt-PT",
    ("nl", "netherlands", "nederland"): "nl-NL",
    ("mx", "mexico", "méxico"): "es-MX",
    ("ar", "argentina"): "es-AR",
    ("co", "colombia"): "es-CO",
    ("cl", "chile"): "es-CL",
    ("pk", "pakistan"): "en-PK",
    ("au", "australia"): "en-AU",
    ("ca", "canada"): "en-CA",
}
_LOCALE_BY_COUNTRY = {name: locale for names, locale in _COUNTRY_LOCALES.items() for name in names}

_cache: dict[tuple[str, str], tuple[list, float]] = {}


def locale_for_country(country: str | None) -> str:
    """SearXNG language code for a country, or "all" (no bias) if unknown."""
    return _LOCALE_BY_COUNTRY.get((country or "").strip().lower(), "all")

async def searxng_search(query: str, num_results: int = 5, language: str = "all"):
    cache_key = (query, language)
    if cache_key in _cache:
        results, ts = _cache[cache_key]
        if time.time() - ts < 120:
            return results[:num_results]

    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(
                    settings.SEARXNG_URL,
                    params={"q": query, "format": "json", "language": language},
                    headers={
                        "X-Forwarded-For": "127.0.0.1",
                        "X-Real-IP": "127.0.0.1",
                    },
                )
                response.raise_for_status()
                results = response.json().get("results", [])
                if not results:
                    continue
                _cache[cache_key] = (results, time.time())
                return results[:num_results]
        except Exception as e:
            last_exc = e
            logger.warning(f"SearXNG attempt {attempt + 1}/3 failed: {type(e).__name__}: {e}")

    logger.error(f"SearXNG all retries exhausted: {last_exc}")
    return []

def format_search_results(results):
    """
    Formats search results into clean text for LLM / voice.
    """

    if not results:
        return "No search results found."

    formatted = []

    for i, r in enumerate(results, start=1):
        title = r.get("title", "No title")
        url = r.get("url", "")
        content = r.get("content", "No description available")

        formatted.append({
            "title": title,
            "url": url,
            "content": content
        })

    return formatted

async def web_search(query: str, num_results: int = 5, country: str | None = None):
    """
    Performs a web search using SearXNG and returns formatted results.
    """
    num_results = max(1, min(num_results, MAX_RESULTS))
    raw_results = await searxng_search(query, num_results, locale_for_country(country))
    return format_search_results(raw_results)


async def warm_up():
    """Fire a throwaway query on startup so SearXNG's connection pool is alive."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            await client.get(
                settings.SEARXNG_URL,
                params={"q": "health", "format": "json", "language": "all"},
            )
        logger.info("SearXNG warm-up complete.")
    except Exception as e:
        logger.warning(f"SearXNG warm-up failed (will retry on first real query): {e}")