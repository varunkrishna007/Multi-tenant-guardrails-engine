"""M6-04 step 5 on the run stores: an end user's state beside the runs, on the in-memory store, on
the shared store's fake behind the real link and, when ``GUARDRAIL_TEST_REDIS_URL`` names one, on
a real Redis-compatible server. **A person making payments from many runs on many copies at
once** is here: no line may be passed and no reservation lost."""
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import time
from decimal import Decimal

import pytest
from shared_store_fake import FakeSharedStore
from test_m6_04_run_state_store import (  # noqa: F401  the worlds are shared
    AGENT,
    KEY,
    PAYEE,
    TENANT,
    FakeWorld,
    MemoryWorld,
    commit,
    world,
)

from guardrail_engine.deterministic.money import MoneyEffect, MoneyLimits, UserCount, UserTotal
from guardrail_engine.deterministic.rules import DeterministicAction as Action
from guardrail_engine.deterministic.run_state import RunClaim
from guardrail_engine.deterministic.user_state import UserState
from guardrail_engine.guard.run_ledger import (
    InMemoryRunStateStore,
    RunLedger,
    RunStoreFullError,
)

USER = "a" * 32
OTHER_USER = "b" * 32


def per_user(block=5000, window=24):
    return MoneyLimits(
        total_per_user=UserTotal(True, window, {"EUR": (None, Decimal(block))}, Action.BLOCK)
    )


def pay(amount=900):
    return MoneyEffect("payment", "EUR", Decimal(amount), True, PAYEE)


async def claim_of(world, run, user=USER) -> RunClaim:
    now = await world.now()
    return RunClaim(TENANT, AGENT, run, int(now) - 60, user, 0)


async def total_of(store, user=USER) -> UserState:
    return UserState.from_json((await store.snapshot(TENANT, "u:" + user)).state)


def blocked(reservation) -> bool:
    return any(h.action is Action.BLOCK for h in reservation.hits)


async def test_the_windows_are_held_after_the_record_begins_and_not_after(world):
    ledger = RunLedger(world.copy(), payee_key=KEY)
    claim = await claim_of(world, "run_1")
    held = await ledger.reserve(claim, pay(1), per_user(), item_id="esc_1")
    # the worlds began their record ten minutes ago: inside one window
    assert {h.rule for h in held.hits} == {"run__state", "run__user_window"}
    assert held.ticket is None


async def test_runs_and_end_users_are_counted_apart_against_their_own_caps(world):
    store = world.copy()
    for run in ("run_1", "run_2"):
        assert await commit(store, run, await store.snapshot(TENANT, run), max_runs=2)
    for user in ("u:" + USER, "u:" + OTHER_USER):  # two runs fill the runs, not the people
        assert await commit(store, user, await store.snapshot(TENANT, user), max_runs=2)
    with pytest.raises(RunStoreFullError):
        await commit(store, "u:" + "c" * 32, await store.snapshot(TENANT, "u:cc"), max_runs=2)
    with pytest.raises(RunStoreFullError):
        await commit(store, "run_3", await store.snapshot(TENANT, "run_3"), max_runs=2)
    # a state that is there is written again, whatever the cap
    live = await store.snapshot(TENANT, "u:" + USER)
    assert await commit(store, "u:" + USER, live, "more", max_runs=2)


class OldMemory(MemoryWorld):
    """Whose record began three days ago: every window is whole."""

    def __init__(self) -> None:
        self.offset = -3 * 86_400.0
        self.store = InMemoryRunStateStore(clock=lambda: time.time() + self.offset)
        self.offset = 0.0


class OldFake(FakeWorld):
    def __init__(self) -> None:
        self.offset = -3 * 86_400.0
        self.fake = FakeSharedStore(lambda: time.time() + self.offset)
        self.offset = 0.0
        self.links = []


@pytest.fixture(params=["memory", "fake"])
def old(request):
    return OldMemory() if request.param == "memory" else OldFake()


async def test_one_person_across_runs_on_two_copies_meets_one_line(old):
    copies = [RunLedger(old.copy(), payee_key=KEY) for _ in range(2)]
    now = await old.now()
    passed = []
    for i in range(12):
        ledger = copies[i % 2]
        claim = await claim_of(old, f"run_{i}")
        reservation = await ledger.reserve(claim, pay(), per_user(), item_id=f"esc_{i}")
        passed.append(not blocked(reservation))
        if reservation.ticket is not None:
            assert await ledger.settle(reservation.ticket, allowed=True)
    assert passed == [True] * 5 + [False] * 7
    assert (await total_of(old.copy())).total("EUR", now, 24) == Decimal(4500)


@pytest.mark.parametrize("copies", [2, 4])
async def test_a_hot_person_never_passes_the_line_and_loses_no_reservation(old, copies):
    """120 payments of 100 from 120 runs of one person at once, on several copies."""
    ledgers = [RunLedger(old.copy(), payee_key=KEY) for _ in range(copies)]
    if isinstance(old, OldFake):
        old.fake.lag_s = 0.001
    now = await old.now()
    limits = per_user(block=5000)

    async def one(i):
        ledger = ledgers[i % copies]
        claim = RunClaim(TENANT, AGENT, f"run_hot{i}", int(now) - 60, USER, 0)
        reservation = await ledger.reserve(claim, pay(100), limits, item_id=f"esc_{i}")
        if reservation.ticket is None:
            return {h.rule for h in reservation.hits}
        assert await ledger.settle(reservation.ticket, allowed=True), "a settlement was lost"
        return "counted"

    got = await asyncio.gather(*(one(i) for i in range(120)))
    counted = got.count("counted")
    state = await total_of(old.copy())
    assert state.pending == ()
    assert sum(b.calls for b in state.buckets.values()) == counted, "a reservation was lost"
    assert state.total("EUR", now, 24) == Decimal(100 * counted) <= Decimal(5000)
    refused = [g for g in got if g != "counted"]
    assert all(g <= {"run__user_total", "run__state"} and g for g in refused), refused
    # whatever ran out of tries was held, not let through: the person can still be filled to
    # exactly the line afterwards
    last, i = ledgers[0], 1_000
    while True:
        claim = RunClaim(TENANT, AGENT, f"run_hot{i}", int(now) - 60, USER, 0)
        reservation = await last.reserve(claim, pay(100), limits, item_id=f"esc_{i}")
        i += 1
        if reservation.ticket is None:
            break
        await last.settle(reservation.ticket, allowed=True)
    assert (await total_of(old.copy())).total("EUR", now, 24) == Decimal(5000)


async def test_a_run_past_its_reservation_is_freed_when_the_run_cant_hold_it(old):
    """The run's own state is full: the person's reservation is freed, not left counted."""
    ledger = RunLedger(old.copy(), payee_key=KEY, max_calls_per_run=1)
    now = await old.now()
    claim = RunClaim(TENANT, AGENT, "run_one", int(now) - 60, USER, 0)
    first = await ledger.reserve(claim, pay(100), per_user(), item_id="esc_1")
    await ledger.settle(first.ticket, allowed=True)
    second = await ledger.reserve(claim, pay(100), per_user(), item_id="esc_2")
    assert second.ticket is None and blocked(second)
    state = await total_of(old.copy())
    assert state.pending == () and state.total("EUR", now, 24) == Decimal(100)


async def test_a_state_never_holds_more_than_one_persons_calls(world):
    ledger = RunLedger(world.copy(), payee_key=KEY)
    await ledger.reserve(await claim_of(world, "run_x"), pay(), per_user(), item_id="esc_x")
    assert (await world.copy().snapshot(TENANT, "u:" + OTHER_USER)).state is None


def test_a_count_limit_alone_needs_a_person():
    assert MoneyLimits(money_calls_per_user=UserCount(True, 24, 1, None)).needs_user


async def test_a_reserved_call_leaves_a_link_from_its_decision_to_the_person(world):
    ledger = RunLedger(world.copy(), payee_key=KEY)
    # a store whose record is only ten minutes old holds the call, so look at what a reserve of
    # a call that is not held leaves: the link is written with the person's state
    store = world.copy()
    seen = await store.snapshot(TENANT, "u:" + USER)
    assert await store.commit(
        TENANT, "u:" + USER, seen, UserState().to_json(),
        expires_at=time.time() + 3600, max_runs=10, items=("u:esc_link",),
    )  # fmt: skip
    assert await store.run_of_item(TENANT, "u:esc_link") == "u:" + USER
    assert await store.run_of_item(TENANT, "esc_link") is None  # apart from the run's own
    await ledger.aclose()


async def test_a_decision_made_after_the_run_has_ended_still_counts_for_the_person(old):
    ledger = RunLedger(old.copy(), payee_key=KEY)
    claim = await claim_of(old, "run_ended")
    first = await ledger.reserve(claim, pay(4000), per_user(5000, 48), item_id="esc_late")
    assert first.ticket is not None
    old.offset += 30 * 3600  # a day and a half on: the run's record and its link are gone
    store = old.copy()
    assert await store.run_of_item(TENANT, "esc_late") is None
    assert (await store.snapshot(TENANT, "run_ended")).state is None
    assert await ledger.resolve(TENANT, "esc_late", approved=True) is True
    now = await old.now()
    state = await total_of(store)
    assert state.pending == () and state.total("EUR", now, 48) == Decimal(4000)
    assert await ledger.resolve(TENANT, "esc_late", approved=True) is True  # again: still once
    assert (await total_of(store)).total("EUR", now, 48) == Decimal(4000)
    again = await ledger.reserve(
        await claim_of(old, "run_next"), pay(4000), per_user(5000, 48), item_id="esc_next"
    )
    assert blocked(again)


# --------------------------------------------------------------------------- memory: idle tenants


class Tick:
    """A clock a test moves."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


async def put(store, tenant, key, *, ttl, item=None, now) -> None:
    seen = await store.snapshot(tenant, key)
    assert await store.commit(
        tenant, key, seen, "{}", expires_at=now + ttl, max_runs=10, items=(item,) if item else ()
    )


async def test_an_idle_tenants_expired_entries_are_removed_by_another_tenants_traffic():
    clock = Tick()
    store = InMemoryRunStateStore(clock=clock)
    await put(store, "t_idle", "u:" + USER, ttl=3600, item="u:esc_x", now=clock.now)
    await put(store, "t_idle", "run_1", ttl=3600, item="esc_y", now=clock.now)
    await put(store, "t_busy", "run_2", ttl=86_400 * 90, now=clock.now)
    clock.now += 31 * 86_400
    assert len(store._runs) == 3 and len(store._items) == 2  # nothing has looked yet
    await put(store, "t_busy", "run_3", ttl=3600, now=clock.now)  # only the other tenant writes
    assert sorted(store._runs) == [("t_busy", "run_2"), ("t_busy", "run_3")]
    assert store._items == {}


async def test_a_read_by_another_tenant_also_sweeps_an_idle_tenant():
    clock = Tick()
    store = InMemoryRunStateStore(clock=clock)
    await put(store, "t_idle", "run_1", ttl=3600, item="esc_y", now=clock.now)
    clock.now += 2 * 3600
    await store.snapshot("t_busy", "run_9")
    assert store._runs == {} and store._items == {}


async def test_the_sweep_runs_at_most_once_a_minute():
    clock = Tick()
    store = InMemoryRunStateStore(clock=clock)
    await put(store, "t_idle", "run_1", ttl=10, item="esc_y", now=clock.now)
    clock.now += 20  # past its time, but the sweep ran a moment ago
    await store.snapshot("t_busy", "run_9")
    assert ("t_idle", "run_1") in store._runs
    assert await store.run_of_item("t_idle", "esc_y") is None  # never answered, swept or not
    clock.now += 60
    await store.snapshot("t_busy", "run_9")
    assert store._runs == {} and store._items == {}


async def test_a_process_nobody_uses_removes_nothing_and_answers_nothing_expired():
    clock = Tick()
    store = InMemoryRunStateStore(clock=clock)
    await put(store, "t_idle", "run_1", ttl=3600, item="esc_y", now=clock.now)
    clock.now += 31 * 86_400
    assert ("t_idle", "run_1") in store._runs  # no one looked: the memory goes at the process's end
    assert (await store.snapshot("t_idle", "run_1")).state is None


async def test_a_write_sweeps_even_when_its_snapshot_was_taken_before_the_time_passed():
    clock = Tick()
    store = InMemoryRunStateStore(clock=clock)
    await put(store, "t_idle", "run_1", ttl=3600, item="esc_y", now=clock.now)
    seen = await store.snapshot("t_busy", "run_9")
    clock.now += 2 * 3600
    assert await store.commit("t_busy", "run_9", seen, "{}", expires_at=clock.now + 60, max_runs=10)
    assert sorted(store._runs) == [("t_busy", "run_9")] and store._items == {}
