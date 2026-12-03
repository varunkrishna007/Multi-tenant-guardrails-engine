"""The registrar's store in memory, **for tests only**: it writes into the same
:class:`~guardrail_engine.issuer.memory.InMemoryAgentRegistry` the issuer reads."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

from guardrail_engine.issuer.memory import InMemoryAgentRegistry
from guardrail_engine.issuer.model import AgentExistsError
from guardrail_engine.policy.loosening import loosened_agents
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
from guardrail_engine.store.port import ScopeMismatchError
from guardrail_engine.tenant_scope import TenantScope


class InMemoryRegistrarStore:
    offboard_tables = ("tenant_agent_names", "tenant_agent_changes")

    def __init__(self, registry: InMemoryAgentRegistry | None = None) -> None:
        self.registry = registry or InMemoryAgentRegistry()
        self._keys: dict[tuple[str, str], tuple[ListedKey, ...]] = {}
        self._state: dict[tuple[str, str], tuple[bool, int, int]] = {}
        """``(enabling, version, applied_version)``."""
        self._names: dict[tuple[str, str], str] = {}
        self._changes: dict[tuple[str, str], AgentChange] = {}
        self._events: list[AgentEvent] = []
        self.fail_writes = False
        self.versions: Any | None = None
        """The tenant's stored versions (an in-memory lifecycle store, M8-06), which a write
        that asks about loosenings reads."""

    def scoped_for_registrar(self, scope: TenantScope) -> _Scoped:
        if not isinstance(scope, TenantScope):
            raise TypeError("scoped_for_registrar() takes a TenantScope")
        return _Scoped(self, scope)

    def shares_publish_lock(self, lifecycle: object) -> bool:
        """Memory with memory: the lifecycle store this one reads, kept in this process, where
        nothing runs between the read and the write. A store in a database has a lock this one
        can't take."""
        return (
            lifecycle is not None
            and lifecycle is self.versions
            and getattr(lifecycle, "in_memory", False) is True
        )

    def offboard_tenant(
        self, tenant_id: str, table: str, limit: int, *, count_only: bool = False
    ) -> dict[str, int]:
        held: dict = self._names if table == "tenant_agent_names" else self._changes
        mine = [key for key in held if key[0] == tenant_id]
        if count_only:
            return {table: len(mine)}
        for key in mine[:limit]:
            del held[key]
        return {table: len(mine[:limit])}


class _Scoped:
    def __init__(self, store: InMemoryRegistrarStore, scope: TenantScope) -> None:
        self._s = store
        self._scope = scope
        self._tenant = scope.tenant_id

    async def _loosened(self, agent_id: str) -> bool:
        """Whether any stored version gives the agent a loosening. In memory nothing here
        yields to the event loop, so this and the write after it are one step."""
        if self._s.versions is None:
            return False
        stored = self._s.versions.scoped(self._scope)
        for entry in await stored.versions(self._tenant):
            document = await stored.document(self._tenant, entry.version)
            if document is None:  # a version that can't be read might have
                return True
            if agent_id in loosened_agents(document):
                return True
        return False

    def _record(self, agent_id: str) -> AgentRecord | None:
        key = (self._tenant, agent_id)
        registration = self._s.registry._agents.get(key)
        if registration is None:
            return None
        enabling, version, applied = self._s._state.get(key, (False, 1, 0))
        return AgentRecord(
            registration,
            self._s._keys.get(key, ()),
            enabling,
            version,
            applied,
            self._s._names.get(key),
        )

    async def record(self, agent_id: str) -> AgentRecord | None:
        return self._record(agent_id)

    async def records(self) -> Sequence[AgentRecord]:
        ids = sorted(a for tenant, a in self._s.registry._agents if tenant == self._tenant)
        return [self._record(a) for a in ids]  # type: ignore[misc]

    def _check(self, events: Sequence[AgentEvent]) -> None:
        if self._s.fail_writes:
            raise ConnectionError("the registry is down")
        if any(e.tenant_id != self._tenant or not e.actor for e in events):
            raise ScopeMismatchError()

    def _write(self, record: AgentRecord, events: Sequence[AgentEvent]) -> None:
        key = (self._tenant, record.agent_id)
        before = self._record(record.agent_id)
        cut_off = (
            before is not None
            and (before.registration.enabled or before.enabling)
            and not (record.registration.enabled or record.enabling)
        )
        self._s.registry._agents[key] = record.registration
        self._s._keys[key] = record.keys
        self._s._state[key] = (record.enabling, record.version, record.applied_version)
        self._s._events.extend(events)
        if cut_off:
            self._s.registry.cut_off(self._tenant, record.agent_id)

    async def count_agents(self) -> int:
        return sum(tenant == self._tenant for tenant, _ in self._s.registry._agents)

    async def create(
        self, record: AgentRecord, events: Sequence[AgentEvent], *, max_agents: int
    ) -> None:
        # No await between the count and the write: they are one step.
        if await self.count_agents() >= max_agents:
            raise LimitReachedError()
        self._check(events)
        if record.registration.tenant_id != self._tenant:
            raise ScopeMismatchError()
        if record.registration.enabled:
            raise ValueError("a new agent isn't enabled until the authorization server has it")
        if (self._tenant, record.agent_id) in self._s.registry._agents or any(
            a.client_id == record.registration.client_id for a in self._s.registry._agents.values()
        ):
            raise AgentExistsError()
        self._write(record, events)
        if record.name is not None:
            self._s._names[(self._tenant, record.agent_id)] = record.name

    async def replace(
        self,
        record: AgentRecord,
        *,
        expected_version: int,
        events: Sequence[AgentEvent],
        second_person: SecondPerson | None = None,
    ) -> None:
        self._check(events)
        if second_person is not None:
            loosened = second_person.whoever or await self._loosened(record.agent_id)
            if loosened and await second_person.two_people():
                raise SecondPersonNeededError()
        current = self._record(record.agent_id)
        if current is None or current.version != expected_version:
            raise StaleAgentError()
        old, new = current.registration, record.registration
        if (old.tenant_id, old.agent_id, old.client_id) != (
            new.tenant_id,
            new.agent_id,
            new.client_id,
        ):
            raise ValueError("an agent's ids never change")
        if new.enabled and not old.enabled:
            raise ValueError("only a confirmation enables an agent")
        let_in = old.enabled or current.enabling
        if (new.enabled, new.enabled or record.enabling) != (old.enabled, let_in) and (
            record.version <= current.version
        ):
            raise ValueError("letting in or cutting off raises the version")
        self._write(record, events)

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
        current = self._record(agent_id)
        if current is None or current.version != version:
            raise StaleAgentError()
        confirmed = current.confirmed()
        events = []
        if confirmed.registration.enabled and not current.registration.enabled:
            events.append(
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
            )
        self._check(events)
        self._write(confirmed, events)
        return confirmed

    async def change(self, change_id: str) -> AgentChange | None:
        return self._s._changes.get((self._tenant, change_id))

    async def changes(
        self,
        *,
        now: datetime,
        status: str | None = None,
        after: tuple[datetime, str] | None = None,
        limit: int,
    ) -> Sequence[AgentChange]:
        mine = (
            shown_at(c, now)
            for (tenant, _), c in self._s._changes.items()
            if tenant == self._tenant
        )
        found = sorted(
            (
                c
                for c in mine
                if status in (None, c.status) and (after is None or (c.requested_at, c.id) < after)
            ),
            key=lambda c: (c.requested_at, c.id),
            reverse=True,
        )
        return found[:limit]

    async def add_change(self, change: AgentChange, event: AgentEvent, *, max_open: int) -> None:
        self._check([event])
        if change.tenant_id != self._tenant or change.status != STATUS_PENDING:
            raise ScopeMismatchError()
        waiting = sum(
            tenant == self._tenant and shown_at(c, change.requested_at).status == STATUS_PENDING
            for (tenant, _), c in self._s._changes.items()
        )
        if waiting >= max_open:
            raise LimitReachedError()
        self._s._changes[(self._tenant, change.id)] = change
        self._s._events.append(event)

    def _pending(self, change_id: str) -> AgentChange | None:
        current = self._s._changes.get((self._tenant, change_id))
        return current if current is not None and current.status == STATUS_PENDING else None

    async def close_change(self, change_id: str, *, status: str, event: AgentEvent) -> bool:
        if status not in (STATUS_CANCELLED, STATUS_EXPIRED):
            raise ValueError("a change is closed as cancelled or expired")
        self._check([event])
        current = self._pending(change_id)
        if current is None:
            return False
        self._s._changes[(self._tenant, change_id)] = replace(current, status=status)
        self._s._events.append(event)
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
        current = self._pending(change_id)
        if current is None:
            raise ChangeNotPendingError()
        if approved_by == current.requested_by:
            raise ValueError("nobody approves their own request")
        # No await from here: the two writes are one step.
        if expected_version == 0:
            await self.create(record, events, max_agents=max_agents)
        else:
            await self.replace(record, expected_version=expected_version, events=events)
        self._s._changes[(self._tenant, change_id)] = replace(
            current, status=STATUS_APPROVED, approved_by=approved_by
        )

    async def agent_events(self) -> Sequence[AgentEvent]:
        return [e for e in self._s._events if e.tenant_id == self._tenant]


__all__ = ["InMemoryRegistrarStore"]
