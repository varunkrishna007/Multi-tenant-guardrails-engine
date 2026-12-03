"""What an end user's windows hold, and how a money call is judged against them (M6-04 step 5,
docs/m6-04-end-user.md). **Pure:** no clock of its own, no I/O. The caller says what time it is
(the store's clock), and every store keeps what is here as text.

An end user's state is **hourly buckets**: for each hour in which a money call of the person was
allowed or approved, the amounts per currency and the number of calls; and the calls **reserved**
and not yet decided, each with the hour it was reserved in. A reserved call counts as much as an
allowed one, so two calls made at once can't both fit under a line. Nothing else is kept: no
amount of one call once it is counted, no payee, no run, no id of the person (the state is found
by a keyed hash).

**A bucket counts until its hour has left the window**, so a window reads up to an hour wider than
said, never narrower. A call reserved and not yet decided **counts in every window until it is
decided** (an escalation can wait for a person for days) **or is** :data:`UNDECIDED_HOURS` **old**,
when the next write moves it into a bucket, as if it had been allowed then; a call a person
approves, or a check settles, is counted **in the hour it was decided**, so that every window it
can fall in sees it: **a total can read high, never low.** No bucket older than
:data:`RETAIN_HOURS` is kept, whatever window a limit has. A call decided more than
:data:`UNDECIDED_HOURS` after it was made is the one thing not counted again.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Final

from guardrail_engine.deterministic.money import (
    LimitHit,
    Limits,
    MoneyEffect,
    UserCount,
    UserTotal,
    limit_hit,
    lines_action,
    merged,
)
from guardrail_engine.deterministic.rules import (
    RUN_CURRENCY_RULE,
    RUN_STATE_RULE,
    RUN_USER_CALLS_RULE,
    RUN_USER_TOTAL_RULE,
    RUN_USER_WINDOW_RULE,
    DeterministicAction,
)

_FORMAT: Final = 1
HOUR_S: Final = 3600
RETAIN_HOURS: Final = 168
"""The longest window a limit may have. A state keeps this much, so a longer window of another
agent's profile always finds what a shorter one wrote."""
UNDECIDED_HOURS: Final = 696
"""How long a call reserved and not decided counts in every window, and its state and its
decision's link are kept: 29 days. **Under 30 days on purpose:** a tenant's offboarding promises
its data gone within 30 days, a state is kept (this plus a margin of 2 hours) after its last
write, and the last write of a terminating tenant's person is about a minute after the tenant
began to terminate. The run store is not swept, so this bound is what holds in every process.
Past it the call is counted once, in the hour the state next changes, and no longer reserved."""
MAX_CURRENCIES_PER_HOUR: Final = 8
"""The currencies one hour's bucket (counted and reserved) holds. A ninth is blocked."""
MAX_PENDING: Final = 100
"""The calls reserved and not yet decided that one person's state holds. One more is blocked."""


def hour_of(now: float) -> int:
    """The hour a time (the store's clock, Unix seconds) falls in."""
    return int(now // HOUR_S)


@dataclass(frozen=True, slots=True)
class Bucket:
    """What was counted in one hour."""

    calls: int = 0
    totals: Mapping[str, Decimal] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class UserPending:
    """A reserved call, counted as if it were allowed, in the hour it was reserved."""

    number: int
    hour: int
    currency: str
    amount: Decimal | None
    item_id: str
    """The id the call's escalation item would have: how a person's decision finds it."""


@dataclass(frozen=True, slots=True)
class UserState:
    buckets: Mapping[int, Bucket] = field(default_factory=lambda: MappingProxyType({}))
    pending: tuple[UserPending, ...] = ()
    next_number: int = 1

    def total(self, currency: str, now: float, window_hours: int) -> Decimal:
        """Counted and reserved together. A reservation counts whatever the window."""
        first = hour_of(now) - window_hours
        counted = sum(
            (b.totals.get(currency, Decimal(0)) for h, b in self.buckets.items() if h >= first),
            Decimal(0),
        )
        return counted + sum(
            (p.amount for p in self.pending if p.currency == currency and p.amount is not None),
            Decimal(0),
        )

    def calls(self, now: float, window_hours: int) -> int:
        """The money calls, counted and reserved."""
        first = hour_of(now) - window_hours
        return sum(b.calls for h, b in self.buckets.items() if h >= first) + len(self.pending)

    def currencies_in(self, hour: int) -> frozenset[str]:
        """The currencies counted or reserved in one hour."""
        found = set(self.buckets[hour].totals) if hour in self.buckets else set()
        found |= {p.currency for p in self.pending if p.hour == hour and p.amount is not None}
        return frozenset(found)

    def to_json(self) -> str:
        return json.dumps(
            {
                "v": _FORMAT,
                "b": {
                    str(h): [b.calls, {c: str(v) for c, v in sorted(b.totals.items())}]
                    for h, b in sorted(self.buckets.items())
                },
                "p": [
                    [p.number, p.hour, p.currency, None if p.amount is None else str(p.amount),
                     p.item_id]
                    for p in self.pending
                ],
                "n": self.next_number,
            },
            separators=(",", ":"),
        )  # fmt: skip

    @classmethod
    def from_json(cls, text: str) -> UserState:
        """What :meth:`to_json` wrote. Anything else raises ``ValueError``: a state that can't be
        read is not an empty one."""
        try:
            doc: Any = json.loads(text)
            if doc["v"] != _FORMAT:
                raise ValueError("an end user's state of another format")
            return cls(
                buckets=MappingProxyType(
                    {
                        int(h): Bucket(
                            int(calls), MappingProxyType({c: Decimal(v) for c, v in totals.items()})
                        )
                        for h, (calls, totals) in doc["b"].items()
                    }
                ),
                pending=tuple(
                    UserPending(int(n), int(h), c, None if a is None else Decimal(a), i)
                    for n, h, c, a, i in doc["p"]
                ),
                next_number=int(doc["n"]),
            )
        except (KeyError, TypeError, ArithmeticError, AttributeError) as exc:
            raise ValueError(f"not an end user's state ({type(exc).__name__})") from None


# --------------------------------------------------------------------------- judging


def judge_user(limits: Limits, effect: MoneyEffect, state: UserState, now: float) -> list[LimitHit]:
    """The hits of the limits over an end user's windows, for this call added to ``state``. Each
    set of limits is judged by itself, and for each rule the most severe hit wins."""
    return merged([hit for one in limits.sets for hit in _user_hits(one, effect, state, now)])


def _user_hits(limits: Any, effect: MoneyEffect, state: UserState, now: float) -> list[LimitHit]:
    hits: list[LimitHit] = []
    total: UserTotal | None = limits.total_per_user
    if total is not None and effect.amount is not None:
        lines = total.currencies.get(effect.currency)
        if lines is None:
            hits.append(limit_hit(RUN_CURRENCY_RULE, total.enforce, total.unlisted))
        elif (
            action := lines_action(
                state.total(effect.currency, now, total.window_hours) + effect.amount, *lines
            )
        ) is not None:
            hits.append(limit_hit(RUN_USER_TOTAL_RULE, total.enforce, action))
    calls: UserCount | None = limits.money_calls_per_user
    if calls is not None:
        action = lines_action(
            state.calls(now, calls.window_hours) + 1, calls.escalate_above, calls.block_above
        )
        if action is not None:
            hits.append(limit_hit(RUN_USER_CALLS_RULE, calls.enforce, action))
    return hits


def window_held(
    limits: Limits, complete_since: float, now: float, skew_s: float, *, outdated: bool = False
) -> list[LimitHit]:
    """What a call takes while the record of an end user's windows isn't whole yet: for each set
    of limits with a limit for each end user, ``run__state`` with ``run__user_window`` beside it,
    both with the set's ``on_missing_run`` action, **until the record has been whole for the
    longest window of the set** (the store's start, or the end-user key's last change, whichever
    is later, plus the window). Nothing is held that the windows could have counted.
    ``outdated``: the call's pseudonym was made under a key since changed, so its windows end
    where the new key's begin, and **it is held for as long as its run lives**."""
    hits: list[LimitHit] = []
    for one in limits.sets:
        windows = [limit.window_hours for limit in one.per_user]
        if windows and (outdated or now < complete_since + max(windows) * HOUR_S + skew_s):
            action = one.missing_run
            hits.append(limit_hit(RUN_STATE_RULE, one.run_enforcing, action))
            hits.append(limit_hit(RUN_USER_WINDOW_RULE, one.run_enforcing, action))
    return merged(hits)


def no_end_user(limits: Limits) -> list[LimitHit]:
    """What a call takes whose run has no end user, for each set of limits that needs one: it
    can't be judged, as a run that can't be trusted can't."""
    return merged(
        [
            limit_hit(RUN_STATE_RULE, one.run_enforcing, one.missing_run)
            for one in limits.sets
            if one.needs_user
        ]
    )


def over_bound(limits: Limits) -> list[LimitHit]:
    """What a call takes when the person's state can't hold it (too many currencies in the hour,
    or too many undecided calls): **a block, whatever the tenant chose for a missing run**, in an
    enforced set, since a call let through unreserved would never be counted. A set that only
    logs only logs it."""
    return merged(
        [
            limit_hit(RUN_STATE_RULE, one.run_enforcing, DeterministicAction.BLOCK)
            for one in limits.sets
            if one.needs_user
        ]
    )


def longest_window(limits: Limits) -> int | None:
    """The longest window, in hours, of any limit for each end user in ``limits``."""
    windows = [limit.window_hours for one in limits.sets for limit in one.per_user]
    return max(windows) if windows else None


# --------------------------------------------------------------------------- changing


def _pruned(state: UserState, now: float) -> UserState:
    """``state`` without the buckets older than :data:`RETAIN_HOURS`, and with the calls
    undecided for :data:`UNDECIDED_HOURS` **counted in the hour of** ``now``: a reservation is
    never dropped without being counted, so a total reads high and never low. **While the state is
    written:** one nobody writes again is not pruned, it ends with its expiry."""
    first = hour_of(now) - RETAIN_HOURS
    stale_before = hour_of(now) - UNDECIDED_HOURS
    old = tuple(p for p in state.pending if p.hour < stale_before)
    if not old and all(h >= first for h in state.buckets):
        return state
    buckets = dict(state.buckets)
    at = hour_of(now)
    for entry in old:
        held = buckets.get(at, Bucket())
        totals = dict(held.totals)
        if entry.amount is not None:
            totals[entry.currency] = totals.get(entry.currency, Decimal(0)) + entry.amount
        buckets[at] = Bucket(held.calls + 1, MappingProxyType(totals))
    return replace(
        state,
        buckets=MappingProxyType({h: b for h, b in buckets.items() if h >= first}),
        pending=tuple(p for p in state.pending if p.hour >= stale_before),
    )


def too_many_currencies(state: UserState, effect: MoneyEffect, now: float) -> bool:
    """Whether reserving this call would put more than :data:`MAX_CURRENCIES_PER_HOUR` currencies
    in the hour, or more than :data:`MAX_PENDING` undecided calls in the state. Nothing is
    reserved then, **whatever the tenant chose for a missing run**, and the call is blocked."""
    if len(state.pending) >= MAX_PENDING:
        return True
    if effect.amount is None:
        return False
    found = state.currencies_in(hour_of(now))
    return effect.currency not in found and len(found) >= MAX_CURRENCIES_PER_HOUR


def reserved_user(
    state: UserState, effect: MoneyEffect, item_id: str, now: float
) -> tuple[UserState, int]:
    """``state`` with the call reserved in the hour of ``now``, and the reservation's number."""
    state = _pruned(state, now)
    number = state.next_number
    entry = UserPending(number, hour_of(now), effect.currency, effect.amount, item_id)
    return replace(state, pending=(*state.pending, entry), next_number=number + 1), number


def _counted_user(state: UserState, entries: tuple[UserPending, ...], now: float) -> UserState:
    """``state`` with the calls counted **in the hour of the decision** (``now``), not the hour
    they were reserved in: a person can approve days later, and the windows the payment then
    falls in must see it."""
    buckets = dict(state.buckets)
    at = hour_of(now)
    for entry in entries:
        held = buckets.get(at, Bucket())
        totals = dict(held.totals)
        if entry.amount is not None:
            totals[entry.currency] = totals.get(entry.currency, Decimal(0)) + entry.amount
        buckets[at] = Bucket(held.calls + 1, MappingProxyType(totals))
    return _pruned(replace(state, buckets=MappingProxyType(buckets)), now)


def settled_user(state: UserState, number: int, *, allowed: bool, now: float) -> UserState | None:
    """``state`` once the reservation is counted (``allowed``) or freed. None if it isn't
    reserved any more: settling twice counts once."""
    mine = tuple(p for p in state.pending if p.number == number)
    if not mine:
        return None
    rest = replace(state, pending=tuple(p for p in state.pending if p.number != number))
    return _counted_user(rest, mine, now) if allowed else rest


def resolved_user(
    state: UserState, item_id: str, *, approved: bool, now: float
) -> UserState | None:
    """``state`` once a person decided the escalation item: every reservation under it is counted
    or freed. None if there is none."""
    mine = tuple(p for p in state.pending if p.item_id == item_id)
    if not mine:
        return None
    rest = replace(state, pending=tuple(p for p in state.pending if p.item_id != item_id))
    return _counted_user(rest, mine, now) if approved else rest


def expires_after(state: UserState, now: float) -> float:
    """When ``state``, last written at ``now``, is no longer needed: nothing it holds is in any
    window by then, and no decision can still reach a call it holds as undecided. The link of a
    decision to the state lives as long."""
    kept = UNDECIDED_HOURS if state.pending else RETAIN_HOURS
    return now + (kept + 2) * HOUR_S


__all__ = [
    "MAX_CURRENCIES_PER_HOUR",
    "MAX_PENDING",
    "RETAIN_HOURS",
    "UNDECIDED_HOURS",
    "Bucket",
    "UserPending",
    "UserState",
    "expires_after",
    "hour_of",
    "judge_user",
    "longest_window",
    "no_end_user",
    "over_bound",
    "reserved_user",
    "resolved_user",
    "settled_user",
    "too_many_currencies",
    "window_held",
]
