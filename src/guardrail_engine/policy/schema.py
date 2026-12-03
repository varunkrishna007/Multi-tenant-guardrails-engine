"""The tenant policy bundle schema (design §Config model, plus backlog M1-01 additions).

Pydantic checks only JSON shape: types, unknown fields and required fields. Every product
rule (AC-C1) lives in the compiler, so it gets its own stable error code. That is why
enum-like fields are plain ``str`` here.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer

from guardrail_engine.tenant_ids import TENANT_ID_PATTERN, is_valid_tenant_id

GUARD_POINTS = ("input", "plan", "tool_call", "tool_result", "output")
FAIL_MODES = ("closed", "open")
RULE_MODES = ("enforce", "shadow")
SEVERITIES = ("low", "medium", "high")
DETERMINISTIC_ACTIONS = ("block", "escalate", "redact", "log")  # PF-11
ESCALATION_TARGETS = ("queue", "webhook")  # S1
STORE_CONTENT = ("hash_only", "full")  # R3: "full" is post-redaction content (class C)
RUN_LIMIT_MODES = ("log", "enforce")
RUN_LIMIT_ACTIONS = ("escalate", "block")
MAX_LIMIT_CURRENCIES = 32
MAX_RUN_COUNT_LINE = 1_000
"""As many money calls as a run's state holds: a higher line could never be crossed."""
MAX_USER_COUNT_LINE = 100_000
"""A line on an end user's money calls over a window."""
MIN_WINDOW_HOURS, MAX_WINDOW_HOURS, DEFAULT_WINDOW_HOURS = 1, 168, 24
MAX_USERS_PER_TENANT = 1_000_000


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Thresholds(_Strict):
    block_at: float | None = None
    escalate_at: float | None = None


class Defaults(Thresholds):
    fail_mode: str | None = None


class GuardPointConfig(_Strict):
    enabled: bool = True
    max_input_tokens: int | None = Field(default=None, ge=1)
    chunk_tokens: int | None = Field(default=None, ge=1)
    fail_mode: str | None = None
    tool_allowlist: list[str] | None = None
    stream_window: str | None = None


class Rule(Thresholds):
    """A tenant rule, compiled to the ``noul`` question ``t__<id>``."""

    id: str
    guard_points: list[str]
    question: str | None = None
    true_description: str | None = None
    false_description: str | None = None
    severity: str = "medium"
    mode: str = "enforce"
    origin: str = "custom"
    """``custom``, ``template:<id>@<version>`` or ``fork:<pack rule key>`` (R1)."""
    template_unedited: bool = False


class Override(Thresholds):
    """Changes to a floor (``p__``) or pack (``d__``) rule.

    Only lowering ``block_at`` and ``escalate_at`` is allowed. The other fields exist so
    that attempts to disable, shadow or reword a platform rule get a specific error code.
    """

    rule: str
    enabled: bool | None = None
    mode: str | None = None
    question: str | None = None
    true_description: str | None = None
    false_description: str | None = None
    max_action: str | None = None
    """Never changeable by a tenant: naming it with a different value than the catalog's gets
    ``override.max_action_edited`` (M4-10). Exists so the attempt has a specific error."""
    justification: str | None = None
    """Why the tenant opts out of this rule. Required with ``enabled: false`` on a rule of a
    per-rule-optional pack (R4.6, M4-10), and kept in the class A audit event of the publish."""

    @model_serializer(mode="wrap")
    def _omit_unset_m4_10_fields(self, handler: Any) -> dict[str, Any]:
        """The two fields M4-10 added are optional and left out of a dump when unset, so the
        content a version 1 bundle document means (and its frozen defaults snapshot) is the
        one it had before them."""
        data: dict[str, Any] = handler(self)
        for name in ("max_action", "justification"):
            if data.get(name) is None:
                data.pop(name, None)
        return data


class PiiConfig(_Strict):
    detect: list[str] = Field(default_factory=list)
    action: str = "redact"


class DenyPattern(_Strict):
    id: str
    regex: str
    action: str = "block"


class Deterministic(_Strict):
    pii: PiiConfig | None = None
    deny_patterns: list[DenyPattern] = Field(default_factory=list)


class AmountLines(_Strict):
    """One currency's lines: a call over ``escalate_above`` goes to a person, one over
    ``block_above`` is refused. Numbers, never text."""

    escalate_above: float | None = Field(default=None, strict=True)
    block_above: float | None = Field(default=None, strict=True)


class AmountPerCallLimit(_Strict):
    mode: str
    """``log`` or ``enforce``. **No default**: nothing is enforced, or only logged, by
    leaving it out."""
    currencies: dict[str, AmountLines]
    unlisted_currency: str = "block"


class PayeeChangeLimit(_Strict):
    mode: str
    action: str


class TotalPerRunLimit(_Strict):
    """Lines on a run's total in each currency, the call being judged included."""

    mode: str
    currencies: dict[str, AmountLines]
    unlisted_currency: str = "block"


class RunCountLimit(_Strict):
    """Lines on a count over a run, the call being judged included. Whole numbers."""

    mode: str
    escalate_above: int | None = Field(default=None, strict=True)
    block_above: int | None = Field(default=None, strict=True)


class HeldStepLimit(_Strict):
    mode: str
    action: str


class PayeeNotNamedLimit(_Strict):
    """A money call that names a payee the user never named (M6-04 step 4)."""

    mode: str
    action: str


class UserTotalLimit(_Strict):
    """Lines on an end user's total in each currency over a rolling window (M6-04 step 5)."""

    mode: str
    currencies: dict[str, AmountLines]
    unlisted_currency: str = "block"
    window_hours: int | None = Field(default=None, strict=True)
    """Whole hours, 1 to 168. Default 24."""


class UserCountLimit(_Strict):
    """Lines on an end user's money calls over a rolling window (M6-04 step 5)."""

    mode: str
    escalate_above: int | None = Field(default=None, strict=True)
    block_above: int | None = Field(default=None, strict=True)
    window_hours: int | None = Field(default=None, strict=True)


_NEW_LIMITS = (
    "total_per_run",
    "money_calls",
    "payees",
    "held_step",
    "on_missing_run",
    "payee_not_named_by_user",
    "total_per_user",
    "money_calls_per_user",
    "max_users_per_tenant",
)


class RunLimits(_Strict):
    """Limits on money-moving tool calls (M6-04), schema version 2. Each is off unless it is
    here. They apply to tools with a money map in the tenant's registry.

    ``amount_per_call`` and ``payee_change`` judge one call. The rest judge a **run**, and need
    the deployment to keep run state."""

    amount_per_call: AmountPerCallLimit | None = None
    payee_change: PayeeChangeLimit | None = None
    total_per_run: TotalPerRunLimit | None = None
    money_calls: RunCountLimit | None = None
    payees: RunCountLimit | None = None
    """Distinct payees."""
    held_step: HeldStepLimit | None = None
    """Once an ``input`` or ``tool_result`` check of the run is held."""
    on_missing_run: str | None = None
    """``block`` (the default) or ``escalate``: what a money call takes when its run can't be
    trusted. Only with a limit that judges a run."""
    payee_not_named_by_user: PayeeNotNamedLimit | None = None
    """A payee the user never typed, a person never approved in the run, and the tenant's list
    of known payees doesn't hold. Needs a run."""
    total_per_user: UserTotalLimit | None = None
    """An end user's total over a window, across the tenant's agents (M6-04 step 5)."""
    money_calls_per_user: UserCountLimit | None = None
    max_users_per_tenant: int | None = Field(default=None, strict=True)
    """The most end-user states live at once, 1 to 1,000,000. The tenant's own ``run_limits``
    only."""

    @model_serializer(mode="wrap")
    def _omit_unset_run_state_limits(self, handler: Any) -> dict[str, Any]:
        """The limits added later are left out of a dump when unset, so a bundle written
        without them reads as it did."""
        data: dict[str, Any] = handler(self)
        for name in _NEW_LIMITS:
            if data.get(name) is None:
                data.pop(name, None)
        return data


URL_FORMAT = {"format": "uri"}
"""Marks a bundle field that holds a URL (JSON Schema ``format: uri``). Such a value may be a
bearer secret (a webhook with a token in its path or query), so anything that records bundle
content outside the policy store (the class A diff, M1-11) records only its scheme, host and
hash. Metadata only: it changes no validation, default or hash."""


class Escalation(_Strict):
    target: str = "queue"
    url: str | None = Field(default=None, json_schema_extra=URL_FORMAT)


class Audit(_Strict):
    records_days: int | None = None
    store_content: str = "hash_only"
    content_days: int | None = None


class LoosenedRunLimits(_Strict):
    """The members of ``run_limits`` a profile may replace (M8-06). **Not** ``held_step``, which
    answers what a run has read whatever the lines are, **nor** ``on_missing_run``."""

    amount_per_call: AmountPerCallLimit | None = None
    payee_change: PayeeChangeLimit | None = None
    total_per_run: TotalPerRunLimit | None = None
    money_calls: RunCountLimit | None = None
    payees: RunCountLimit | None = None

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler: Any) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        return {name: value for name, value in data.items() if value is not None}


class Loosens(_Strict):
    """What can make a profile's agents milder than **the tenant's policy in the same
    version** (M8-06). It can't touch a floor or pack rule: there is no way to name one."""

    tools: list[str] | None = None
    """Tools allowed **whatever the tenant's list or the profile's says**, where either is in
    force."""
    run_limits: LoosenedRunLimits | None = None
    """Each member **replaces** the tenant's member of the same name."""

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler: Any) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        return {name: value for name, value in data.items() if value is not None}


class AgentProfile(_Strict):
    """What one profile changes of the tenant's policy for the agents that have it (M8-06).
    ``tools``, ``run_limits`` and ``rules`` only add; **only what is under** ``loosens`` **can
    make an agent milder.** A member this version doesn't have is refused, never ignored."""

    tools: list[str] | None = None
    """At ``plan`` and ``tool_call``: a tool must be in this list **and** in the tenant's list
    for that guard point, where it has one. An empty list allows no tool."""
    run_limits: RunLimits | None = None
    """Money limits judged **as well as** the tenant's."""
    rules: list[Rule] | None = None
    """Tenant rules that only this profile's agents are asked, **as well as** the floor's, the
    packs' and the tenant's. Their ids are unique across the bundle."""
    loosens: Loosens | None = None

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler: Any) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        return {name: value for name, value in data.items() if value is not None}


UNLISTED_TENANT_POLICY = "tenant_policy"
UNLISTED_BLOCK = "block"
RESERVED_PROFILE_NAMES = (UNLISTED_TENANT_POLICY, UNLISTED_BLOCK)
"""What ``unlisted_agents`` may say besides a profile's name, so no profile may have one."""
PROFILE_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,63}")
MAX_AGENT_PROFILES = 20
MAX_PROFILE_ASSIGNMENTS = 500
"""The most agents a tenant registers."""


class AgentProfiles(_Strict):
    """Per-agent guardrails (M8-06), schema version 3. **The verified context's agent picks the
    profile.** While a version has this, a check whose context names no agent is blocked."""

    unlisted_agents: str
    """What an agent not in ``agents`` gets: ``tenant_policy``, ``block``, or a profile's name.
    **No default.**"""
    profiles: dict[str, AgentProfile]
    agents: dict[str, str]
    """Agent id to profile name."""


class Bundle(_Strict):
    """The model the compiler works on: a document read under its ``schema_version``.

    Defaults here belong to the schema versions that have them and are frozen with those.
    Don't change a default or add a defaulted field without a new schema version: see
    ``policy/document.py``.
    """

    schema_version: int
    tenant_id: str
    version: int = Field(ge=1)
    extends: list[str]
    defaults: Defaults = Field(default_factory=Defaults)
    guard_points: dict[str, GuardPointConfig] = Field(default_factory=dict)
    rules: list[Rule] = Field(default_factory=list)
    overrides: list[Override] = Field(default_factory=list)
    deterministic: Deterministic = Field(default_factory=Deterministic)
    escalation: Escalation = Field(default_factory=Escalation)
    audit: Audit = Field(default_factory=Audit)
    run_limits: RunLimits | None = None
    """Schema version 2. Version 1 documents have none."""
    agent_profiles: AgentProfiles | None = None
    """Schema version 3. Earlier versions have none."""

    @model_serializer(mode="wrap")
    def _omit_unset_later_members(self, handler: Any) -> dict[str, Any]:
        """Left out of a dump when unset, so an earlier version's document means what it
        meant."""
        data: dict[str, Any] = handler(self)
        for name in ("run_limits", "agent_profiles"):
            if data.get(name) is None:
                data.pop(name, None)
        return data

    @field_validator("tenant_id")
    @classmethod
    def _tenant_id_format(cls, value: str) -> str:
        """One id rule everywhere (B3): a clear error at publish rather than a
        tenant that can be published but never authenticate."""
        if not is_valid_tenant_id(value):
            raise ValueError(f"tenant_id must match {TENANT_ID_PATTERN.pattern}")
        return value
