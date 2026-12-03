"""What copies of the gateway share about the provider's health (M7-10 step 5): the port.

Each copy still **detects** trouble from its own calls. What is shared is the result: that a
key's provider-health breaker is open, whose turn it is to probe, and an operator's hold.

Every method is one atomic operation of the store, which keeps its own time, so waits are given
and read in seconds from now. A store that can't be used raises
:class:`~guardrail_engine.shared.link.SharedStoreUnavailable`, and the copy then goes by its own
state: what it last read, and what its own calls show. The authentication breaker is not shared:
each copy finds a bad key from its own call.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

PROBE_CLAIMED = "claimed"
PROBE_NOT_DUE = "not_due"
PROBE_NOT_OPEN = "not_open"


@dataclass(frozen=True)
class SharedBreaker:
    """An open provider-health breaker, as the store holds it."""

    cause: str
    delay_s: float
    """The wait that led to the next probe; the one after is twice this, capped."""
    probe_in_s: float


@dataclass(frozen=True)
class SharedHold:
    """The operator's hold, as last set. ``version`` is new with every set, so a copy applies
    each set once and an old one never undoes what an operator did on this copy since."""

    held: bool
    version: str


@dataclass(frozen=True)
class SharedView:
    breaker: SharedBreaker | None
    hold: SharedHold | None
    """None: never set, or the store has lost it. Neither lifts a hold."""


class SharedHealth(Protocol):
    def read(self, scope: str) -> SharedView:
        """The breaker of ``scope`` (a key of a project) and the operator's hold."""
        ...

    def trip(self, scope: str, cause: str, delay_s: float) -> None:
        """Open ``scope``'s breaker, the first probe ``delay_s`` from now. An open one stays as
        it is."""
        ...

    def claim_probe(self, scope: str, delay_s: float) -> str:
        """If ``scope``'s breaker is open and its probe is due, take the probe: the next one is
        ``delay_s`` from now (:data:`PROBE_CLAIMED`). Otherwise :data:`PROBE_NOT_DUE` or
        :data:`PROBE_NOT_OPEN`."""
        ...

    def schedule_probe(self, scope: str, delay_s: float, probe_in_s: float) -> None:
        """Set an open breaker's delay and next probe (a probe that was never sent gives its
        turn back). Nothing if it is closed."""
        ...

    def close(self, scope: str) -> None:
        """The provider answers ``scope`` again."""
        ...

    def set_hold(self, held: bool) -> str:
        """An operator holds the provider degraded, or lifts the hold, on every copy. Returns
        the new version."""
        ...


__all__ = [
    "PROBE_CLAIMED",
    "PROBE_NOT_DUE",
    "PROBE_NOT_OPEN",
    "SharedBreaker",
    "SharedHealth",
    "SharedHold",
    "SharedView",
]
