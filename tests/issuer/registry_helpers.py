"""For tests only: an agent put into the registry **by the registrar's own writes**, without its
second person or its authorization server. So the rules the registry keeps hold for the agents
tests make: one is made not enabled, then confirmed."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from guardrail_engine.issuer.model import AgentRegistration
from guardrail_engine.registrar.model import (
    EVENT_DISABLED,
    EVENT_ENABLE_ASKED,
    EVENT_REGISTERED,
    MAX_AGENTS_PER_TENANT,
    AgentEvent,
    AgentRecord,
)
from guardrail_engine.tenant_scope import issue_scope


def event(record: AgentRecord, action: str, actor: str) -> AgentEvent:
    r = record.registration
    return AgentEvent(
        datetime.now(UTC),
        r.tenant_id,
        r.agent_id,
        r.client_id,
        action,
        actor,
        r.caller,
        r.enabled,
    )


async def _confirm(scoped, agent_id: str, version: int, actor: str) -> None:
    await scoped.confirm(
        agent_id,
        version=version,
        actor=actor,
        at=datetime.now(UTC),
        cross_tenant=False,
        platform_operator=False,
    )


async def register_agent(store, registration: AgentRegistration, *, actor: str = "op#test"):
    """``registration`` in ``store`` (a registrar's), enabled if it says so."""
    scoped = store.scoped_for_registrar(issue_scope(registration.tenant_id))
    record = AgentRecord(
        replace(registration, enabled=False), keys=(), enabling=registration.enabled
    )
    await scoped.create(
        record, [event(record, EVENT_REGISTERED, actor)], max_agents=MAX_AGENTS_PER_TENANT
    )
    if registration.enabled:
        await _confirm(scoped, registration.agent_id, record.version, actor)


async def set_agent_enabled(
    store, tenant_id: str, agent_id: str, enabled: bool, *, actor: str = "admin#test"
):
    scoped = store.scoped_for_registrar(issue_scope(tenant_id))
    record = await scoped.record(agent_id)
    if (record.registration.enabled or record.enabling) is enabled:
        return
    changed = replace(
        record,
        registration=replace(record.registration, enabled=False),
        enabling=enabled,
        version=record.version + 1,
    )
    action = EVENT_ENABLE_ASKED if enabled else EVENT_DISABLED
    await scoped.replace(
        changed, expected_version=record.version, events=[event(changed, action, actor)]
    )
    if enabled:
        await _confirm(scoped, agent_id, changed.version, actor)
