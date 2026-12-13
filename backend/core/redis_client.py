"""Redis client wrapper with real Redis support and FakeRedis fallback for local/test runs."""

from __future__ import annotations

import json
import logging
from typing import Any

import fakeredis
import redis

from core.config import settings

logger = logging.getLogger(__name__)


class RedisStore:
    """Manages Redis connection with automatic FakeRedis fallback when Redis is unavailable."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.backend = "fakeredis"
        self.client = self._connect(url)

    def _connect(self, url: str):
        try:
            client = redis.Redis.from_url(
                url,
                decode_responses=True,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
            )
            client.ping()
            self.backend = "redis"
            return client
        except Exception:
            logger.info("Redis daemon unreachable at %s; using FakeRedis fallback.", url)
            self.backend = "fakeredis"
            return fakeredis.FakeRedis(decode_responses=True)

    def ping(self) -> dict[str, Any]:
        try:
            ok = bool(self.client.ping())
            return {"ok": ok, "backend": self.backend}
        except Exception as exc:
            return {"ok": False, "backend": self.backend, "error": str(exc)}

    def get_json(self, key: str) -> Any | None:
        raw = self.client.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    def set_json(self, key: str, value: Any, ttl_seconds: int = 30) -> None:
        self.client.setex(key, max(1, ttl_seconds), json.dumps(value, default=str))

    def delete_key(self, key: str) -> None:
        self.client.delete(key)

    def increment_window(self, key: str, window_seconds: int) -> tuple[int, int]:
        """Increment a rate-limit window counter and return (count, ttl_remaining)."""
        pipe = self.client.pipeline()
        pipe.incr(key)
        pipe.ttl(key)
        count, ttl = pipe.execute()
        if ttl is None or ttl < 0:
            self.client.expire(key, window_seconds)
            ttl = window_seconds
        return int(count), max(1, int(ttl))

    def revoke_jti(self, jti: str, ttl_seconds: int) -> None:
        self.client.setex(f"revoked_jti:{jti}", max(1, ttl_seconds), "1")

    def is_jti_revoked(self, jti: str) -> bool:
        return bool(self.client.exists(f"revoked_jti:{jti}"))


redis_store = RedisStore(settings.redis_url)
