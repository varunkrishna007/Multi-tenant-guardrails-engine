"""A bundle's tenant rules, **wherever they are written** (M8-06): its ``rules``, which every
agent is asked, and each agent profile's ``rules``, which only that profile's agents are asked.

**Whatever reads the tenant's rules reads them through here:** the evidence gates, calibration,
the soak's snapshots, the keys whose scores are never shown. A reader of ``bundle.rules`` alone
would pass a profile's rule by, and a gate that passes a rule by lets it enforce on no evidence.
Rule ids are unique across the bundle, so an id says which rule is meant."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from guardrail_engine.policy.schema import (
    UNLISTED_BLOCK,
    UNLISTED_TENANT_POLICY,
    Bundle,
    Rule,
)


def all_rules(bundle: Bundle) -> tuple[tuple[Rule, str | None], ...]:
    """Every tenant rule with the profile that has it (None: the tenant's own), the tenant's
    first, then each profile's in the order written."""
    found: list[tuple[Rule, str | None]] = [(rule, None) for rule in bundle.rules]
    section = bundle.agent_profiles
    if section is not None:
        for name, profile in section.profiles.items():
            found += [(rule, name) for rule in profile.rules or ()]
    return tuple(found)


def _profiles(document: Mapping[str, Any]) -> Mapping[str, Any]:
    section = document.get("agent_profiles")
    profiles = section.get("profiles") if isinstance(section, Mapping) else None
    return profiles if isinstance(profiles, Mapping) else {}


def document_rules(document: Mapping[str, Any]) -> list[tuple[dict[str, Any], str | None]]:
    """:func:`all_rules` of a document as stored, which may not be one the schema takes: what
    isn't a rule object is left out. **The objects are the document's own.**"""

    def objects(rules: object) -> list[dict[str, Any]]:
        return [r for r in rules if isinstance(r, dict)] if isinstance(rules, list) else []

    found: list[tuple[dict[str, Any], str | None]] = [
        (rule, None) for rule in objects(document.get("rules"))
    ]
    for name, profile in _profiles(document).items():
        if isinstance(profile, Mapping):
            found += [(rule, name) for rule in objects(profile.get("rules"))]
    return found


def judged_profile(document: Mapping[str, Any], agent_id: str | None) -> str | None:
    """The profile that judges a check naming ``agent_id`` under this document, or None where
    none does: no profiles, no agent, ``tenant_policy`` or ``block``."""
    section = document.get("agent_profiles")
    if agent_id is None or not isinstance(section, Mapping):
        return None
    agents = section.get("agents")
    unlisted = section.get("unlisted_agents")
    name = agents.get(agent_id, unlisted) if isinstance(agents, Mapping) else unlisted
    if name in (UNLISTED_TENANT_POLICY, UNLISTED_BLOCK) or name not in _profiles(document):
        return None
    return name


def has_rules_at(document: Mapping[str, Any], profile: str, guard_point: str) -> bool:
    """Whether the profile has a rule of its own at ``guard_point``."""
    return any(
        name == profile and guard_point in (rule.get("guard_points") or ())
        for rule, name in document_rules(document)
    )


def reachable_profiles(document: Mapping[str, Any]) -> frozenset[str]:
    """The profiles that some agent would be judged by: one is assigned it, or the agents that
    aren't listed get it. **No check asks the rules of any other.**"""
    section = document.get("agent_profiles")
    if not isinstance(section, Mapping):
        return frozenset()
    agents = section.get("agents")
    named = set(agents.values()) if isinstance(agents, Mapping) else set()
    named.add(section.get("unlisted_agents"))
    return frozenset(name for name in _profiles(document) if name in named)


__all__ = [
    "all_rules",
    "document_rules",
    "has_rules_at",
    "judged_profile",
    "reachable_profiles",
]
