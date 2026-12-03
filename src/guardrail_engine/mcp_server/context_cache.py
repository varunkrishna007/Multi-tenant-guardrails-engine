"""The signed contexts one copy of the HTTP server holds (M8-04): **a cache, and the only thing
it keeps per caller.** Another copy that hasn't a context makes its own exchange.

* Keyed by **a hash of the access token**, never by a tenant, an agent or a client alone: a
  context is only ever used again with the very token that got it. For a call in a run, by the
  token **and the run handle together** (M8-04): a context holds its run, so it is never used
  for another run, or for a call in none.
* Held until shortly before it expires. Every request's token is verified before the cache is
  asked, so an expired token reaches nothing.
* Bounded, in memory. Concurrent first calls with one token make **one** exchange.
* A failed exchange is not kept, and not retried: that check is withheld.

An exchange is also limited per client on this copy (:class:`ExchangeLimit`), so that a client
whose exchanges fail can't turn each of its requests into a call to the issuer. That protects
this copy and the issuer; it is nobody's allowance.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from guardrail_engine.client_window import DEFAULT_MAX_CLIENTS_PER_TENANT, ClientWindow

DEFAULT_MAX_ENTRIES = 10_000
REFRESH_MARGIN_S = 10.0
"""A context isn't used in its last seconds: the check has its own time to take."""
DEFAULT_EXCHANGES_PER_MINUTE = 30


class ExchangeLimitedError(Exception):
    """This copy has asked for as many exchanges for this client as it allows in a minute."""


class ExchangeLimit:
    def __init__(
        self,
        per_minute: int = DEFAULT_EXCHANGES_PER_MINUTE,
        *,
        max_clients: int = DEFAULT_MAX_CLIENTS_PER_TENANT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``max_clients``: how many of one tenant's clients are counted at once."""
        self._window = ClientWindow(per_minute, max_clients=max_clients, clock=clock)

    def take(self, tenant_id: str, client_id: str) -> None:
        """Counts one exchange for the tenant's client, or raises
        :class:`ExchangeLimitedError`."""
        if not self._window.take(tenant_id, client_id):
            raise ExchangeLimitedError()


@dataclass(frozen=True, slots=True)
class _Held:
    context: str = field(repr=False)
    until: float


class ContextCache:
    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self._max = max_entries
        self._clock = clock
        self._held: OrderedDict[bytes, _Held] = OrderedDict()
        self._asking: dict[bytes, asyncio.Task[str]] = {}

    def __len__(self) -> int:
        return len(self._held)

    async def get(
        self,
        token: str,
        exchange: Callable[[], Awaitable[tuple[str, int]]],
        *,
        run_handle: str | None = None,
    ) -> str:
        """The context for ``token``, and ``run_handle`` if the call has one: the one held, or
        ``exchange()``'s ``(context, seconds it lives)``. Whatever ``exchange`` raises reaches
        every caller waiting for it."""
        # two digests of a fixed length side by side: no pair of values can read as another
        key = _digest(token) + (b"" if run_handle is None else _digest(run_handle))
        held = self._held.get(key)
        if held is not None:
            if self._clock() < held.until:
                self._held.move_to_end(key)
                return held.context
            del self._held[key]
        task = self._asking.get(key)
        if task is None:
            task = self._asking[key] = asyncio.ensure_future(self._ask(key, exchange))
            task.add_done_callback(_observed)
        # A caller that is cancelled leaves the exchange running for the others.
        return await asyncio.shield(task)

    async def _ask(self, key: bytes, exchange: Callable[[], Awaitable[tuple[str, int]]]) -> str:
        try:
            started = self._clock()
            context, lives_s = await exchange()
            until = started + lives_s - REFRESH_MARGIN_S
            if until > self._clock():
                self._held[key] = _Held(context, until)
                while len(self._held) > self._max:
                    self._held.popitem(last=False)
            return context
        finally:
            del self._asking[key]


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).digest()


def _observed(task: asyncio.Task[str]) -> None:
    """If every caller left, nobody reads the failure: read it, so that nothing is logged."""
    if not task.cancelled():
        task.exception()


__all__ = [
    "DEFAULT_EXCHANGES_PER_MINUTE",
    "REFRESH_MARGIN_S",
    "ContextCache",
    "ExchangeLimit",
    "ExchangeLimitedError",
]
