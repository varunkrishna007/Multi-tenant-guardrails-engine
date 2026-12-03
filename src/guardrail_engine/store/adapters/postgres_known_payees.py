"""The tenant's list of known payees on Postgres (M6-04 step 4; schema ``071_known_payees.sql``).

``scoped(scope)`` returns a view whose every operation runs in one transaction with
``app.tenant_id`` set from the scope (forced row-level security), like the approval store. A
write takes the tenant's list lock, so the count that bounds the list and the entry it adds are
one step, and appends its class A event in the same transaction. **Neither a payee nor its hash
is in an event.**
"""

from __future__ import annotations

import contextlib
from datetime import datetime
from typing import Any

from guardrail_engine.admin.approvals import SelfApprovalError
from guardrail_engine.admin.known_payees import (
    MAX_ENTRIES,
    SWEEP_AFTER,
    AlreadyListedError,
    KnownPayee,
    KnownPayeeEvent,
    KnownPayeeExpiredError,
    KnownPayeeNotFoundError,
    KnownPayeeNotPendingError,
    KnownPayeesFullError,
    KnownPayeeStore,
)
from guardrail_engine.store.adapters.postgres import tenant_connection
from guardrail_engine.store.port import ScopeMismatchError
from guardrail_engine.tenant_scope import TenantScope

COLUMNS = (
    "id, tenant_id, payee_hash, key_check, hint, label, status, added_by, added_at, expires_at, "
    "approved_by, approved_at"
)
EVENT_COLUMNS = "tenant_id, at, action, actor, entry_id, hint, detail, cross_tenant, operator"
LIST_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext($1))"
_UNIQUE_VIOLATION = "23505"


def _entry(row: Any) -> KnownPayee:
    return KnownPayee(
        id=row["id"], tenant_id=row["tenant_id"], payee_hash=row["payee_hash"],
        key_check=row["key_check"], hint=row["hint"], label=row["label"], status=row["status"],
        added_by=row["added_by"], added_at=row["added_at"], expires_at=row["expires_at"],
        approved_by=row["approved_by"], approved_at=row["approved_at"],
    )  # fmt: skip


def _event(row: Any) -> KnownPayeeEvent:
    return KnownPayeeEvent(
        at=row["at"], actor=row["actor"], tenant_id=row["tenant_id"], action=row["action"],
        entry_id=row["entry_id"], hint=row["hint"], detail=row["detail"],
        cross_tenant=row["cross_tenant"], operator=row["operator"],
    )  # fmt: skip


async def _append(conn: Any, event: KnownPayeeEvent) -> None:
    await conn.execute(
        f"INSERT INTO tenant_known_payee_audit ({EVENT_COLUMNS}) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)",
        event.tenant_id, event.at, event.action, event.actor, event.entry_id, event.hint,
        event.detail, event.cross_tenant, event.operator,
    )  # fmt: skip


class PostgresKnownPayeeStore:
    def __init__(self, pool: Any, operator_pool: Any | None = None) -> None:
        self._pool = pool
        self._operator_pool = operator_pool

    def scoped(self, scope: TenantScope) -> KnownPayeeStore:
        if not isinstance(scope, TenantScope):
            raise TypeError("scoped() takes a TenantScope")
        return _ScopedPostgresKnownPayees(self._pool, scope, self._operator_pool)


class _ScopedPostgresKnownPayees:
    def __init__(self, pool: Any, scope: TenantScope, operator_pool: Any | None) -> None:
        self._pool = pool
        self._operator_pool = operator_pool
        self._scope = scope

    def _check(self, tenant_id: str, event: KnownPayeeEvent | None = None) -> None:
        if tenant_id != self._scope.tenant_id or (
            event is not None and event.tenant_id != tenant_id
        ):
            raise ScopeMismatchError()

    def _conn(self) -> contextlib.AbstractAsyncContextManager[Any]:
        return tenant_connection(self._pool, self._scope, self._operator_pool)

    @staticmethod
    async def _lock(conn: Any, tenant_id: str) -> None:
        await conn.execute(LIST_LOCK_SQL, "known_payees:" + tenant_id)

    async def entries(self, tenant_id: str) -> list[KnownPayee]:
        self._check(tenant_id)
        async with self._conn() as conn:
            rows = await conn.fetch(
                f"SELECT {COLUMNS} FROM tenant_known_payees WHERE tenant_id = $1 "
                "ORDER BY added_at, id",
                tenant_id,
            )
        return [_entry(r) for r in rows]

    async def get(self, tenant_id: str, entry_id: str) -> KnownPayee | None:
        self._check(tenant_id)
        async with self._conn() as conn:
            row = await conn.fetchrow(
                f"SELECT {COLUMNS} FROM tenant_known_payees WHERE tenant_id = $1 AND id = $2",
                tenant_id, entry_id,
            )  # fmt: skip
        return None if row is None else _entry(row)

    async def add(
        self, tenant_id: str, entry: KnownPayee, event: KnownPayeeEvent, *, now: datetime
    ) -> None:
        self._check(tenant_id, event)
        if entry.tenant_id != tenant_id:
            raise ScopeMismatchError()
        async with self._conn() as conn:
            await self._lock(conn, tenant_id)
            # a pending entry that lapsed doesn't hold its payee: it is added again
            await conn.execute(
                "DELETE FROM tenant_known_payees WHERE tenant_id = $1 AND status = 'pending' "
                "AND expires_at <= $4 AND ((payee_hash = $2 AND key_check = $3) "
                "OR expires_at <= $4 - make_interval(secs => $5))",
                tenant_id, entry.payee_hash, entry.key_check, now, SWEEP_AFTER.total_seconds(),
            )  # fmt: skip
            held = await conn.fetchval(
                "SELECT count(*) FROM tenant_known_payees WHERE tenant_id = $1 "
                "AND (status = 'active' OR expires_at > $2)",
                tenant_id, now,
            )  # fmt: skip
            if held >= MAX_ENTRIES:
                raise KnownPayeesFullError()
            try:
                async with conn.transaction():  # a savepoint: the conflict leaves the rest alone
                    await conn.execute(
                        "INSERT INTO tenant_known_payees (tenant_id, id, payee_hash, key_check, "
                        "hint, label, status, added_by, added_at, expires_at) "
                        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)",
                        tenant_id, entry.id, entry.payee_hash, entry.key_check, entry.hint,
                        entry.label, entry.status, entry.added_by, entry.added_at,
                        entry.expires_at,
                    )  # fmt: skip
            except Exception as exc:
                if getattr(exc, "sqlstate", None) == _UNIQUE_VIOLATION:
                    raise AlreadyListedError() from None
                raise
            await _append(conn, event)

    async def approve(
        self,
        tenant_id: str,
        entry_id: str,
        *,
        approver: str,
        at: datetime,
        event: KnownPayeeEvent,
    ) -> KnownPayee:
        self._check(tenant_id, event)
        async with self._conn() as conn:
            await self._lock(conn, tenant_id)
            row = await conn.fetchrow(
                f"SELECT {COLUMNS} FROM tenant_known_payees WHERE tenant_id = $1 AND id = $2 "
                "FOR UPDATE",
                tenant_id, entry_id,
            )  # fmt: skip
            if row is None:
                raise KnownPayeeNotFoundError()
            held = _entry(row)
            if held.status != "pending":
                raise KnownPayeeNotPendingError()
            if held.expired(at):
                raise KnownPayeeExpiredError()
            if approver == held.added_by:
                raise SelfApprovalError()
            done = await conn.fetchrow(
                "UPDATE tenant_known_payees SET status = 'active', expires_at = NULL, "
                "approved_by = $3, approved_at = $4 WHERE tenant_id = $1 AND id = $2 "
                f"AND status = 'pending' RETURNING {COLUMNS}",
                tenant_id, entry_id, approver, at,
            )  # fmt: skip
            if done is None:
                raise KnownPayeeNotFoundError()
            await _append(conn, event)
        return _entry(done)

    async def remove(self, tenant_id: str, entry_id: str, event: KnownPayeeEvent) -> KnownPayee:
        self._check(tenant_id, event)
        async with self._conn() as conn:
            await self._lock(conn, tenant_id)
            row = await conn.fetchrow(
                f"DELETE FROM tenant_known_payees WHERE tenant_id = $1 AND id = $2 "
                f"RETURNING {COLUMNS}",
                tenant_id, entry_id,
            )  # fmt: skip
            if row is None:
                raise KnownPayeeNotFoundError()
            await _append(conn, event)
        return _entry(row)

    async def record(self, tenant_id: str, event: KnownPayeeEvent) -> None:
        self._check(tenant_id, event)
        async with self._conn() as conn:
            await _append(conn, event)

    async def events(self, tenant_id: str) -> list[KnownPayeeEvent]:
        self._check(tenant_id)
        async with self._conn() as conn:
            rows = await conn.fetch(
                f"SELECT {EVENT_COLUMNS} FROM tenant_known_payee_audit WHERE tenant_id = $1 "
                "ORDER BY id",
                tenant_id,
            )
        return [_event(r) for r in rows]

    async def hashes(self, scope: TenantScope, key_check: str) -> frozenset[str]:
        if scope.tenant_id != self._scope.tenant_id:
            raise ScopeMismatchError()
        async with self._conn() as conn:
            rows = await conn.fetch(
                "SELECT payee_hash FROM tenant_known_payees WHERE tenant_id = $1 "
                "AND status = 'active' AND key_check = $2",
                scope.tenant_id, key_check,
            )  # fmt: skip
        return frozenset(r["payee_hash"] for r in rows)


__all__ = ["PostgresKnownPayeeStore"]
