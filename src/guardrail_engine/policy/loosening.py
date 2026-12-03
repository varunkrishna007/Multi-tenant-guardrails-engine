"""Which agents a bundle document gives a loosening (M8-06): those assigned to a profile that has
``loosens``. **That is measured against the tenant's policy in the same document,** not against the
version before. ``unlisted_agents`` can't name such a profile, so only an assignment gives one.

The publish diff's flags, a publish approval's list of agents, the rule for those agents' keys
and the rule for a rollback all read this. It reads the document itself, so that it answers for
every stored version."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from guardrail_engine.policy.schema import LoosenedRunLimits


def loosened_agents(document: Mapping[str, Any] | None) -> dict[str, str]:
    """Agent id to the profile with ``loosens`` that the document assigns it."""
    section = document.get("agent_profiles") if isinstance(document, Mapping) else None
    if not isinstance(section, Mapping):
        return {}
    profiles, agents = section.get("profiles"), section.get("agents")
    if not isinstance(profiles, Mapping) or not isinstance(agents, Mapping):
        return {}
    loosening = {
        name
        for name, profile in profiles.items()
        if isinstance(profile, Mapping) and isinstance(profile.get("loosens"), Mapping)
    }
    return {agent: name for agent, name in agents.items() if name in loosening}


@dataclass(frozen=True, slots=True)
class LooseningChange:
    """An agent whose loosening differs between two documents: it moved into or out of a
    profile with ``loosens``, or its profile gained or lost it. The diff's paths don't show
    this: a changed assignment is one name for another, and a profile that gains ``loosens``
    changes no agent's assignment."""

    agent_id: str
    before: str | None
    """The profile with ``loosens`` it had, or None for none."""
    after: str | None

    def as_dict(self) -> dict[str, str | None]:
        return {"agent_id": self.agent_id, "before": self.before, "after": self.after}


def loosening_changes(
    before: Mapping[str, Any] | None, after: Mapping[str, Any] | None
) -> tuple[LooseningChange, ...]:
    """In agent id order. A change inside a ``loosens`` that an agent keeps isn't here: its
    path in the diff has ``loosens``."""
    old, new = loosened_agents(before), loosened_agents(after)
    return tuple(
        LooseningChange(agent, old.get(agent), new.get(agent))
        for agent in sorted(set(old) | set(new))
        if old.get(agent) != new.get(agent)
    )


_NOTHING = object()


def _limits(written: object) -> dict[str, Any]:
    """A ``loosens.run_limits`` with its defaults filled in, so that a default written out and
    one left out compare as the same. One the schema won't take is compared as written."""
    if not isinstance(written, Mapping):
        return {}
    try:
        return LoosenedRunLimits.model_validate(dict(written)).model_dump(mode="json")
    except ValidationError:
        return dict(written)


def _granted(document: Mapping[str, Any] | None) -> dict[str, tuple[frozenset[str], dict]]:
    """For each loosened agent: the tools its ``loosens`` grants and the limits it
    replaces."""
    found = {}
    for agent, name in loosened_agents(document).items():
        assert document is not None
        loosens = document["agent_profiles"]["profiles"][name]["loosens"]
        found[agent] = (
            frozenset(str(tool) for tool in loosens.get("tools") or ()),
            _limits(loosens.get("run_limits")),
        )
    return found


def gained_loosenings(
    running: Mapping[str, Any] | None, target: Mapping[str, Any] | None
) -> tuple[str, ...]:
    """The agents that ``target`` gives a loosening they don't have under ``running``, in
    order. What counts is **what an agent's** ``loosens`` **gives it**, not the profile's name:
    a tool ``running`` doesn't grant it, or a limit replaced by anything but what replaces it
    in ``running``, is new. Less than it has isn't. (Lines aren't compared, so a replacement
    that differs is new even where it is stricter.)"""
    now = _granted(running)
    gained = []
    for agent, (tools, limits) in _granted(target).items():
        held_tools, held_limits = now.get(agent, (None, {}))
        if (
            held_tools is None
            or not tools <= held_tools
            or any(
                value is not None and held_limits.get(member, _NOTHING) != value
                for member, value in limits.items()
            )
        ):
            gained.append(agent)
    return tuple(sorted(gained))


__all__ = ["LooseningChange", "gained_loosenings", "loosened_agents", "loosening_changes"]
