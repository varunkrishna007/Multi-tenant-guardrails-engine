"""At most so many of something for each client in any minute, **in one process**. What a copy
uses to protect itself and what is behind it. It is nobody's allowance: with *n* copies a client
may get *n* times as many.

Clients are counted **for each tenant apart**, so many of one tenant's never take another's
room."""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from collections.abc import Callable
from typing import Final

WINDOW_S: Final = 60.0
DEFAULT_MAX_CLIENTS_PER_TENANT: Final = 1_000
"""Twice the most agents a tenant registers."""

_Clients = OrderedDict[str, deque[float]]


class ClientWindow:
    def __init__(
        self,
        per_minute: int,
        *,
        max_clients: int = DEFAULT_MAX_CLIENTS_PER_TENANT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``max_clients``: how many of **one tenant's** clients are counted at once."""
        if per_minute < 1 or max_clients < 1:
            raise ValueError("the limits must be at least 1")
        self._per_minute = per_minute
        self._max_clients = max_clients
        self._clock = clock
        self._tenants: OrderedDict[str, _Clients] = OrderedDict()
        """The tenants, and each one's clients, in the order they were last counted."""

    def take(self, tenant_id: str, client: str) -> bool:
        """Count one for the tenant's ``client``. False, and nothing counted, if it has had as
        many as it may in the last minute, or if as many of the tenant's clients are being
        counted as can be: **a count still running is never forgotten** to make room."""
        now = self._clock()
        clients = self._tenants.get(tenant_id)
        if clients is None:
            self._forget_idle_tenants(now)
            clients = self._tenants[tenant_id] = OrderedDict()
        times = clients.get(client)
        if times is None:
            while clients and self._idle(next(iter(clients.values())), now):
                clients.popitem(last=False)
            if len(clients) >= self._max_clients:
                return False
            times = clients[client] = deque()
        while times and now - times[0] >= WINDOW_S:
            times.popleft()
        if len(times) >= self._per_minute:
            return False
        times.append(now)
        clients.move_to_end(client)
        self._tenants.move_to_end(tenant_id)
        return True

    @staticmethod
    def _idle(times: deque[float], now: float) -> bool:
        return not times or now - times[-1] >= WINDOW_S

    def _forget_idle_tenants(self, now: float) -> None:
        while self._tenants:
            clients = next(iter(self._tenants.values()))
            if clients and not self._idle(next(reversed(clients.values())), now):
                return
            self._tenants.popitem(last=False)


__all__ = ["DEFAULT_MAX_CLIENTS_PER_TENANT", "ClientWindow"]
