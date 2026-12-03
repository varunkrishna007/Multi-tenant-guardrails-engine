"""The compiled deterministic rules of a guard point (M3-01).

The policy compiler turns a bundle's ``deterministic.deny_patterns`` and a guard point's
``tool_allowlist`` into these, once, when the bundle compiles: an invalid pattern is a
validation error then, so nothing is compiled on the check path. The Guard Service
(:mod:`guardrail_engine.guard.deterministic`) runs them before the model call.

**Rule ids.** A fired rule is reported by id and nothing else, never by the text it matched:

=====================  ==============================================================
``deny__<id>``         a tenant's deny pattern (``deterministic.deny_patterns[].id``)
``tool_allowlist``     a ``tool_call`` for a tool outside the guard point's allow-list
``tool_mismatch``      a ``tool_call`` whose content names a different tool than the
                       check's ``tool``
``tool_schema``        a ``tool_call`` whose arguments don't satisfy the JSON Schema the
                       tool registry holds for the tool (M3-03)
``xtenant_identifier`` another tenant's identifier in a ``tool_result`` or ``output``
``size_limit``         content over the guard point's maximum content tokens
``run__*``             a bundle's money limits on a ``tool_call`` to a tool with a money map
                       (M6-04): on one call, ``run__amount_per_call``, ``run__payee_change``,
                       ``run__currency`` and ``run__unreadable``; over the calls of a run,
                       ``run__total_amount``, ``run__money_calls``, ``run__payees``,
                       ``run__held_step``, ``run__payee_not_named_by_user`` (a payee the
                       user never named, M6-04 step 4); over an end user's last hours (M6-04
                       step 5), ``run__user_total`` and ``run__user_money_calls``; and
                       ``run__state`` (the run can't be trusted), with ``run__user_window``
                       beside it where the cause is the end user's window not being whole yet
``p__secret``          a credential in a known format (M7-01): a ``block`` at ``plan``,
                       ``tool_call``, ``tool_result`` and ``output``, a ``redact`` at
                       ``input`` (the floor rule's own id: the model question stays for
                       the formats nothing here can recognise)
=====================  ==============================================================

This module imports nothing from ``guard`` or ``policy``, so both can depend on it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from guardrail_engine.deterministic.regex import CompiledRegex

if TYPE_CHECKING:  # ``money`` imports this module's ids and actions
    from guardrail_engine.deterministic.money import MoneyLimits


class DeterministicAction(StrEnum):
    """What a deterministic rule does."""

    BLOCK = "block"
    """Content is not released and **no model call is made**."""
    ESCALATE = "escalate"
    """The model still runs; the more severe of the two results wins."""
    REDACT = "redact"
    """Each match is replaced by :data:`REDACTION_PLACEHOLDER` before rendering."""
    LOG = "log"
    """Recorded only."""


class DeterministicKind(StrEnum):
    DENY_PATTERN = "deny_pattern"
    TOOL_ALLOWLIST = "tool_allowlist"
    TOOL_MISMATCH = "tool_mismatch"
    TOOL_SCHEMA = "tool_schema"
    CROSS_TENANT = "cross_tenant"
    SIZE_LIMIT = "size_limit"
    SECRET_FORMAT = "secret_format"
    REPEAT_ATTEMPT = "repeat_attempt"
    RUN_LIMIT = "run_limit"
    AGENT_PROFILE = "agent_profile"


REDACTION_PLACEHOLDER = "[REDACTED]"
"""What a ``redact`` deny pattern's match is replaced by. The same for every rule, so the
placeholder says nothing about what was removed."""

DENY_RULE_PREFIX = "deny__"
TOOL_ALLOWLIST_RULE = "tool_allowlist"
TOOL_MISMATCH_RULE = "tool_mismatch"
TOOL_SCHEMA_RULE = "tool_schema"
CROSS_TENANT_RULE = "xtenant_identifier"
SIZE_LIMIT_RULE = "size_limit"
SECRET_RULE = "p__secret"
SECRET_PLACEHOLDER = "[SECRET]"
"""What a known-format credential is replaced by at ``input`` (M7-01). The same for every
format, so the placeholder says nothing about which kind of credential was removed."""
REPEAT_ATTEMPT_RULE = "repeat_attempt"
RUN_AMOUNT_RULE = "run__amount_per_call"
RUN_PAYEE_CHANGE_RULE = "run__payee_change"
RUN_CURRENCY_RULE = "run__currency"
RUN_UNREADABLE_RULE = "run__unreadable"
RUN_TOTAL_RULE = "run__total_amount"
RUN_CALLS_RULE = "run__money_calls"
RUN_PAYEES_RULE = "run__payees"
RUN_HELD_RULE = "run__held_step"
RUN_PAYEE_NOT_NAMED_RULE = "run__payee_not_named_by_user"
RUN_USER_TOTAL_RULE = "run__user_total"
RUN_USER_CALLS_RULE = "run__user_money_calls"
RUN_USER_WINDOW_RULE = "run__user_window"
RUN_STATE_RULE = "run__state"
AGENT_MISSING_RULE = "agent__missing"
"""The policy has agent profiles and the check's context names no agent (M8-06)."""
AGENT_UNLISTED_RULE = "agent__unlisted"
"""The context's agent has no profile, and the policy blocks such agents."""


@dataclass(frozen=True, slots=True)
class DenyRule:
    """One compiled deny pattern."""

    id: str
    action: DeterministicAction
    regex: CompiledRegex

    @property
    def rule_id(self) -> str:
        return DENY_RULE_PREFIX + self.id


@dataclass(frozen=True, slots=True)
class GuardPointChecks:
    """The deterministic rules that apply at one guard point."""

    deny_rules: tuple[DenyRule, ...] = ()
    tool_allowlist: tuple[str, ...] | None = None
    """Enforced at ``tool_call`` (M3-01) and ``plan`` (M3-03), each against its own guard
    point's list. ``None`` means no allow-list: any tool may be called or planned. An empty
    tuple allows no tool."""
    money_limits: MoneyLimits | None = None
    """The bundle's ``run_limits`` (M6-04), at ``tool_call`` only. ``None``: none set."""
    marks_held_step: bool = False
    """At ``input`` and ``tool_result``, when the bundle limits what follows a held step
    (M6-04): a check here that isn't allowed marks its run."""
    names_payees: bool = False
    """At ``input``, when the bundle has the limit on a payee the user didn't name (M6-04 step
    4): an allowed check that the runtime says is the user's own message names the payees in
    it, in its run."""

    @property
    def empty(self) -> bool:
        return (
            not self.deny_rules
            and self.tool_allowlist is None
            and self.money_limits is None
            and not self.marks_held_step
            and not self.names_payees
        )


NO_CHECKS = GuardPointChecks()
