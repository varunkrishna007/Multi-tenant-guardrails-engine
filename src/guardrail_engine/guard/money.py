"""Reading a money-moving ``tool_call`` and the limits on **one** call (M6-04,
docs/m6-04-run-limits.md). The limits over a run's calls are judged against its state
(:mod:`~guardrail_engine.guard.run_ledger`).

A deterministic check like the others: it runs before the model call, a ``block`` makes none,
an ``escalate`` leaves the model to run and the more severe result wins, and a ``log`` is only
recorded. So a limit can only make a decision stricter. A hit is a rule id and an action,
**never an amount, a payee or an argument**.

**What is read is what the tool receives.** The content is parsed as for the argument schema
(:func:`~guardrail_engine.guard.tool_schema.call_arguments`: strict JSON, no duplicate keys,
no ``NaN``, exactly one of ``arguments`` and ``args``), with amounts as exact decimals. The
tool is the check's own ``tool``, the one the runtime will execute.

**What the limits don't see:** a tool without a money map in the tenant's registry, and a tool
the registry doesn't know.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from decimal import Decimal

from guardrail_engine.deterministic.money import (
    CURRENCY_PATTERN,
    PAYMENT,
    LimitHit,
    MoneyEffect,
    ToolMoneyMap,
    normalise_payee,
    valid_amount,
)
from guardrail_engine.deterministic.rules import DeterministicKind
from guardrail_engine.guard.tenants import ToolInfo
from guardrail_engine.guard.tool_schema import ARGUMENT_KEYS, call_arguments
from guardrail_engine.guard.verdict import DeterministicHit


def read_effect(money: ToolMoneyMap, content: str) -> MoneyEffect | None:
    """The effect of a ``tool_call`` content under a tool's money map, or None if it can't be
    read in full."""
    strict, _ = call_arguments(content)
    if not strict:
        return None
    try:
        document = json.loads(content, parse_float=Decimal)  # amounts are never floats
    except (ValueError, ArithmeticError, RecursionError):
        return None
    arguments = next((document[k] for k in ARGUMENT_KEYS if k in document), None)
    if not isinstance(arguments, dict):
        return None
    mapped = {money.amount, money.currency_argument, money.payee} - {None}
    if set(arguments) - mapped - money.ignored:
        return None
    currency: object = money.currency
    if money.currency_argument is not None:
        currency = arguments.get(money.currency_argument)
    if not isinstance(currency, str) or not CURRENCY_PATTERN.fullmatch(currency):
        return None
    amount: Decimal | None = None
    if money.amount in arguments and (amount := _amount(arguments[money.amount])) is None:
        return None
    named: str | None = None
    if money.payee is not None and money.payee in arguments:
        payee = arguments[money.payee]
        if not isinstance(payee, str) or not (named := normalise_payee(payee)):
            return None
    if money.effect == PAYMENT and (amount is None or named is None):
        return None
    return MoneyEffect(money.effect, currency, amount, named is not None, named)


def _amount(value: object) -> Decimal | None:
    """A positive JSON number within bounds. Text such as ``"100"`` is refused: the tool may
    read it differently."""
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        return None
    amount = Decimal(value)
    return amount if valid_amount(amount) else None


def money_call(
    tools: Mapping[str, ToolInfo], tool: str | None, content: str
) -> tuple[bool, MoneyEffect | None]:
    """Whether this ``tool_call`` check may move money, and what it does if it can be read in
    full. ``tools`` is the tenant's profile, ``tool`` the check's. With no tool named while the
    tenant maps any, nothing says the call moves no money, so it is one that can't be read."""
    if tool is None:
        return any(info.money is not None for info in tools.values()), None
    info = tools.get(tool)
    if info is None or info.money is None:
        return False, None
    return True, read_effect(info.money, content)


def deterministic_hits(hits: Iterable[LimitHit]) -> list[DeterministicHit]:
    return [
        DeterministicHit(
            rule=hit.rule,
            kind=DeterministicKind.RUN_LIMIT,
            action=hit.action,
            layer="tenant",
            would_be=hit.would_be,
        )
        for hit in hits
    ]


__all__ = ["deterministic_hits", "money_call", "read_effect"]
