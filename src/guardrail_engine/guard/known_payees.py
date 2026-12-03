"""What the Guard Service reads of a tenant's list of known payees (M6-04 step 4,
docs/m6-04-payee-named-design.md). The list itself, its writers and its stores are the Admin API's
(:mod:`guardrail_engine.admin.known_payees`); this is the one narrow thing the check path needs:
the keyed hashes of the tenant's **active** entries, from a cache.

**A list that can't be read is empty:** payees are then judged as not named, which holds more.
It is logged, and tried again after a short wait, so a database that is down isn't asked once for
every money call. A removal reaches a copy within :data:`DEFAULT_TTL_S`.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from collections.abc import Callable
from typing import Final, Protocol

from guardrail_engine.tenant_scope import TenantScope

logger = logging.getLogger("guardrail_engine.known_payees")

DEFAULT_TTL_S: Final = 15.0
"""How long a copy keeps a tenant's list before it reads it again."""
FAILURE_TTL_S: Final = 5.0
"""How long a list that couldn't be read stays empty before it is tried again."""
MAX_CACHED_TENANTS: Final = 10_000


def payee_key_check(key: bytes) -> str:
    """A short check of the payee key an entry was hashed under. An entry written under another
    key can't match anything: the reader skips it."""
    return hmac.new(key, b"known-payee-key-check", hashlib.sha256).hexdigest()[:8]


class KnownPayeeSource(Protocol):
    async def hashes(self, scope: TenantScope, key_check: str) -> frozenset[str]:
        """The keyed hashes of the tenant's active entries written under ``key_check``."""
        ...


class CachedKnownPayees:
    """The tenant's known payees as the check path asks for them: ``await cache.hashes(scope)``."""

    def __init__(
        self,
        source: KnownPayeeSource,
        payee_key: bytes,
        *,
        ttl_s: float = DEFAULT_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_s <= 0:
            raise ValueError("ttl_s must be positive")
        self._source = source
        self._check = payee_key_check(payee_key)
        self._ttl = ttl_s
        self._clock = clock
        self._seen: dict[str, tuple[float, frozenset[str]]] = {}

    def __repr__(self) -> str:
        return "CachedKnownPayees()"

    async def hashes(self, scope: TenantScope) -> frozenset[str]:
        now = self._clock()
        held = self._seen.get(scope.tenant_id)
        if held is not None and now < held[0]:
            return held[1]
        try:
            found = frozenset(await self._source.hashes(scope, self._check))
            until = now + self._ttl
        except Exception as exc:
            logger.error("a tenant's known payees couldn't be read (%s)", type(exc).__name__)
            found, until = frozenset(), now + FAILURE_TTL_S
        if len(self._seen) >= MAX_CACHED_TENANTS:
            self._seen = {t: v for t, v in self._seen.items() if now < v[0]}
            if len(self._seen) >= MAX_CACHED_TENANTS:
                self._seen.clear()
        self._seen[scope.tenant_id] = (until, found)
        return found

    def forget(self, tenant_id: str) -> None:
        """Read the tenant's list again at the next check (an Admin API in the same process
        calls it after a write)."""
        self._seen.pop(tenant_id, None)


__all__ = [
    "DEFAULT_TTL_S",
    "FAILURE_TTL_S",
    "CachedKnownPayees",
    "KnownPayeeSource",
    "payee_key_check",
]
