"""The agent registry in memory, **for tests only** (M8-04): the hosted service keeps it in
Postgres, so that every copy of the issuer reads the same."""

from __future__ import annotations

from collections.abc import Callable

from guardrail_engine.agent_ids import HOST_ONLY
from guardrail_engine.issuer.model import (
    AgentNotAdmittedError,
    AgentRegistration,
    AgentRun,
    TooManyRunsError,
)
from guardrail_engine.store.port import ScopeMismatchError
from guardrail_engine.tenant_scope import TenantScope


class InMemoryAgentRegistry:
    """The registry as the issuer reads it. **It has no writes:** the registrar's in-memory
    store (:class:`~guardrail_engine.registrar.memory.InMemoryRegistrarStore`) puts the agents
    here."""

    def __init__(self) -> None:
        self._agents: dict[tuple[str, str], AgentRegistration] = {}
        self._on_cut_off: list[Callable[[str, str], None]] = []

    def cut_off(self, tenant_id: str, agent_id: str) -> None:
        """The agent stopped being let in: what the database does with a trigger."""
        for told in self._on_cut_off:
            told(tenant_id, agent_id)

    def scoped(self, scope: TenantScope) -> _Scoped:
        if not isinstance(scope, TenantScope):
            raise TypeError("scoped() takes a TenantScope")
        return _Scoped(self, scope)


class _Scoped:
    def __init__(self, registry: InMemoryAgentRegistry, scope: TenantScope) -> None:
        self._r = registry
        self._tenant = scope.tenant_id

    async def by_client(self, client_id: str) -> AgentRegistration | None:
        return next(
            (
                a
                for (tenant, _), a in self._r._agents.items()
                if tenant == self._tenant and a.client_id == client_id
            ),
            None,
        )

    async def get(self, agent_id: str) -> AgentRegistration | None:
        return self._r._agents.get((self._tenant, agent_id))


class InMemoryKeyEpoch:
    """The end-user key's row in memory, **for tests only** (M6-04 step 5): the hosted service
    keeps it in Postgres, so that every copy of the issuer reads the same."""

    def __init__(self) -> None:
        self.row: tuple[str, int] | None = None
        """``(key check, since)``."""

    async def current(self) -> tuple[str, int] | None:
        return self.row

    async def epoch(self, key_check: str, now: int) -> tuple[int, str]:
        if self.row is None:
            self.row = (key_check, 0)
            return 0, "created"
        if self.row[0] == key_check:
            return self.row[1], "same"
        self.row = (key_check, now)
        return now, "changed"


class InMemoryRunStore:
    """Runs in memory, **for tests only**."""

    offboard_tables = ("agent_runs",)

    def __init__(self, registry: InMemoryAgentRegistry | None = None) -> None:
        """With ``registry``, as on Postgres: a run is kept only for an agent that is let in
        and host-only there, and cutting one off ends its runs."""
        self._runs: dict[tuple[str, str], AgentRun] = {}
        """``(tenant, handle hash)``."""
        self._registry = registry
        if registry is not None:
            registry._on_cut_off.append(self.end_runs)

    def end_runs(self, tenant_id: str, agent_id: str) -> None:
        for key in [
            k for k, r in self._runs.items() if k[0] == tenant_id and r.agent_id == agent_id
        ]:
            del self._runs[key]

    def scoped(self, scope: TenantScope) -> _ScopedRuns:
        if not isinstance(scope, TenantScope):
            raise TypeError("scoped() takes a TenantScope")
        return _ScopedRuns(self, scope.tenant_id)

    def offboard_tenant(
        self, tenant_id: str, table: str, limit: int, *, count_only: bool = False
    ) -> dict[str, int]:
        mine = [key for key in self._runs if key[0] == tenant_id]
        if count_only:
            return {table: len(mine)}
        for key in mine[:limit]:
            del self._runs[key]
        return {table: len(mine[:limit])}


class _ScopedRuns:
    def __init__(self, store: InMemoryRunStore, tenant_id: str) -> None:
        self._s = store
        self._tenant = tenant_id

    async def add(
        self,
        handle_hash: str,
        run: AgentRun,
        *,
        now: int,
        max_per_agent: int,
        max_per_tenant: int,
    ) -> None:
        if run.tenant_id != self._tenant:
            raise ScopeMismatchError()
        if (registry := self._s._registry) is not None:  # no await from here to the write
            agent = registry._agents.get((self._tenant, run.agent_id))
            if agent is None or not agent.enabled or agent.caller != HOST_ONLY:
                raise AgentNotAdmittedError()
        runs = self._s._runs
        for key in [k for k, r in runs.items() if k[0] == self._tenant and r.expires_at <= now]:
            del runs[key]
        live = [r for (tenant, _), r in runs.items() if tenant == self._tenant]
        if (
            len(live) >= max_per_tenant
            or sum(r.agent_id == run.agent_id for r in live) >= max_per_agent
        ):
            raise TooManyRunsError()
        if (self._tenant, handle_hash) in runs or any(r.run_id == run.run_id for r in live):
            raise ValueError("a run's handle and id are new")
        runs[(self._tenant, handle_hash)] = run

    async def by_hash(self, handle_hash: str) -> AgentRun | None:
        return self._s._runs.get((self._tenant, handle_hash))
