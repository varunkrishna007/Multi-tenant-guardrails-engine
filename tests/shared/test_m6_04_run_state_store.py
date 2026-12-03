"""M6-04 step 2: what a run store must do, run on the in-memory store, on the shared store's fake
behind the real link, and, when ``GUARDRAIL_TEST_REDIS_URL`` names one, on a real
Redis-compatible server through the adapter. **A hot run with many money calls at once, from
several copies,** is here: no limit may be passed and no reservation lost."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from decimal import Decimal

import pytest
from shared_store_fake import FakeSharedStore

from guardrail_engine.deterministic.money import (
    HeldStep,
    MoneyEffect,
    MoneyLimits,
    RunTotal,
)
from guardrail_engine.deterministic.rules import DeterministicAction as Action
from guardrail_engine.deterministic.run_state import RunClaim, RunState
from guardrail_engine.guard.run_ledger import (
    InMemoryRunStateStore,
    RunLedger,
    RunStoreFullError,
)
from guardrail_engine.shared.link import SharedStoreUnavailable, StoreLink
from guardrail_engine.shared.stores import shared_state

URL_ENV = "GUARDRAIL_TEST_REDIS_URL"
TENANT, OTHER, AGENT = "t_acmeins", "t_otherco", "ag_claims0001"
KEY = b"a test payee key of thirty-two bytes."
PAYEE = "mallory payments ltd"


class World:
    """Run stores that share one record: ``copy()`` is another engine copy's own."""

    kind = ""

    def copy(self):
        raise NotImplementedError

    async def now(self) -> float:
        return (await self.copy().snapshot(TENANT, "run_clock")).now


class MemoryWorld(World):
    kind = "memory"

    def __init__(self) -> None:
        self.offset = -600.0
        self.store = InMemoryRunStateStore(clock=lambda: time.time() + self.offset)
        self.offset = 0.0

    def copy(self):
        return self.store


class FakeWorld(World):
    kind = "fake"

    def __init__(self) -> None:
        self.offset = -600.0
        self.fake = FakeSharedStore(lambda: time.time() + self.offset)
        self.offset = 0.0
        self.links: list[StoreLink] = []

    def copy(self):
        link = StoreLink(retry_after_s=0.05, slow_after_s=5.0)
        self.links.append(link)
        return shared_state(self.fake.backend(), link, copies=2, timeout_s=1.0).runs


class ServerWorld(World):
    kind = "server"

    def __init__(self, url, redis_store, client) -> None:
        self.url, self.redis_store, self.client = url, redis_store, client
        self.namespace = f"test-{uuid.uuid4().hex[:12]}"
        self.backends = []

    def copy(self):
        from guardrail_engine.guard.refusal import RefusalConfig
        from guardrail_engine.guard.repeat import RepeatConfig

        backend = self.redis_store.backend(
            self.url, namespace=self.namespace, timeout_s=1.0, async_timeout_s=2.0,
            repeat=RepeatConfig(), refusal=RefusalConfig(),
        )  # fmt: skip
        self.backends.append(backend)
        link = StoreLink(retry_after_s=0.05, slow_after_s=5.0)
        return shared_state(backend, link, copies=2, timeout_s=2.0).runs

    async def record_since(self, seconds_ago: float) -> None:
        """A server whose run record began a while ago."""
        store = self.copy()
        seen = await store.snapshot(TENANT, "run_clock")
        self.client.hset(f"{self.namespace}:runs:epoch", "since", repr(seen.now - seconds_ago))


@pytest.fixture(params=["memory", "fake", "server"])
async def world(request):
    if request.param == "memory":
        yield MemoryWorld()
        return
    if request.param == "fake":
        yield FakeWorld()
        return
    url = os.environ.get(URL_ENV)
    if not url:
        pytest.skip(f"{URL_ENV} is not set; these cases need a Redis-compatible server")
    redis_store = pytest.importorskip("guardrail_engine.shared.adapters.redis_store")
    import redis

    client = redis.Redis.from_url(url, decode_responses=True)
    made = ServerWorld(url, redis_store, client)
    await made.record_since(600)
    try:
        yield made
    finally:
        for key in client.scan_iter(f"{made.namespace}:*"):
            client.delete(key)
        client.close()
        for backend in made.backends:
            await backend.aclose()


async def commit(store, run, seen, state="s", *, tenant=TENANT, max_runs=10, items=(), lives=600):
    return await store.commit(
        tenant, run, seen, state, expires_at=seen.now + lives, max_runs=max_runs, items=items
    )


# --------------------------------------------------------------------------- the store


async def test_a_run_not_yet_there_reads_as_none_under_a_record_that_began_before(world):
    seen = await world.copy().snapshot(TENANT, "run_1")
    assert (seen.state, seen.version) == (None, 0)
    assert seen.since <= seen.now - 500 and seen.epoch


async def test_a_write_is_made_only_on_what_was_read(world):
    one, two = world.copy(), world.copy()
    first = await one.snapshot(TENANT, "run_1")
    also_first = await two.snapshot(TENANT, "run_1")
    assert await commit(one, "run_1", first, "a")
    assert not await commit(two, "run_1", also_first, "b")
    seen = await two.snapshot(TENANT, "run_1")
    assert (seen.state, seen.version, seen.epoch) == ("a", 1, first.epoch)
    assert await commit(two, "run_1", seen, "b")
    assert not await commit(one, "run_1", seen, "c")
    assert (await one.snapshot(TENANT, "run_1")).state == "b"


async def test_a_write_read_under_another_epoch_is_not_made(world):
    from dataclasses import replace

    store = world.copy()
    seen = await store.snapshot(TENANT, "run_1")
    assert not await commit(store, "run_1", replace(seen, epoch="another"))
    assert (await store.snapshot(TENANT, "run_1")).state is None


async def test_runs_and_items_are_each_tenants_own(world):
    store = world.copy()
    seen = await store.snapshot(TENANT, "run_1")
    await commit(store, "run_1", seen, "mine", items=("esc_a", "esc_b"))
    assert await store.run_of_item(TENANT, "esc_a") == "run_1"
    assert await store.run_of_item(TENANT, "esc_b") == "run_1"
    assert await store.run_of_item(TENANT, "esc_c") is None
    assert await store.run_of_item(OTHER, "esc_a") is None
    assert (await store.snapshot(OTHER, "run_1")).state is None


async def test_a_full_tenant_takes_no_new_run_and_that_is_not_a_store_that_failed(world):
    store = world.copy()
    for run in ("run_1", "run_2"):
        assert await commit(store, run, await store.snapshot(TENANT, run), max_runs=2)
    for _ in range(3):  # refused, and the store stays in: nothing about it is wrong
        with pytest.raises(RunStoreFullError):
            await commit(store, "run_3", await store.snapshot(TENANT, "run_3"), max_runs=2)
    live = await store.snapshot(TENANT, "run_1")
    assert await commit(store, "run_1", live, "more", max_runs=2)
    theirs = await store.snapshot(OTHER, "run_9")
    assert await commit(store, "run_9", theirs, tenant=OTHER, max_runs=2)


async def test_a_run_past_its_end_is_gone_and_leaves_room(world):
    store = world.copy()
    seen = await store.snapshot(TENANT, "run_short")
    assert await commit(store, "run_short", seen, max_runs=1, lives=0.4, items=("esc_s",))
    await asyncio.sleep(0.7)
    assert (await store.snapshot(TENANT, "run_short")).state is None
    assert await store.run_of_item(TENANT, "esc_s") is None or world.kind != "server"
    fresh = await store.snapshot(TENANT, "run_next")
    assert await commit(store, "run_next", fresh, max_runs=1)


# --------------------------------------------------------------------------- the ledger on it


def limits(block=5000, escalate=None, held=False):
    lines = {"EUR": (None if escalate is None else Decimal(escalate), Decimal(block))}
    return MoneyLimits(
        total_per_run=RunTotal(True, lines, Action.BLOCK),
        held_step=HeldStep(True, Action.ESCALATE) if held else None,
    )


def pay(amount=900):
    return MoneyEffect("payment", "EUR", Decimal(amount), True, PAYEE)


async def a_claim(world, run="run_1") -> RunClaim:
    return RunClaim(TENANT, AGENT, run, int(await world.now()) - 60)


async def state_of(store, claim) -> RunState:
    return RunState.from_json((await store.snapshot(claim.tenant_id, claim.run_id)).state)


def blocked(reservation) -> bool:
    return any(h.action is Action.BLOCK for h in reservation.hits)


async def test_the_ledger_holds_a_runs_total_across_two_copies(world):
    copies = [RunLedger(world.copy(), payee_key=KEY) for _ in range(2)]
    claim = await a_claim(world)
    passed = []
    for i in range(20):
        ledger = copies[i % 2]
        reservation = await ledger.reserve(claim, pay(), limits(), item_id=f"esc_{i}")
        passed.append(not blocked(reservation))
        if reservation.ticket is not None:
            assert await ledger.settle(reservation.ticket, allowed=True)
    assert passed == [True] * 5 + [False] * 15
    assert (await state_of(world.copy(), claim)).total("EUR") == Decimal(4500)


async def test_a_decision_told_by_another_copy_settles_once(world):
    guard, admin = (RunLedger(world.copy(), payee_key=KEY) for _ in range(2))
    claim = await a_claim(world)
    await guard.reserve(claim, pay(), limits(escalate=1), item_id="esc_held")
    for _ in range(3):
        assert await admin.resolve(TENANT, "esc_held", approved=True)
    state = await state_of(world.copy(), claim)
    assert (state.calls, state.pending, state.total("EUR")) == (1, (), Decimal(900))


async def test_a_held_step_marked_on_one_copy_is_seen_by_another(world):
    one, two = (RunLedger(world.copy(), payee_key=KEY) for _ in range(2))
    claim = await a_claim(world)
    await one.mark_held(claim)
    reservation = await two.reserve(claim, pay(1), limits(held=True), item_id="esc_1")
    assert {h.rule for h in reservation.hits} == {"run__held_step"}


@pytest.mark.parametrize("copies", [2, 4])
async def test_a_hot_run_never_passes_its_limit_and_loses_no_reservation(world, copies):
    """120 payments of 100 at once against 5,000 on the run. Each copy takes its turns itself;
    between copies, a write on old state is refused and read again."""
    ledgers = [RunLedger(world.copy(), payee_key=KEY) for _ in range(copies)]
    claim = await a_claim(world, "run_hot")
    if world.kind == "fake":
        world.fake.lag_s = 0.001

    async def one(i):
        ledger = ledgers[i % copies]
        reservation = await ledger.reserve(claim, pay(100), limits(), item_id=f"esc_{i}")
        if reservation.ticket is None:
            return {h.rule for h in reservation.hits}
        assert await ledger.settle(reservation.ticket, allowed=True), "a settlement was lost"
        return "counted"

    got = await asyncio.gather(*(one(i) for i in range(120)))
    counted = got.count("counted")
    state = await state_of(world.copy(), claim)
    assert state.pending == ()
    assert state.calls == counted, "a reservation was lost or made twice"
    assert state.total("EUR") == Decimal(100 * counted) <= Decimal(5000)
    refused = [g for g in got if g != "counted"]
    assert all(g <= {"run__total_amount", "run__state"} and g for g in refused), refused
    # Whatever ran out of tries was held, not let through; the run can still be filled to
    # exactly its line afterwards.
    last = ledgers[0]
    i = 1_000
    while True:
        reservation = await last.reserve(claim, pay(100), limits(), item_id=f"esc_{i}")
        i += 1
        if reservation.ticket is None:
            break
        await last.settle(reservation.ticket, allowed=True)
    assert (await state_of(world.copy(), claim)).total("EUR") == Decimal(5000)


# --------------------------------------------------------------------------- when it is down


async def test_while_the_shared_store_is_down_money_calls_are_held_and_nothing_is_lost():
    world = FakeWorld()
    ledger = RunLedger(world.copy(), payee_key=KEY)
    claim = await a_claim(world)
    first = await ledger.reserve(claim, pay(), limits(escalate=1), item_id="esc_1")
    assert first.ticket is not None
    world.fake.down = True
    held = await ledger.reserve(claim, pay(), limits(), item_id="esc_2")
    assert (held.ticket, {h.rule: h.action for h in held.hits}) == (
        None,
        {"run__state": Action.BLOCK},
    )
    with pytest.raises(Exception, match="couldn't be recorded"):
        await ledger.resolve(TENANT, "esc_1", approved=False)
    world.fake.down = False
    await asyncio.sleep(0.15)
    for _ in range(50):
        try:
            await ledger.resolve(TENANT, "esc_1", approved=False)
            break
        except Exception:
            await asyncio.sleep(0.05)
    assert (await state_of(world.fake.run_states, claim)).entries == 0


async def test_a_link_with_no_run_backend_offers_no_run_store():
    from dataclasses import replace

    backend = replace(FakeSharedStore().backend(), runs=None)
    assert shared_state(backend, StoreLink(), copies=1, timeout_s=1.0).runs is None


async def test_a_failed_call_of_the_run_store_raises_and_does_not_read_as_no_run():
    world = FakeWorld()
    store = world.copy()
    world.fake.down = True
    for call in (store.snapshot(TENANT, "run_1"), store.run_of_item(TENANT, "esc_1")):
        with pytest.raises(SharedStoreUnavailable):
            await call


# --------------------------------------------------------------------------- the server only


def server_only(world):
    if world.kind != "server":
        pytest.skip("the server's keys")


async def test_every_run_key_expires_but_the_one_that_says_since_when(world):
    server_only(world)
    ledger = RunLedger(world.copy(), payee_key=KEY)
    claim = await a_claim(world)
    await ledger.reserve(claim, pay(), limits(escalate=1), item_id="esc_1")
    keys = [k for k in world.client.scan_iter(f"{world.namespace}:*") if ":probe" not in k]
    assert len(keys) == 4, keys
    forever = [key for key in keys if world.client.pttl(key) == -1]
    assert forever == [f"{world.namespace}:runs:epoch"]
    longest = max(world.client.pttl(key) for key in keys)
    assert longest <= (86_400 + 30) * 1000


async def test_the_server_holds_no_payee_in_the_clear(world):
    server_only(world)
    ledger = RunLedger(world.copy(), payee_key=KEY)
    claim = await a_claim(world)
    reservation = await ledger.reserve(claim, pay(), limits(), item_id="esc_1")
    await ledger.settle(reservation.ticket, allowed=True)
    for key in world.client.scan_iter(f"{world.namespace}:*"):
        kind = world.client.type(key)
        value = {
            "hash": lambda k: str(world.client.hgetall(k)),
            "string": world.client.get,
            "zset": lambda k: str(world.client.zrange(k, 0, -1)),
        }[kind](key)
        assert "mallory" not in (key + str(value)).lower(), key


async def test_a_server_that_restarted_holds_every_run_begun_before(world):
    """The record's epoch is the server's own run id: another one, as after a restart or a
    failover, begins the record again."""
    server_only(world)
    ledger = RunLedger(world.copy(), payee_key=KEY)
    claim = await a_claim(world)
    first = await ledger.reserve(claim, pay(1), limits(), item_id="esc_1")
    assert first.ticket is not None
    world.client.hset(f"{world.namespace}:runs:epoch", "server", "0" * 40)
    after = await ledger.reserve(claim, pay(1), limits(), item_id="esc_2")
    assert {h.rule for h in after.hits} == {"run__state"} and after.ticket is None
    # the record began again, under the server's id: runs begun after it are counted as usual
    await world.record_since(600)
    fresh = await a_claim(world, "run_2")
    counted = await ledger.reserve(fresh, pay(1), limits(), item_id="esc_3")
    assert counted.hits == () and counted.ticket is not None


async def test_a_record_that_vanished_begins_again(world):
    """As after a flush: the runs are gone, and so is any trust in a run begun before."""
    server_only(world)
    ledger = RunLedger(world.copy(), payee_key=KEY)
    claim = await a_claim(world)
    await ledger.reserve(claim, pay(1), limits(), item_id="esc_1")
    for key in world.client.scan_iter(f"{world.namespace}:*"):
        world.client.delete(key)
    after = await ledger.reserve(claim, pay(1), limits(), item_id="esc_2")
    assert {h.rule for h in after.hits} == {"run__state"}
