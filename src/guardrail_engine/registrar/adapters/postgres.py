"""The registrar's store on Postgres (migrations 059 to 063), under forced row-level security.
Each write and its class A events are one transaction. The driver is the policy store's.

**An agent is read in one statement**, so its version and its keys are of one moment: the
authorization server is told "version *n* is this", and that must be true.

**The registry is in the policy store's database** (M8-06). Each write of an agent takes the
tenant's lifecycle lock, which a publish holds, and takes it before any other. The engine takes
this store only on the lifecycle store's own pool (:meth:`PostgresRegistrarStore.
shares_publish_lock`): in another database the lock would be another lock and the versions
another table's."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from guardrail_engine.issuer.model import AgentExistsError, AgentRegistration
from guardrail_engine.registrar.keys import key_from_json
from guardrail_engine.registrar.model import (
    EVENT_ENABLED,
    STATUS_APPROVED,
    STATUS_CANCELLED,
    STATUS_EXPIRED,
    STATUS_PENDING,
    AgentChange,
    AgentEvent,
    AgentRecord,
    ChangeNotPendingError,
    LimitReachedError,
    ListedKey,
    SecondPerson,
    SecondPersonNeededError,
    StaleAgentError,
    shown_at,
)
from guardrail_engine.store.adapters.approval_sql import LIFECYCLE_LOCK_SQL
from guardrail_engine.store.adapters.postgres import tenant_connection
from guardrail_engine.store.port import ScopeMismatchError
from guardrail_engine.tenant_scope import TenantScope

_RECORD = (
    "SELECT r.tenant_id, r.agent_id, r.client_id, r.caller, r.enabled, r.enabling, r.version, "
    "r.applied_version, "
    "(SELECT n.name FROM tenant_agent_names n "
    "  WHERE n.tenant_id = r.tenant_id AND n.agent_id = r.agent_id) AS name, "
    "(SELECT json_agg(json_build_object('jwk', k.jwk, 'removing', k.removing) "
    "                 ORDER BY k.thumbprint) FROM agent_keys k "
    "  WHERE k.tenant_id = r.tenant_id AND k.agent_id = r.agent_id) AS keys "
    "FROM agent_registrations r WHERE r.tenant_id = $1"
)
# Every stored version, active or not. The text test leaves unparsed the versions that can't
# have one.
_LOOSENED = (
    "SELECT EXISTS (SELECT 1 FROM ("
    "  SELECT document::jsonb -> 'agent_profiles' AS p FROM policy_bundle_versions"
    "  WHERE tenant_id = $1 AND position('\"loosens\"' in document) > 0 OFFSET 0"
    ") found WHERE jsonb_typeof("
    "  found.p -> 'profiles' -> (found.p -> 'agents' ->> $2::text) -> 'loosens') = 'object')"
)
_CHANGE_COLUMNS = (
    "tenant_id, change_id, kind, agent_id, caller, thumbprints, base_version, requested_by, "
    "requested_at, expires_at, status, approved_by, name, new_key"
)
_EVENT_COLUMNS = (
    "at, tenant_id, agent_id, client_id, action, actor, caller, enabled, thumbprints, "
    "change_id, cross_tenant, platform_operator"
)


def _record(row: Any) -> AgentRecord:
    keys = tuple(
        ListedKey(key_from_json(k["jwk"]), k["removing"]) for k in json.loads(row["keys"] or "[]")
    )
    return AgentRecord(
        AgentRegistration(
            row["tenant_id"], row["agent_id"], row["client_id"], row["caller"], row["enabled"]
        ),
        keys,
        row["enabling"],
        row["version"],
        row["applied_version"],
        row["name"],
    )


def _change(row: Any) -> AgentChange:
    return AgentChange(
        id=row["change_id"],
        tenant_id=row["tenant_id"],
        kind=row["kind"],
        agent_id=row["agent_id"],
        caller=row["caller"],
        thumbprints=tuple(row["thumbprints"]),
        base_version=row["base_version"],
        requested_by=row["requested_by"],
        requested_at=row["requested_at"],
        expires_at=row["expires_at"],
        status=row["status"],
        approved_by=row["approved_by"],
        name=row["name"],
        new_key=None if row["new_key"] is None else key_from_json(row["new_key"]),
    )


async def _audit(conn: Any, events: Sequence[AgentEvent]) -> None:
    for e in events:
        await conn.execute(
            f"INSERT INTO agent_registry_audit ({_EVENT_COLUMNS}) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)",
            e.at, e.tenant_id, e.agent_id, e.client_id, e.action, e.actor, e.caller, e.enabled,
            list(e.thumbprints), e.change_id, e.cross_tenant, e.platform_operator,
        )  # fmt: skip


async def _write_keys(conn: Any, tenant: str, record: AgentRecord) -> None:
    await conn.execute(
        "DELETE FROM agent_keys WHERE tenant_id = $1 AND agent_id = $2", tenant, record.agent_id
    )
    for listed in record.keys:
        await conn.execute(
            "INSERT INTO agent_keys (tenant_id, agent_id, thumbprint, jwk, removing) "
            "VALUES ($1, $2, $3, $4, $5)",
            tenant, record.agent_id, listed.key.thumbprint, listed.key.to_json(), listed.removing,
        )  # fmt: skip


class PostgresRegistrarStore:
    def __init__(self, pool: Any, operator_pool: Any = None) -> None:
        self._pool = pool
        self._operator_pool = operator_pool

    def scoped_for_registrar(self, scope: TenantScope) -> _Scoped:
        if not isinstance(scope, TenantScope):
            raise TypeError("scoped_for_registrar() takes a TenantScope")
        return _Scoped(self._pool, scope, self._operator_pool)

    def shares_publish_lock(self, lifecycle: object) -> bool:
        """Only a Postgres lifecycle store on **this very pool** (and, where this store has an
        operator pool, on that one): the one way to know the two are one database and one
        schema."""
        on = getattr(lifecycle, "on_pools", None)
        return on is not None and bool(on(self._pool, self._operator_pool))


class _Scoped:
    def __init__(self, pool: Any, scope: TenantScope, operator_pool: Any) -> None:
        self._pool = pool
        self._scope = scope
        self._operator_pool = operator_pool
        self._tenant = scope.tenant_id

    def _conn(self) -> Any:
        return tenant_connection(self._pool, self._scope, self._operator_pool)

    def _check(self, events: Sequence[AgentEvent]) -> None:
        if any(e.tenant_id != self._tenant for e in events):
            raise ScopeMismatchError()

    async def record(self, agent_id: str) -> AgentRecord | None:
        async with self._conn() as conn:
            row = await conn.fetchrow(f"{_RECORD} AND r.agent_id = $2", self._tenant, agent_id)
        return None if row is None else _record(row)

    async def records(self) -> Sequence[AgentRecord]:
        async with self._conn() as conn:
            rows = await conn.fetch(f"{_RECORD} ORDER BY r.agent_id", self._tenant)
        return [_record(row) for row in rows]

    async def _lock_tenant(self, conn: Any) -> None:
        """The tenant's lifecycle lock, held until commit (M8-06)."""
        await conn.execute(LIFECYCLE_LOCK_SQL, "lifecycle:" + self._tenant)

    async def _take_turn(self, conn: Any) -> None:
        """One registrar write that counts, of this tenant, at a time, on every copy: held until
        commit, so the next one's count sees this one's rows."""
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended('agent_registrar:' || $1, 0))",
            self._tenant,
        )

    async def count_agents(self) -> int:
        async with self._conn() as conn:
            return await self._count_agents(conn)

    async def _count_agents(self, conn: Any) -> int:
        return await conn.fetchval(
            "SELECT count(*) FROM agent_registrations WHERE tenant_id = $1", self._tenant
        )

    async def _check_room(self, conn: Any, max_agents: int) -> None:
        if await self._count_agents(conn) >= max_agents:
            raise LimitReachedError()

    async def create(
        self, record: AgentRecord, events: Sequence[AgentEvent], *, max_agents: int
    ) -> None:
        self._check(events)
        async with self._conn() as conn:
            await self._lock_tenant(conn)
            await self._take_turn(conn)
            await self._check_room(conn, max_agents)
            await self._insert(conn, record)
            await _audit(conn, events)

    async def _insert(self, conn: Any, record: AgentRecord) -> None:
        r = record.registration
        if r.tenant_id != self._tenant:
            raise ScopeMismatchError()
        if r.enabled:
            raise ValueError("a new agent isn't enabled until the authorization server has it")
        row = await conn.fetchrow(
            "INSERT INTO agent_registrations (tenant_id, agent_id, client_id, caller, "
            "enabled, enabling, version, applied_version) "
            "VALUES ($1, $2, $3, $4, false, $5, $6, $7) "
            "ON CONFLICT DO NOTHING RETURNING agent_id",
            r.tenant_id, r.agent_id, r.client_id, r.caller,
            record.enabling, record.version, record.applied_version,
        )  # fmt: skip
        if row is None:
            raise AgentExistsError()
        await _write_keys(conn, self._tenant, record)
        if record.name is not None:
            await conn.execute(
                "INSERT INTO tenant_agent_names (tenant_id, agent_id, name) VALUES ($1, $2, $3)",
                self._tenant,
                r.agent_id,
                record.name,
            )

    async def _update(self, conn: Any, record: AgentRecord, expected_version: int) -> None:
        r = record.registration
        row = await conn.fetchrow(
            "UPDATE agent_registrations SET caller = $3, enabled = $4, enabling = $5, "
            "version = $6, applied_version = $7 "
            "WHERE tenant_id = $1 AND agent_id = $2 AND version = $8 AND client_id = $9 "
            "RETURNING agent_id",
            self._tenant, r.agent_id, r.caller, r.enabled, record.enabling, record.version,
            record.applied_version, expected_version, r.client_id,
        )  # fmt: skip
        if row is None:
            raise StaleAgentError()
        await _write_keys(conn, self._tenant, record)

    async def replace(
        self,
        record: AgentRecord,
        *,
        expected_version: int,
        events: Sequence[AgentEvent],
        second_person: SecondPerson | None = None,
    ) -> None:
        self._check(events)
        async with self._conn() as conn:
            await self._lock_tenant(conn)
            if second_person is not None:
                # READ COMMITTED: this statement sees every version committed before the lock
                loosened = second_person.whoever or await conn.fetchval(
                    _LOOSENED, self._tenant, record.agent_id
                )
                if loosened and await second_person.two_people():
                    raise SecondPersonNeededError()
            await self._update(conn, record, expected_version)
            await _audit(conn, events)

    async def confirm(
        self,
        agent_id: str,
        *,
        version: int,
        actor: str,
        at: datetime,
        cross_tenant: bool,
        platform_operator: bool,
    ) -> AgentRecord:
        async with self._conn() as conn:
            await self._lock_tenant(conn)
            # The row's lock first, so no change comes between reading and writing.
            locked = await conn.fetchrow(
                "SELECT version FROM agent_registrations "
                "WHERE tenant_id = $1 AND agent_id = $2 FOR UPDATE",
                self._tenant,
                agent_id,
            )
            if locked is None or locked["version"] != version:
                raise StaleAgentError()
            row = await conn.fetchrow(f"{_RECORD} AND r.agent_id = $2", self._tenant, agent_id)
            current = _record(row)
            confirmed = current.confirmed()
            await self._update(conn, confirmed, version)
            if confirmed.registration.enabled and not current.registration.enabled:
                await _audit(
                    conn,
                    [
                        AgentEvent(
                            at,
                            self._tenant,
                            agent_id,
                            current.registration.client_id,
                            EVENT_ENABLED,
                            actor,
                            current.caller,
                            True,
                            confirmed.thumbprints(),
                            None,
                            cross_tenant,
                            platform_operator,
                        )
                    ],
                )
        return confirmed

    async def change(self, change_id: str) -> AgentChange | None:
        async with self._conn() as conn:
            row = await conn.fetchrow(
                f"SELECT {_CHANGE_COLUMNS} FROM tenant_agent_changes "
                "WHERE tenant_id = $1 AND change_id = $2",
                self._tenant,
                change_id,
            )
        return None if row is None else _change(row)

    async def changes(
        self,
        *,
        now: datetime,
        status: str | None = None,
        after: tuple[datetime, str] | None = None,
        limit: int,
    ) -> Sequence[AgentChange]:
        shown = "CASE WHEN status = 'pending' AND expires_at <= $2 THEN 'expired' ELSE status END"
        async with self._conn() as conn:
            rows = await conn.fetch(
                f"SELECT {_CHANGE_COLUMNS} FROM tenant_agent_changes WHERE tenant_id = $1 "
                f"AND ($3::text IS NULL OR {shown} = $3) "
                "AND ($4::timestamptz IS NULL OR (requested_at, change_id) < ($4, $5::text)) "
                "ORDER BY requested_at DESC, change_id DESC LIMIT $6",
                self._tenant,
                now,
                status,
                None if after is None else after[0],
                None if after is None else after[1],
                limit,
            )
        return [shown_at(_change(row), now) for row in rows]

    async def add_change(self, change: AgentChange, event: AgentEvent, *, max_open: int) -> None:
        self._check([event])
        if change.tenant_id != self._tenant or change.status != STATUS_PENDING:
            raise ScopeMismatchError()
        c = change
        async with self._conn() as conn:
            await self._take_turn(conn)
            waiting = await conn.fetchval(
                "SELECT count(*) FROM tenant_agent_changes "
                "WHERE tenant_id = $1 AND status = 'pending' AND expires_at > $2",
                self._tenant,
                c.requested_at,
            )
            if waiting >= max_open:
                raise LimitReachedError()
            await conn.execute(
                f"INSERT INTO tenant_agent_changes ({_CHANGE_COLUMNS}) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)",
                c.tenant_id, c.id, c.kind, c.agent_id, c.caller, list(c.thumbprints),
                c.base_version, c.requested_by, c.requested_at, c.expires_at, c.status,
                c.approved_by, c.name, None if c.new_key is None else c.new_key.to_json(),
            )  # fmt: skip
            await _audit(conn, [event])

    async def _close(self, conn: Any, change_id: str, status: str, approved_by: str | None) -> bool:
        row = await conn.fetchrow(
            "UPDATE tenant_agent_changes SET status = $3, approved_by = $4 "
            "WHERE tenant_id = $1 AND change_id = $2 AND status = 'pending' "
            "RETURNING change_id",
            self._tenant,
            change_id,
            status,
            approved_by,
        )
        return row is not None

    async def close_change(self, change_id: str, *, status: str, event: AgentEvent) -> bool:
        if status not in (STATUS_CANCELLED, STATUS_EXPIRED):
            raise ValueError("a change is closed as cancelled or expired")
        self._check([event])
        async with self._conn() as conn:
            if not await self._close(conn, change_id, status, None):
                return False
            await _audit(conn, [event])
        return True

    async def approve_change(
        self,
        change_id: str,
        *,
        approved_by: str,
        record: AgentRecord,
        expected_version: int,
        events: Sequence[AgentEvent],
        max_agents: int,
    ) -> None:
        self._check(events)
        async with self._conn() as conn:  # one transaction: both, or neither
            await self._lock_tenant(conn)
            if expected_version == 0:  # before any row is locked, as every counting write does
                await self._take_turn(conn)
            if not await self._close(conn, change_id, STATUS_APPROVED, approved_by):
                raise ChangeNotPendingError()
            if expected_version == 0:
                await self._check_room(conn, max_agents)
                await self._insert(conn, record)
            else:
                await self._update(conn, record, expected_version)
            await _audit(conn, events)

    async def agent_events(self) -> Sequence[AgentEvent]:
        async with self._conn() as conn:
            rows = await conn.fetch(
                f"SELECT {_EVENT_COLUMNS} FROM agent_registry_audit "
                "WHERE tenant_id = $1 ORDER BY id",
                self._tenant,
            )
        return [AgentEvent(**{**dict(r), "thumbprints": tuple(r["thumbprints"])}) for r in rows]


__all__ = ["PostgresRegistrarStore"]
