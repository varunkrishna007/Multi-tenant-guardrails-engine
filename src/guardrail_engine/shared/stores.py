"""Everything a copy keeps in the shared store, behind one link: what the store's adapter must
offer (:class:`SharedBackend`) and what the engine is given (:class:`SharedState`).

The rate store falls back to the copy's own counts while the store is down
(:mod:`guardrail_engine.shared.rate`). The others raise, and each caller already has its rule for
that: for provider health the copy's own state; **no repeat refusal** (the check goes to the
model, and there is no claim across copies); and **block, never escalate**. Neither of the last
two falls back to a copy's own count.

The shared store keeps its own time: the ``now`` a caller passes is its process's clock, which
means nothing in another process.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol, TypeVar

from guardrail_engine.gateway.shared_health import SharedHealth, SharedView
from guardrail_engine.gateway.token_rate import TokenRateStore
from guardrail_engine.guard.refusal import Take
from guardrail_engine.guard.repeat import RepeatClaims, RepeatSlot
from guardrail_engine.guard.run_ledger import RunStoreFullError, Snapshot
from guardrail_engine.shared.link import StoreLink
from guardrail_engine.shared.rate import AwaitableFallbackRateStore, AwaitableRateSteps

T = TypeVar("T")


class RepeatBackend(RepeatClaims, Protocol):
    """The shared store's side of the repeat counts, on its own clock."""

    async def blocked(self, slot: RepeatSlot) -> int: ...

    async def note_block(self, slot: RepeatSlot) -> None: ...


class RefusalBackend(Protocol):
    """The shared store's side of the refusal-escalation cap, on its own clock."""

    async def take(self, tenant_id: str, guard_point: str) -> Take: ...


class LinkedRepeatAttempts:
    """A :class:`~guardrail_engine.guard.repeat.RepeatAttemptStore` and
    :class:`~guardrail_engine.guard.repeat.RepeatClaims` over the shared store."""

    def __init__(self, backend: RepeatBackend, link: StoreLink, *, timeout_s: float) -> None:
        self._backend = backend
        self._link = link
        self._timeout_s = timeout_s

    async def _call(self, op: Callable[[], Awaitable[T]]) -> T:
        return await self._link.call_async(op, self._timeout_s)

    async def blocked(self, slot: RepeatSlot, now: float) -> int:
        return await self._call(lambda: self._backend.blocked(slot))

    async def note_block(self, slot: RepeatSlot, now: float) -> None:
        await self._call(lambda: self._backend.note_block(slot))

    async def claim(self, slot: RepeatSlot, ttl_s: float) -> tuple[str | None, int]:
        return await self._call(lambda: self._backend.claim(slot, ttl_s))

    async def unclaim(self, slot: RepeatSlot, token: str) -> None:
        await self._call(lambda: self._backend.unclaim(slot, token))


class LinkedRefusalCap:
    """A :class:`~guardrail_engine.guard.refusal.RefusalCapStore` over the shared store."""

    def __init__(self, backend: RefusalBackend, link: StoreLink, *, timeout_s: float) -> None:
        self._backend = backend
        self._link = link
        self._timeout_s = timeout_s

    async def take(self, tenant_id: str, guard_point: str, now: float) -> Take:
        return await self._link.call_async(
            lambda: self._backend.take(tenant_id, guard_point), self._timeout_s
        )


class LinkedHealth:
    """The :class:`~guardrail_engine.gateway.shared_health.SharedHealth` over the shared
    store. Synchronous: a slow answer counts against the link."""

    def __init__(self, backend: SharedHealth, link: StoreLink) -> None:
        self._backend = backend
        self._link = link

    def read(self, scope: str) -> SharedView:
        return self._link.call(lambda: self._backend.read(scope))

    def trip(self, scope: str, cause: str, delay_s: float) -> None:
        self._link.call(lambda: self._backend.trip(scope, cause, delay_s))

    def claim_probe(self, scope: str, delay_s: float) -> str:
        return self._link.call(lambda: self._backend.claim_probe(scope, delay_s))

    def schedule_probe(self, scope: str, delay_s: float, probe_in_s: float) -> None:
        self._link.call(lambda: self._backend.schedule_probe(scope, delay_s, probe_in_s))

    def close(self, scope: str) -> None:
        self._link.call(lambda: self._backend.close(scope))

    def set_hold(self, held: bool) -> str:
        return self._link.call(lambda: self._backend.set_hold(held))


class RunStateBackend(Protocol):
    """The shared store's side of the run state (M6-04). As
    :class:`~guardrail_engine.guard.run_ledger.RunStateStore`, but ``commit`` answers 1
    (written), 0 (changed since it was read) or -1 (the tenant is full): a full store is not a
    store that failed."""

    async def snapshot(self, tenant_id: str, run_id: str) -> Snapshot: ...

    async def commit(
        self,
        tenant_id: str,
        run_id: str,
        seen: Snapshot,
        state: str,
        *,
        expires_at: float,
        max_runs: int,
        items: Sequence[str] = (),
    ) -> int: ...

    async def run_of_item(self, tenant_id: str, item_id: str) -> str | None: ...


class LinkedRunStates:
    """A :class:`~guardrail_engine.guard.run_ledger.RunStateStore` over the shared store. While
    the store is down it raises, and the ledger holds money calls (``run__state``): there is no
    copy's own record to fall back on."""

    def __init__(self, backend: RunStateBackend, link: StoreLink, *, timeout_s: float) -> None:
        self._backend = backend
        self._link = link
        self._timeout_s = timeout_s

    async def snapshot(self, tenant_id: str, run_id: str) -> Snapshot:
        return await self._link.call_async(
            lambda: self._backend.snapshot(tenant_id, run_id), self._timeout_s
        )

    async def commit(
        self,
        tenant_id: str,
        run_id: str,
        seen: Snapshot,
        state: str,
        *,
        expires_at: float,
        max_runs: int,
        items: Sequence[str] = (),
    ) -> bool:
        answer = await self._link.call_async(
            lambda: self._backend.commit(
                tenant_id,
                run_id,
                seen,
                state,
                expires_at=expires_at,
                max_runs=max_runs,
                items=items,
            ),
            self._timeout_s,
        )
        if answer < 0:
            raise RunStoreFullError()
        return answer == 1

    async def run_of_item(self, tenant_id: str, item_id: str) -> str | None:
        return await self._link.call_async(
            lambda: self._backend.run_of_item(tenant_id, item_id), self._timeout_s
        )


@dataclass(frozen=True)
class SharedBackend:
    """A shared store, as its adapter offers it. ``probe`` is a cheap synchronous write, safe to
    run on another thread; ``aclose`` closes the store's connections."""

    rate: TokenRateStore
    awaited_rate: AwaitableRateSteps
    """The same rate state's operations on a check's path, without holding the event loop."""
    health: SharedHealth
    repeats: RepeatBackend
    refusals: RefusalBackend
    probe: Callable[[], object]
    aclose: Callable[[], Awaitable[None]] | None = None
    runs: RunStateBackend | None = None


@dataclass(frozen=True)
class SharedState:
    """What the engine's gateways and Guard Service are given."""

    link: StoreLink
    rate: AwaitableFallbackRateStore
    health: LinkedHealth
    repeats: LinkedRepeatAttempts
    refusals: LinkedRefusalCap
    runs: LinkedRunStates | None = None


def shared_state(
    backend: SharedBackend, link: StoreLink, *, copies: int, timeout_s: float
) -> SharedState:
    """``backend`` behind ``link``, for one of ``copies`` copies. ``timeout_s`` bounds each
    asynchronous call (the synchronous client has its own)."""
    link.probe = backend.probe
    return SharedState(
        link,
        AwaitableFallbackRateStore(
            backend.rate, link, copies=copies, awaited=backend.awaited_rate, timeout_s=timeout_s
        ),
        LinkedHealth(backend.health, link),
        LinkedRepeatAttempts(backend.repeats, link, timeout_s=timeout_s),
        LinkedRefusalCap(backend.refusals, link, timeout_s=timeout_s),
        None if backend.runs is None else LinkedRunStates(backend.runs, link, timeout_s=timeout_s),
    )


__all__ = [
    "LinkedHealth",
    "LinkedRefusalCap",
    "LinkedRepeatAttempts",
    "LinkedRunStates",
    "RefusalBackend",
    "RepeatBackend",
    "RunStateBackend",
    "SharedBackend",
    "SharedState",
    "shared_state",
]
