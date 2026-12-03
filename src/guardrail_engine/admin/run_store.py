"""Where a tenant stands with the record of its end users' windows (M6-04 step 5,
docs/m6-04-end-user.md): ``GET …/guardrails/run-store``.

After the run store restarts or fails over, or the end-user key is changed or rolled back, the
record of an end user's windows begins again, and **a money call under a limit for each end user
is held until the record has been whole for the limit's window**. This route says when that is
for the tenant, so that an operator or an administrator can tell a held payment from a fault.
It shows **no amount, no person and no pseudonym**: two times.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final

from guardrail_engine.admin.service import _scope_of
from guardrail_engine.authz.authorizer import AuthzDecision
from guardrail_engine.guard.run_ledger import CLOCK_SKEW_S
from guardrail_engine.policy.schema import DEFAULT_WINDOW_HOURS, Bundle, RunLimits
from guardrail_engine.store.port import ScopedPolicyStores

GET: Final = ("GET", "/v1/tenants/{tid}/guardrails/run-store")
HOUR_S: Final = 3600


@dataclass(frozen=True, slots=True)
class RunStoreStatus:
    record_complete_since: int | None
    """The later of the run store's record start and the end-user key's last change (Unix
    seconds). None: this service can't see the run store (it keeps none, or another process's)."""
    held_until: int | None
    """When the record will have been whole for the longest window of a limit for each end user
    in the tenant's active version; None when no such window is being held now, or the tenant has
    no such limit."""
    longest_window_hours: int | None
    """The longest ``window_hours`` of a limit for each end user in the tenant's active version."""


def longest_window_hours(bundle: Bundle) -> int | None:
    """The longest window of any limit for each end user in the bundle: the tenant's own
    ``run_limits`` and every profile's."""
    sets: list[RunLimits | None] = [bundle.run_limits]
    if bundle.agent_profiles is not None:
        sets += [p.run_limits for p in bundle.agent_profiles.profiles.values()]
    windows = [
        DEFAULT_WINDOW_HOURS if limit.window_hours is None else limit.window_hours
        for found in sets
        if found is not None
        for limit in (found.total_per_user, found.money_calls_per_user)
        if limit is not None
    ]
    return max(windows) if windows else None


class RunStoreService:
    def __init__(
        self,
        policies: ScopedPolicyStores,
        *,
        record_since: Callable[[], Awaitable[float | None]],
        key_since: Callable[[], Awaitable[int | None]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """``record_since``: when the run store's record began, as this process sees the store
        (None if it can't). ``key_since``: when the end-user key last changed (None: never, or
        not readable here)."""
        self._policies = policies
        self._record_since = record_since
        self._key_since = key_since
        self._clock = clock

    def __repr__(self) -> str:
        return "RunStoreService()"

    async def status(self, decision: AuthzDecision) -> RunStoreStatus:
        scope = _scope_of(decision, GET)
        policies = self._policies.scoped(scope)
        version = await policies.get_active_version(scope.tenant_id)
        longest = None
        if version is not None:
            stored = await policies.get_version(scope.tenant_id, version)
            longest = longest_window_hours(stored.bundle)
        began = await self._record_since()
        if began is not None and self._key_since is not None:
            began = max(began, float(await self._key_since() or 0))
        if began is None:
            return RunStoreStatus(None, None, longest)
        held = None
        if longest is not None:
            until = began + longest * HOUR_S + CLOCK_SKEW_S
            held = int(until) if self._clock() < until else None
        return RunStoreStatus(int(began), held, longest)


__all__ = ["GET", "RunStoreService", "RunStoreStatus", "longest_window_hours"]
