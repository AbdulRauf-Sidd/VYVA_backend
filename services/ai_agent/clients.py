"""Shared connections used by the agent: OpenAI and Redis (for the per-user lock)."""
from typing import Optional

import redis.asyncio as redis_asyncio
from openai import AsyncOpenAI

from core.config import settings

openai_client: Optional[AsyncOpenAI] = None
redis_client = None


def get_openai_client() -> AsyncOpenAI:
    global openai_client
    if openai_client is None:
        if not settings.OPENAI_API_KEY:
            raise RuntimeError("OPENAI_API_KEY is not configured")
        openai_client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)
    return openai_client


def get_redis_client():
    global redis_client
    if redis_client is None:
        redis_client = redis_asyncio.from_url(settings.REDIS_URL)
    return redis_client
