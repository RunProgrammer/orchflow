import json
import os
from datetime import datetime, timezone
from typing import Optional

import redis.asyncio as aioredis

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
TTL = 60 * 60 * 24

_client: Optional[aioredis.Redis] = None


async def get_redis() -> aioredis.Redis:
    global _client
    if _client is None:
        _client = aioredis.from_url(REDIS_URL, decode_responses=True)
    return _client


async def close_redis() -> None:
    global _client
    if _client:
        await _client.aclose()
        _client = None


async def save_run_state(run_id: str, state: dict) -> None:
    r = await get_redis()
    await r.setex(f"run:{run_id}", TTL, json.dumps(state, default=str))


async def get_run_state(run_id: str) -> Optional[dict]:
    r = await get_redis()
    raw = await r.get(f"run:{run_id}")
    return json.loads(raw) if raw else None


async def set_run_status(run_id: str, status: str) -> None:
    r = await get_redis()
    await r.setex(f"run:{run_id}:status", TTL, status)


async def get_run_status(run_id: str) -> Optional[str]:
    r = await get_redis()
    return await r.get(f"run:{run_id}:status")


async def save_run_meta(
    run_id: str,
    task: str,
    webhook_url: Optional[str] = None,
    provider_id: Optional[str] = None,
    llm_provider: Optional[str] = None,
) -> None:
    r = await get_redis()
    meta = {
        "run_id": run_id,
        "task": task,
        "webhook_url": str(webhook_url) if webhook_url else None,
        "provider_id": provider_id,
        "llm_provider": llm_provider,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "completed_at": None,
    }
    await r.setex(f"run:{run_id}:meta", TTL, json.dumps(meta, default=str))


async def get_run_meta(run_id: str) -> Optional[dict]:
    r = await get_redis()
    raw = await r.get(f"run:{run_id}:meta")
    return json.loads(raw) if raw else None


async def set_completed_at(run_id: str) -> None:
    r = await get_redis()
    raw = await r.get(f"run:{run_id}:meta")
    if raw:
        meta = json.loads(raw)
        meta["completed_at"] = datetime.now(timezone.utc).isoformat()
        await r.setex(f"run:{run_id}:meta", TTL, json.dumps(meta, default=str))
