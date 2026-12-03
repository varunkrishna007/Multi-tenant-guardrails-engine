"""M8-06 in the engine: **the publish counts the records the Guard Service writes.** A store the
guard doesn't write to would always count none, so these go through a real check."""

import contextlib
import json
import logging

import pytest
from engine_fixtures import TENANT, bundle
from test_engine_propagation import build, check, draft_and_publish

from guardrail_engine.admin import DraftInvalidError
from guardrail_engine.audit.store import InMemoryDecisionRecords

CALLERS = "agent_profiles.callers_without_agent"
CHANGE = {"mode": "enforce", "action": "block"}


def profiled() -> dict:
    return {
        **bundle(TENANT),
        "schema_version": 3,
        "agent_profiles": {"unlisted_agents": "block", "profiles": {"open": {}}, "agents": {}},
    }


async def refused(engine, *args) -> list[str]:
    with pytest.raises(DraftInvalidError) as why:
        await draft_and_publish(engine, profiled(), *args)
    return [e.code for e in why.value.errors]


async def test_a_check_with_no_agent_that_the_engine_served_holds_the_first_profiles():
    records = InMemoryDecisionRecords()
    engine = await build(decision_records=records)
    try:
        await draft_and_publish(engine, bundle(TENANT))
        await check(engine)  # a v1 context: no agent
        await engine.decision_writer.flush()
        assert await refused(engine) == [CALLERS]
    finally:
        await engine.shutdown()


async def test_with_records_kept_and_no_such_check_the_first_profiles_publish_and_block():
    engine = await build(decision_records=InMemoryDecisionRecords())
    try:
        await draft_and_publish(engine, profiled())
        verdict = await check(engine)
        assert [h.rule for h in verdict.deterministic] == ["agent__missing"]
    finally:
        await engine.shutdown()


async def test_an_engine_that_keeps_no_records_cannot_publish_the_first_profiles():
    engine = await build()
    try:
        assert await refused(engine) == ["agent_profiles.callers_unknown"]
        await draft_and_publish(engine, bundle(TENANT))  # nothing else is held
    finally:
        await engine.shutdown()


async def test_the_drafts_validation_and_the_publish_ask_the_same_checks():
    records = InMemoryDecisionRecords()
    engine = await build(decision_records=records)
    try:
        checks = engine.publish_service._agent_profiles
        assert engine.draft_tools._agent_profiles is checks
        assert checks._records is records
        assert checks._registry is None  # no registrar: no client authority
    finally:
        await engine.shutdown()


async def test_with_a_registrar_the_publish_knows_the_tenants_agents():
    from guardrail_engine.registrar.memory import InMemoryRegistrarStore

    class Authority:
        async def put_client(self, state):
            raise AssertionError("nothing is registered here")

    store = InMemoryRegistrarStore()
    engine = await build(
        decision_records=InMemoryDecisionRecords(),
        client_authority=Authority(),
        registrar_store=store,
    )
    try:
        assert engine.publish_service._agent_profiles._registry is store
        doc = profiled()
        doc["agent_profiles"]["agents"] = {"ag_nosuchagent": "open"}
        with pytest.raises(DraftInvalidError) as why:
            await draft_and_publish(engine, doc)
        assert [e.code for e in why.value.errors] == ["agent_profiles.agent_not_registered"]
    finally:
        await engine.shutdown()


async def test_a_bootstrap_publish_flags_the_agents_it_loosens(caplog):
    engine = await build()
    try:
        document = profiled()
        document["agent_profiles"] = {
            "unlisted_agents": "block",
            "profiles": {"wide": {"loosens": {"run_limits": {"payee_change": CHANGE}}}},
            "agents": {"ag_claims0001": "wide"},
        }
        document["run_limits"] = {"payee_change": CHANGE}
        with caplog.at_level(logging.INFO, "guardrail_engine.audit.class_a"):
            await engine.bootstrap_publish(document)
    finally:
        await engine.shutdown()
    [line] = [r.getMessage() for r in caplog.records if "class A audit event" in r.getMessage()]
    event = json.loads(line.partition("class A audit event ")[2])
    assert event["loosening"] == [{"agent_id": "ag_claims0001", "before": None, "after": "wide"}]


async def test_a_bootstrap_publish_stores_its_version_under_the_publishs_lock(monkeypatch):
    """A key change takes the same lock, so it sees the version or is over before it."""
    engine = await build()
    try:
        held, stored = [], []
        lifecycle = engine._lifecycle_store
        real_scoped, real_store = lifecycle.scoped, engine.store.scoped

        def scoped(scope):
            found = real_scoped(scope)

            @contextlib.asynccontextmanager
            async def exclusive(tenant_id):
                held.append(tenant_id)
                try:
                    yield
                finally:
                    held.remove(tenant_id)

            found.exclusive = exclusive
            return found

        def policies(scope):
            found = real_store(scope)
            put = found.put_version

            async def put_version(*args, **kwargs):
                stored.append(list(held))
                return await put(*args, **kwargs)

            found.put_version = put_version
            return found

        monkeypatch.setattr(lifecycle, "scoped", scoped)
        monkeypatch.setattr(engine.store, "scoped", policies)
        await engine.bootstrap_publish(bundle(TENANT))
        assert stored == [[TENANT]] and held == []
    finally:
        await engine.shutdown()
