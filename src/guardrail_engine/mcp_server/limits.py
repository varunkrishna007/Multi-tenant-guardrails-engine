"""The MCP server's own call limits (M8-01). With no protocol sessions, they are per server
process, which over stdio is one client. They protect against a model that calls in a loop; the
tenant's real limits stay in the engine."""

from __future__ import annotations

import sys
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from guardrail_engine.mcp_server.tools import Refused

DEFAULT_MAX_IN_FLIGHT = 8
DEFAULT_MAX_PER_MINUTE = 120
WINDOW_S = 60.0


class CallLimiter:
    def __init__(
        self,
        max_in_flight: int = DEFAULT_MAX_IN_FLIGHT,
        max_per_minute: int = DEFAULT_MAX_PER_MINUTE,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_in_flight < 1 or max_per_minute < 1:
            raise ValueError("both limits must be at least 1")
        self.max_in_flight = max_in_flight
        self._max_per_minute = max_per_minute
        self._clock = clock
        self._in_flight = 0
        self._started: deque[float] = deque()

    @property
    def idle(self) -> bool:
        """Nothing in flight and nothing counted: forgetting it would change nothing."""
        self._expire(self._clock())
        return not self._in_flight and not self._started

    def _expire(self, now: float) -> None:
        while self._started and now - self._started[0] >= WINDOW_S:
            self._started.popleft()

    @contextmanager
    def slot(self) -> Iterator[None]:
        """Holds one check's place while it is in flight. Raises :class:`Refused` over a limit;
        a refused call counts for nothing."""
        now = self._clock()
        self._expire(now)
        if self._in_flight >= self.max_in_flight:
            raise Refused("this server already has as many checks in flight as it allows")
        if len(self._started) >= self._max_per_minute:
            raise Refused("this server has made as many checks as it allows in a minute")
        self._started.append(now)
        self._in_flight += 1
        try:
            yield
        finally:
            self._in_flight -= 1


DEFAULT_MAX_IN_FLIGHT_TOTAL = 64
DEFAULT_MAX_AGENTS_PER_TENANT = 1_000
"""Twice the most agents a tenant registers."""


class _Slots:
    def __init__(self, *limiters: CallLimiter) -> None:
        self._limiters = limiters

    @contextmanager
    def slot(self) -> Iterator[None]:
        whole, one = self._limiters
        with whole.slot(), one.slot():
            yield


class PerAgentLimiters:
    """**One copy's protection of itself** (M8-04), and nobody's allowance: a cap on the checks
    it has in flight, and each agent's checks in flight and a minute **on this copy**, so that
    one looping agent doesn't take the copy from the others. With *n* copies an agent can get
    *n* times as many. A tenant's exact share is the gateway's.

    Agents are counted **for each tenant apart**, so many of one tenant's never take another's
    room."""

    def __init__(
        self,
        max_in_flight: int = DEFAULT_MAX_IN_FLIGHT,
        max_per_minute: int = DEFAULT_MAX_PER_MINUTE,
        max_in_flight_total: int = DEFAULT_MAX_IN_FLIGHT_TOTAL,
        *,
        max_agents: int = DEFAULT_MAX_AGENTS_PER_TENANT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``max_agents``: how many of **one tenant's** agents are counted at once."""
        if max_agents < 1:
            raise ValueError("max_agents must be at least 1")
        self._per_agent = (max_in_flight, max_per_minute)
        self._clock = clock
        self._max_agents = max_agents
        self._tenants: OrderedDict[str, OrderedDict[str, CallLimiter]] = OrderedDict()
        """The tenants, and each one's agents, in the order they were last asked for."""
        CallLimiter(*self._per_agent)  # refuse limits under 1 now
        # The whole copy has no limit a minute: only how much it does at once.
        self._whole = CallLimiter(max_in_flight_total, sys.maxsize, clock)

    def for_agent(self, tenant_id: str, agent_id: str) -> _Slots:
        """The limiter of one request from this agent: its ``slot()`` takes a place in the
        copy and in the agent's own limits. **Take it before anything is awaited:** until then
        nothing counts it as in use, so it could be forgotten. Raises :class:`Refused` if the
        copy already counts as many of the tenant's agents as it holds for one and none is idle:
        a running count is never forgotten."""
        agents = self._tenants.get(tenant_id)
        if agents is None:
            self._forget_idle_tenants()
            agents = self._tenants[tenant_id] = OrderedDict()
        one = agents.get(agent_id)
        if one is None:
            if len(agents) >= self._max_agents:
                idle = next((k for k, v in agents.items() if v.idle), None)
                if idle is None:
                    raise Refused("this server is counting as many agents as it can")
                del agents[idle]
            one = agents[agent_id] = CallLimiter(*self._per_agent, self._clock)
        agents.move_to_end(agent_id)
        self._tenants.move_to_end(tenant_id)
        return _Slots(self._whole, one)

    def _forget_idle_tenants(self) -> None:
        """From the one asked for longest ago, up to one with an agent still counted."""
        while self._tenants:
            if not all(v.idle for v in next(iter(self._tenants.values())).values()):
                return
            self._tenants.popitem(last=False)


__all__ = [
    "DEFAULT_MAX_IN_FLIGHT",
    "DEFAULT_MAX_IN_FLIGHT_TOTAL",
    "DEFAULT_MAX_PER_MINUTE",
    "CallLimiter",
    "PerAgentLimiters",
]
