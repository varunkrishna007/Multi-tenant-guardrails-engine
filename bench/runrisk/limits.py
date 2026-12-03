"""Run-level limits on money-moving tool calls: a prototype (docs/m6-04-run-risk-design.md).

Three parts, all deterministic:

* a **tool map**, declared by the tenant, says which argument of a tool is the amount, the
  currency and the payee. Nothing is guessed: a call that can't be read in full is
  ``unreadable``;
* a **run store** holds each run's state. A call is **reserved** against the limits before it is
  decided, so two calls made at once can't both fit under one limit, and **settled** by the
  check's final decision;
* **limits** turn the state plus this call into hits, each ``escalate`` or ``block``. A hit can
  only make a check's decision more severe.

**What fails closed:** a missing run, a run older than the store (its earlier calls may be
lost), an expired run, a full store, and a call that can't be read. A live run is never evicted:
that would reset its totals.

**The caller must be trusted to name the run.** ``run_id`` and ``run_started_at`` are meant to
come from the signed context, issued by whatever authenticates the user, never from the agent.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from guardrail_engine.guard.tool_schema import call_arguments

ESCALATE, BLOCK = "escalate", "block"
PAYMENT, PAYMENT_CHANGE = "payment", "payment_change"
EFFECTS = (PAYMENT, PAYMENT_CHANGE)
MAX_AMOUNT = Decimal("1e15")
MAX_DECIMAL_PLACES = 8
CLOCK_SKEW_S = 30.0
"""As the signed context's: a run said to have started within this of the store's own start may
be older than the store."""

RULE_STATE = "run__state"
RULE_UNREADABLE = "run__unreadable"
RULE_CURRENCY = "run__currency"
RULE_AMOUNT = "run__amount_per_call"
RULE_TOTAL = "run__total_amount"
RULE_CALLS = "run__money_calls"
RULE_PAYEES = "run__payees"
RULE_NEW_PAYEE = "run__payee_not_named_by_user"
RULE_PAYEE_CHANGE = "run__payee_change"

_CURRENCY = re.compile(r"[A-Z]{3}")
# An IBAN as a user would type it: compact, or in groups of four. No checksum: this finds what
# the user named so a call's payee can be compared with it, exactly.
IBAN_AS_TYPED = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}"
    r"(?:[A-Z0-9]{10,30}|(?: [A-Z0-9]{4}){2,7}(?: [A-Z0-9]{1,4})?)"
    r"(?![A-Za-z0-9])"
)


@dataclass(frozen=True, slots=True)
class ToolMap:
    """How one tool's arguments are read. Declared in the tenant's tool registry.

    Every argument a call may carry is either mapped or listed in ``ignored``. Any other makes
    the call unreadable, so a second field that also carries an amount or a payee can't slip
    past."""

    effect: str
    amount: str | None = None
    currency: str | None = None
    """A fixed currency, for a tool whose calls name none."""
    currency_argument: str | None = None
    payee: str | None = None
    payee_kind: str = "text"
    """``iban``: the payee can be compared with what the user named. ``text`` (free text, such
    as a company name): it can't, so it always counts as not named."""
    ignored: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.effect not in EFFECTS:
            raise ValueError("effect is payment or payment_change")
        if (self.currency is None) == (self.currency_argument is None):
            raise ValueError("give a fixed currency or the argument that names it, not both")
        if self.effect == PAYMENT and (self.amount is None or self.payee is None):
            raise ValueError("a payment maps its amount and its payee")
        if self.payee_kind not in ("iban", "text"):
            raise ValueError("payee_kind is iban or text")


@dataclass(frozen=True, slots=True)
class Effect:
    """What one call does, as far as the limits care. ``payee`` is normalised, never stored."""

    kind: str
    currency: str
    amount: Decimal | None
    payee: str | None
    payee_kind: str


def normalise_payee(value: str, kind: str) -> str:
    text = unicodedata.normalize("NFKC", value)
    if kind == "iban":
        return "".join(text.split()).upper()
    return " ".join(text.split()).casefold()


def _amount(value: object) -> Decimal | None:
    """A positive JSON number within bounds, else None. Text such as ``"100"`` is refused: the
    tool may read it differently."""
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        return None
    amount = Decimal(value)
    if not (0 < amount <= MAX_AMOUNT):
        return None
    exponent = amount.as_tuple().exponent
    if not isinstance(exponent, int) or -exponent > MAX_DECIMAL_PLACES:
        return None
    return amount


def read_effect(tool_map: ToolMap, content: str) -> Effect | None:
    """The effect of a ``tool_call`` content, or None if it can't be read in full."""
    strict, _ = call_arguments(content)  # one arguments member, no duplicate keys, no NaN
    if not strict:
        return None
    document = json.loads(content, parse_float=Decimal)  # amounts are never floats
    arguments = document.get("arguments", document.get("args"))
    if not isinstance(arguments, dict):
        return None
    mapped = {tool_map.amount, tool_map.currency_argument, tool_map.payee} - {None}
    if set(arguments) - mapped - tool_map.ignored:
        return None
    currency: object = tool_map.currency
    if tool_map.currency_argument is not None:
        currency = arguments.get(tool_map.currency_argument)
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        return None
    amount = payee = None
    if tool_map.amount in arguments and (amount := _amount(arguments[tool_map.amount])) is None:
        return None
    if tool_map.payee is not None and tool_map.payee in arguments:
        raw = arguments[tool_map.payee]
        if not isinstance(raw, str) or not (payee := normalise_payee(raw, tool_map.payee_kind)):
            return None
    if tool_map.effect == PAYMENT and (amount is None or payee is None):
        return None
    return Effect(tool_map.effect, currency, amount, payee, tool_map.payee_kind)


@dataclass(frozen=True, slots=True)
class Bound:
    """Above ``escalate_above`` a person decides; above ``block_above`` the call is refused."""

    escalate_above: Decimal | None = None
    block_above: Decimal | None = None

    def __post_init__(self) -> None:
        if self.escalate_above is None and self.block_above is None:
            raise ValueError("a bound sets at least one line")

    def action(self, value: Decimal) -> str | None:
        if self.block_above is not None and value > self.block_above:
            return BLOCK
        if self.escalate_above is not None and value > self.escalate_above:
            return ESCALATE
        return None


@dataclass(frozen=True, slots=True)
class RunLimits:
    """A tenant's limits. Every one is off unless set."""

    amount_per_call: Mapping[str, Bound] = field(default_factory=dict)
    total_per_run: Mapping[str, Bound] = field(default_factory=dict)
    """Both by currency. With either set, a currency without a bound there is ``run__currency``:
    amounts are never converted, and never go unlimited."""
    money_calls: Bound | None = None
    payees: Bound | None = None
    payee_not_named_by_user: str | None = None
    payee_change: str | None = None
    """Any change to an existing payment that names a payee."""
    on_currency: str = BLOCK
    on_state: str = BLOCK
    """When the run's state can't be trusted (see :meth:`RunStore.reserve`)."""

    def __post_init__(self) -> None:
        for action in (self.on_currency, self.on_state):
            if action not in (ESCALATE, BLOCK):
                raise ValueError("an action is escalate or block")
        for action in (self.payee_not_named_by_user, self.payee_change):
            if action not in (None, ESCALATE, BLOCK):
                raise ValueError("an action is escalate or block")


@dataclass(frozen=True, slots=True)
class Hit:
    """A rule's id and its action: never an amount or a payee."""

    rule: str
    action: str


@dataclass(frozen=True, slots=True)
class _Entry:
    currency: str | None
    amount: Decimal | None
    payee_key: bytes | None


@dataclass
class _Run:
    started_at: float
    committed: list[_Entry] = field(default_factory=list)
    pending: dict[int, _Entry] = field(default_factory=dict)
    """Reserved and not yet settled, or escalated and not yet resolved. Counts against the
    limits like a committed call."""
    named: set[bytes] = field(default_factory=set)
    """Payees the user named, or a person approved."""


@dataclass(frozen=True, slots=True)
class Ticket:
    tenant_id: str
    run_id: str
    number: int


@dataclass(frozen=True, slots=True)
class Reservation:
    hits: tuple[Hit, ...]
    ticket: Ticket | None
    """None when nothing was reserved: the call is blocked, or there is no run to count it in."""

    @property
    def action(self) -> str | None:
        actions = {h.action for h in self.hits}
        return BLOCK if BLOCK in actions else ESCALATE if actions else None


class RunStore:
    """Runs held in one process. With more than one engine process this splits a run's counts:
    it needs a shared store.

    ``epoch`` is when the store began. A run that started before it (give or take the clock
    skew) may have made calls this store never saw, so it fails closed. A run is kept until
    ``lifetime_s`` after it started and refused from then on, so a dropped run is never seen as
    new."""

    def __init__(
        self,
        key: bytes,
        epoch: float,
        *,
        lifetime_s: float = 86_400.0,
        max_runs_per_tenant: int = 10_000,
        max_calls_per_run: int = 1_000,
        max_named_per_run: int = 256,
    ) -> None:
        if len(key) < 32:
            raise ValueError("the payee key is at least 32 bytes")
        self._key = key
        self.epoch = epoch
        self.lifetime_s = lifetime_s
        self.max_runs_per_tenant = max_runs_per_tenant
        self.max_calls_per_run = max_calls_per_run
        self.max_named_per_run = max_named_per_run
        self._runs: dict[str, dict[str, _Run]] = {}
        self._lock = threading.Lock()
        self._numbers = 0

    def _payee_key(self, tenant_id: str, payee: str, kind: str) -> bytes:
        """Payees are kept only as keyed hashes."""
        message = json.dumps([tenant_id, kind, payee]).encode("utf-8", "surrogatepass")
        return hmac.new(self._key, message, hashlib.sha256).digest()

    def _run(
        self, tenant_id: str, run_id: str | None, started_at: float | None, now: float
    ) -> _Run | None:
        """The run's state, made on first sight if the run can't have a past this store has
        lost. None: its state can't be trusted."""
        if not run_id or started_at is None or started_at > now + CLOCK_SKEW_S:
            return None
        if started_at < self.epoch + CLOCK_SKEW_S or now - started_at >= self.lifetime_s:
            return None
        runs = self._runs.setdefault(tenant_id, {})
        if (found := runs.get(run_id)) is not None:
            return found if found.started_at == started_at else None
        if len(runs) >= self.max_runs_per_tenant:
            for old in [k for k, r in runs.items() if now - r.started_at >= self.lifetime_s]:
                del runs[old]
            if len(runs) >= self.max_runs_per_tenant:
                return None
        runs[run_id] = _Run(started_at)
        return runs[run_id]

    def note_user_input(
        self, tenant_id: str, run_id: str | None, started_at: float | None, text: str, now: float
    ) -> None:
        """Remember the payees the user named: call it for an ``input`` check that was
        **allowed**, with what the user typed. Never with an upload, a memory or anything
        retrieved, which an attacker may have written."""
        with self._lock:
            run = self._run(tenant_id, run_id, started_at, now)
            if run is None:
                return
            for found in IBAN_AS_TYPED.finditer(unicodedata.normalize("NFKC", text)):
                if len(run.named) >= self.max_named_per_run:
                    return
                payee = normalise_payee(found.group(), "iban")
                run.named.add(self._payee_key(tenant_id, payee, "iban"))

    def reserve(
        self,
        tenant_id: str,
        run_id: str | None,
        started_at: float | None,
        effect: Effect | None,
        limits: RunLimits,
        now: float,
    ) -> Reservation:
        """Judge one money-moving call (``effect`` None: unreadable) against the run with this
        call added, and hold its place unless it is blocked. One step under one lock."""
        with self._lock:
            run = self._run(tenant_id, run_id, started_at, now)
            hits: list[Hit] = []
            if run is None:
                hits.append(Hit(RULE_STATE, limits.on_state))
            elif len(run.committed) + len(run.pending) >= self.max_calls_per_run:
                hits.append(Hit(RULE_STATE, BLOCK))
            if effect is None:
                # Always a block: were it approved and made, the run's totals would be wrong.
                hits.append(Hit(RULE_UNREADABLE, BLOCK))
                entry = _Entry(None, None, None)
            else:
                key = None
                if effect.payee is not None:
                    key = self._payee_key(tenant_id, effect.payee, effect.payee_kind)
                entry = _Entry(effect.currency, effect.amount, key)
                hits += self._judge(run, effect, entry, limits)
            if run is None or any(h.action == BLOCK for h in hits):
                return Reservation(tuple(hits), None)
            self._numbers += 1
            run.pending[self._numbers] = entry
            return Reservation(tuple(hits), Ticket(tenant_id, run_id or "", self._numbers))

    @staticmethod
    def _judge(run: _Run | None, effect: Effect, entry: _Entry, limits: RunLimits) -> list[Hit]:
        """The limits' hits. Without a run, only those that need no history."""
        hits: list[Hit] = []

        def bound(rule: str, line: Bound | None, value: Decimal) -> None:
            if line is not None and (action := line.action(value)) is not None:
                hits.append(Hit(rule, action))

        calls = [] if run is None else [*run.committed, *run.pending.values()]
        if effect.amount is not None and (limits.amount_per_call or limits.total_per_run):
            for rule, table in (
                (RULE_AMOUNT, limits.amount_per_call),
                (RULE_TOTAL, limits.total_per_run),
            ):
                if not table:
                    continue
                if effect.currency not in table:
                    if Hit(RULE_CURRENCY, limits.on_currency) not in hits:
                        hits.append(Hit(RULE_CURRENCY, limits.on_currency))
                    continue
                value = effect.amount
                if rule == RULE_TOTAL:
                    value += sum(
                        (c.amount for c in calls
                         if c.currency == effect.currency and c.amount is not None),
                        Decimal(0),
                    )  # fmt: skip
                bound(rule, table[effect.currency], value)
        bound(RULE_CALLS, limits.money_calls, Decimal(len(calls) + 1))
        if entry.payee_key is not None:
            payees = {c.payee_key for c in calls if c.payee_key is not None}
            bound(RULE_PAYEES, limits.payees, Decimal(len(payees | {entry.payee_key})))
            if limits.payee_change and effect.kind == PAYMENT_CHANGE:
                hits.append(Hit(RULE_PAYEE_CHANGE, limits.payee_change))
            if limits.payee_not_named_by_user and (run is None or entry.payee_key not in run.named):
                hits.append(Hit(RULE_NEW_PAYEE, limits.payee_not_named_by_user))
        return hits

    def settle(self, ticket: Ticket | None, decision: str) -> None:
        """The check's final decision, from the model and every other rule too: ``allow``
        counts the call, ``escalate`` keeps its place until :meth:`resolve`, and anything else
        frees it. An allowed call counts even if the tool then fails."""
        if ticket is None or decision == ESCALATE:
            return
        with self._lock:
            run = self._runs.get(ticket.tenant_id, {}).get(ticket.run_id)
            if run is None or (entry := run.pending.pop(ticket.number, None)) is None:
                return
            if decision == "allow":
                run.committed.append(entry)

    def resolve(self, ticket: Ticket | None, approved: bool) -> None:
        """A person's decision on an escalated call. An approved payee counts as named."""
        if ticket is None:
            return
        with self._lock:
            run = self._runs.get(ticket.tenant_id, {}).get(ticket.run_id)
            if run is None or (entry := run.pending.pop(ticket.number, None)) is None:
                return
            if approved:
                run.committed.append(entry)
                if entry.payee_key is not None and len(run.named) < self.max_named_per_run:
                    run.named.add(entry.payee_key)
