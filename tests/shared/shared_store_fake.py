"""A shared store in memory for the M7-10 step 5 tests, with a clock of its own and faults to
inject. Its behaviour is held to the real adapter's by ``test_m7_10_store_contract.py``, which
runs the same cases against both."""

from __future__ import annotations

import asyncio
import time

from guardrail_engine.gateway.shared_health import (
    PROBE_CLAIMED,
    PROBE_NOT_DUE,
    PROBE_NOT_OPEN,
    SharedBreaker,
    SharedHold,
    SharedView,
)
from guardrail_engine.gateway.token_rate import InProcessTokenRateStore
from guardrail_engine.guard.refusal import InMemoryRefusalCap, RefusalConfig
from guardrail_engine.guard.repeat import InMemoryRepeatAttempts, RepeatConfig
from guardrail_engine.guard.run_ledger import InMemoryRunStateStore, RunStoreFullError
from guardrail_engine.shared.stores import SharedBackend


class Clock:
    def __init__(self, now: float = 5_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeSharedStore:
    """``down``: every call fails. ``delay_s``: each synchronous call takes that long, on
    ``waste`` (by default real time). ``hang``: asynchronous calls never answer. ``calls`` lists
    the calls that reached the store, ``probes`` counts the probes."""

    def __init__(
        self,
        clock=None,
        *,
        repeat: RepeatConfig | None = None,
        refusal: RefusalConfig | None = None,
        waste=time.sleep,
    ) -> None:
        self.clock = clock or Clock()
        self.run_states = InMemoryRunStateStore(clock=lambda: self.clock())
        self.waste = waste
        self.gate: asyncio.Event | None = None
        """While set to an unset event, asynchronous calls wait for it."""
        self.lag_s = 0.0
        """How long each asynchronous call takes, by ``pause``."""
        self.pause = asyncio.sleep
        """What ``lag_s`` is waited with: a test on virtual time passes its own sleep."""
        self.late_writes = False
        """A write is made only after its lag, not when it is asked: a reader meanwhile
        doesn't find it."""
        self.held = None
        """``(name, asked) -> bool``: which of the check path's steps wait for ``release``,
        after the store has made them."""
        self.release = asyncio.Event()
        self.waiting = 0
        self.down = False
        self.hang = False
        self.delay_s = 0.0
        self.calls: list[str] = []
        self.probes = 0
        self.closed = False
        self._rate = InProcessTokenRateStore()
        self._repeats = InMemoryRepeatAttempts(repeat)
        self._refusals = InMemoryRefusalCap(refusal)
        self.claims: dict[object, tuple[str, float]] = {}
        self._breakers: dict[str, tuple[str, float, float]] = {}
        self._hold: SharedHold | None = None
        self._made = 0

    def lose_everything(self) -> None:
        """A restart without persistence."""
        self._rate = InProcessTokenRateStore()
        self._breakers.clear()
        self._hold = None
        self.claims.clear()

    def backend(self) -> SharedBackend:
        async def aclose() -> None:
            self.closed = True

        return SharedBackend(
            rate=_Rate(self),
            health=_Health(self),
            repeats=_Repeats(self),
            refusals=_Refusals(self),
            probe=self.probe,
            aclose=aclose,
            awaited_rate=_AwaitedRate(self),
            runs=_Runs(self),
        )

    def probe(self) -> None:
        self.probes += 1
        if self.delay_s:
            self.waste(self.delay_s)
        if self.down:
            raise ConnectionError("redis://:hunter2@store.internal:6379 refused")

    def touch(self, name: str) -> None:
        self.calls.append(name)
        if self.delay_s:
            self.waste(self.delay_s)
        if self.down:
            raise ConnectionError("redis://:hunter2@store.internal:6379 refused")

    async def touch_async(self, name: str) -> None:
        self.calls.append(name)
        if self.hang:
            await asyncio.Event().wait()
        if self.gate is not None:
            await self.gate.wait()
        await self.pause(self.lag_s)
        if self.down:
            raise ConnectionError("redis://:hunter2@store.internal:6379 refused")

    def made(self) -> str:
        self._made += 1
        return f"v{self._made}-{id(self)}"


class _Rate:
    def __init__(self, store: FakeSharedStore) -> None:
        self._s = store

    def acquire(self, project_id, tokens, *, now, rate_per_s, capacity):
        self._s.touch("acquire")
        return self._s._rate.acquire(
            project_id, tokens, now=self._s.clock(), rate_per_s=rate_per_s, capacity=capacity
        )

    def level(self, project_id, *, now, rate_per_s, capacity):
        self._s.touch("level")
        return self._s._rate.level(
            project_id, now=self._s.clock(), rate_per_s=rate_per_s, capacity=capacity
        )

    def adjust(self, project_id, delta, *, now, rate_per_s, capacity):
        self._s.touch("adjust")
        self._s._rate.adjust(
            project_id, delta, now=self._s.clock(), rate_per_s=rate_per_s, capacity=capacity
        )

    def count_request(self, project_id, period):
        self._s.touch("count_request")
        return self._s._rate.count_request(project_id, period)

    def requests(self, project_id, period):
        self._s.touch("requests")
        return self._s._rate.requests(project_id, period)

    def add_spend(self, project_id, period, usd):
        self._s.touch("add_spend")
        return self._s._rate.add_spend(project_id, period, usd)

    def spend(self, project_id, period):
        self._s.touch("spend")
        return self._s._rate.spend(project_id, period)

    def take(self, take, *, now):
        self._s.touch("take_step")
        return self._s._rate.take(take, now=self._s.clock())

    def post(self, post, *, now):
        self._s.touch("post_step")
        return self._s._rate.post(post, now=self._s.clock())


class _AwaitedRate:
    """The awaited operations. The call is made first and answered after, as over a network:
    a caller cancelled while it waits has still had its step made."""

    def __init__(self, store: FakeSharedStore) -> None:
        self._s = store

    async def _answer(self, name: str, op, asked=None):
        self._s.calls.append(name)
        if self._s.hang:
            await asyncio.Event().wait()
        if self._s.down:
            raise ConnectionError("redis://:hunter2@store.internal:6379 refused")
        result = op()
        if self._s.gate is not None:
            await self._s.gate.wait()
        if self._s.held is not None and self._s.held(name, asked):
            self._s.waiting += 1
            try:
                await self._s.release.wait()
            finally:
                self._s.waiting -= 1
        await self._s.pause(self._s.lag_s)
        return result

    async def take_async(self, take, *, now):
        return await self._answer(
            "take_step", lambda: self._s._rate.take(take, now=self._s.clock()), take
        )

    async def post_async(self, post, *, now):
        if self._s.late_writes:
            await self._s.pause(self._s.lag_s)
        return await self._answer(
            "post_step", lambda: self._s._rate.post(post, now=self._s.clock()), post
        )

    async def level_async(self, project_id, *, now, rate_per_s, capacity):
        return await self._answer(
            "level",
            lambda: self._s._rate.level(
                project_id, now=self._s.clock(), rate_per_s=rate_per_s, capacity=capacity
            ),
        )


class _Health:
    def __init__(self, store: FakeSharedStore) -> None:
        self._s = store

    def read(self, scope):
        self._s.touch("health_read")
        held = self._s._breakers.get(scope)
        breaker = None
        if held is not None:
            cause, delay, next_at = held
            breaker = SharedBreaker(cause, delay, max(0.0, next_at - self._s.clock()))
        return SharedView(breaker, self._s._hold)

    def trip(self, scope, cause, delay_s):
        self._s.touch("trip")
        self._s._breakers.setdefault(scope, (cause, delay_s, self._s.clock() + delay_s))

    def claim_probe(self, scope, delay_s):
        self._s.touch("claim_probe")
        held = self._s._breakers.get(scope)
        if held is None:
            return PROBE_NOT_OPEN
        if self._s.clock() < held[2]:
            return PROBE_NOT_DUE
        self._s._breakers[scope] = (held[0], delay_s, self._s.clock() + delay_s)
        return PROBE_CLAIMED

    def schedule_probe(self, scope, delay_s, probe_in_s):
        self._s.touch("schedule_probe")
        held = self._s._breakers.get(scope)
        if held is not None:
            self._s._breakers[scope] = (held[0], delay_s, self._s.clock() + probe_in_s)

    def close(self, scope):
        self._s.touch("close")
        self._s._breakers.pop(scope, None)

    def set_hold(self, held):
        self._s.touch("set_hold")
        self._s._hold = SharedHold(held, self._s.made())
        return self._s._hold.version


class _Repeats:
    def __init__(self, store: FakeSharedStore) -> None:
        self._s = store

    async def blocked(self, slot):
        await self._s.touch_async("blocked")
        return await self._s._repeats.blocked(slot, self._s.clock())

    async def note_block(self, slot):
        await self._s.touch_async("note_block")
        await self._s._repeats.note_block(slot, self._s.clock())

    async def claim(self, slot, ttl_s):
        await self._s.touch_async("claim")
        count = await self._s._repeats.blocked(slot, self._s.clock())
        held = self._s.claims.get(slot.shared)
        if held is not None and held[1] > self._s.clock():
            return None, count
        token = self._s.made()
        self._s.claims[slot.shared] = (token, self._s.clock() + ttl_s)
        return token, count

    async def unclaim(self, slot, token):
        await self._s.touch_async("unclaim")
        if self._s.claims.get(slot.shared, ("", 0))[0] == token:
            del self._s.claims[slot.shared]


class _Runs:
    def __init__(self, store: FakeSharedStore) -> None:
        self._s = store

    async def snapshot(self, tenant_id, run_id):
        await self._s.touch_async("run_snapshot")
        return await self._s.run_states.snapshot(tenant_id, run_id)

    async def commit(self, tenant_id, run_id, seen, state, **kwargs):
        await self._s.touch_async("run_commit")
        try:
            written = await self._s.run_states.commit(tenant_id, run_id, seen, state, **kwargs)
        except RunStoreFullError:
            return -1
        return 1 if written else 0

    async def run_of_item(self, tenant_id, item_id):
        await self._s.touch_async("run_of_item")
        return await self._s.run_states.run_of_item(tenant_id, item_id)


class _Refusals:
    def __init__(self, store: FakeSharedStore) -> None:
        self._s = store

    async def take(self, tenant_id, guard_point):
        await self._s.touch_async("take")
        return await self._s._refusals.take(tenant_id, guard_point, self._s.clock())
