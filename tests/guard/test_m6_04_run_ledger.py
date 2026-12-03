"""M6-04 step 2: the run ledger over the in-memory store. Offline.

**The rule everything here holds:** a limit over a run is never passed by calls the ledger was
asked about, and whatever it can't know, it holds (``run__state``)."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from decimal import Decimal

import pytest

from guardrail_engine.deterministic.money import (
    AmountPerCall,
    HeldStep,
    MoneyEffect,
    MoneyLimits,
    RunCount,
    RunTotal,
    limit_hits,
    merged,
    normalise_payee,
)
from guardrail_engine.deterministic.rules import DeterministicAction as Action
from guardrail_engine.deterministic.run_state import RunClaim, RunState
from guardrail_engine.guard.run_ledger import (
    CLOCK_SKEW_S,
    InMemoryRunStateStore,
    RunLedger,
    RunStateUnavailable,
)

TENANT, AGENT, OTHER_AGENT = "t_acmeins", "ag_claims0001", "ag_billing002"
KEY = b"a test payee key of thirty-two bytes."
BEGAN = 1_800_000_000.0
D = Decimal


class Clock:
    def __init__(self, now: float = BEGAN) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Kit:
    def __init__(self, store=None, **ledger) -> None:
        self.clock = Clock()
        self.store = store or InMemoryRunStateStore(clock=self.clock)
        self.clock.now = BEGAN + 600  # ten minutes after the store's record began
        self.ledger = RunLedger(self.store, payee_key=KEY, **ledger)
        self._items = 0

    def claim(self, run="run_1", *, agent=AGENT, started=BEGAN + 100, tenant=TENANT) -> RunClaim:
        return RunClaim(tenant, agent, run, int(started))

    async def reserve(self, limits, effect="default", *, claim=None, item=None, **kwargs):
        self._items += 1
        return await self.ledger.reserve(
            claim if claim is not None else self.claim(),
            pay(900) if effect == "default" else effect,
            limits,
            item_id=item or f"esc_{self._items:04d}",
            **kwargs,
        )

    async def call(self, limits, effect="default", *, claim=None, **kwargs) -> str:
        """One call that the rest of the check allows: reserved, then settled. What it got."""
        reservation = await self.reserve(limits, effect, claim=claim, **kwargs)
        action = decision(reservation.hits)
        if reservation.ticket is not None and action == "allow":
            assert await self.ledger.settle(reservation.ticket, allowed=True)
        return action

    async def state(self, claim=None) -> RunState | None:
        claim = claim or self.claim()
        seen = await self.store.snapshot(claim.tenant_id, claim.run_id)
        return None if seen.state is None else RunState.from_json(seen.state)


def pay(amount, payee="GB29 NWBK 6016 1331 9268 19", currency="EUR", effect="payment"):
    amount = None if amount is None else D(str(amount))
    named = None if payee is None else normalise_payee(payee)
    return MoneyEffect(effect, currency, amount, named is not None, named)


def decision(hits) -> str:
    actions = {h.action for h in hits}
    if Action.BLOCK in actions:
        return "block"
    return "escalate" if Action.ESCALATE in actions else "allow"


def rules(reservation) -> dict[str, str]:
    return {h.rule: h.action.value for h in reservation.hits}


def total(block=None, escalate=None, *, enforce=True, unlisted=Action.BLOCK, currency="EUR"):
    lines = {currency: tuple(None if v is None else D(v) for v in (escalate, block))}
    return MoneyLimits(total_per_run=RunTotal(enforce, lines, unlisted))


def calls(escalate=None, block=None, *, enforce=True):
    return MoneyLimits(money_calls=RunCount(enforce, escalate, block))


def payees(escalate=None, block=None):
    return MoneyLimits(payees=RunCount(True, escalate, block))


HELD = MoneyLimits(held_step=HeldStep(True, Action.ESCALATE))
ANY = total(block=10**9)


# --------------------------------------------------------------------------- the limits


async def test_many_small_transfers_are_held_by_the_runs_total_and_by_no_line_on_one_call():
    """The design's made-up case: twenty payments of 900, a line of 1,000 on one and of 5,000
    on the run. Five pass (4,500) and fifteen are held."""
    one = MoneyLimits(amount_per_call=AmountPerCall(True, {"EUR": (None, D(1000))}, Action.BLOCK))
    both = replace(total(block=5000), amount_per_call=one.amount_per_call)
    assert [decision(limit_hits(one, pay(900))) for _ in range(20)] == ["allow"] * 20
    kit = Kit()
    got = [await kit.call(both) for _ in range(20)]
    assert got == ["allow"] * 5 + ["block"] * 15
    assert (await kit.state()).total("EUR") == D(4500)


async def test_split_over_four_runs_all_twenty_pass_which_a_limit_per_run_cannot_see():
    kit = Kit()
    got = [await kit.call(total(block=5000), claim=kit.claim(f"run_{i % 4}")) for i in range(20)]
    assert got == ["allow"] * 20


async def test_a_line_is_crossed_by_going_over_it_and_amounts_are_exact():
    kit = Kit()
    limits = total(escalate="0.3", block="1000000000000000")
    assert await kit.call(limits, pay("0.1")) == "allow"
    assert await kit.call(limits, pay("0.2")) == "allow"  # 0.3 exactly, not 0.30000000000000004
    assert await kit.call(limits, pay("0.00000001")) == "escalate"
    # at the top of the range, one step of the smallest amount over the line, and no earlier
    big = Kit()
    assert await big.call(limits, pay("999999999999999.99999999")) == "escalate"
    assert await big.call(limits, pay("0.00000001")) == "escalate"
    assert (await big.state()).total("EUR") == D("1000000000000000")
    assert await big.call(limits, pay("0.00000001")) == "block"


async def test_totals_are_kept_for_each_currency_and_one_without_a_line_is_held():
    kit = Kit()
    limits = total(block=1000)
    assert await kit.call(limits, pay(800)) == "allow"
    unlisted = await kit.reserve(limits, pay(1, currency="JPY"))
    assert rules(unlisted) == {"run__currency": "block"} and unlisted.ticket is None
    soft = total(block=1000, unlisted=Action.ESCALATE)
    assert rules(await kit.reserve(soft, pay(1, currency="JPY"))) == {"run__currency": "escalate"}


def test_two_limits_that_find_no_line_for_a_currency_make_one_hit_the_stricter():
    per_call = AmountPerCall(True, {"EUR": (None, D(1))}, Action.ESCALATE)
    both = replace(total(block=5), amount_per_call=per_call)
    from guardrail_engine.deterministic.run_state import judge_history

    effect = pay(1, currency="JPY")
    hits = merged(
        limit_hits(both, effect) + judge_history(both, effect, None, RunState(AGENT, 1), held=False)
    )
    assert [(h.rule, h.action.value) for h in hits] == [("run__currency", "block")]
    logged = replace(both, total_per_run=replace(both.total_per_run, enforce=False))
    hits = merged(
        limit_hits(logged, effect)
        + judge_history(logged, effect, None, RunState(AGENT, 1), held=False)
    )
    assert [(h.action.value, h.would_be) for h in hits] == [("escalate", None)]


async def test_the_count_of_money_calls_takes_in_changes_that_name_no_amount():
    kit = Kit()
    change = pay(None, effect="payment_change")
    got = [await kit.call(calls(block=3), pay(1) if i % 2 else change) for i in range(5)]
    assert got == ["allow"] * 3 + ["block"] * 2


async def test_distinct_payees_are_counted_however_one_is_written():
    kit = Kit()
    ibans = ("GB29 NWBK 6016 1331 9268 19", "gb29nwbk60161331926819", "GB29NWBK 60161331926819")
    for written in (
        *ibans,
        "Acme  Ltd",
        "acme ltd",
        "\uff21\uff23\uff2d\uff25\u3000\uff2c\uff34\uff24",
    ):
        assert await kit.call(payees(block=2), pay(1, written)) == "allow", written
    assert len((await kit.state()).payees) == 2
    assert await kit.call(payees(block=2), pay(1, "Someone Else")) == "block"
    assert await kit.call(payees(block=2), pay(1, ibans[0])) == "allow"
    assert await kit.call(payees(block=2), pay(1, None, effect="payment_change")) == "allow"


async def test_a_run_keeps_no_payee_in_the_clear_and_no_amount_of_a_counted_call():
    kit = Kit()
    await kit.call(total(block=10**6), pay("1234.56", "Mallory Payments Ltd"))
    await kit.call(total(block=10**6), pay("1000.01", "Mallory Payments Ltd"))
    kept = (await kit.store.snapshot(TENANT, "run_1")).state
    assert "mallory" not in kept.lower() and "1234.56" not in kept and "1000.01" not in kept
    assert "2234.57" in kept
    reserved = await kit.reserve(total(block=10**6), pay("77.77", "Mallory Payments Ltd"))
    assert "77.77" in (await kit.store.snapshot(TENANT, "run_1")).state  # until it is decided
    await kit.ledger.settle(reserved.ticket, allowed=True)
    assert "77.77" not in (await kit.store.snapshot(TENANT, "run_1")).state


async def test_the_same_payee_hashes_differently_by_tenant_and_by_key():
    ledger = Kit().ledger
    other = RunLedger(InMemoryRunStateStore(), payee_key=b"x" * 32)
    mine = ledger._payee_hash(TENANT, "acme ltd")
    assert len({mine, ledger._payee_hash("t_otherco", "acme ltd"),
                other._payee_hash(TENANT, "acme ltd")}) == 3  # fmt: skip
    assert "payee key" not in repr(ledger) and KEY.decode() not in repr(ledger)


@pytest.mark.parametrize("key", [b"", b"short", b"x" * 31])
def test_a_short_payee_key_is_refused(key):
    with pytest.raises(ValueError):
        RunLedger(InMemoryRunStateStore(), payee_key=key)


# --------------------------------------------------------------------------- reserve and settle


async def test_a_reserved_call_counts_until_it_is_settled_and_a_freed_one_does_not():
    kit = Kit()
    limits = total(block=1000)
    first = await kit.reserve(limits, pay(600))
    assert first.ticket is not None and first.hits == ()
    assert rules(await kit.reserve(limits, pay(600))) == {"run__total_amount": "block"}
    assert await kit.ledger.settle(first.ticket, allowed=False)
    second = await kit.reserve(limits, pay(600))
    assert second.hits == ()
    assert await kit.ledger.settle(second.ticket, allowed=True)
    assert (await kit.state()).entries == 1


async def test_settling_twice_counts_once_and_a_late_settle_cannot_undo():
    kit = Kit()
    one = await kit.reserve(ANY, pay(10))
    for allowed in (True, True, False):
        assert await kit.ledger.settle(one.ticket, allowed=allowed)
    state = await kit.state()
    assert (state.calls, state.total("EUR"), state.pending) == (1, D(10), ())


async def test_a_blocked_call_and_one_something_else_blocked_reserve_nothing():
    kit = Kit()
    assert (await kit.reserve(total(block=1), pay(5))).ticket is None
    held = await kit.reserve(total(block=100), pay(5), hold=False)
    assert held.ticket is None and held.hits == ()
    assert await kit.state() is None


async def test_a_logged_limit_reserves_and_counts_like_an_enforced_one():
    kit = Kit()
    limits = total(block=1000, enforce=False)
    got = [await kit.call(limits, pay(600)) for _ in range(3)]
    assert got == ["allow"] * 3 and (await kit.state()).total("EUR") == D(1800)
    logged = await kit.reserve(limits, pay(1))
    assert [(h.rule, h.action.value, h.would_be.value) for h in logged.hits] == [
        ("run__total_amount", "log", "block")
    ]


async def test_an_unreadable_call_that_only_logging_lets_through_is_counted_as_a_call():
    kit = Kit()
    limits = calls(block=2, enforce=False)
    for _ in range(2):
        await kit.call(limits, None)
    assert (await kit.state()).calls == 2


# --------------------------------------------------------------------------- a person decides


@pytest.mark.parametrize(("approved", "counted"), [(True, 1), (False, 0)])
async def test_an_escalated_call_counts_until_a_person_decides_once(approved, counted):
    kit = Kit()
    await kit.reserve(total(escalate=1), pay(5), item="esc_held")
    assert (await kit.state()).total("EUR") == D(5)  # undecided: counted
    for _ in range(3):
        assert await kit.ledger.resolve(TENANT, "esc_held", approved=approved)
    state = await kit.state()
    assert (state.calls, len(state.pending)) == (counted, 0)
    assert state.total("EUR") == D(5 * counted)
    # a different decision afterwards changes nothing: the first was the decision
    assert await kit.ledger.resolve(TENANT, "esc_held", approved=not approved)
    assert (await kit.state()).calls == counted


async def test_a_decision_on_an_item_no_run_holds_is_nothing():
    kit = Kit()
    await kit.call(ANY)
    assert not await kit.ledger.resolve(TENANT, "esc_other", approved=True)
    assert not await kit.ledger.resolve("t_otherco", "esc_0001", approved=True)


async def test_two_checks_under_one_item_are_both_decided_by_its_one_decision():
    kit = Kit()
    for _ in range(2):
        await kit.reserve(ANY, pay(5), item="esc_same")
    await kit.ledger.resolve(TENANT, "esc_same", approved=True)
    assert (await kit.state()).calls == 2


class Breaks(InMemoryRunStateStore):
    """Fails the operations named in ``failing``; ``hangs`` never answers them."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.failing: set[str] = set()
        self.hangs: set[str] = set()

    async def _maybe(self, name):
        if name in self.hangs:
            await asyncio.Event().wait()
        if name in self.failing:
            raise ConnectionError("redis://:hunter2@store.internal refused")

    async def snapshot(self, *args):
        await self._maybe("snapshot")
        return await super().snapshot(*args)

    async def commit(self, *args, **kwargs):
        await self._maybe("commit")
        return await super().commit(*args, **kwargs)

    async def run_of_item(self, *args):
        await self._maybe("run_of_item")
        return await super().run_of_item(*args)


def broken(**ledger) -> tuple[Kit, Breaks]:
    kit = Kit()
    store = Breaks(clock=kit.clock)
    store._since = BEGAN
    kit.store = store
    kit.ledger = RunLedger(store, payee_key=KEY, store_timeout_s=0.05, **ledger)
    return kit, store


async def retried(ledger: RunLedger) -> None:
    """The round of writing the held steps owed, if one is under way, is over."""
    while ledger._retrying is not None:
        await asyncio.sleep(0)


@pytest.mark.parametrize("what", ["run_of_item", "snapshot", "commit"])
@pytest.mark.parametrize("approved", [True, False])
async def test_a_decision_that_cannot_be_told_stays_counted_and_telling_it_later_counts_once(
    what, approved
):
    kit, store = broken()
    await kit.reserve(total(escalate=1), pay(5), item="esc_held")
    store.failing = {what}
    with pytest.raises(RunStateUnavailable) as failed:
        await kit.ledger.resolve(TENANT, "esc_held", approved=approved)
    assert "hunter2" not in str(failed.value)
    store.failing = set()
    state = await kit.state()
    assert len(state.pending) == 1 and state.total("EUR") == D(5)  # still counted
    for _ in range(2):
        assert await kit.ledger.resolve(TENANT, "esc_held", approved=approved)
    state = await kit.state()
    assert (state.calls, state.pending) == (int(approved), ())
    assert state.total("EUR") == D(5 * int(approved))


@pytest.mark.parametrize("allowed", [True, False])
async def test_a_settlement_that_cannot_be_written_leaves_the_call_counted(allowed):
    kit, store = broken()
    reservation = await kit.reserve(total(block=1000), pay(600))
    store.failing = {"commit"}
    assert not await kit.ledger.settle(reservation.ticket, allowed=allowed)
    store.failing = set()
    assert rules(await kit.reserve(total(block=1000), pay(600))) == {"run__total_amount": "block"}


# --------------------------------------------------------------------------- failing closed


async def state_rule(kit, claim, limits=ANY, **kwargs) -> dict[str, str]:
    reservation = await kit.ledger.reserve(claim, pay(1), limits, item_id="esc_x", **kwargs)
    assert reservation.ticket is None
    return rules(reservation)


async def test_a_call_with_no_run_is_held():
    assert await state_rule(Kit(), None) == {"run__state": "block"}


@pytest.mark.parametrize(
    ("started", "now"),
    [
        (BEGAN - 1, BEGAN + 600),  # began before the store's record did
        (BEGAN, BEGAN + 600),
        (BEGAN + CLOCK_SKEW_S - 1, BEGAN + 600),  # or within the clock allowance of it
        (BEGAN + 600 + CLOCK_SKEW_S + 1, BEGAN + 600),  # said to start in the future
        (BEGAN + 100, BEGAN + 100 + 86_400),  # past its lifetime
    ],
    ids=["before the store", "with it", "just after it", "in the future", "past its life"],
)
async def test_a_run_that_could_have_a_past_the_store_lacks_is_held(started, now):
    kit = Kit()
    kit.clock.now = now
    assert await state_rule(kit, kit.claim(started=started)) == {"run__state": "block"}


async def test_the_edges_of_what_is_trusted():
    kit = Kit()
    for run, started in (("run_a", BEGAN + CLOCK_SKEW_S), ("run_b", BEGAN + 600 + CLOCK_SKEW_S)):
        assert await kit.call(ANY, claim=kit.claim(run, started=started)) == "allow", run
    kit.clock.now = BEGAN + CLOCK_SKEW_S + 86_399
    assert await kit.call(ANY, claim=kit.claim("run_a", started=BEGAN + CLOCK_SKEW_S)) == "allow"


@pytest.mark.parametrize(
    "wrong", [{"agent": OTHER_AGENT}, {"started": BEGAN + 101}], ids=["agent", "start"]
)
async def test_a_run_belongs_to_one_agent_and_has_one_start(wrong):
    kit = Kit()
    assert await kit.call(ANY) == "allow"
    assert await state_rule(kit, kit.claim(**wrong)) == {"run__state": "block"}
    assert (await kit.state()).entries == 1 and await kit.call(ANY) == "allow"


async def test_the_same_run_id_under_another_tenant_is_another_run():
    kit = Kit()
    assert await kit.call(total(block=1000), pay(900)) == "allow"
    theirs = kit.claim(tenant="t_otherco", agent=OTHER_AGENT)
    assert await kit.call(total(block=1000), pay(900), claim=theirs) == "allow"


async def test_what_a_tenant_chose_for_a_missing_run_is_what_a_missing_run_takes():
    kit = Kit()
    soft = replace(ANY, missing_run=Action.ESCALATE)
    assert await state_rule(kit, None, soft) == {"run__state": "escalate"}
    logged = replace(total(block=5, enforce=False), missing_run=Action.BLOCK)
    [hit] = (await kit.ledger.reserve(None, pay(1), logged, item_id="esc_y")).hits
    assert (hit.rule, hit.action.value, hit.would_be.value) == ("run__state", "log", "block")


async def test_a_run_full_of_calls_blocks_whatever_the_tenant_chose():
    kit = Kit(max_calls_per_run=3)
    soft = replace(ANY, missing_run=Action.ESCALATE)
    assert [await kit.call(soft) for _ in range(4)] == ["allow"] * 3 + ["block"]
    assert rules(await kit.reserve(soft)) == {"run__state": "block"}
    logged = total(block=10**9, enforce=False)
    reservation = await kit.reserve(logged)
    assert [h.action.value for h in reservation.hits] == ["log"] and reservation.ticket is None


async def test_a_tenant_at_the_most_runs_gets_no_new_one_and_no_live_run_is_dropped():
    kit = Kit(max_runs_per_tenant=2, lifetime_s=1_000)
    for run in ("run_a", "run_b"):
        assert await kit.call(ANY, claim=kit.claim(run)) == "allow"
    assert await state_rule(kit, kit.claim("run_c", started=BEGAN + 500)) == {"run__state": "block"}
    for run in ("run_a", "run_b"):
        assert await kit.call(ANY, claim=kit.claim(run)) == "allow"
    theirs = kit.claim("run_z", tenant="t_otherco")
    assert await kit.call(ANY, claim=theirs) == "allow"
    kit.clock.now = BEGAN + 100 + 1_000 + CLOCK_SKEW_S  # the two are past their lives
    assert await kit.call(ANY, claim=kit.claim("run_c", started=BEGAN + 500)) == "allow"


async def test_an_expired_run_is_never_taken_for_a_new_one():
    kit = Kit(lifetime_s=1_000)
    assert await kit.call(total(block=1000), pay(900)) == "allow"
    for now in (BEGAN + 1_100, BEGAN + 1_100 + CLOCK_SKEW_S + 1, BEGAN + 10**6):
        kit.clock.now = now
        assert await state_rule(kit, kit.claim(), total(block=1000)) == {"run__state": "block"}


async def test_a_store_that_may_have_lost_something_holds_every_run_begun_before():
    kit = Kit()
    assert await kit.call(ANY) == "allow"
    kit.clock.now = BEGAN + 700
    kit.store._begin()  # as after a restart
    assert await state_rule(kit, kit.claim()) == {"run__state": "block"}
    kit.clock.now = BEGAN + 800
    fresh = kit.claim("run_2", started=BEGAN + 700 + CLOCK_SKEW_S)
    assert await kit.call(ANY, claim=fresh) == "allow"


@pytest.mark.parametrize("how", ["failing", "hangs"])
@pytest.mark.parametrize("what", ["snapshot", "commit"])
async def test_a_store_that_cannot_be_reached_holds_the_call(how, what, caplog):
    kit, store = broken()
    setattr(store, how, {what})
    with caplog.at_level(logging.DEBUG):
        assert await state_rule(kit, kit.claim()) == {"run__state": "block"}
    assert "hunter2" not in caplog.text


@pytest.mark.parametrize(
    "state",
    ["", "{}", "[]", "not json", '{"v":2}', '{"v":1,"agent":"ag_claims0001"}'],
)
async def test_a_state_that_cannot_be_read_is_not_an_empty_one(state):
    kit = Kit()
    await kit.call(ANY)
    kit.store._runs[(TENANT, "run_1")] = (state, 1, BEGAN + 10**6)
    assert await state_rule(kit, kit.claim()) == {"run__state": "block"}


def test_a_state_reads_back_as_it_was_written():
    written = RunState(AGENT, 5, held=True, calls=2, totals={"EUR": D("1.50000001")})
    assert RunState.from_json(written.to_json()) == written
    assert json.loads(written.to_json())["totals"] == {"EUR": "1.50000001"}


# --------------------------------------------------------------------------- at once


async def test_calls_made_at_once_cannot_both_fit_under_one_limit():
    kit = Kit()
    got = await asyncio.gather(*(kit.call(total(block=5000), pay(900)) for _ in range(40)))
    assert sorted(got) == ["allow"] * 5 + ["block"] * 35
    assert (await kit.state()).total("EUR") == D(4500)


class Slow(InMemoryRunStateStore):
    """Lets other work in between a read and a write, as a real store does."""

    conflicts = 0

    async def snapshot(self, *args):
        seen = await super().snapshot(*args)
        for _ in range(3):
            await asyncio.sleep(0)
        return seen

    async def commit(self, *args, **kwargs):
        await asyncio.sleep(0)
        written = await super().commit(*args, **kwargs)
        self.conflicts += not written
        return written


async def test_one_process_makes_a_runs_calls_take_turns_so_none_is_held_for_their_own_sake():
    """Without the turns they would find the state changed again and again, and a busy run's
    payments would be held with room to spare."""
    clock = Clock()
    store = Slow(clock=clock)
    clock.now = BEGAN + 600
    ledger = RunLedger(store, payee_key=KEY, attempts=3)
    claim = RunClaim(TENANT, AGENT, "run_busy", int(BEGAN + 100))

    async def one(i):
        reservation = await ledger.reserve(claim, pay(1), ANY, item_id=f"esc_{i}")
        assert reservation.ticket is not None, rules(reservation)
        assert await ledger.settle(reservation.ticket, allowed=True)

    await asyncio.gather(*(one(i) for i in range(40)))
    assert store.conflicts == 0
    state = RunState.from_json((await store.snapshot(TENANT, "run_busy")).state)
    assert (state.calls, state.pending) == (40, ())


async def test_copies_that_share_a_store_never_pass_a_limit_and_lose_no_reservation():
    clock = Clock()
    store = Slow(clock=clock)
    clock.now = BEGAN + 600
    copies = [RunLedger(store, payee_key=KEY) for _ in range(4)]
    claim = RunClaim(TENANT, AGENT, "run_hot", int(BEGAN + 100))
    limits = total(block=5000)

    async def one(i):
        ledger = copies[i % 4]
        reservation = await ledger.reserve(claim, pay(100), limits, item_id=f"esc_{i}")
        if reservation.ticket is None:
            return rules(reservation)
        assert await ledger.settle(reservation.ticket, allowed=True)
        return "counted"

    got = await asyncio.gather(*(one(i) for i in range(80)))
    counted = got.count("counted")
    state = RunState.from_json((await store.snapshot(TENANT, "run_hot")).state)
    assert store.conflicts > 0, "the copies did meet"
    assert state.total("EUR") == D(100 * counted) <= D(5000), "none lost, none passed"
    assert state.pending == () and state.calls == counted
    # what was refused was refused for the limit, or because the tries ran out
    refused = [g for g in got if g != "counted"]
    assert all(set(g) <= {"run__total_amount", "run__state"} for g in refused), refused


async def test_when_the_tries_run_out_the_call_is_held_never_judged_on_old_state():
    class Contended(InMemoryRunStateStore):
        commits = 0

        async def commit(self, *args, **kwargs):
            self.commits += 1
            return False  # always changed since it was read

    clock = Clock()
    store = Contended(clock=clock)
    clock.now = BEGAN + 600
    ledger = RunLedger(store, payee_key=KEY, attempts=5)
    claim = RunClaim(TENANT, AGENT, "run_1", int(BEGAN + 100))
    reservation = await ledger.reserve(claim, pay(1), ANY, item_id="esc_1")
    assert (rules(reservation), reservation.ticket) == ({"run__state": "block"}, None)
    assert store.commits == 5
    assert ledger._turns == {}


async def test_a_call_cancelled_while_it_waits_its_turn_leaves_no_lock_behind():
    kit, store = broken()
    store.hangs = {"snapshot"}
    kit.ledger._timeout_s = 5
    first = asyncio.ensure_future(kit.reserve(ANY))
    second = asyncio.ensure_future(kit.reserve(ANY))
    await asyncio.sleep(0.01)
    second.cancel()
    first.cancel()
    await asyncio.gather(first, second, return_exceptions=True)
    assert kit.ledger._turns == {}


# --------------------------------------------------------------------------- the held step


async def test_after_a_held_step_every_money_call_of_the_run_takes_the_action():
    kit = Kit()
    assert await kit.call(HELD) == "allow"
    await kit.ledger.mark_held(kit.claim())
    assert rules(await kit.reserve(HELD)) == {"run__held_step": "escalate"}
    assert rules(await kit.reserve(HELD)) == {"run__held_step": "escalate"}
    assert await kit.call(HELD, claim=kit.claim("run_2")) == "allow"


async def test_a_run_may_be_marked_before_its_first_money_call():
    kit = Kit()
    await kit.ledger.mark_held(kit.claim())
    assert rules(await kit.reserve(HELD)) == {"run__held_step": "escalate"}


@pytest.mark.parametrize(
    "wrong", [{"agent": OTHER_AGENT}, {"started": BEGAN + 101}], ids=["agent", "start"]
)
async def test_another_agents_claim_marks_nothing(wrong):
    kit = Kit()
    assert await kit.call(HELD) == "allow"
    await kit.ledger.mark_held(kit.claim(**wrong))
    assert await kit.call(HELD) == "allow" and kit.ledger._unwritten == {}


async def test_a_mark_that_cannot_be_written_holds_here_and_is_written_with_the_next_call():
    kit, store = broken()
    other_copy = RunLedger(store, payee_key=KEY)
    store.failing = {"commit"}
    await kit.ledger.mark_held(kit.claim())
    store.failing = set()
    # a gap that is stated: another copy can't see a mark that isn't written
    assert not (await kit.state() or RunState(AGENT, 0)).held
    here = await kit.reserve(HELD)
    assert rules(here) == {"run__held_step": "escalate"} and kit.ledger._unwritten == {}
    there = await other_copy.reserve(kit.claim(), pay(1), HELD, item_id="esc_other")
    assert rules(there) == {"run__held_step": "escalate"}


async def test_a_mark_for_a_run_no_call_can_pass_is_not_kept_waiting():
    kit, _store = broken()
    await kit.ledger.mark_held(kit.claim(started=BEGAN - 100))
    assert kit.ledger._unwritten == {}


async def test_past_the_most_marks_it_can_keep_a_run_that_could_be_dropped_is_held(monkeypatch):
    monkeypatch.setattr("guardrail_engine.guard.run_ledger.MAX_UNWRITTEN_MARKS", 2)
    kit, store = broken()
    store.failing = {"commit", "snapshot"}
    for i in range(3):
        await kit.ledger.mark_held(kit.claim(f"run_{i}"))
    assert len(kit.ledger._unwritten) == 2
    store.failing = set()
    assert rules(await kit.reserve(HELD, claim=kit.claim("run_never_marked"))) == {
        "run__held_step": "escalate"
    }
    await retried(kit.ledger)


async def test_after_an_outage_and_a_week_nothing_is_still_held_or_kept(monkeypatch):
    """Marks made during an outage don't outlive their runs: a week on, they take no room and
    a run that was never held isn't held."""
    monkeypatch.setattr("guardrail_engine.guard.run_ledger.MAX_UNWRITTEN_MARKS", 5)
    kit, store = broken()
    store.failing = {"commit", "snapshot"}
    for i in range(7):  # five kept, two with no room
        await kit.ledger.mark_held(kit.claim(f"run_{i}"))
    assert len(kit.ledger._unwritten) == 5 and list(kit.ledger._lost) == [TENANT]
    store.failing = set()
    kit.clock.now += 7 * 86_400
    fresh = kit.claim("run_fresh", started=kit.clock.now - 10)
    assert await kit.call(HELD, claim=fresh) == "allow"
    await retried(kit.ledger)
    assert kit.ledger._unwritten == {} and kit.ledger._lost == {}
    assert not (await kit.state(fresh)).held


async def test_a_dropped_mark_holds_every_run_until_its_own_run_is_past_trusting(monkeypatch):
    """Not until the kept marks are written: the dropped one's run could still pay."""
    monkeypatch.setattr("guardrail_engine.guard.run_ledger.MAX_UNWRITTEN_MARKS", 1)
    kit, store = broken(mark_retry_s=0)
    store.failing = {"commit", "snapshot"}
    kit.clock.now = BEGAN + 5_000
    await kit.ledger.mark_held(kit.claim("run_kept", started=BEGAN + 100))
    await kit.ledger.mark_held(kit.claim("run_dropped_late", started=BEGAN + 4_000))
    await kit.ledger.mark_held(kit.claim("run_dropped_early", started=BEGAN + 200))
    store.failing = set()
    limits = HELD
    # every kept mark can be written now, and a run past the early one's life but not the late
    kit.clock.now = BEGAN + 200 + 86_400
    other = kit.claim("run_other", started=BEGAN + 3_000)
    assert rules(await kit.reserve(limits, claim=other)) == {"run__held_step": "escalate"}
    await retried(kit.ledger)
    assert kit.ledger._unwritten == {}
    assert rules(await kit.reserve(limits, claim=kit.claim("run_2", started=BEGAN + 4_000))) == {
        "run__held_step": "escalate"
    }
    kit.clock.now = BEGAN + 4_000 + 86_400  # the latest dropped run is over
    last = kit.claim("run_last", started=kit.clock.now - 10)
    assert await kit.call(limits, claim=last) == "allow"


async def test_a_store_whose_record_started_over_ends_the_hold_on_every_run(monkeypatch):
    monkeypatch.setattr("guardrail_engine.guard.run_ledger.MAX_UNWRITTEN_MARKS", 1)
    kit, store = broken()
    store.failing = {"commit", "snapshot"}
    for i in range(2):
        await kit.ledger.mark_held(kit.claim(f"run_{i}"))
    store.failing = set()
    store._begin()  # every run from before is past trusting now
    kit.clock.now += 100
    fresh = kit.claim("run_fresh", started=kit.clock.now - 10)
    assert await kit.call(HELD, claim=fresh) == "allow"
    await retried(kit.ledger)


@pytest.mark.parametrize("through", ["reserve", "settle", "resolve", "mark"])
async def test_a_mark_still_owed_is_written_once_the_store_answers_again(through):
    """With no further call in its own run, so other copies see it."""
    kit, store = broken(mark_retry_s=0)
    held = await kit.reserve(total(escalate=1), pay(5), claim=kit.claim("run_2"), item="esc_two")
    store.failing = {"commit", "snapshot"}
    await kit.ledger.mark_held(kit.claim())
    store.failing = set()
    assert await kit.state() is None
    if through == "reserve":
        await kit.reserve(HELD, claim=kit.claim("run_3"))
    elif through == "settle":
        await kit.ledger.settle(held.ticket, allowed=False)
    elif through == "resolve":
        await kit.ledger.resolve(TENANT, "esc_two", approved=False)
    else:
        await kit.ledger.mark_held(kit.claim("run_3"))
    await retried(kit.ledger)
    assert (await kit.state()).held and kit.ledger._unwritten == {}


async def test_a_round_ends_at_the_stores_first_failure_and_the_next_waits_its_turn():
    kit, store = broken(mark_retry_s=3_600)
    store.failing = {"commit"}
    for i in range(3):
        await kit.ledger.mark_held(kit.claim(f"run_{i}"))
    await retried(kit.ledger)
    tried = []
    real = kit.ledger._write_mark

    async def counted(claim):
        tried.append(claim.run_id)
        return await real(claim)

    kit.ledger._write_mark = counted
    kit.ledger._retry_at = 0.0
    await kit.reserve(HELD, claim=kit.claim("run_9"), hold=False)
    await retried(kit.ledger)
    assert len(tried) == 1 and len(kit.ledger._unwritten) == 3
    await kit.reserve(HELD, claim=kit.claim("run_9"), hold=False)  # too soon for another
    await retried(kit.ledger)
    assert len(tried) == 1
    store.failing = set()
    kit.ledger._retry_at = 0.0
    await kit.reserve(HELD, claim=kit.claim("run_9"), hold=False)
    await retried(kit.ledger)
    assert kit.ledger._unwritten == {} and len(tried) == 4


async def test_a_mark_a_round_cannot_write_yet_is_tried_by_a_later_one():
    kit, _store = broken(mark_retry_s=0)
    soon = kit.claim("run_ahead", started=kit.clock.now + 100)  # another clock, well ahead
    await kit.ledger.mark_held(soon)
    for _ in range(2):  # two rounds that still can't
        await kit.reserve(HELD, claim=kit.claim("run_other"), hold=False)
        await retried(kit.ledger)
    assert list(kit.ledger._unwritten) == [(TENANT, "run_ahead")]
    kit.clock.now += 100
    await kit.reserve(HELD, claim=kit.claim("run_other"), hold=False)
    await retried(kit.ledger)
    assert kit.ledger._unwritten == {} and (await kit.state(soon)).held


async def test_one_tenants_full_store_does_not_stop_the_other_marks_being_written():
    kit, store = broken(mark_retry_s=0, max_runs_per_tenant=1)
    await kit.reserve(HELD, claim=kit.claim("run_taken"))  # the tenant has all it may
    stranger = kit.claim("run_elsewhere", tenant="t_other0001")
    store.failing = {"commit", "snapshot"}
    await kit.ledger.mark_held(kit.claim("run_no_room"))
    await kit.ledger.mark_held(stranger)
    store.failing = set()
    await kit.reserve(HELD, claim=kit.claim("run_taken"))
    await retried(kit.ledger)
    assert (await kit.state(stranger)).held
    assert list(kit.ledger._unwritten) == [(TENANT, "run_no_room")]


async def test_a_run_that_cannot_be_a_dropped_one_is_neither_held_nor_marked(monkeypatch):
    """Each dropped run started no later than the latest dropped, and is of a tenant that
    lost one."""
    monkeypatch.setattr("guardrail_engine.guard.run_ledger.MAX_UNWRITTEN_MARKS", 2)
    kit, store = broken(mark_retry_s=0)
    store.failing = {"commit", "snapshot"}
    for run, started in (("run_a", 100), ("run_b", 200), ("run_dropped", 300)):
        await kit.ledger.mark_held(kit.claim(run, started=BEGAN + started))
    store.failing = set()
    kit.clock.now = BEGAN + 4_000
    other_copy = RunLedger(store, payee_key=KEY)
    cases = {
        "started after the latest dropped": kit.claim("run_after", started=BEGAN + 301),
        "started well after": kit.claim("run_later", started=BEGAN + 3_300),
        "another tenant's, older": kit.claim(
            "run_theirs", started=BEGAN + 50, tenant="t_other0001"
        ),
    }
    for case, claim in cases.items():
        assert await kit.call(HELD, claim=claim) == "allow", case
        assert not (await kit.state(claim)).held, case
        there = await other_copy.reserve(claim, pay(1), HELD, item_id=f"esc_{claim.run_id}")
        assert rules(there) == {}, case
    could_be = kit.claim("run_unmarked", started=BEGAN + 250)
    assert rules(await kit.reserve(HELD, claim=could_be)) == {"run__held_step": "escalate"}
    assert (await kit.state(could_be)).held, "written down: it may be the dropped one"
    kit.clock.now = BEGAN + 300 + 86_400  # the latest dropped run is over: the window closes
    still_trusted = {
        "started well after": cases["started well after"],
        "another tenant's": kit.claim("run_theirs_2", started=BEGAN + 3_000, tenant="t_other0001"),
    }
    for case, claim in still_trusted.items():
        for copy, ledger in (("here", kit.ledger), ("another", other_copy)):
            item = f"esc_{copy}_{claim.run_id}"
            again = await ledger.reserve(claim, pay(1), HELD, item_id=item)
            assert rules(again) == {} and again.ticket is not None, (case, copy)
        assert not (await kit.state(claim)).held, case
    assert kit.ledger._lost == {}
    await retried(kit.ledger)


async def test_each_tenants_dropped_marks_hold_and_end_by_themselves(monkeypatch):
    monkeypatch.setattr("guardrail_engine.guard.run_ledger.MAX_UNWRITTEN_MARKS", 1)
    kit, store = broken(mark_retry_s=3_600)
    kit.ledger._retry_at = float("inf")
    store.failing = {"commit", "snapshot"}
    kit.clock.now = BEGAN + 5_000
    theirs = "t_other0001"
    await kit.ledger.mark_held(kit.claim("run_kept"))
    await kit.ledger.mark_held(kit.claim("run_mine", started=BEGAN + 200))
    await kit.ledger.mark_held(kit.claim("run_theirs", started=BEGAN + 4_000, tenant=theirs))
    store.failing = set()
    assert kit.ledger._lost == {TENANT: BEGAN + 200, theirs: BEGAN + 4_000}
    kit.clock.now = BEGAN + 200 + 86_400  # mine is over, theirs isn't
    probe = kit.claim("run_probe", started=BEGAN + 3_000, tenant=theirs)
    assert rules(await kit.reserve(HELD, claim=probe)) == {"run__held_step": "escalate"}
    mine = kit.claim("run_new", started=kit.clock.now - 10)
    assert await kit.call(HELD, claim=mine) == "allow"
    assert kit.ledger._lost == {theirs: BEGAN + 4_000}


async def test_room_is_made_by_forgetting_marks_that_are_over_before_one_is_dropped(
    monkeypatch,
):
    monkeypatch.setattr("guardrail_engine.guard.run_ledger.MAX_UNWRITTEN_MARKS", 1)
    kit, store = broken(mark_retry_s=3_600)
    kit.ledger._retry_at = float("inf")  # no round runs: only the want of room forgets
    store.failing = {"commit"}
    await kit.ledger.mark_held(kit.claim("run_old"))
    kit.clock.now += 86_400
    await kit.ledger.mark_held(kit.claim("run_newer", started=kit.clock.now - 10))
    kit.clock.now += 1
    newest = kit.claim("run_newest", started=kit.clock.now - 10)
    await kit.ledger.mark_held(newest)
    assert [k[1] for k in kit.ledger._unwritten] == ["run_newer"]
    assert kit.ledger._lost == {TENANT: newest.started_at}


async def test_a_mark_that_can_be_written_is_written_however_many_are_waiting(monkeypatch):
    monkeypatch.setattr("guardrail_engine.guard.run_ledger.MAX_UNWRITTEN_MARKS", 1)
    kit, store = broken(mark_retry_s=3_600)
    kit.ledger._retry_at = float("inf")
    store.failing = {"commit"}
    await kit.ledger.mark_held(kit.claim("run_waiting"))
    store.failing = set()
    await kit.ledger.mark_held(kit.claim("run_new"))
    assert (await kit.state(kit.claim("run_new"))).held and kit.ledger._lost == {}


async def test_closing_stops_a_round_that_cannot_finish(caplog):
    kit, store = broken(mark_retry_s=0)
    store.failing = {"commit"}
    await kit.ledger.mark_held(kit.claim("run_owed"))
    store.failing = set()
    store.hangs = {"commit"}
    kit.ledger._timeout_s = 0.05
    await kit.ledger._snapshot(TENANT, "run_any")  # the store answers: a round begins
    assert kit.ledger._retrying is not None
    with caplog.at_level(logging.ERROR, "guardrail_engine.runs"):
        await asyncio.wait_for(kit.ledger.aclose(), 1)
    assert kit.ledger._retrying is None
    assert "1 held steps were never written" in caplog.text
