"""M6-04 step 2: the memory run store's lease in Postgres (with ``GUARDRAIL_TEST_PG_DSN``).
**One process of a database's schema holds it. One that hasn't got it, or has lost it, holds
every money call** (``run__state``)."""

from __future__ import annotations

import asyncio
import sys
import time
import uuid
from pathlib import Path

import pytest

from guardrail_engine.guard.run_ledger import InMemoryRunStateStore, RunStateUnavailable
from guardrail_engine.store.adapters.postgres_run_lease import PostgresRunLease

for folder in ("engine", "guard"):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / folder))


async def pid_of(lease) -> int:
    return await lease._connection.fetchval("SELECT pg_backend_pid()")


async def kill(pg_env, pid: int) -> None:
    await pg_env.pool.execute("SELECT pg_terminate_backend($1)", pid)
    await asyncio.sleep(0.2)


@pytest.fixture
async def leases(pg_env):
    made: list[PostgresRunLease] = []

    def new() -> PostgresRunLease:
        made.append(PostgresRunLease(pg_env.pool, retry_after_s=0.0))
        return made[-1]

    yield new
    for lease in made:
        await lease.close()


async def test_one_of_two_processes_holds_it_and_the_other_is_told(leases):
    first, second = leases(), leases()
    assert await first.hold() == 1
    for _ in range(3):
        with pytest.raises(RunStateUnavailable, match="another process holds"):
            await second.hold()
        assert await first.hold() == 1  # held still, and the same hold
    await first.close()
    assert await second.hold() == 1
    with pytest.raises(RunStateUnavailable, match="closed"):
        await first.hold()


async def test_while_another_has_it_it_is_not_asked_for_on_every_call(pg_env, leases):
    first = leases()
    await first.hold()
    patient = PostgresRunLease(pg_env.pool, retry_after_s=60.0)
    try:
        for _ in range(3):
            with pytest.raises(RunStateUnavailable):
                await patient.hold()
        await first.close()
        with pytest.raises(RunStateUnavailable):  # free now, and not asked for yet
            await patient.hold()
    finally:
        await patient.close()


async def test_a_lost_connection_is_a_lost_lease_and_another_may_take_it(pg_env, leases):
    first, second = leases(), leases()
    assert await first.hold() == 1
    await kill(pg_env, await pid_of(first))
    assert await second.hold() == 1
    with pytest.raises(RunStateUnavailable):
        await first.hold()
    await second.close()
    assert await first.hold() == 2  # taken anew: another number


async def test_a_connection_that_stops_answering_is_given_up(pg_env, leases):
    lease = leases()
    await lease.hold()
    real = lease._connection

    class Hangs:
        async def fetchval(self, *args):
            await asyncio.Event().wait()

        def terminate(self):
            real.terminate()

    hung = lease._connection = Hangs()
    lease._timeout_s = 0.2
    released: list = []
    real_pool = lease._pool

    class Pool:
        acquire = real_pool.acquire

        async def release(self, connection):
            released.append(connection)
            await real_pool.release(real if connection is hung else connection)

    lease._pool = Pool()
    started = time.monotonic()
    assert await lease.hold() == 2
    assert time.monotonic() - started < 2.0 and released == [hung]


async def test_a_lease_taken_anew_starts_the_record_over(pg_env, leases):
    """What another process may have counted in between is unknown: nothing older is
    trusted."""
    store = InMemoryRunStateStore(lease=leases())
    assert await store.start()
    seen = await store.snapshot("t_acmeins", "run_1")
    assert await store.commit(
        "t_acmeins", "run_1", seen, "s", expires_at=seen.now + 600, max_runs=5, items=("esc_1",)
    )
    await kill(pg_env, await pid_of(store._lease))
    kept = await store.snapshot("t_acmeins", "run_1")  # not asked at a read
    written = await store.commit(
        "t_acmeins", "run_1", kept, "t", expires_at=kept.now + 600, max_runs=5
    )
    assert not written, "the write that finds the lease lost is not made"
    after = await store.snapshot("t_acmeins", "run_1")
    assert (after.state, after.epoch != seen.epoch, after.since > seen.since) == (None, True, True)
    assert await store.run_of_item("t_acmeins", "esc_1") is None


async def test_a_store_whose_lease_another_holds_keeps_and_answers_nothing(leases):
    holder = leases()
    await holder.hold()
    store = InMemoryRunStateStore(lease=leases())
    assert not await store.start()
    with pytest.raises(RunStateUnavailable):
        await store.snapshot("t_acmeins", "run_1")
    with pytest.raises(RunStateUnavailable):
        await store.run_of_item("t_acmeins", "esc_1")
    await holder.close()
    assert (await store.snapshot("t_acmeins", "run_1")).state is None


# --------------------------------------------------------------------------- two engines


async def test_of_two_engines_on_one_database_only_one_counts_runs(pg_env):
    """Both declare one engine process. The database shows that one of them is wrong."""
    from engine_fixtures import bundle, directory, settings
    from test_m6_04_run_limits import TOOLS, send

    from guardrail_engine.decision import FakeDecisionModel
    from guardrail_engine.engine import build_engine
    from guardrail_engine.guard import CheckContext, Decision, TenantProfile
    from guardrail_engine.guard.signed_context import (
        Ed25519ContextSigner,
        Ed25519ContextVerifier,
        KeyEntry,
        Keyset,
    )
    from guardrail_engine.policy import TenantAttributes
    from guardrail_engine.signing.adapters.ed25519 import Ed25519Key

    tenant = "t_dogfood"
    key = Ed25519Key.generate()
    signer = Ed25519ContextSigner(key, "ci-1", "context-issuer")
    verifier = Ed25519ContextVerifier(
        Keyset([KeyEntry("ci-1", key.verifier(), time.time() - 60)]), ["context-issuer"]
    )
    profile = TenantProfile.build(
        TenantAttributes(tenant_id=tenant, tier="standard"),
        "insurance",
        slug="dogfood",
        tools=TOOLS,
    )
    document = bundle(tenant)
    document["schema_version"] = 2
    document["run_limits"] = {
        "total_per_run": {"mode": "enforce", "currencies": {"EUR": {"block_above": 1000}}}
    }

    async def engine():
        return await build_engine(
            settings(run_limits={"store": "memory"}, serving_copies=1, store={"kind": "postgres"}),
            verifier=verifier,
            tenants=directory(profile),
            model=FakeDecisionModel(),
            pg_pool=pg_env.pool,
        )

    def began_a_while_ago(made):
        made.run_ledger._store._since -= 600

    async def pay(made, run):
        context = CheckContext(
            signed_context=signer.issue_for_agent(
                tenant, "ag_claims0001", run=(run, int(time.time()) - 60)
            ),
            tool="pay.send",
            request_id=uuid.uuid4().hex,
        )
        verdict = await made.check(context, "tool_call", send(900))
        return verdict.decision, {h.rule for h in verdict.deterministic}

    one = await engine()
    two = await engine()
    try:
        await one.bootstrap_publish(document)
        began_a_while_ago(one)
        assert await pay(one, "run_a") == (Decision.ALLOW, set())
        # even for a run its record would otherwise be old enough to trust: it has no lease
        began_a_while_ago(two)
        assert await pay(two, "run_b") == (Decision.BLOCK, {"run__state"})
        await one.shutdown()  # gives the lease up, before the pool could be closed
        await asyncio.sleep(1.1)
        # the second takes it, and trusts no run begun before it did
        assert await pay(two, "run_b") == (Decision.BLOCK, {"run__state"})
        began_a_while_ago(two)
        assert await pay(two, "run_c") == (Decision.ALLOW, set())
    finally:  # both, so that a failure is reported and not waited on for ever
        await two.shutdown()
        await one.shutdown()
    free = await pg_env.pool.fetchval(
        "SELECT pg_try_advisory_lock(hashtextextended('mute:run-store:' || current_schema(), 0))"
    )
    assert free is True, "the engine gave its lease up at shutdown"
    await pg_env.pool.execute("SELECT pg_advisory_unlock_all()")
