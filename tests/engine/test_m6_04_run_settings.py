"""M6-04 step 2 in the engine: the two declarations, what stops a start, what stops a publish,
and what a published limit does in a deployment that keeps no run state. Offline."""

from __future__ import annotations

import logging
import sys
import time
import uuid
from pathlib import Path

import pytest
from engine_fixtures import TENANT, bundle, directory, settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "guard"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shared"))

from shared_store_fake import FakeSharedStore
from test_m6_04_run_limits import TOOLS, send

from guardrail_engine.decision import FakeDecisionModel
from guardrail_engine.engine import EngineSettings, SettingsError, build_engine
from guardrail_engine.engine.factory import RUN_PAYEE_KEY_ENV, _run_limit_checks
from guardrail_engine.guard import CheckContext, Decision, Reason, TenantProfile
from guardrail_engine.guard.run_ledger import (
    InMemoryRunStateStore,
    NoSharedDatabase,
    RunLedger,
)
from guardrail_engine.guard.signed_context import (
    Ed25519ContextSigner,
    Ed25519ContextVerifier,
    KeyEntry,
    Keyset,
)
from guardrail_engine.policy import (
    PlatformSettings,
    PolicyInvalidError,
    TenantAttributes,
)
from guardrail_engine.signing.adapters.ed25519 import Ed25519Key

SECRET = "a-payee-key-that-is-long-enough-0123456789"
MEMORY = {"run_limits": {"store": "memory"}, "serving_copies": 1}
SHARED = {
    "run_limits": {"store": "shared"},
    "serving_copies": 1,  # more than one also needs the Postgres policy store
    "shared_store": {"kind": "redis"},
}
TOTAL = {"total_per_run": {"mode": "enforce", "currencies": {"EUR": {"block_above": 1000}}}}
PER_CALL = {"amount_per_call": {"mode": "enforce", "currencies": {"EUR": {"block_above": 1000}}}}


def problems(**sections) -> str:
    with pytest.raises(SettingsError) as refused:
        settings(**sections)
    return "\n".join(refused.value.problems)


# --------------------------------------------------------------------------- the declaration


def test_no_run_store_is_the_default():
    assert settings().run_limits.store is None


@pytest.mark.parametrize("store", ["memory", "shared"])
def test_a_run_store_needs_the_number_of_copies_said_and_its_default_does_not_count(store):
    assert "declare serving_copies" in problems(run_limits={"store": store})


def test_the_memory_store_is_for_exactly_one_process():
    assert settings(**MEMORY).run_limits.store == "memory"
    said = problems(run_limits={"store": "memory"}, serving_copies=2,
                    shared_store={"kind": "redis"})  # fmt: skip
    assert "serving_copies = 1, not 2" in said


@pytest.mark.parametrize(
    "bad",
    [
        {"store": "both"},
        {"lifetime_s": 59},
        {"lifetime_s": 7 * 86_400 + 1},
        {"max_calls_per_run": 1_001},
        {"max_runs_per_tenant": 0},
        {"payee_key": "in the configuration"},
    ],
    ids=str,
)
def test_the_settings_are_checked_and_no_key_is_a_setting(bad):
    with pytest.raises(SettingsError):
        EngineSettings.from_mapping({"run_limits": bad, "environment": "test"})


# --------------------------------------------------------------------------- what stops a start


def profile() -> TenantProfile:
    return TenantProfile.build(
        TenantAttributes(tenant_id=TENANT, tier="standard"), "insurance", slug="dogfood",
        tools=TOOLS,
    )  # fmt: skip


class Signed:
    def __init__(self) -> None:
        key = Ed25519Key.generate()
        self.signer = Ed25519ContextSigner(key, "ci-1", "context-issuer")
        self.verifier = Ed25519ContextVerifier(
            Keyset([KeyEntry("ci-1", key.verifier(), time.time() - 60)]), ["context-issuer"]
        )
        # a run has one start: every context of a run says the same one
        self.started = int(time.time()) - 60

    def context(self, run="run_a", **kw) -> CheckContext:
        claimed = None if run is None else (run, self.started)
        return CheckContext(
            signed_context=self.signer.issue_for_agent(TENANT, "ag_claims0001", run=claimed),
            request_id=uuid.uuid4().hex,
            **kw,
        )


async def build(signed=None, *, sections=MEMORY, **more):
    signed = signed or Signed()
    return await build_engine(
        settings(**sections),
        verifier=signed.verifier,
        tenants=directory(profile()),
        model=FakeDecisionModel(),
        **more,
    )


async def test_the_shared_run_store_needs_the_shared_store(monkeypatch):
    monkeypatch.setenv(RUN_PAYEE_KEY_ENV, SECRET)
    sections = {"run_limits": {"store": "shared"}, "serving_copies": 1}
    with pytest.raises(SettingsError) as refused:
        await build(sections=sections)
    assert any('needs shared_store.kind = "redis"' in p for p in refused.value.problems)


@pytest.mark.parametrize("value", [None, "", "short", " " * 64, "x" * 31])
async def test_the_shared_run_store_needs_the_payee_key_and_never_repeats_it(
    monkeypatch, caplog, value
):
    if value is not None:
        monkeypatch.setenv(RUN_PAYEE_KEY_ENV, value)
    with caplog.at_level(logging.DEBUG), pytest.raises(SettingsError) as refused:
        await build(sections=SHARED, shared_backend=FakeSharedStore().backend())
    [problem] = refused.value.problems
    assert RUN_PAYEE_KEY_ENV in problem and "32 bytes" in problem
    if value and value.strip():
        assert value not in problem and value not in caplog.text


def test_with_a_policy_store_of_ones_own_the_lease_has_to_be_said():
    """The engine can't look into it to see whether there is a shared database."""
    found: list[str] = []
    declared = settings("test", **MEMORY).model_copy(update={"environment": "production"})
    asks = {"shares": False, "own_store": True, "run_state_store": None}
    _run_limit_checks(declared, found, run_lease=None, **asks)
    assert len(found) == 1 and "pass run_lease (NoSharedDatabase()" in found[0]
    found.clear()
    _run_limit_checks(declared, found, run_lease=NoSharedDatabase(), **asks)
    _run_limit_checks(
        declared, found, run_lease=None, shares=False, own_store=False, run_state_store=None
    )
    assert found == []


# --------------------------------------------------------------------------- what stops a publish


def limited(limits, version=1) -> dict:
    document = bundle(TENANT, version=version)
    document["schema_version"] = 2
    document["run_limits"] = limits
    return document


@pytest.mark.parametrize(
    "extra",
    [{}, {"platform": {"run_state_declared": True}}],
    ids=["nothing declared", "the platform setting written by hand"],
)
async def test_without_a_run_store_a_limit_over_a_run_cannot_be_published(extra):
    engine = await build(sections=extra)
    try:
        with pytest.raises(PolicyInvalidError) as refused:
            await engine.bootstrap_publish(limited(TOTAL))
        assert [str(e.code) for e in refused.value.errors] == ["run_limits.no_run_store"]
        await engine.bootstrap_publish(limited(PER_CALL))  # needs no run: as before
    finally:
        await engine.shutdown()


async def test_with_a_run_store_it_is_published_and_counts():
    signed = Signed()
    engine = await build(signed)
    try:
        assert engine.run_ledger is not None
        engine.run_ledger._store._since -= 600  # the record began a while ago
        await engine.bootstrap_publish(limited(TOTAL))
        got = []
        for _ in range(3):
            verdict = await engine.check(signed.context(tool="pay.send"), "tool_call", send(400))
            got.append(verdict.decision)
        assert got == [Decision.ALLOW, Decision.ALLOW, Decision.BLOCK]
    finally:
        await engine.shutdown()


async def test_a_run_begun_before_the_engine_is_held():
    signed = Signed()
    engine = await build(signed)
    try:
        await engine.bootstrap_publish(limited(TOTAL))
        verdict = await engine.check(signed.context(tool="pay.send"), "tool_call", send(1))
        assert [h.rule for h in verdict.deterministic] == ["run__state"]
    finally:
        await engine.shutdown()


async def test_a_published_limit_loads_where_no_run_is_kept_and_holds_the_money_calls():
    """A deployment that lost its declaration must not lose the tenant's whole policy: the
    version loads, other calls are checked, and money calls are held."""
    signed = Signed()
    first = await build(signed)
    try:
        await first.bootstrap_publish(limited(TOTAL))
        second = await build(signed, sections={}, store=first.store)
        try:
            paid = await second.check(signed.context(tool="pay.send"), "tool_call", send(1))
            said = await second.check(signed.context(), "output", "Hello.")
        finally:
            await second.guard.aclose()  # the store is the first engine's to close
    finally:
        await first.shutdown()
    assert (paid.decision, paid.reason) == (Decision.BLOCK, Reason.DETERMINISTIC)
    assert [(h.rule, h.action.value) for h in paid.deterministic] == [("run__state", "block")]
    assert (said.decision, said.reason) == (Decision.ALLOW, Reason.POLICY)


def test_the_platform_setting_alone_is_what_the_compiler_reads():
    assert PlatformSettings().run_state_declared is False


# --------------------------------------------------------------------------- the shared store


async def test_two_engines_on_the_shared_store_keep_one_record(monkeypatch):
    monkeypatch.setenv(RUN_PAYEE_KEY_ENV, SECRET)
    fake = FakeSharedStore(time.time)
    fake.run_states._since -= 600
    signed = Signed()
    store = None
    engines = []
    try:
        for _ in range(2):
            made = await build(
                signed, sections=SHARED, shared_backend=fake.backend(),
                **({} if store is None else {"store": store}),
            )  # fmt: skip
            engines.append(made)
            store = made.store
        await engines[0].bootstrap_publish(limited(TOTAL))
        got = []
        for i in range(3):
            verdict = await engines[i % 2].check(
                signed.context(tool="pay.send"), "tool_call", send(400)
            )
            got.append(verdict.decision)
        assert got == [Decision.ALLOW, Decision.ALLOW, Decision.BLOCK]
        assert "run_commit" in fake.calls
        for made in engines:
            assert SECRET not in repr(made.run_ledger) and SECRET not in repr(made.settings)
    finally:
        for made in reversed(engines):
            await made.shutdown()


async def test_the_memory_ledger_makes_its_own_key():
    keys = []
    for _ in range(2):
        engine = await build()
        keys.append(engine.run_ledger._key)
        assert isinstance(engine.run_ledger, RunLedger)
        assert isinstance(engine.run_ledger._store, InMemoryRunStateStore)
        await engine.shutdown()
    assert len(keys[0]) >= 32 and keys[0] != keys[1]


async def test_the_queue_reports_decisions_to_the_ledger():
    engine = await build()
    try:
        assert engine.escalation_service is not None
        assert engine.escalation_service._run_report == engine.run_ledger.resolve
    finally:
        await engine.shutdown()
    without = await build(sections={})
    try:
        assert without.run_ledger is None
        assert without.escalation_service is None or without.escalation_service._run_report is None
    finally:
        await without.shutdown()
