"""What the Admin API checks about agent profiles (M8-06, docs/m8-06-agent-profiles.md) that the
compiler can't, since it takes the tenant's registry of agents and its decision records.

* **The first profiles to enforce.** Once a version with profiles enforces, a check whose context
  names no agent is blocked. So when the active version has none, whatever would enforce them (a
  publish, a promotion, or a larger share for an enforce candidate) counts the tenant's checks of
  the last :data:`CALLER_WINDOW` that named no agent, **and is refused while there is one**, or
  while they can't be counted. A rollback isn't held. **Zero isn't proof:** a caller that didn't
  run in the window isn't seen, nor is a record that was dropped.
* **Registered agents.** Where the deployment has a registrar, an assigned id that isn't one of
  the tenant's is refused: it would leave the real agent unlisted.
* **A warning** for each ``model`` agent that a limit over a run applies to: such an agent can't
  send a run handle, so the limit can't count its run.
* **A warning** for each profile whose ``loosens`` leaves its agents no enforced limit where the
  tenant has one: their unreadable money calls, or their calls in a run that can't be trusted,
  are then only logged.
* **Loosening** (``loosens``). Where there is a registrar, a publish approval names each agent
  the version gives one, with its caller setting and keys (:meth:`AgentProfileChecks.keys_of`),
  and validation shows which agents' loosening a draft changes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Final

from guardrail_engine.admin.approvals import LoosenedAgent, loosened_snapshot
from guardrail_engine.admin.lifecycle import ScopedLifecycleStores
from guardrail_engine.admin.run_store import longest_window_hours
from guardrail_engine.admin.service import DraftError
from guardrail_engine.agent_ids import MODEL
from guardrail_engine.policy.document import ParsedBundle
from guardrail_engine.policy.json_document import json_path
from guardrail_engine.policy.loosening import LooseningChange, loosened_agents, loosening_changes
from guardrail_engine.policy.profiles import has_rules_at, judged_profile
from guardrail_engine.policy.schema import UNLISTED_BLOCK, UNLISTED_TENANT_POLICY, Bundle
from guardrail_engine.registrar.model import RegistrarStore
from guardrail_engine.tenant_scope import TenantScope

logger = logging.getLogger(__name__)

CALLER_WINDOW: Final = timedelta(days=7)
"""How far back a first publish looks for checks that named no agent. Provisional."""
MOST_COUNTED: Final = 10_000
"""They are counted up to this many."""
MOST_NAMED: Final = 10
"""The most agents a warning names."""

RUN_LIMITS: Final = (
    "total_per_run",
    "money_calls",
    "payees",
    "held_step",
    "payee_not_named_by_user",
    "total_per_user",
    "money_calls_per_user",
)
"""The members of ``run_limits`` that judge a run."""
MONEY_LIMITS: Final = ("amount_per_call", "payee_change", *RUN_LIMITS)

CALLERS_CODE: Final = "agent_profiles.callers_without_agent"
UNCOUNTABLE_CODE: Final = "agent_profiles.callers_unknown"
UNREGISTERED_CODE: Final = "agent_profiles.agent_not_registered"


@dataclass(frozen=True, slots=True)
class AgentReport:
    """What validation says about a draft's agent profiles."""

    first_profiles: bool
    """The active version has none: enforcing this draft is what starts blocking checks that
    name no agent."""
    checks_without_agent: int | None
    """In the window, up to :data:`MOST_COUNTED`. None: they can't be counted here."""
    warnings: tuple[str, ...]
    loosening: tuple[LooseningChange, ...] = ()
    """The agents whose loosening the draft changes, from the active version."""

    def as_dict(self) -> dict[str, Any]:
        return {
            "first_profiles": self.first_profiles,
            "checks_without_agent": self.checks_without_agent,
            "window_days": CALLER_WINDOW.days,
            "counted_up_to": MOST_COUNTED,
            "warnings": list(self.warnings),
            "loosening": [change.as_dict() for change in self.loosening],
        }


class AgentProfileChecks:
    def __init__(
        self,
        lifecycle: ScopedLifecycleStores,
        *,
        records: Any | None = None,
        registry: RegistrarStore | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """``records``: **where the Guard Service writes its decision records**, with
        ``count_without_agent(scope, since, most)``. Without it nothing can be counted, and no
        first version with profiles can enforce. ``registry``: the registrar's, if the
        deployment has one."""
        self._lifecycle = lifecycle
        self._records = records
        self._registry = registry
        self._clock = clock

    async def _document(self, scope: TenantScope, version: int | None) -> dict[str, Any] | None:
        if version is None:
            return None
        return await self._lifecycle.scoped(scope).document(scope.tenant_id, version)

    async def _first_profiles(self, scope: TenantScope, active: int | None) -> bool:
        document = await self._document(scope, active)
        return document is None or document.get("agent_profiles") is None

    def loosened_ids(self, document: dict[str, Any]) -> tuple[str, ...] | None:
        """The agents ``document`` gives a loosening, in order, or None with no registrar: the
        rules about their keys need one."""
        if self._registry is None:
            return None
        return tuple(sorted(loosened_agents(document)))

    async def keys_of(self, scope: TenantScope, ids: tuple[str, ...]) -> tuple[LoosenedAgent, ...]:
        """The registry's view of those agents now, as a publish approval holds it."""
        if self._registry is None or not ids:
            return ()
        records = await self._registry.scoped_for_registrar(scope).records()
        return loosened_snapshot(records, ids)

    async def _agentless(self, scope: TenantScope) -> int | None:
        count = getattr(self._records, "count_without_agent", None)
        if count is None:
            return None
        try:
            return int(await count(scope, self._clock() - CALLER_WINDOW, MOST_COUNTED))
        except Exception as exc:
            logger.error("checks without an agent can't be counted (%s)", type(exc).__name__)
            return None

    async def enforce_errors(
        self, scope: TenantScope, document: dict[str, Any], active: int | None
    ) -> list[DraftError]:
        """For a publish, a promotion or a larger share that would enforce ``document`` while
        ``active`` is the active version."""
        if document.get("agent_profiles") is None or not await self._first_profiles(scope, active):
            return []
        found = await self._agentless(scope)
        if found == 0:
            return []
        if found is None:
            return [
                DraftError(
                    UNCOUNTABLE_CODE,
                    "$.agent_profiles",
                    "the checks that named no agent can't be counted here, so a first version "
                    "with agent profiles can't enforce: it needs the stored decision records",
                )
            ]
        some = f"at least {found}" if found >= MOST_COUNTED else str(found)
        return [
            DraftError(
                CALLERS_CODE,
                "$.agent_profiles",
                f"{some} checks in the last {CALLER_WINDOW.days} days named no agent, and this "
                "version would block them: move those callers to contexts that name an agent, "
                "then wait until their old checks are outside that time",
            )
        ]

    async def _agents(self, scope: TenantScope) -> dict[str, str] | None:
        """The tenant's agents and their callers, or None with no registrar."""
        if self._registry is None:
            return None
        records = await self._registry.scoped_for_registrar(scope).records()
        return {record.agent_id: record.caller for record in records}

    async def registration_errors(
        self, scope: TenantScope, parsed: ParsedBundle
    ) -> list[DraftError]:
        section = parsed.bundle.agent_profiles
        if section is None:
            return []
        known = await self._agents(scope)
        if known is None:
            return []
        return [
            DraftError(
                UNREGISTERED_CODE,
                json_path(("agent_profiles", "agents", agent)),
                "not an agent registered to this tenant",
            )
            for agent in sorted(set(section.agents) - set(known))
        ]

    async def warnings(self, scope: TenantScope, parsed: ParsedBundle) -> list[str]:
        bundle = parsed.bundle
        found = _end_user_hold(bundle)
        if bundle.agent_profiles is None:
            return found
        found += _only_logged(bundle)
        known = await self._agents(scope) or {}
        affected = sorted(
            agent
            for agent, caller in known.items()
            if caller == MODEL and _judges_a_run(bundle, agent)
        )
        if affected:
            found.append(
                "a limit over a run applies to model agents, which can't send a run handle, so "
                "it can't count their runs (each money call of theirs is in no run): "
                f"{_some(affected)}"
            )
        return found

    async def report(self, scope: TenantScope, parsed: ParsedBundle) -> AgentReport | None:
        """None for a bundle without agent profiles that changes no agent's loosening."""
        state = await self._lifecycle.scoped(scope).state(scope.tenant_id)
        active = await self._document(scope, state.active)
        changes = loosening_changes(active, parsed.document)
        profiled = parsed.bundle.agent_profiles is not None
        if not profiled and not changes and longest_window_hours(parsed.bundle) is None:
            return None
        first = profiled and (active is None or active.get("agent_profiles") is None)
        return AgentReport(
            first,
            await self._agentless(scope) if first else 0,
            tuple(await self.warnings(scope, parsed)),
            changes,
        )


def _end_user_hold(bundle: Bundle) -> list[str]:
    """What a limit for each end user costs when the record of its windows begins again (M6-04
    step 5): say it plainly, with the window it would hold for."""
    longest = longest_window_hours(bundle)
    if longest is None:
        return []
    action = (bundle.run_limits.on_missing_run if bundle.run_limits is not None else None) or (
        "block"
    )
    what = "refused" if action == "block" else "sent to a person"
    return [
        f"after a restart or failover of the run store, or a change of the end-user key, a money "
        f"call under a limit for each end user is {what} (run__state, run__user_window) until the "
        f"record has been whole for the limit's window: up to {longest} hours for this draft"
    ]


def _some(names: list[str]) -> str:
    more = f" and {len(names) - MOST_NAMED} more" if len(names) > MOST_NAMED else ""
    return f"{', '.join(names[:MOST_NAMED])}{more}"


def _enforced(sets: tuple[Any, ...], members: tuple[str, ...]) -> bool:
    return any(
        (limit := getattr(one, member, None)) is not None and limit.mode == "enforce"
        for one in sets
        for member in members
    )


def _only_logged(bundle: Bundle) -> list[str]:
    """For the profiles whose ``loosens`` replaces the tenant's enforced limits so that none
    stays: an enforced limit is also what blocks a money call that can't be read, and, for a
    limit over a run, a call in a run that can't be trusted (docs/m8-06-agent-profiles.md)."""
    section, tenant = bundle.agent_profiles, bundle.run_limits
    assert section is not None
    tool_call = bundle.guard_points.get("tool_call")
    if tenant is None or (tool_call is not None and not tool_call.enabled):
        return []
    unread, untrusted = [], []
    for name, profile in sorted(section.profiles.items()):
        replaced = None if profile.loosens is None else profile.loosens.run_limits
        if replaced is None:
            continue
        own = SimpleNamespace(
            **{
                member: getattr(replaced, member, None) or getattr(tenant, member)
                for member in MONEY_LIMITS
            }
        )
        theirs = (own, profile.run_limits)  # the second is what the profile adds, if anything
        for members, found in ((MONEY_LIMITS, unread), (RUN_LIMITS, untrusted)):
            if _enforced((tenant,), members) and not _enforced(theirs, members):
                found.append(name)
    run = "a money call of theirs in a run that can't be trusted"
    said = (
        (unread, "no money limit enforced, so a money call of theirs that can't be read"),
        (untrusted, f"no limit over a run enforced, so {run}"),
    )
    return [
        f"loosens leaves the agents of these profiles {what} is only logged: {_some(names)}"
        for names, what in said
        if names
    ]


async def label_profile(
    lifecycle: ScopedLifecycleStores,
    scope: TenantScope,
    version: int | None,
    agent_id: str | None,
    guard_point: str,
) -> str | None:
    """The agent profile whose golden sets take the label of a resolved escalation: the one
    that judged it, **if it had rules of its own at that guard point** in the version that
    decided. Otherwise None, the tenant's: a profile with no rules there asked what the tenant
    asks, and no rule would ever be measured on a set of its own."""
    if version is None or agent_id is None:
        return None
    document = await lifecycle.scoped(scope).document(scope.tenant_id, version)
    if document is None:
        return None
    profile = judged_profile(document, agent_id)
    if profile is None or not has_rules_at(document, profile, guard_point):
        return None
    return profile


def _judges_a_run(bundle: Bundle, agent: str) -> bool:
    """Whether a limit over a run applies to this agent under ``bundle``."""
    section = bundle.agent_profiles
    assert section is not None
    name = section.agents.get(agent, section.unlisted_agents)
    if name == UNLISTED_BLOCK:
        return False
    sets = [bundle.run_limits]
    if name != UNLISTED_TENANT_POLICY:
        profile = section.profiles.get(name)
        sets.append(None if profile is None else profile.run_limits)
    return any(
        found is not None and any(getattr(found, member) for member in RUN_LIMITS) for found in sets
    )


__all__ = [
    "CALLERS_CODE",
    "CALLER_WINDOW",
    "MOST_COUNTED",
    "UNCOUNTABLE_CODE",
    "UNREGISTERED_CODE",
    "AgentProfileChecks",
    "AgentReport",
]
