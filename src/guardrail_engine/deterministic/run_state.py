"""What a run holds and how a money call is judged against it (M6-04,
docs/m6-04-run-store.md). **Pure:** no clock, no I/O. Every store keeps what is here as text,
so there is one judgement of the limits wherever the state lives.

A run's state is the agent it began with, its start, the calls already allowed (as running
totals), the calls **reserved** and not yet decided, whether a step of the run was held, the
payees as keyed hashes, and which of them the user **named** (M6-04 step 4). **No amount of one
call is kept once it is counted, no payee in the clear and no content.**

A call is **reserved** before it is decided, and a reserved call counts as much as an allowed
one: so two calls made at once can't both fit under one limit. The check's final decision then
settles it. ``allow`` counts it. ``escalate`` leaves it reserved until a person decides, under
the id of its escalation item. Anything else frees it. Whatever goes unreported stays reserved,
and so counted: **a total can read high, never low.**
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
    MoneyLimits,
    limit_hit,
    lines_action,
    merged,
)
from guardrail_engine.deterministic.rules import (
    RUN_CALLS_RULE,
    RUN_CURRENCY_RULE,
    RUN_HELD_RULE,
    RUN_PAYEE_NOT_NAMED_RULE,
    RUN_PAYEES_RULE,
    RUN_TOTAL_RULE,
)

_FORMAT: Final = 1
MAX_NAMED: Final = 256
"""The payees a run keeps as named. Past it a payee isn't kept, which holds more."""


@dataclass(frozen=True, slots=True)
class RunClaim:
    """The run a check's **verified** signed context names, and whose agent it is."""

    tenant_id: str
    agent_id: str
    run_id: str
    started_at: int
    end_user: str | None = None
    """The end user's pseudonym a verified ``v4`` context names (M6-04 step 5): 32 hex characters,
    never the person's id."""
    key_since: int = 0
    """When the end-user key in use was last changed, as the context says (Unix seconds; 0: never).
    The windows of the end user are whole only from then on."""
    key_outdated: bool = False
    """The pseudonym was made under another key than the one in use (a run begun before a change of
    key): its windows are not whole for the rest of the run's life."""


@dataclass(frozen=True, slots=True)
class Pending:
    """A reserved call: allowed to no one yet, and counted as if it were."""

    number: int
    currency: str
    amount: Decimal | None
    payee: str | None
    """The keyed hash of the payee, or None if the call names none."""
    item_id: str
    """The id the call's escalation item would have: how a person's decision finds it."""
    nameable: bool = False
    """The payee is shaped like an IBAN and the tenant has the limit on a payee nobody named, so
    a person's approval names it (M6-04 step 4). Written only then."""


@dataclass(frozen=True, slots=True)
class RunState:
    agent_id: str
    started_at: int
    calls: int = 0
    """Money calls allowed, or approved by a person."""
    totals: Mapping[str, Decimal] = field(default_factory=lambda: MappingProxyType({}))
    payees: frozenset[str] = frozenset()
    pending: tuple[Pending, ...] = ()
    next_number: int = 1
    held: bool = False
    """A step of the run was held (M6-04's held-step mark). It is never unset."""
    named: frozenset[str] = frozenset()
    """The keyed hashes of the payees the user typed, and of those a person approved in the run
    (M6-04 step 4). At most :data:`MAX_NAMED`."""
    user: str | None = None
    """The end user's pseudonym the run was begun for (M6-04 step 5): a run has one for its life.
    Written with the run's first write."""

    @property
    def entries(self) -> int:
        """The calls the run holds, counted and reserved."""
        return self.calls + len(self.pending)

    def total(self, currency: str) -> Decimal:
        """Counted and reserved together."""
        return self.totals.get(currency, Decimal(0)) + sum(
            (p.amount for p in self.pending if p.currency == currency and p.amount is not None),
            Decimal(0),
        )

    def all_payees(self) -> frozenset[str]:
        return self.payees | {p.payee for p in self.pending if p.payee is not None}

    def to_json(self) -> str:
        return json.dumps(
            {
                "v": _FORMAT,
                "agent": self.agent_id,
                "start": self.started_at,
                "calls": self.calls,
                "totals": {c: str(v) for c, v in sorted(self.totals.items())},
                "payees": sorted(self.payees),
                "pending": [
                    [p.number, p.currency, None if p.amount is None else str(p.amount), p.payee,
                     p.item_id, *([True] if p.nameable else [])]
                    for p in self.pending
                ],
                "next": self.next_number,
                "held": self.held,
                **({"named": sorted(self.named)} if self.named else {}),
                **({"user": self.user} if self.user is not None else {}),
            },
            separators=(",", ":"),
        )  # fmt: skip

    @classmethod
    def from_json(cls, text: str) -> RunState:
        """What :meth:`to_json` wrote. Anything else raises ``ValueError``: a state that can't
        be read is not an empty one."""
        try:
            doc: Any = json.loads(text)
            if doc["v"] != _FORMAT:
                raise ValueError("a run state of another format")
            return cls(
                agent_id=doc["agent"],
                started_at=int(doc["start"]),
                calls=int(doc["calls"]),
                totals=MappingProxyType({c: Decimal(v) for c, v in doc["totals"].items()}),
                payees=frozenset(doc["payees"]),
                pending=tuple(
                    Pending(int(n), c, None if a is None else Decimal(a), p, i, bool(rest))
                    for n, c, a, p, i, *rest in doc["pending"]
                ),
                next_number=int(doc["next"]),
                held=bool(doc["held"]),
                named=frozenset(doc.get("named", ())),
                user=doc.get("user"),
            )
        except (KeyError, TypeError, ArithmeticError, AttributeError) as exc:
            raise ValueError(f"not a run state ({type(exc).__name__})") from None


def judge_history(
    limits: Limits,
    effect: MoneyEffect,
    payee: str | None,
    state: RunState,
    *,
    held: bool,
    known: frozenset[str] = frozenset(),
    nameable: bool = False,
) -> list[LimitHit]:
    """The hits of the limits that need the run's history, for this call added to ``state``.
    ``payee`` is the keyed hash of the call's. ``held``: a step of the run was held. ``known``:
    the tenant's list of known payees, as keyed hashes. ``nameable``: the payee is shaped like an
    IBAN, the only kind that can be named; any other is always taken as not named."""
    return merged(
        [
            hit
            for one in limits.sets
            for hit in _history_hits(
                one, effect, payee, state, held=held, known=known, nameable=nameable
            )
        ]
    )


def _history_hits(
    limits: MoneyLimits,
    effect: MoneyEffect,
    payee: str | None,
    state: RunState,
    *,
    held: bool,
    known: frozenset[str],
    nameable: bool,
) -> list[LimitHit]:
    hits: list[LimitHit] = []
    total = limits.total_per_run
    if total is not None and effect.amount is not None:
        lines = total.currencies.get(effect.currency)
        if lines is None:
            hits.append(limit_hit(RUN_CURRENCY_RULE, total.enforce, total.unlisted))
        elif (
            action := lines_action(state.total(effect.currency) + effect.amount, *lines)
        ) is not None:
            hits.append(limit_hit(RUN_TOTAL_RULE, total.enforce, action))
    calls = limits.money_calls
    if calls is not None:
        action = lines_action(state.entries + 1, calls.escalate_above, calls.block_above)
        if action is not None:
            hits.append(limit_hit(RUN_CALLS_RULE, calls.enforce, action))
    payees = limits.payees
    if payees is not None and payee is not None:
        count = len(state.all_payees() | {payee})
        action = lines_action(count, payees.escalate_above, payees.block_above)
        if action is not None:
            hits.append(limit_hit(RUN_PAYEES_RULE, payees.enforce, action))
    after = limits.held_step
    if after is not None and (held or state.held):
        hits.append(limit_hit(RUN_HELD_RULE, after.enforce, after.action))
    unnamed = limits.payee_not_named
    if (
        unnamed is not None
        and payee is not None
        and not (nameable and (payee in state.named or payee in known))
    ):
        hits.append(limit_hit(RUN_PAYEE_NOT_NAMED_RULE, unnamed.enforce, unnamed.action))
    return hits


def reserved(
    state: RunState, effect: MoneyEffect, payee: str | None, item_id: str, *, nameable: bool = False
) -> tuple[RunState, int]:
    """``state`` with the call reserved, and the reservation's number."""
    number = state.next_number
    entry = Pending(number, effect.currency, effect.amount, payee, item_id, nameable)
    return replace(state, pending=(*state.pending, entry), next_number=number + 1), number


def _counted(state: RunState, entries: tuple[Pending, ...]) -> RunState:
    totals = dict(state.totals)
    for entry in entries:
        if entry.amount is not None:
            totals[entry.currency] = totals.get(entry.currency, Decimal(0)) + entry.amount
    return replace(
        state,
        calls=state.calls + len(entries),
        totals=MappingProxyType(totals),
        payees=state.payees | {e.payee for e in entries if e.payee is not None},
    )


def settled(state: RunState, number: int, *, allowed: bool) -> RunState | None:
    """``state`` once the reservation is counted (``allowed``) or freed. None if it isn't
    reserved any more: settling twice counts once."""
    mine = tuple(p for p in state.pending if p.number == number)
    if not mine:
        return None
    rest = replace(state, pending=tuple(p for p in state.pending if p.number != number))
    return _counted(rest, mine) if allowed else rest


def resolved(state: RunState, item_id: str, *, approved: bool) -> RunState | None:
    """``state`` once a person decided the escalation item: every reservation under it is
    counted or freed. None if there is none: reporting a decision twice counts once.

    Two checks of one request and content share an item, so one decision is both's."""
    mine = tuple(p for p in state.pending if p.item_id == item_id)
    if not mine:
        return None
    rest = replace(state, pending=tuple(p for p in state.pending if p.item_id != item_id))
    if not approved:
        return rest
    # a person saw the call and its payee, and approved it: the run has the payee named
    return _named(_counted(rest, mine), {e.payee for e in mine if e.nameable and e.payee})


def _named(state: RunState, payees: set[str] | frozenset[str]) -> RunState:
    """``state`` with ``payees`` named, as many as fit under :data:`MAX_NAMED`."""
    room = MAX_NAMED - len(state.named)
    fresh = sorted(payees - state.named)[: max(room, 0)]
    return state if not fresh else replace(state, named=state.named | frozenset(fresh))


def name_payees(state: RunState, payees: set[str] | frozenset[str]) -> RunState | None:
    """``state`` with the payees the user typed named. None if there is nothing new to write."""
    after = _named(state, payees)
    return None if after is state else after


__all__ = [
    "Pending",
    "RunClaim",
    "RunState",
    "judge_history",
    "name_payees",
    "reserved",
    "resolved",
    "settled",
]
