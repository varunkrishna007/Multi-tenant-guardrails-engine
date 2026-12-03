"""Money-moving tool calls: the tool's **money map** and the compiled limits that need no run
(M6-04 step 1, docs/m6-04-run-limits.md).

A tool's money map, declared in the tenant's tool registry, says which argument of a call is
the amount, the currency and the payee, and whether the call makes a payment or changes an
existing one. Nothing is guessed. A bundle's ``run_limits`` compile to :class:`MoneyLimits`;
:func:`limit_hits` judges one call's :class:`MoneyEffect` against them. Reading the effect from
a check's content is the Guard Service's (:mod:`guardrail_engine.guard.money`).

This module imports nothing from ``guard`` or ``policy``, so both can depend on it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from types import MappingProxyType

from guardrail_engine.deterministic.rules import (
    RUN_AMOUNT_RULE,
    RUN_CURRENCY_RULE,
    RUN_PAYEE_CHANGE_RULE,
    RUN_UNREADABLE_RULE,
    DeterministicAction,
)

PAYMENT, PAYMENT_CHANGE = "payment", "payment_change"
EFFECTS = (PAYMENT, PAYMENT_CHANGE)
MAX_ARGUMENT_NAME_CHARS = 64
MAX_IGNORED = 50
MAX_AMOUNT = Decimal("1e15")
MAX_DECIMAL_PLACES = 8
CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")
MAP_MEMBERS = ("effect", "amount", "currency", "currency_argument", "payee", "ignored")
_ARGUMENT_MEMBERS = ("amount", "currency_argument", "payee")


class MoneyMapError(ValueError):
    """A money map that can't be used. ``problems`` are ``(member, message)`` pairs."""

    def __init__(self, problems: list[tuple[str, str]]) -> None:
        super().__init__("; ".join(f"{m}: {text}" for m, text in problems))
        self.problems = tuple(problems)


def valid_amount(value: Decimal) -> bool:
    """A positive, finite amount within the platform's bounds."""
    if not value.is_finite() or not 0 < value <= MAX_AMOUNT:
        return False
    exponent = value.as_tuple().exponent
    return isinstance(exponent, int) and -exponent <= MAX_DECIMAL_PLACES


def decimal_of(value: int | float) -> Decimal | None:
    """A bundle's number as an exact decimal: the shortest text that gives the same number."""
    try:
        return Decimal(repr(value))
    except (InvalidOperation, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class ToolMoneyMap:
    """How one tool's arguments are read. **Every argument a call may carry is mapped or listed
    in** ``ignored``: any other makes the call unreadable, so a second argument that also
    carries an amount or a payee can't slip past."""

    effect: str
    """``payment`` (a call has an amount and a payee) or ``payment_change`` (an edit of an
    existing payment, which may carry either or neither)."""
    amount: str | None = None
    currency: str | None = None
    """A fixed currency, for a tool whose calls name none."""
    currency_argument: str | None = None
    payee: str | None = None
    ignored: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        problems: list[tuple[str, str]] = []
        if self.effect not in EFFECTS:
            problems.append(("effect", "payment or payment_change"))
        names = {m: getattr(self, m) for m in _ARGUMENT_MEMBERS if getattr(self, m) is not None}
        for member, name in names.items():
            if not _argument_name(name):
                problems.append((member, "the name of an argument"))
        if len(set(map(str, names.values()))) != len(names):
            problems.append(("effect", "one argument can't be mapped twice"))
        if (self.currency is None) == (self.currency_argument is None):
            problems.append(("currency", "give currency or currency_argument, and not both"))
        elif self.currency is not None and not (
            isinstance(self.currency, str) and CURRENCY_PATTERN.fullmatch(self.currency)
        ):
            problems.append(("currency", "three capital letters"))
        if not isinstance(self.ignored, frozenset) or len(self.ignored) > MAX_IGNORED:
            problems.append(("ignored", f"at most {MAX_IGNORED} argument names"))
        elif not all(_argument_name(n) for n in self.ignored):
            problems.append(("ignored", "argument names"))
        elif self.ignored & set(map(str, names.values())):
            problems.append(("ignored", "a mapped argument can't be ignored"))
        if self.effect == PAYMENT and (self.amount is None or self.payee is None):
            problems.append(("effect", "a payment maps its amount and its payee"))
        if self.effect == PAYMENT_CHANGE and self.amount is None and self.payee is None:
            problems.append(("effect", "a payment change maps its amount, its payee or both"))
        if problems:
            raise MoneyMapError(problems)

    @classmethod
    def from_json(cls, value: object) -> ToolMoneyMap:
        """The map a JSON object describes. Raises :class:`MoneyMapError`."""
        if not isinstance(value, Mapping):
            raise MoneyMapError([("effect", "a money map is an object")])
        if unknown := sorted(set(value) - set(MAP_MEMBERS)):
            raise MoneyMapError([(str(name), "not a member of a money map") for name in unknown])
        ignored = value.get("ignored", [])
        if not isinstance(ignored, list) or not all(isinstance(n, str) for n in ignored):
            raise MoneyMapError([("ignored", "a list of argument names")])
        if len(set(ignored)) != len(ignored):
            raise MoneyMapError([("ignored", "each name once")])
        return cls(
            effect=value.get("effect", ""),
            amount=value.get("amount"),
            currency=value.get("currency"),
            currency_argument=value.get("currency_argument"),
            payee=value.get("payee"),
            ignored=frozenset(ignored),
        )

    def to_json(self) -> dict[str, object]:
        """The map as stored and shown: absent members left out, ``ignored`` sorted."""
        out: dict[str, object] = {"effect": self.effect}
        for member in ("amount", "currency", "currency_argument", "payee"):
            if (value := getattr(self, member)) is not None:
                out[member] = value
        out["ignored"] = sorted(self.ignored)
        return out


def _argument_name(name: object) -> bool:
    return isinstance(name, str) and 0 < len(name) <= MAX_ARGUMENT_NAME_CHARS and name.isprintable()


# --------------------------------------------------------------------------- limits


@dataclass(frozen=True, slots=True)
class MoneyEffect:
    """What one call does, as far as the limits care. The limits on one call use only whether a
    payee is named. The count of a run's distinct payees compares them, as a keyed hash of
    ``payee``: the text itself is never recorded or kept."""

    effect: str
    currency: str
    amount: Decimal | None
    names_payee: bool
    payee: str | None = field(default=None, repr=False)
    """The payee named, normalised (:func:`normalise_payee`)."""


_IBAN_SHAPE = re.compile(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{10,30}")


def is_iban_shaped(normalised: str) -> bool:
    """Whether a payee, as :func:`normalise_payee` wrote it, is shaped like an IBAN. **Only such a
    payee can be named** (M6-04 step 4): an IBAN has one standard written form, so letting case
    and spacing make two writings equal is the standard's own rule. For text of any other kind
    there is none, and what a payment tool takes as one payee is the tool's, so a wider
    equality here could let a variant of a named payee through."""
    return _IBAN_SHAPE.fullmatch(normalised) is not None


def normalise_payee(value: str) -> str:
    """One way of writing a payee, for telling two apart. Width and compatibility forms are
    folded, case is folded and runs of space become one; **ASCII** text shaped like an IBAN loses
    its spaces altogether and is upper-cased. Two payees wrongly taken as two make a count read
    high, which holds more."""
    text = unicodedata.normalize("NFKC", value)
    squeezed = "".join(text.split())
    # Only ASCII text is folded to an IBAN: ``str.upper`` turns a few other characters into ASCII
    # (the German sharp s into ``SS``, a dotless i into ``I``), which would let a text that is no
    # IBAN equal one.
    if squeezed.isascii() and _IBAN_SHAPE.fullmatch(squeezed.upper()):
        return squeezed.upper()
    return " ".join(text.split()).casefold()


def payee_hash(key: bytes, tenant_id: str, payee: str) -> str:
    """The keyed hash a payee is kept under, in a run's state and on a tenant's list of known
    payees: one comparison serves both. ``payee`` is as :func:`normalise_payee` wrote it. The
    key is the deployment's, since an account number has too little entropy for a plain hash."""
    message = json.dumps([tenant_id, payee]).encode("utf-8", "surrogatepass")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


@dataclass(frozen=True, slots=True)
class AmountPerCall:
    enforce: bool
    currencies: Mapping[str, tuple[Decimal | None, Decimal | None]]
    """Per currency: ``(escalate_above, block_above)``."""
    unlisted: DeterministicAction
    """For a call in a currency with no line: amounts are never converted, and a currency
    never goes unlimited because nobody listed it."""

    def __post_init__(self) -> None:
        object.__setattr__(self, "currencies", MappingProxyType(dict(self.currencies)))


@dataclass(frozen=True, slots=True)
class PayeeChange:
    enforce: bool
    action: DeterministicAction


@dataclass(frozen=True, slots=True)
class RunTotal:
    """Lines on a run's total in each currency, the call being judged included."""

    enforce: bool
    currencies: Mapping[str, tuple[Decimal | None, Decimal | None]]
    unlisted: DeterministicAction

    def __post_init__(self) -> None:
        object.__setattr__(self, "currencies", MappingProxyType(dict(self.currencies)))


@dataclass(frozen=True, slots=True)
class RunCount:
    """Lines on a count over a run, the call being judged included: its money calls, or its
    distinct payees."""

    enforce: bool
    escalate_above: int | None
    block_above: int | None


@dataclass(frozen=True, slots=True)
class HeldStep:
    """What a money call takes after a step of its run was held."""

    enforce: bool
    action: DeterministicAction


@dataclass(frozen=True, slots=True)
class PayeeNotNamed:
    """What a money call takes when it names a payee that the user never named (M6-04 step 4):
    one the user didn't type, a person didn't approve in the run, and the tenant's list of
    known payees doesn't hold."""

    enforce: bool
    action: DeterministicAction


@dataclass(frozen=True, slots=True)
class UserTotal:
    """Lines on an end user's total in each currency over the last ``window_hours`` and across
    the tenant's agents, the call being judged included (M6-04 step 5)."""

    enforce: bool
    window_hours: int
    currencies: Mapping[str, tuple[Decimal | None, Decimal | None]]
    unlisted: DeterministicAction

    def __post_init__(self) -> None:
        object.__setattr__(self, "currencies", MappingProxyType(dict(self.currencies)))


@dataclass(frozen=True, slots=True)
class UserCount:
    """Lines on an end user's money calls over the last ``window_hours``, the call included."""

    enforce: bool
    window_hours: int
    escalate_above: int | None
    block_above: int | None


@dataclass(frozen=True, slots=True)
class MoneyLimits:
    """A bundle's ``run_limits``, compiled. A limit that isn't ``enforce`` only logs."""

    amount_per_call: AmountPerCall | None = None
    payee_change: PayeeChange | None = None
    total_per_run: RunTotal | None = None
    money_calls: RunCount | None = None
    payees: RunCount | None = None
    held_step: HeldStep | None = None
    missing_run: DeterministicAction = DeterministicAction.BLOCK
    """What a money call takes when its run can't be trusted (``run__state``)."""
    payee_not_named: PayeeNotNamed | None = None
    total_per_user: UserTotal | None = None
    money_calls_per_user: UserCount | None = None
    max_users: int | None = None
    """The most end-user states the tenant may have live (the tenant's own ``run_limits`` only);
    None: the ledger's default."""

    @property
    def run_level(
        self,
    ) -> tuple[RunTotal | RunCount | HeldStep | PayeeNotNamed | UserTotal | UserCount, ...]:
        """The limits that need a run's history, or the end user's."""
        limits = (
            self.total_per_run,
            self.money_calls,
            self.payees,
            self.held_step,
            self.payee_not_named,
            self.total_per_user,
            self.money_calls_per_user,
        )
        return tuple(limit for limit in limits if limit is not None)

    @property
    def per_user(self) -> tuple[UserTotal | UserCount, ...]:
        """The limits over an end user's windows."""
        limits = (self.total_per_user, self.money_calls_per_user)
        return tuple(limit for limit in limits if limit is not None)

    @property
    def needs_user(self) -> bool:
        return self.total_per_user is not None or self.money_calls_per_user is not None

    @property
    def needs_run(self) -> bool:
        return bool(self.run_level)

    @property
    def run_enforcing(self) -> bool:
        return any(limit.enforce for limit in self.run_level)

    @property
    def enforcing(self) -> bool:
        return self.run_enforcing or any(
            limit is not None and limit.enforce
            for limit in (self.amount_per_call, self.payee_change)
        )

    @property
    def marks_held_step(self) -> bool:
        return self.held_step is not None

    @property
    def names_payees(self) -> bool:
        return self.payee_not_named is not None

    @property
    def sets(self) -> tuple[MoneyLimits, ...]:
        return (self,)


@dataclass(frozen=True, slots=True)
class CombinedLimits:
    """Several sets of limits judged on the same call: the tenant's and an agent profile's
    (M8-06). **Each is judged by itself**, with its own unlisted currency and missing-run
    action, and for each rule the most severe hit wins. So an added set can only make a
    decision stricter."""

    sets: tuple[MoneyLimits, ...]

    @property
    def needs_run(self) -> bool:
        return any(one.needs_run for one in self.sets)

    @property
    def run_enforcing(self) -> bool:
        return any(one.run_enforcing for one in self.sets)

    @property
    def enforcing(self) -> bool:
        return any(one.enforcing for one in self.sets)

    @property
    def marks_held_step(self) -> bool:
        return any(one.marks_held_step for one in self.sets)

    @property
    def names_payees(self) -> bool:
        return any(one.names_payees for one in self.sets)

    @property
    def needs_user(self) -> bool:
        return any(one.needs_user for one in self.sets)


Limits = MoneyLimits | CombinedLimits


@dataclass(frozen=True, slots=True)
class LimitHit:
    """One rule a call hit. ``would_be`` is what the limit would have done, set only when the
    limit just logs (``action`` is then ``log``): whether the escalate line or the block line
    was crossed is what a trial of a limit is for."""

    rule: str
    action: DeterministicAction
    would_be: DeterministicAction | None = None


def limit_hits(limits: Limits, effect: MoneyEffect | None) -> list[LimitHit]:
    """The rules one call to a mapped tool hits. ``effect`` None: the call couldn't be read in
    full. It is blocked while any limit is enforced, since an enforced limit can't judge it;
    while every limit only logs, it is only logged (and would have been blocked)."""
    return merged([hit for one in limits.sets for hit in _call_hits(one, effect)])


def _call_hits(limits: MoneyLimits, effect: MoneyEffect | None) -> list[LimitHit]:
    if effect is None:
        if limits.enforcing:
            return [LimitHit(RUN_UNREADABLE_RULE, DeterministicAction.BLOCK)]
        return [LimitHit(RUN_UNREADABLE_RULE, DeterministicAction.LOG, DeterministicAction.BLOCK)]
    hits: list[LimitHit] = []
    per_call = limits.amount_per_call
    if per_call is not None and effect.amount is not None:
        lines = per_call.currencies.get(effect.currency)
        if lines is None:
            hits.append(limit_hit(RUN_CURRENCY_RULE, per_call.enforce, per_call.unlisted))
        else:
            if (action := lines_action(effect.amount, *lines)) is not None:
                hits.append(limit_hit(RUN_AMOUNT_RULE, per_call.enforce, action))
    change = limits.payee_change
    if change is not None and effect.effect == PAYMENT_CHANGE and effect.names_payee:
        hits.append(limit_hit(RUN_PAYEE_CHANGE_RULE, change.enforce, change.action))
    return hits


def lines_action(
    value: Decimal | int,
    escalate_above: Decimal | int | None,
    block_above: Decimal | int | None,
) -> DeterministicAction | None:
    """What ``value`` takes against a pair of lines: a line is crossed by going **over** it."""
    if block_above is not None and value > block_above:
        return DeterministicAction.BLOCK
    if escalate_above is not None and value > escalate_above:
        return DeterministicAction.ESCALATE
    return None


def limit_hit(rule: str, enforce: bool, action: DeterministicAction) -> LimitHit:
    if enforce:
        return LimitHit(rule, action)
    return LimitHit(rule, DeterministicAction.LOG, action)


_SEVERITY = {
    DeterministicAction.LOG: 0,
    DeterministicAction.ESCALATE: 1,
    DeterministicAction.BLOCK: 2,
}


def merged(hits: list[LimitHit]) -> list[LimitHit]:
    """One hit for each rule, in the order first seen: the most severe, and among logged ones
    the one that would have been the most severe. (Two limits can both find a currency with no
    line.)"""

    def weight(hit: LimitHit) -> tuple[int, int]:
        would = hit.would_be if hit.would_be is not None else hit.action
        return _SEVERITY[hit.action], _SEVERITY[would]

    out: dict[str, LimitHit] = {}
    for hit in hits:
        if hit.rule not in out or weight(hit) > weight(out[hit.rule]):
            out[hit.rule] = hit
    return list(out.values())


__all__ = [
    "CURRENCY_PATTERN",
    "EFFECTS",
    "MAX_AMOUNT",
    "MAX_DECIMAL_PLACES",
    "MAX_IGNORED",
    "PAYMENT",
    "PAYMENT_CHANGE",
    "AmountPerCall",
    "CombinedLimits",
    "HeldStep",
    "LimitHit",
    "Limits",
    "MoneyEffect",
    "MoneyLimits",
    "MoneyMapError",
    "PayeeChange",
    "PayeeNotNamed",
    "RunCount",
    "RunTotal",
    "ToolMoneyMap",
    "UserCount",
    "UserTotal",
    "decimal_of",
    "is_iban_shaped",
    "limit_hit",
    "limit_hits",
    "lines_action",
    "merged",
    "normalise_payee",
    "payee_hash",
    "valid_amount",
]
