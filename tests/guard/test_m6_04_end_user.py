"""M6-04 step 5 through the Guard Service, with the fake model: the limits for each end user
(``total_per_user``, ``money_calls_per_user``), the windows the person's state keeps beside the
runs, and what is held while the record of those windows isn't whole yet
(docs/m6-04-end-user.md)."""

from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from guard_fixtures import ALPHA
from test_m6_04_run_checks import AGENT, OTHER_AGENT, RUN, Harness, hits, reviewer
from test_m6_04_run_limits import IBAN, send
from test_signed_context import NOW

from guardrail_engine.deterministic.user_state import RETAIN_HOURS, UNDECIDED_HOURS, UserState
from guardrail_engine.guard import Decision

U1, U2, U3 = "1" * 32, "2" * 32, "3" * 32
HOUR = 3600
LONG_AGO = 3 * 86_400


def per_user_total(block=5000, escalate=None, window=24, mode="enforce", **more):
    lines = {k: v for k, v in (("block_above", block), ("escalate_above", escalate)) if v}
    return {
        "total_per_user": {
            "mode": mode, "window_hours": window, "currencies": {"EUR": lines}, **more
        }
    }  # fmt: skip


def per_user_calls(block=None, escalate=None, window=24, mode="enforce"):
    lines = {k: v for k, v in (("block_above", block), ("escalate_above", escalate)) if v}
    return {"money_calls_per_user": {"mode": mode, "window_hours": window, **lines}}


class UserHarness(Harness):
    """The Guard Service with ``v4`` contexts for an end user. The store's record began
    ``record_age`` seconds before the first check."""

    def __init__(self, limits, *, record_age=LONG_AGO, **kw) -> None:
        super().__init__(limits, **kw)
        self.user: str | None = U1
        self.key_since = 0
        self.key_outdated = False
        self._record_age = record_age
        self.runs = 0

    async def __aenter__(self):
        await super().__aenter__()
        self.store._since = NOW - self._record_age
        return self

    def token(self, run=RUN, agent=AGENT):
        user = None if run is None or self.user is None else (self.user, self.key_since)
        return self.kit.signer.issue_for_agent(
            ALPHA, agent, run=run, end_user=user, key_outdated=self.key_outdated
        )

    def advance(self, seconds: float) -> None:
        """Both clocks, so a new run can begin later."""
        self.kit.clock.now += seconds
        self.store._clock.now += seconds

    def new_run(self) -> tuple[str, int]:
        self.runs += 1
        return (f"run_new{self.runs:04d}", int(self.kit.clock.now) - 60)

    async def ustate(self, user=U1) -> UserState | None:
        seen = await self.store.snapshot(ALPHA, "u:" + user)
        return None if seen.state is None else UserState.from_json(seen.state)

    async def counted(self, user=U1, hours=24) -> tuple[Decimal, int]:
        state = await self.ustate(user)
        if state is None:
            return Decimal(0), 0
        now = self.store._clock.now
        return state.total("EUR", now, hours), state.calls(now, hours)


async def pay(h, amount=900, **kw):
    return await h.check(send(amount), **kw)


# --------------------------------------------------------------------------- the total


async def test_the_same_payments_split_over_runs_meet_the_persons_line():
    """Twenty payments of 900 in four runs of five: every limit over a run passes them, and the
    person's total does not."""
    async with UserHarness(per_user_total(block=5000)) as h:
        verdicts = []
        for _ in range(4):
            run = h.new_run()
            verdicts += [await pay(h, run=run) for _ in range(5)]
        counted = await h.counted()
    assert [v.decision for v in verdicts[:5]] == [Decision.ALLOW] * 5
    assert all(v.decision is Decision.BLOCK for v in verdicts[5:])
    assert hits(verdicts[5]) == {"run__user_total": "block"}
    assert counted == (Decimal(4500), 5)
    assert len(h.env.fake.calls) == 5, "a blocked call asks the model nothing"


async def test_two_agents_of_the_tenant_add_to_one_total():
    async with UserHarness(per_user_total(block=2000)) as h:
        first = await pay(h, 900, run=h.new_run())
        second = await pay(h, 900, run=h.new_run(), agent=OTHER_AGENT)
        third = await pay(h, 900, run=h.new_run())
    assert [v.decision for v in (first, second, third)] == [
        Decision.ALLOW,
        Decision.ALLOW,
        Decision.BLOCK,
    ]


async def test_another_person_has_a_total_of_their_own():
    async with UserHarness(per_user_total(block=1000)) as h:
        assert (await pay(h, 900)).decision is Decision.ALLOW
        assert (await pay(h, 900, run=h.new_run())).decision is Decision.BLOCK
        h.user = U2
        assert (await pay(h, 900, run=h.new_run())).decision is Decision.ALLOW
        assert await h.counted(U2) == (Decimal(900), 1) and await h.counted(U1) == (900, 1)


async def test_the_window_rolls_a_payment_leaves_it_once_its_hour_has_passed():
    async with UserHarness(per_user_total(block=1000, window=2)) as h:
        assert (await pay(h, 900)).decision is Decision.ALLOW
        h.advance(HOUR)
        assert (await pay(h, 900, run=h.new_run())).decision is Decision.BLOCK  # still inside
        h.advance(3 * HOUR)  # three hours on: its hour is out of a two-hour window
        later = await pay(h, 900, run=h.new_run())
    assert later.decision is Decision.ALLOW


async def test_a_window_reads_up_to_an_hour_wider_than_said_and_never_narrower():
    async with UserHarness(per_user_total(block=1000, window=1)) as h:
        await pay(h, 900)
        h.advance(HOUR + 60)  # an hour and a minute on: the bucket's hour still touches the window
        assert (await pay(h, 900, run=h.new_run())).decision is Decision.BLOCK
        h.advance(2 * HOUR)  # three hours on: its hour is out
        assert (await pay(h, 900, run=h.new_run())).decision is Decision.ALLOW


async def test_a_line_is_crossed_by_going_over_it():
    async with UserHarness(per_user_total(block=1800)) as h:
        assert (await pay(h, 900)).decision is Decision.ALLOW
        assert (await pay(h, 900, run=h.new_run())).decision is Decision.ALLOW  # exactly 1800
        assert (await pay(h, 1, run=h.new_run())).decision is Decision.BLOCK


async def test_a_currency_with_no_line_takes_the_unlisted_action():
    async with UserHarness(per_user_total(block=1800, unlisted_currency="escalate")) as h:
        verdict = await h.check(send(10, currency="USD"))
    assert (verdict.decision, hits(verdict)) == (Decision.ESCALATE, {"run__currency": "escalate"})


async def test_a_ninth_currency_in_an_hour_takes_run_state():
    currencies = ["EUR", "USD", "GBP", "CHF", "SEK", "NOK", "DKK", "PLN", "CZK"]
    lines = {c: {"block_above": 100_000} for c in currencies}
    limits = {"total_per_user": {"mode": "enforce", "currencies": lines}}
    async with UserHarness(limits) as h:
        got = [(await h.check(send(1, currency=c), run=h.new_run())).decision for c in currencies]
    assert got == [Decision.ALLOW] * 8 + [Decision.BLOCK]


async def test_a_logged_limit_changes_nothing_and_says_what_it_would_have_done():
    async with UserHarness(per_user_total(block=1000, mode="log")) as h:
        await pay(h, 900)
        second = await pay(h, 900, run=h.new_run())
    assert second.decision is Decision.ALLOW
    assert [(x.rule, x.action.value, x.would_be.value) for x in second.deterministic] == [
        ("run__user_total", "log", "block")
    ]


# --------------------------------------------------------------------------- the count


async def test_the_persons_money_calls_are_counted_across_runs():
    async with UserHarness(per_user_calls(block=3)) as h:
        got = [(await pay(h, 1, run=h.new_run())).decision for _ in range(5)]
        counted = await h.counted()
    assert got == [Decision.ALLOW] * 3 + [Decision.BLOCK] * 2
    assert counted == (Decimal(3), 3)


async def test_both_limits_of_the_person_are_judged_together():
    limits = {**per_user_total(block=5000), **per_user_calls(escalate=1)}
    async with UserHarness(limits) as h:
        first = await pay(h, 100)
        second = await pay(h, 100, run=h.new_run())
    assert first.decision is Decision.ALLOW
    assert (second.decision, hits(second)) == (
        Decision.ESCALATE,
        {"run__user_money_calls": "escalate"},
    )


# --------------------------------------------------------------------------- no person


async def test_a_run_with_no_end_user_can_not_be_judged_by_a_limit_for_each_one():
    async with UserHarness(per_user_total(block=5000)) as h:
        h.user = None
        verdict = await pay(h)
    assert (verdict.decision, hits(verdict)) == (Decision.BLOCK, {"run__state": "block"})
    assert len(h.env.fake.calls) == 0


async def test_a_run_with_no_end_user_is_judged_by_the_limits_that_need_none():
    limits = {
        **per_user_total(block=5000),
        **{"money_calls": {"mode": "enforce", "block_above": 9}},
    }
    async with UserHarness(limits) as h:
        h.user = None
        verdict = await pay(h)
    assert hits(verdict) == {"run__state": "block"}  # only the limit for each end user can't judge


async def test_a_run_has_one_end_user_for_its_life():
    async with UserHarness(per_user_total(block=5000)) as h:
        assert (await pay(h, 10)).decision is Decision.ALLOW
        h.user = U2  # a context for the same run that names another person
        other = await pay(h, 10)
        h.user = None
        none = await pay(h, 10)
    assert hits(other) == {"run__state": "block"} and hits(none) == {"run__state": "block"}


async def test_a_tenant_without_a_limit_for_each_end_user_writes_no_state_for_one():
    async with UserHarness({"money_calls": {"mode": "enforce", "block_above": 9}}) as h:
        assert (await pay(h, 10)).decision is Decision.ALLOW
        assert await h.ustate() is None
        state = await h.state()
    assert state.user == U1  # the run keeps whom it is for


# --------------------------------------------------------------------------- what is held


async def test_after_the_record_begins_the_windows_are_held_for_one_window():
    async with UserHarness(per_user_total(block=5000), record_age=HOUR) as h:
        held = await pay(h, 10)
        assert (held.decision, hits(held)) == (
            Decision.BLOCK,
            {"run__state": "block", "run__user_window": "block"},
        )
        assert len(h.env.fake.calls) == 0
        h.advance(24 * HOUR - HOUR - 60)  # a minute short of the window's end
        assert (await pay(h, 10, run=h.new_run())).decision is Decision.BLOCK
        h.advance(2 * HOUR)  # past it (with the skew)
        assert (await pay(h, 10, run=h.new_run())).decision is Decision.ALLOW


async def test_each_limit_holds_for_its_own_window():
    async with UserHarness(per_user_total(block=5000, window=2), record_age=3 * HOUR) as h:
        assert (await pay(h, 10)).decision is Decision.ALLOW  # whole for two hours already
    async with UserHarness(per_user_total(block=5000, window=48), record_age=3 * HOUR) as h:
        assert (await pay(h, 10)).decision is Decision.BLOCK


async def test_the_longest_window_of_the_set_holds():
    limits = {**per_user_total(block=5000, window=2), **per_user_calls(block=9, window=48)}
    async with UserHarness(limits, record_age=3 * HOUR) as h:
        verdict = await pay(h, 10)
    assert hits(verdict) == {"run__state": "block", "run__user_window": "block"}


async def test_the_hold_takes_what_the_tenant_chose_for_a_missing_run():
    limits = {**per_user_total(block=5000), "on_missing_run": "escalate"}
    async with UserHarness(limits, record_age=HOUR) as h:
        verdict = await pay(h, 10)
    assert (verdict.decision, hits(verdict)) == (
        Decision.ESCALATE,
        {"run__state": "escalate", "run__user_window": "escalate"},
    )
    assert len(h.env.fake.calls) == 1, "an escalate leaves the model's call"


async def test_a_logged_limit_only_logs_the_hold():
    async with UserHarness(per_user_total(block=5000, mode="log"), record_age=HOUR) as h:
        verdict = await pay(h, 10)
    assert verdict.decision is Decision.ALLOW
    assert {x.rule: x.action.value for x in verdict.deterministic} == {
        "run__state": "log",
        "run__user_window": "log",
    }


async def test_a_change_of_the_end_user_key_holds_every_person_for_a_window():
    async with UserHarness(per_user_total(block=5000)) as h:
        assert (await pay(h, 10)).decision is Decision.ALLOW
        h.advance(HOUR)
        h.key_since = int(h.kit.clock.now) - 10  # the context says the key changed just now
        held = await pay(h, 10, run=h.new_run())
        assert hits(held) == {"run__state": "block", "run__user_window": "block"}
        h.advance(24 * HOUR + 60)
        assert (await pay(h, 10, run=h.new_run())).decision is Decision.ALLOW


async def test_a_key_that_was_never_changed_holds_nothing():
    async with UserHarness(per_user_total(block=5000)) as h:
        h.key_since = 0
        assert (await pay(h, 10)).decision is Decision.ALLOW


async def test_a_money_call_held_by_a_window_is_not_reserved_when_blocked():
    async with UserHarness(per_user_total(block=5000), record_age=HOUR) as h:
        await pay(h, 900)
        assert await h.ustate() is None


async def test_a_lost_record_takes_run_state():
    async with UserHarness(per_user_total(block=5000)) as h:
        h.store.failing = frozenset({"snapshot"})
        verdict = await pay(h, 10)
    assert hits(verdict) == {"run__state": "block"}


# --------------------------------------------------------------------------- the reservation


async def test_a_call_the_runs_own_limit_blocks_leaves_nothing_in_the_persons_state():
    limits = {
        **per_user_total(block=50_000),
        "total_per_run": {"mode": "enforce", "currencies": {"EUR": {"block_above": 1000}}},
    }
    async with UserHarness(limits) as h:
        ok = await pay(h, 900)
        blocked = await pay(h, 900)
        counted = await h.counted()
    assert (ok.decision, blocked.decision) == (Decision.ALLOW, Decision.BLOCK)
    assert counted == (Decimal(900), 1)


async def test_payments_made_at_once_cannot_both_fit_under_the_persons_line():
    async with UserHarness(per_user_total(block=4500)) as h:
        h.env.fake.latency_s = 0.01
        runs = [h.new_run() for _ in range(12)]
        verdicts = await asyncio.gather(*(pay(h, 900, run=run) for run in runs))
        counted = await h.counted()
    assert sum(v.decision is Decision.ALLOW for v in verdicts) == 5
    assert counted == (Decimal(4500), 5)


async def test_an_escalated_payment_counts_until_a_person_decides():
    limits = {**per_user_total(block=5000, escalate=500)}
    async with UserHarness(limits) as h:
        verdict = await pay(h, 900)
        assert verdict.decision is Decision.ESCALATE
        assert await h.counted() == (Decimal(900), 1)  # counted while it waits


@pytest.mark.parametrize(("decision", "counted"), [("allow", 900), ("block", 0)])
async def test_the_queues_decision_settles_the_persons_state_too(decision, counted):
    async with UserHarness({"total_per_run": {"mode": "enforce", "currencies": {"EUR": {
        "escalate_above": 500}}}, **per_user_total(block=5000)}) as h:  # fmt: skip
        verdict = await pay(h, 900)
        assert verdict.decision is Decision.ESCALATE
        assert await h.queue.router.drain(2.0)
        from esc_fixtures import item_of

        item = item_of(h.queue).id
        result = await h.queue.resolve(reviewer(), item, decision=decision)
        assert not result.run_report_failed
        state = await h.ustate()
        total = state.total("EUR", h.store._clock.now, 24)
    assert state.pending == () and total == Decimal(counted)


async def test_a_call_settled_twice_counts_once():
    async with UserHarness(per_user_total(block=5000)) as h:
        await pay(h, 900)
        state = await h.ustate()
    assert sum(b.calls for b in state.buckets.values()) == 1


# --------------------------------------------------------------------------- the cap


async def test_a_tenant_at_its_cap_holds_the_calls_of_a_person_it_has_no_state_for():
    limits = {**per_user_total(block=50_000), "max_users_per_tenant": 2}
    async with UserHarness(limits) as h:
        got = []
        for user in (U1, U2, U3, U1):
            h.user = user
            got.append((await pay(h, 10, run=h.new_run())).decision)
    assert got == [Decision.ALLOW, Decision.ALLOW, Decision.BLOCK, Decision.ALLOW]


async def test_the_cap_does_not_count_runs_and_runs_do_not_count_against_it():
    limits = {**per_user_total(block=50_000), "max_users_per_tenant": 1}
    async with UserHarness(limits) as h:
        got = [(await pay(h, 1, run=h.new_run())).decision for _ in range(5)]
    assert got == [Decision.ALLOW] * 5


async def test_a_state_is_kept_for_the_longest_window_a_limit_may_have():
    async with UserHarness(per_user_total(block=5000, window=1)) as h:
        await pay(h, 10)
        seen = await h.store.snapshot(ALPHA, "u:" + U1)
        held_for = h.store._runs[(ALPHA, "u:" + U1)][2] - h.store._clock.now
    assert seen.state is not None and held_for >= RETAIN_HOURS * HOUR


async def test_the_state_holds_no_payee_no_run_and_no_person():
    async with UserHarness(per_user_total(block=5000)) as h:
        await pay(h, 10)
        text = (await h.store.snapshot(ALPHA, "u:" + U1)).state
    assert IBAN not in text and RUN[0] not in text and ALPHA not in text


async def test_a_state_keeps_what_a_longer_window_of_another_limit_needs():
    """Two sets of limits with their own windows: what one wrote must still be there for the
    other's longer window."""
    async with UserHarness(per_user_total(block=1000, window=100), record_age=10 * 86_400) as h:
        assert (await pay(h, 900)).decision is Decision.ALLOW
        h.advance(90 * HOUR)
        assert (await pay(h, 900, run=h.new_run())).decision is Decision.BLOCK
        assert (await h.ustate()) is not None
        h.advance(30 * HOUR)  # 120 hours on: out of the window, still in what is kept
        state = await h.ustate()
        assert sum(b.calls for b in state.buckets.values()) == 1


class RunWriteFailsOnce(UserHarness):
    """The run's own write finds its state changed, once."""

    failed = False

    async def __aenter__(self):
        await super().__aenter__()
        real = self.store.commit

        async def commit(tenant, run, seen, state, **kw):
            if not run.startswith("u:") and not self.failed:
                self.failed = True
                return False
            return await real(tenant, run, seen, state, **kw)

        self.store.commit = commit
        return self


async def test_a_reservation_whose_run_write_failed_is_freed_before_the_try_again():
    async with RunWriteFailsOnce(per_user_total(block=5000)) as h:
        verdict = await pay(h, 900)
        state = await h.ustate()
    assert verdict.decision is Decision.ALLOW and h.failed
    assert (len(state.pending), sum(b.calls for b in state.buckets.values())) == (0, 1)
    assert state.total("EUR", h.store._clock.now, 24) == Decimal(900)


async def test_calls_of_one_person_in_one_process_take_turns_and_need_no_retry():
    async with UserHarness(per_user_total(block=500_000)) as h:
        h.ledger._attempts = 2
        runs = [h.new_run() for _ in range(12)]
        verdicts = await asyncio.gather(*(pay(h, 10, run=run) for run in runs))
    assert [(v.decision, hits(v)) for v in verdicts] == [(Decision.ALLOW, {})] * 12


# --------------------------------------------------------------------------- a late decision


def escalating(limit_user):
    """Every payment over 500 waits for a person, on the run's own limit."""
    return {
        "total_per_run": {"mode": "enforce", "currencies": {"EUR": {"escalate_above": 500}}},
        **limit_user,
    }


async def test_a_payment_approved_two_hours_later_is_in_the_hour_window_that_holds_the_next():
    async with UserHarness(
        escalating(per_user_total(block=1000, window=1)), record_age=10 * 86_400
    ) as h:
        verdict = await pay(h, 900)
        assert verdict.decision is Decision.ESCALATE
        assert await h.queue.router.drain(2.0)
        h.advance(2 * HOUR)
        from esc_fixtures import item_of

        result = await h.queue.resolve(reviewer(), item_of(h.queue).id, decision="allow")
        assert not result.run_report_failed
        later = await pay(h, 400, run=h.new_run())
    assert (later.decision, hits(later)) == (Decision.BLOCK, {"run__user_total": "block"})


async def test_a_payment_approved_after_twenty_hours_still_counts_six_hours_after():
    async with UserHarness(
        escalating(per_user_total(block=5000, window=24)), record_age=10 * 86_400
    ) as h:
        first = await pay(h, 4000)
        assert first.decision is Decision.ESCALATE
        assert await h.queue.router.drain(2.0)
        h.advance(20 * HOUR)
        from esc_fixtures import item_of

        await h.queue.resolve(reviewer(), item_of(h.queue).id, decision="allow")
        h.advance(6 * HOUR)
        second = await pay(h, 4000, run=h.new_run())
    assert second.decision is Decision.BLOCK and hits(second)["run__user_total"] == "block"


async def test_a_payment_still_waiting_for_a_person_counts_in_every_window():
    async with UserHarness(
        escalating(per_user_total(block=1000, window=1)), record_age=10 * 86_400
    ) as h:
        await pay(h, 900)
        h.advance(30 * HOUR)  # the escalation is still open, far past the hour's window
        later = await pay(h, 400, run=h.new_run())
    assert hits(later) == {"run__user_total": "block"}


async def test_a_decision_after_the_run_has_ended_still_counts_for_the_person():
    """5,000 over 168 hours; 4,000 waits for a person, who approves it 30 hours later, when the
    run's own record is gone; 148 hours after that another 4,000 is still over the line."""
    async with UserHarness(
        escalating(per_user_total(block=5000, window=168)), record_age=60 * 86_400
    ) as h:
        first = await pay(h, 4000)
        assert first.decision is Decision.ESCALATE
        assert await h.queue.router.drain(2.0)
        h.advance(30 * HOUR)
        assert (await h.store.snapshot(ALPHA, RUN[0])).state is None  # the run's record has ended
        from esc_fixtures import item_of

        result = await h.queue.resolve(reviewer(), item_of(h.queue).id, decision="allow")
        assert not result.run_report_failed
        assert (await h.ustate()).pending == ()
        h.advance(148 * HOUR)  # 178 hours after the call
        second = await pay(h, 4000, run=h.new_run())
    assert second.decision is Decision.BLOCK and hits(second)["run__user_total"] == "block"


async def test_a_decision_is_told_to_the_person_when_the_run_has_gone_and_when_it_has_not():
    async with UserHarness(
        escalating(per_user_total(block=5000, window=24)), record_age=60 * 86_400
    ) as h:
        await pay(h, 900)
        assert await h.queue.router.drain(2.0)
        from esc_fixtures import item_of

        item = item_of(h.queue).id
        assert await h.ledger.resolve(ALPHA, item, approved=True) is True
        assert await h.ledger.resolve(ALPHA, item, approved=True) is True  # again: counted once
        assert await h.counted() == (Decimal(900), 1)
        assert await h.ledger.resolve(ALPHA, "esc_nothing", approved=True) is False


async def test_a_call_undecided_for_thirty_days_is_counted_and_not_dropped():
    async with UserHarness(
        escalating(per_user_total(block=1000, window=168)), record_age=90 * 86_400
    ) as h:
        assert (await pay(h, 900)).decision is Decision.ESCALATE
        h.advance((UNDECIDED_HOURS + 1) * HOUR)
        later = await pay(h, 5, run=h.new_run())  # a write: the old call moves into a bucket
        state = await h.ustate()
        at = h.store._clock.now
        h.advance(24 * HOUR)
        after = await pay(h, 400, run=h.new_run())
    assert later.decision is Decision.ALLOW and state.pending == ()
    assert state.total("EUR", at, 1) == 905
    assert hits(after) == {"run__user_total": "block"}


# --------------------------------------------------------------------------- what a state can hold

CURRENCIES = ["EUR", "USD", "GBP", "CHF", "SEK", "NOK", "DKK", "PLN", "CZK", "HUF", "RON", "ISK"]


@pytest.mark.parametrize(
    ("more", "mode", "ninth"),
    [
        ({"on_missing_run": "escalate"}, "enforce", Decision.BLOCK),
        ({}, "enforce", Decision.BLOCK),
        ({}, "log", Decision.ALLOW),
    ],
    ids=["escalate", "block", "log"],
)
async def test_no_call_is_reserved_past_eight_currencies_in_an_hour_whatever_was_chosen(
    more, mode, ninth
):
    lines = {c: {"block_above": 100_000} for c in CURRENCIES}
    limits = {"total_per_user": {"mode": mode, "currencies": lines}, **more}
    async with UserHarness(limits) as h:
        got = [(await h.check(send(1, currency=c), run=h.new_run())).decision for c in CURRENCIES]
        state = await h.ustate()
    assert got[:8] == [Decision.ALLOW] * 8 and set(got[8:]) == {ninth}
    assert len(state.currencies_in(next(iter(state.buckets)))) == 8


async def test_a_person_with_a_hundred_calls_waiting_gets_no_more_reserved():
    limits = escalating(per_user_total(block=10_000_000, window=24))
    async with UserHarness(limits) as h:
        got = [(await pay(h, 600, run=h.new_run())).decision for _ in range(102)]
        state = await h.ustate()
    assert got[:100] == [Decision.ESCALATE] * 100 and set(got[100:]) == {Decision.BLOCK}
    assert len(state.pending) == 100


# --------------------------------------------------------------------------- the key's epoch


@pytest.mark.parametrize("missing", ["block", "escalate"])
async def test_a_run_begun_under_an_older_key_is_held_for_the_rest_of_its_life(missing):
    """A line of 1,000 over an hour. The key changes. Past the hold's hour, the old run (its
    old pseudonym) and a new run (the new one) must not both pay 900."""
    limits = {**per_user_total(block=1000, window=1), "on_missing_run": missing}
    old_run = ("run_old00001", int(NOW) - 60)
    async with UserHarness(limits) as h:
        h.user = U2  # the old pseudonym
        assert (await pay(h, 100, run=old_run)).decision is Decision.ALLOW  # before the change
        h.advance(HOUR)
        changed = int(h.kit.clock.now)
        h.key_since = changed
        h.key_outdated = True
        during = await pay(h, 10, run=old_run)
        h.advance(HOUR + 10 * 60)  # past the hold's hour
        late = await pay(h, 10, run=old_run)
        h.user, h.key_outdated = U3, False  # the person's new pseudonym, on a new run
        new = await pay(h, 900, run=h.new_run())
        h.user, h.key_outdated = U2, True
        again = await pay(h, 5, run=old_run)
        h.advance(6 * HOUR)  # hours on, the old run is still held, and a new one is not
        much_later = await pay(h, 5, run=old_run)
    expected = Decision.BLOCK if missing == "block" else Decision.ESCALATE
    assert during.decision is late.decision is again.decision is expected
    assert much_later.decision is expected
    assert hits(late) == {"run__state": missing, "run__user_window": missing}
    assert new.decision is Decision.ALLOW  # and the new run is not held after its hour


async def test_a_run_of_the_current_key_is_not_held_after_the_hold():
    async with UserHarness(per_user_total(block=5000, window=1)) as h:
        h.key_since = int(h.kit.clock.now) - 3 * HOUR
        assert (await pay(h, 10)).decision is Decision.ALLOW


async def test_a_context_with_an_older_key_time_is_held_from_the_latest_a_copy_has_heard_of():
    async with UserHarness(per_user_total(block=5000)) as h:
        assert (await pay(h, 10)).decision is Decision.ALLOW
        h.advance(HOUR)
        h.key_since = int(h.kit.clock.now) - 10
        assert (await pay(h, 10, run=h.new_run())).decision is Decision.BLOCK
        h.key_since = 0  # a context signed by a copy with an older view of the row
        old = await pay(h, 10, run=h.new_run())
        assert hits(old) == {"run__state": "block", "run__user_window": "block"}
        h.advance(24 * HOUR + 60)
        assert (await pay(h, 10, run=h.new_run())).decision is Decision.ALLOW
