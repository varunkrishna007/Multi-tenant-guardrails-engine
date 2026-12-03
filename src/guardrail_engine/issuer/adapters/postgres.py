"""The agent registry as the context issuer reads it, on Postgres (migrations 059 to 061), and
the runs it starts (064), under forced row-level security. **The registry has no writes here:**
they are the registrar's (:mod:`guardrail_engine.registrar.adapters.postgres`). The driver is
the policy store's."""

from __future__ import annotations

from typing import Any

from guardrail_engine.agent_ids import HOST_ONLY
from guardrail_engine.issuer.model import (
    AgentNotAdmittedError,
    AgentRegistration,
    AgentRun,
    TooManyRunsError,
)
from guardrail_engine.store.adapters.postgres import tenant_connection
from guardrail_engine.store.port import ScopeMismatchError
from guardrail_engine.tenant_scope import TenantScope

_COLUMNS = "tenant_id, agent_id, client_id, caller, enabled"


def _registration(row: Any) -> AgentRegistration | None:
    return None if row is None else AgentRegistration(**dict(row))


class PostgresAgentRegistry:
    def __init__(self, pool: Any, operator_pool: Any = None) -> None:
        self._pool = pool
        self._operator_pool = operator_pool

    def scoped(self, scope: TenantScope) -> _Scoped:
        if not isinstance(scope, TenantScope):
            raise TypeError("scoped() takes a TenantScope")
        return _Scoped(self._pool, scope, self._operator_pool)


class _Scoped:
    def __init__(self, pool: Any, scope: TenantScope, operator_pool: Any) -> None:
        self._pool = pool
        self._scope = scope
        self._operator_pool = operator_pool

    def _conn(self) -> Any:
        return tenant_connection(self._pool, self._scope, self._operator_pool)

    async def by_client(self, client_id: str) -> AgentRegistration | None:
        async with self._conn() as conn:
            row = await conn.fetchrow(
                f"SELECT {_COLUMNS} FROM agent_registrations "
                "WHERE tenant_id = $1 AND client_id = $2",
                self._scope.tenant_id,
                client_id,
            )
        return _registration(row)

    async def get(self, agent_id: str) -> AgentRegistration | None:
        async with self._conn() as conn:
            row = await conn.fetchrow(
                f"SELECT {_COLUMNS} FROM agent_registrations "
                "WHERE tenant_id = $1 AND agent_id = $2",
                self._scope.tenant_id,
                agent_id,
            )
        return _registration(row)


_EXPIRED_PER_START = 500
"""Expired runs of the tenant removed with each new one, so that the table stays small."""


class PostgresRunStore:
    """Runs on Postgres (migration 064), under forced row-level security, over **the context
    issuer's own pool**."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def scoped(self, scope: TenantScope) -> _ScopedRuns:
        if not isinstance(scope, TenantScope):
            raise TypeError("scoped() takes a TenantScope")
        return _ScopedRuns(self._pool, scope)


class _ScopedRuns:
    def __init__(self, pool: Any, scope: TenantScope) -> None:
        self._pool = pool
        self._scope = scope

    async def add(
        self,
        handle_hash: str,
        run: AgentRun,
        *,
        now: int,
        max_per_agent: int,
        max_per_tenant: int,
    ) -> None:
        tenant = self._scope.tenant_id
        if run.tenant_id != tenant:
            raise ScopeMismatchError()
        async with tenant_connection(self._pool, self._scope) as conn:  # one transaction
            # one start of this tenant at a time, on every copy: the counts hold until commit
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('agent_runs:' || $1, 0))", tenant
            )
            await conn.execute(
                "DELETE FROM agent_runs WHERE tenant_id = $1 AND handle_hash IN ("
                "SELECT handle_hash FROM agent_runs WHERE tenant_id = $1 AND expires_at <= $2 "
                "LIMIT $3)",
                tenant, now, _EXPIRED_PER_START,
            )  # fmt: skip
            # read under the lock that ending an agent's runs takes (migration 067): either
            # the cut-off waits for this run and deletes it, or it is seen here
            agent = await conn.fetchrow(
                "SELECT enabled, caller FROM agent_registrations "
                "WHERE tenant_id = $1 AND agent_id = $2",
                tenant, run.agent_id,
            )  # fmt: skip
            if agent is None or not agent["enabled"] or agent["caller"] != HOST_ONLY:
                raise AgentNotAdmittedError()
            live = await conn.fetchrow(
                "SELECT count(*) AS tenant, count(*) FILTER (WHERE agent_id = $3) AS agent "
                "FROM agent_runs WHERE tenant_id = $1 AND expires_at > $2",
                tenant, now, run.agent_id,
            )  # fmt: skip
            if live["tenant"] >= max_per_tenant or live["agent"] >= max_per_agent:
                raise TooManyRunsError()
            await conn.execute(
                "INSERT INTO agent_runs (tenant_id, handle_hash, agent_id, run_id, started_at, "
                "expires_at, end_user, end_user_key) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
                tenant, handle_hash, run.agent_id, run.run_id, run.started_at, run.expires_at,
                run.end_user, run.end_user_key,
            )  # fmt: skip

    async def by_hash(self, handle_hash: str) -> AgentRun | None:
        async with tenant_connection(self._pool, self._scope) as conn:
            row = await conn.fetchrow(
                "SELECT tenant_id, agent_id, run_id, started_at, expires_at, end_user, "
                "end_user_key FROM agent_runs "
                "WHERE tenant_id = $1 AND handle_hash = $2",
                self._scope.tenant_id,
                handle_hash,
            )
        return None if row is None else AgentRun(**dict(row))


class PostgresKeyEpoch:
    """The end-user key's row on Postgres (migration 074): one row for the platform, read and
    written by the context issuer's role and nothing else's, in one transaction."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def current(self) -> tuple[str, int] | None:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("SELECT key_check, since FROM end_user_key_epoch")
        return None if row is None else (row["key_check"], int(row["since"]))

    async def epoch(self, key_check: str, now: int) -> tuple[int, str]:
        async with self._pool.acquire() as conn, conn.transaction():
            made = await conn.execute(
                "INSERT INTO end_user_key_epoch (key_check, since) VALUES ($1, 0) "
                "ON CONFLICT (only_row) DO NOTHING",
                key_check,
            )
            row = await conn.fetchrow(
                "SELECT key_check, since FROM end_user_key_epoch WHERE only_row FOR UPDATE"
            )
            if row["key_check"] == key_check:
                return int(row["since"]), "created" if made.endswith(" 1") else "same"
            await conn.execute(
                "UPDATE end_user_key_epoch SET key_check = $1, since = $2 WHERE only_row",
                key_check,
                now,
            )
            return now, "changed"
