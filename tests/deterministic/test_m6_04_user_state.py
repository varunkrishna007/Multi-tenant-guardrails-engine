"""M6-04 step 5: what an end user's state holds and how a call is judged against it. Pure."""

from __future__ import annotations

import random
from decimal import Decimal

import pytest

from guardrail_engine.deterministic.money import (
    CombinedLimits,
    MoneyEffect,
    MoneyLimits,
    UserCount,
    UserTotal,
)
from guardrail_engine.deterministic.rules import DeterministicAction as A
from guardrail_engine.deterministic.user_state import (
    MAX_CURRENCIES_PER_HOUR,
    RETAIN_HOURS,
    UNDECIDED_HOURS,
    UserState,
    expires_after,
    hour_of,
    judge_user,
    longest_window,
    no_end_user,
    reserved_user,
    resolved_user,
    settled_user,
    too_many_currencies,
    window_held,
)

H = 3600
T0 = 1_700_000_000.0
LINES = {"EUR": (Decimal(500), Decimal(1000))}


def total(window=24, enforce=True, lines=None, unlisted=A.BLOCK):
    return UserTotal(enforce, window, LINES if lines is None else lines, unlisted)


def pay(amount=100, currency="EUR"):
    return MoneyEffect("payment", currency, Decimal(amount), True, "p")


def counted(state, effect, now, item="i"):
    state, number = reserved_user(state, effect, item, now)
    after = settled_user(state, number, allowed=True, now=now)
    assert after is not None
    return after


def rules(hits):
    return {h.rule: (h.action, h.would_be) for h in hits}


# --------------------------------------------------------------------------- the window


def test_a_call_counts_in_its_own_hour_and_for_the_window_after():
    state = counted(UserState(), pay(300), T0)
    assert state.total("EUR", T0, 24) == 300
    assert state.total("EUR", T0 + 24 * H, 24) == 300  # its hour still touches the window
    assert state.total("EUR", T0 + 25 * H + 1, 24) == 0


def test_a_window_reads_up_to_an_hour_wider_and_never_narrower():
    state = counted(UserState(), pay(300), T0)
    start = T0 - (T0 % H)  # the start of the call's hour
    for window in (1, 2, 24, 168):
        assert state.total("EUR", start + window * H - 1, window) == 300  # inside: counted
        assert state.total("EUR", start + (window + 1) * H, window) == 0  # its hour is out
        assert (
            state.total("EUR", start + (window + 1) * H - 1, window) == 300
        )  # up to an hour wider


def test_the_total_is_per_currency_and_the_count_is_over_every_call():
    state = counted(counted(UserState(), pay(300), T0), pay(5, "USD"), T0)
    assert (state.total("EUR", T0, 24), state.total("USD", T0, 24)) == (300, 5)
    assert state.calls(T0, 24) == 2


def test_a_reserved_call_counts_as_an_allowed_one():
    state, _ = reserved_user(UserState(), pay(300), "i", T0)
    assert state.total("EUR", T0, 24) == 300 and state.calls(T0, 24) == 1


def test_a_reserved_call_counts_in_every_window_until_it_is_decided_or_long_undecided():
    """An escalation can wait for a person for days: its call is in no window's past, even
    after the hours a bucket is kept for."""
    state, _ = reserved_user(UserState(), pay(300), "i", T0)
    for window in (1, 24, 168):
        for age in (100, RETAIN_HOURS + 1, UNDECIDED_HOURS):
            assert state.total("EUR", T0 + age * H, window) == 300
            assert state.calls(T0 + age * H, window) == 1


def test_a_call_undecided_for_too_long_is_counted_not_dropped():
    """The next write moves it into a bucket of that hour, so it reads high, never low."""
    state, _ = reserved_user(UserState(), pay(300), "i", T0)
    late = T0 + (UNDECIDED_HOURS + 2) * H
    later, _ = reserved_user(state, pay(1), "j", late)
    assert [p.item_id for p in later.pending] == ["j"]
    assert later.total("EUR", late, 1) == 301  # the old call is in this hour's bucket
    assert later.calls(late, 1) == 2
    assert later.total("EUR", late + (RETAIN_HOURS + 1) * H, 168) == 1  # and leaves with it
    counted_late = settled_user(later, 2, allowed=True, now=late)
    assert counted_late.total("EUR", late, 1) == 301  # the old 300, and this call's 1
    # a decision on it afterwards finds nothing: counted once
    assert resolved_user(later, "i", approved=True, now=late) is None


def test_a_decision_after_the_hours_a_bucket_is_kept_is_counted_at_its_hour():
    """4,000 reserved, approved 30 hours later, found 178 hours after the call by a window of
    168 hours: counted. Then 4,000 more is over a 5,000 line."""
    state, _ = reserved_user(UserState(), pay(4000), "i", T0)
    approved = resolved_user(state, "i", approved=True, now=T0 + 30 * H)
    assert approved.total("EUR", T0 + (RETAIN_HOURS + 10) * H, 168) == 4000
    assert approved.total("EUR", T0 + (30 + RETAIN_HOURS + 1) * H, 168) == 0


def test_a_call_with_no_amount_counts_as_a_call_and_adds_no_currency():
    effect = MoneyEffect("payment_change", "EUR", None, True, "p")
    state = counted(UserState(), effect, T0)
    assert state.calls(T0, 24) == 1 and state.total("EUR", T0, 24) == 0
    assert state.currencies_in(hour_of(T0)) == frozenset()


def test_a_decision_counts_in_the_hour_it_was_made_not_the_hour_of_the_reservation():
    state, number = reserved_user(UserState(), pay(300), "i", T0)
    after = settled_user(state, number, allowed=True, now=T0 + 3 * H)
    assert set(after.buckets) == {hour_of(T0 + 3 * H)}
    state, _ = reserved_user(UserState(), pay(300), "item", T0)
    approved = resolved_user(state, "item", approved=True, now=T0 + 50 * H)
    assert set(approved.buckets) == {hour_of(T0 + 50 * H)}


def test_a_late_approval_is_in_the_windows_it_falls_in():
    """900 reserved, approved two hours later: the hour-long window that holds the next
    payment sees it. And 4,000 approved after 20 hours is still there six hours later."""
    state, _ = reserved_user(UserState(), pay(900), "i", T0)
    approved = resolved_user(state, "i", approved=True, now=T0 + 2 * H)
    assert approved.total("EUR", T0 + 2 * H, 1) == 900
    big, _ = reserved_user(UserState(), pay(4000), "j", T0)
    big = resolved_user(big, "j", approved=True, now=T0 + 20 * H)
    assert big.total("EUR", T0 + 26 * H, 24) == 4000


def test_nothing_older_than_whats_kept_is_counted_from_a_late_settlement():
    state, number = reserved_user(UserState(), pay(300), "i", T0)
    after = settled_user(state, number, allowed=True, now=T0 + (RETAIN_HOURS + 5) * H)
    assert after.total("EUR", T0 + (RETAIN_HOURS + 5) * H, 168) == 300  # counted when decided
    assert after.pending == ()


def test_freeing_leaves_nothing_and_settling_twice_counts_once():
    state, number = reserved_user(UserState(), pay(300), "i", T0)
    freed = settled_user(state, number, allowed=False, now=T0)
    assert freed.total("EUR", T0, 24) == 0 and freed.calls(T0, 24) == 0
    once = settled_user(state, number, allowed=True, now=T0)
    assert settled_user(once, number, allowed=True, now=T0) is None


def test_a_decision_on_an_item_counts_or_frees_every_call_under_it():
    state, _ = reserved_user(UserState(), pay(300), "item", T0)
    state, _ = reserved_user(state, pay(200), "item", T0)
    state, _ = reserved_user(state, pay(50), "other", T0)
    yes = resolved_user(state, "item", approved=True, now=T0)
    no = resolved_user(state, "item", approved=False, now=T0)
    assert yes.total("EUR", T0, 24) == 550 and no.total("EUR", T0, 24) == 50
    assert resolved_user(yes, "item", approved=True, now=T0) is None


def test_nothing_older_than_the_longest_window_is_kept():
    state = counted(UserState(), pay(300), T0)
    state = counted(state, pay(1), T0 + (RETAIN_HOURS + 1) * H)
    assert set(state.buckets) == {hour_of(T0 + (RETAIN_HOURS + 1) * H)}


def test_a_ninth_currency_in_one_hour_is_too_many_and_a_new_hour_starts_over():
    state = UserState()
    for i in range(MAX_CURRENCIES_PER_HOUR):
        effect = pay(1, "ABCDEFGH"[i] * 3)
        assert not too_many_currencies(state, effect, T0)
        state = counted(state, effect, T0)
    assert too_many_currencies(state, pay(1, "ZZZ"), T0)
    assert not too_many_currencies(state, pay(1, "AAA"), T0)  # one it has
    assert not too_many_currencies(state, pay(1, "ZZZ"), T0 + H)  # another hour
    assert not too_many_currencies(state, MoneyEffect("payment_change", "ZZZ", None, True), T0)


def test_reserved_currencies_count_towards_the_hours_eight():
    state = UserState()
    for i in range(MAX_CURRENCIES_PER_HOUR):
        state, _ = reserved_user(state, pay(1, "ABCDEFGH"[i] * 3), f"i{i}", T0)
    assert too_many_currencies(state, pay(1, "ZZZ"), T0)


def test_the_state_expires_once_nothing_in_it_is_in_any_window():
    assert expires_after(UserState(), T0) >= T0 + RETAIN_HOURS * H


def test_a_state_with_an_undecided_call_is_kept_as_long_as_a_decision_may_come():
    state, _ = reserved_user(UserState(), pay(1), "i", T0)
    assert expires_after(state, T0) >= T0 + UNDECIDED_HOURS * H
    assert expires_after(UserState(), T0) < T0 + UNDECIDED_HOURS * H


def test_a_state_ends_inside_the_thirty_days_an_offboarding_promises():
    """A tenant's last write is about a minute after it began to terminate; its people's states
    must be gone by 30 days after that, with an undecided call in them or not."""
    state, _ = reserved_user(UserState(), pay(1), "i", T0)
    margin = 12 * H
    assert expires_after(state, T0) - T0 < 30 * 24 * H - margin
    assert expires_after(UserState(), T0) - T0 < 30 * 24 * H - margin
    assert UNDECIDED_HOURS < 30 * 24


# --------------------------------------------------------------------------- the text


def test_the_state_reads_back_what_it_wrote_and_holds_no_text_of_a_call():
    state = counted(counted(UserState(), pay("12.50"), T0), pay(3, "USD"), T0 + H)
    state, _ = reserved_user(state, pay(40), "item-1", T0 + 2 * H)
    text = state.to_json()
    assert UserState.from_json(text) == state
    assert "payee" not in text and '"p"' in text  # the pending calls, and nothing named a payee
    assert "12.50" in text and UserState.from_json(text).total("EUR", T0, 24) == Decimal("52.50")


@pytest.mark.parametrize(
    "text",
    ["", "{}", "[]", '{"v":2,"b":{},"p":[],"n":1}', '{"v":1,"b":{"x":[1,{}]},"p":[],"n":1}',
     '{"v":1,"b":{"1":[1,{"EUR":"x"}]},"p":[],"n":1}', '{"v":1,"b":{},"p":[[1]],"n":1}'],
)  # fmt: skip
def test_a_state_that_cant_be_read_is_not_an_empty_one(text):
    with pytest.raises(ValueError):
        UserState.from_json(text)


# --------------------------------------------------------------------------- judging


def test_a_total_line_is_crossed_by_going_over_it_with_this_call_included():
    limits = MoneyLimits(total_per_user=total())
    state = counted(UserState(), pay(400), T0)
    assert judge_user(limits, pay(100), state, T0) == []  # exactly 500: not over
    assert rules(judge_user(limits, pay(101), state, T0)) == {"run__user_total": (A.ESCALATE, None)}
    assert rules(judge_user(limits, pay(601), state, T0)) == {"run__user_total": (A.BLOCK, None)}
    assert rules(judge_user(limits, pay(601), state, T0 + 26 * H)) == {
        "run__user_total": (A.ESCALATE, None)
    }  # the 400 has left the window: 601 alone is over the escalate line


def test_the_window_of_a_limit_is_its_own():
    state = counted(UserState(), pay(900), T0)
    short = MoneyLimits(total_per_user=total(window=2))
    long = MoneyLimits(total_per_user=total(window=48))
    later = T0 + 5 * H
    assert judge_user(short, pay(200), state, later) == []
    assert rules(judge_user(long, pay(200), state, later)) == {"run__user_total": (A.BLOCK, None)}


def test_a_logged_limit_names_what_it_would_have_done():
    limits = MoneyLimits(total_per_user=total(enforce=False))
    hit = judge_user(limits, pay(2000), UserState(), T0)
    assert rules(hit) == {"run__user_total": (A.LOG, A.BLOCK)}


def test_a_currency_with_no_line_takes_the_unlisted_action_and_never_goes_unlimited():
    limits = MoneyLimits(total_per_user=total(unlisted=A.ESCALATE))
    assert rules(judge_user(limits, pay(1, "USD"), UserState(), T0)) == {
        "run__currency": (A.ESCALATE, None)
    }


def test_a_call_with_no_amount_isnt_judged_by_the_total_but_is_counted_by_the_count():
    limits = MoneyLimits(total_per_user=total(), money_calls_per_user=UserCount(True, 24, None, 1))
    effect = MoneyEffect("payment_change", "EUR", None, True, "p")
    state = counted(UserState(), effect, T0)
    assert rules(judge_user(limits, effect, state, T0)) == {
        "run__user_money_calls": (A.BLOCK, None)
    }


def test_the_count_includes_the_call_being_judged():
    limits = MoneyLimits(money_calls_per_user=UserCount(True, 24, 2, 4))
    state = UserState()
    got = []
    for _ in range(5):
        got.append(rules(judge_user(limits, pay(1), state, T0)))
        state = counted(state, pay(1), T0)
    assert got == [{}, {}, {"run__user_money_calls": (A.ESCALATE, None)},
                   {"run__user_money_calls": (A.ESCALATE, None)},
                   {"run__user_money_calls": (A.BLOCK, None)}]  # fmt: skip


def test_each_set_of_limits_is_judged_by_itself_and_the_most_severe_hit_wins():
    mine = MoneyLimits(total_per_user=total())
    theirs = MoneyLimits(total_per_user=UserTotal(True, 24, {"EUR": (None, Decimal(10))}, A.BLOCK))
    both = CombinedLimits((mine, theirs))
    assert rules(judge_user(both, pay(100), UserState(), T0)) == {
        "run__user_total": (A.BLOCK, None)
    }
    assert judge_user(mine, pay(100), UserState(), T0) == []


def test_a_set_with_no_limit_for_each_end_user_says_nothing():
    assert judge_user(MoneyLimits(), pay(10**9), UserState(), T0) == []


# --------------------------------------------------------------------------- the hold


def test_the_windows_are_held_until_the_record_has_been_whole_for_the_longest_window():
    limits = MoneyLimits(
        total_per_user=total(window=24), money_calls_per_user=UserCount(True, 48, 5, None)
    )
    held = window_held(limits, T0, T0 + 47 * H, 30)
    assert rules(held) == {"run__state": (A.BLOCK, None), "run__user_window": (A.BLOCK, None)}
    assert window_held(limits, T0, T0 + 48 * H + 31, 30) == []
    assert window_held(limits, T0, T0 + 48 * H + 29, 30) != []  # the skew is held too


def test_a_set_holds_for_its_own_missing_run_action_and_log_only_logs():
    limits = MoneyLimits(total_per_user=total(enforce=False), missing_run=A.ESCALATE)
    assert rules(window_held(limits, T0, T0 + H, 30)) == {
        "run__state": (A.LOG, A.ESCALATE),
        "run__user_window": (A.LOG, A.ESCALATE),
    }


def test_only_the_sets_with_a_limit_for_each_end_user_are_held():
    mine = MoneyLimits(money_calls=None, total_per_user=total())
    theirs = MoneyLimits()
    assert window_held(theirs, T0, T0 + H, 30) == []
    held = window_held(CombinedLimits((theirs, mine)), T0, T0 + H, 30)
    assert set(rules(held)) == {"run__state", "run__user_window"}


def test_a_run_with_no_end_user_takes_run_state_from_the_sets_that_need_one_only():
    mine = MoneyLimits(total_per_user=total(), missing_run=A.ESCALATE)
    assert rules(no_end_user(mine)) == {"run__state": (A.ESCALATE, None)}
    assert no_end_user(MoneyLimits()) == []
    assert rules(no_end_user(CombinedLimits((MoneyLimits(), mine)))) == {
        "run__state": (A.ESCALATE, None)
    }


def test_the_longest_window_of_a_set_of_limits():
    assert longest_window(MoneyLimits()) is None
    both = CombinedLimits(
        (MoneyLimits(total_per_user=total(window=3)),
         MoneyLimits(money_calls_per_user=UserCount(True, 90, 5, None)))
    )  # fmt: skip
    assert longest_window(both) == 90


# --------------------------------------------------------------------------- a property


def test_what_is_counted_never_reads_low_across_any_order_of_events():
    """Reserve, settle, free and resolve in any order: the total never falls under what was
    allowed and reserved, and a freed call leaves nothing."""
    rng = random.Random(5)
    for _ in range(200):
        state, now = UserState(), T0
        allowed = Decimal(0)
        live: dict[int, Decimal] = {}
        for _ in range(rng.randint(1, 30)):
            move = rng.choice(["reserve", "reserve", "allow", "free"])
            if move == "reserve":
                amount = Decimal(rng.randint(1, 50))
                state, number = reserved_user(state, pay(amount), f"i{rng.random()}", now)
                live[number] = amount
            elif live:
                number = rng.choice(list(live))
                amount = live.pop(number)
                state = settled_user(state, number, allowed=(move == "allow"), now=now)
                allowed += amount if move == "allow" else 0
            now += rng.choice([0, 0, 60, H])
            window_total = state.total("EUR", now, 168)
            assert window_total == allowed + sum(live.values())


def test_the_count_window_reads_up_to_an_hour_wider_and_never_narrower():
    state = counted(UserState(), pay(300), T0)
    start = T0 - (T0 % H)
    for window in (1, 2, 24):
        assert state.calls(start + window * H - 1, window) == 1
        assert state.calls(start + (window + 1) * H - 1, window) == 1
        assert state.calls(start + (window + 1) * H, window) == 0


def test_a_state_holds_no_more_undecided_calls_than_the_bound():
    from guardrail_engine.deterministic.user_state import MAX_PENDING

    state = UserState()
    for i in range(MAX_PENDING):
        assert not too_many_currencies(state, pay(1), T0)
        state, _ = reserved_user(state, pay(1), f"i{i}", T0)
    assert too_many_currencies(state, pay(1), T0)
    assert too_many_currencies(state, MoneyEffect("payment_change", "EUR", None, True), T0)
    decided = resolved_user(state, "i0", approved=False, now=T0)
    assert not too_many_currencies(decided, pay(1), T0)


def test_what_cant_be_held_is_a_block_whatever_the_tenant_chose_and_only_a_log_where_logging():
    from guardrail_engine.deterministic.user_state import over_bound

    enforced = MoneyLimits(total_per_user=total(), missing_run=A.ESCALATE)
    logging_only = MoneyLimits(total_per_user=total(enforce=False), missing_run=A.ESCALATE)
    assert rules(over_bound(enforced)) == {"run__state": (A.BLOCK, None)}
    assert rules(over_bound(logging_only)) == {"run__state": (A.LOG, A.BLOCK)}
    assert over_bound(MoneyLimits()) == []
