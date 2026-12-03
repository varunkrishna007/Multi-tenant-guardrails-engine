"""The token-rate store of a copy that shares one (M7-10 step 5): the shared store while it
answers, this copy's own counts while it doesn't.

**While the store answers**, every operation is the shared store's, and what this copy takes is
also noted in its own counts, so that they aren't empty when they are needed.

**While it doesn't** (:class:`~guardrail_engine.shared.link.SharedStoreUnavailable`):

* **the project's bucket, daily requests and monthly spend** are this copy's own counts. With
  *n* copies the project can then send up to *n* times its limits; the provider's own refusals are
  what is left;
* **a share** (a tenant's, or a non-production consumer's: keys starting :data:`SHARE_PREFIX`)
  is **divided by the declared number of copies**: this copy allows one part in *n* of the rate,
  the burst, the day's requests and the month's spend. It is worked out as *this copy's use times
  n against the whole share*, so the caller's limits and their alerts stay in whole-share terms.
  A single call larger than this copy's part of the burst is let through from a full bucket and
  leaves it in debt, so the rate over time stays one part in *n*;
* **a count never reads lower than the last the store gave this copy** for the same period, so
  a cap that was already used up doesn't open again because the store went away. A day's count
  still can't be exact: what other copies counted since then can't be read.

**On a check's path the store is awaited** (:class:`AwaitableFallbackRateStore`), so that a
slow store delays the checks that ask it and not every request in the copy.

**The shared store keeps its own time.** Each process's monotonic clock starts somewhere else, so
the ``now`` a caller passes is used only for this copy's own buckets.

What a copy used while the store was down is **not** added to it afterwards.
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from typing import Protocol, TypeVar

from guardrail_engine.gateway.tenant_quota import SHARE_PREFIX
from guardrail_engine.gateway.token_rate import (
    InProcessTokenRateStore,
    RatePost,
    RatePosted,
    RateTake,
    RateTaken,
    TokenRateStore,
)
from guardrail_engine.shared.link import SharedStoreUnavailable, StoreLink

T = TypeVar("T")

_EPSILON = 1e-3


class AwaitableRateSteps(Protocol):
    """The shared store's operations on a check's path, awaited."""

    async def take_async(self, take: RateTake, *, now: float) -> RateTaken: ...

    async def post_async(self, post: RatePost, *, now: float) -> RatePosted: ...

    async def level_async(
        self, project_id: str, *, now: float, rate_per_s: float, capacity: float
    ) -> float: ...


class _ShareBuckets:
    """This copy's part of the shares' buckets: a call costs ``copies`` times its size, so a
    whole share's bucket and rate give one copy one part in ``copies``. A level may go as low as
    ``-copies x capacity`` (the debt of one call as large as the whole bucket)."""

    def __init__(self, copies: int) -> None:
        self._copies = copies
        self._buckets: dict[str, tuple[float, float]] = {}

    def _refilled(self, key: str, now: float, rate: float, capacity: float) -> tuple[float, float]:
        level, at = self._buckets.get(key, (capacity, now))
        if now > at:
            level, at = min(capacity, level + (now - at) * rate), now
        return level, at

    def wait_s(
        self, key: str, tokens: float, *, now: float, rate_per_s: float, capacity: float
    ) -> float:
        """0.0 if :meth:`acquire` would take ``tokens`` now, else the seconds until it
        would. Takes nothing."""
        level, at = self._refilled(key, now, rate_per_s, capacity)
        self._buckets[key] = (level, at)
        need = min(tokens * self._copies, capacity)
        return 0.0 if level + _EPSILON >= need else (need - level) / rate_per_s

    def acquire(
        self, key: str, tokens: float, *, now: float, rate_per_s: float, capacity: float
    ) -> float:
        kwargs = {"now": now, "rate_per_s": rate_per_s, "capacity": capacity}
        if wait := self.wait_s(key, tokens, **kwargs):
            return wait
        level, at = self._buckets[key]
        self._buckets[key] = (level - tokens * self._copies, at)
        return 0.0

    def level(self, key: str, *, now: float, rate_per_s: float, capacity: float) -> float:
        """In the caller's units: what this copy could take now. A full bucket reads as full,
        since it admits a call of any size."""
        level, at = self._refilled(key, now, rate_per_s, capacity)
        self._buckets[key] = (level, at)
        return capacity if level + _EPSILON >= capacity else level / self._copies

    def adjust(
        self, key: str, delta: float, *, now: float, rate_per_s: float, capacity: float
    ) -> None:
        level, at = self._refilled(key, now, rate_per_s, capacity)
        moved = level - delta * self._copies
        self._buckets[key] = (min(capacity, max(-self._copies * capacity, moved)), at)


class FallbackRateStore:
    """A :class:`~guardrail_engine.gateway.token_rate.TokenRateStore` over ``shared``, falling
    back to this copy's own counts. ``copies`` is the declared number of copies that serve
    checks."""

    def __init__(self, shared: TokenRateStore, link: StoreLink, *, copies: int) -> None:
        if isinstance(copies, bool) or not isinstance(copies, int) or copies < 1:
            raise ValueError("copies must be a whole number, at least 1")
        self._shared = shared
        self._link = link
        self._copies = copies
        self._own = InProcessTokenRateStore()
        self._own_shares = _ShareBuckets(copies)
        self._seen_requests: dict[str, tuple[str, int]] = {}
        self._seen_spend: dict[str, tuple[str, float]] = {}

    def __repr__(self) -> str:
        return f"FallbackRateStore(copies={self._copies})"

    def _try(self, op: Callable[[], T]) -> tuple[bool, T | None]:
        try:
            return True, self._link.call(op)
        except SharedStoreUnavailable:
            return False, None

    def _buckets(self, key: str) -> InProcessTokenRateStore | _ShareBuckets:
        return self._own_shares if key.startswith(SHARE_PREFIX) else self._own

    def _parts(self, key: str) -> int:
        return self._copies if key.startswith(SHARE_PREFIX) else 1

    # buckets

    def acquire(
        self, project_id: str, tokens: float, *, now: float, rate_per_s: float, capacity: float
    ) -> float:
        kwargs = {"now": now, "rate_per_s": rate_per_s, "capacity": capacity}
        answered, wait = self._try(lambda: self._shared.acquire(project_id, tokens, **kwargs))
        if not answered:
            return self._buckets(project_id).acquire(project_id, tokens, **kwargs)
        if wait == 0:
            self._buckets(project_id).adjust(project_id, tokens, **kwargs)
        return wait

    def level(self, project_id: str, *, now: float, rate_per_s: float, capacity: float) -> float:
        kwargs = {"now": now, "rate_per_s": rate_per_s, "capacity": capacity}
        answered, level = self._try(lambda: self._shared.level(project_id, **kwargs))
        return level if answered else self._buckets(project_id).level(project_id, **kwargs)

    def adjust(
        self, project_id: str, delta: float, *, now: float, rate_per_s: float, capacity: float
    ) -> None:
        kwargs = {"now": now, "rate_per_s": rate_per_s, "capacity": capacity}
        self._buckets(project_id).adjust(project_id, delta, **kwargs)
        self._try(lambda: self._shared.adjust(project_id, delta, **kwargs))

    # counts

    def count_request(self, project_id: str, period: str) -> int:
        mine = self._own.count_request(project_id, period)
        answered, total = self._try(lambda: self._shared.count_request(project_id, period))
        if answered:
            self._seen_requests[project_id] = (period, total)
            return total
        return self._counted_down(project_id, period, mine)

    def requests(self, project_id: str, period: str) -> int:
        answered, total = self._try(lambda: self._shared.requests(project_id, period))
        if answered:
            self._seen_requests[project_id] = (period, total)
            return total
        return self._requests_down(project_id, period)

    def add_spend(self, project_id: str, period: str, usd: float) -> float:
        mine = self._own.add_spend(project_id, period, usd)
        answered, total = self._try(lambda: self._shared.add_spend(project_id, period, usd))
        if answered:
            self._seen_spend[project_id] = (period, total)
            return total
        return self._spent_down(project_id, period, usd, mine)

    def spend(self, project_id: str, period: str) -> float:
        answered, total = self._try(lambda: self._shared.spend(project_id, period))
        if answered:
            self._seen_spend[project_id] = (period, total)
            return total
        return self._spend_down(project_id, period)

    # the limiters' steps: one call of the store each

    def take(self, take: RateTake, *, now: float) -> RateTaken:
        answered, taken = self._try(lambda: self._shared.take(take, now=now))
        return self._took(take, taken, now) if answered else self._take_down(take, now)

    def _took(self, take: RateTake, taken: RateTaken, now: float) -> RateTaken:
        """Note in this copy's own counts what the store answered."""
        for limit, value in zip(take.limits, taken.values, strict=False):
            table = self._seen_requests if limit.kind == "requests" else self._seen_spend
            table[limit.key] = (limit.period, value)
        if taken.ok:
            for draw in take.draws:
                self._buckets(draw.key).adjust(
                    draw.key,
                    draw.amount,
                    now=now,
                    rate_per_s=draw.rate_per_s,
                    capacity=draw.capacity,
                )
            for spend, total in zip(take.spends, taken.totals, strict=True):
                self._own.add_spend(spend.key, spend.period, spend.usd)
                self._seen_spend[spend.key] = (spend.period, total)
        return taken

    def _take_down(self, take: RateTake, now: float) -> RateTaken:
        values: list[float] = []
        for index, limit in enumerate(take.limits):
            read = self._requests_down if limit.kind == "requests" else self._spend_down
            values.append(read(limit.key, limit.period))
            if values[-1] >= limit.limit:
                return RateTaken(over=index, values=tuple(values))
        for index, draw in enumerate(take.draws):
            kwargs = {"now": now, "rate_per_s": draw.rate_per_s, "capacity": draw.capacity}
            if draw.key.startswith(SHARE_PREFIX):
                wait = self._own_shares.wait_s(draw.key, draw.amount, **kwargs)
            else:
                short = draw.amount - self._own.level(draw.key, **kwargs)
                wait = short / draw.rate_per_s if short > _EPSILON else 0.0
            if wait > 0:
                return RateTaken(short=index, wait_s=wait, values=tuple(values))
        for draw in take.draws:
            self._buckets(draw.key).acquire(
                draw.key,
                draw.amount,
                now=now,
                rate_per_s=draw.rate_per_s,
                capacity=draw.capacity,
            )
        totals = tuple(
            self._spent_down(
                each.key,
                each.period,
                each.usd,
                self._own.add_spend(each.key, each.period, each.usd),
            )
            for each in take.spends
        )
        return RateTaken(values=tuple(values), totals=totals)

    def post(self, post: RatePost, *, now: float) -> RatePosted:
        mine = self._post_own(post, now)
        answered, posted = self._try(lambda: self._shared.post(post, now=now))
        return self._posted(post, posted) if answered else self._post_down(post, mine)

    def _post_own(self, post: RatePost, now: float) -> tuple[list[int], list[float]]:
        """The step's writes in this copy's own counts: each count's and spend's new total."""
        counted = [self._own.count_request(key, period) for key, period in post.counts]
        for move in post.adjusts:
            self._buckets(move.key).adjust(
                move.key,
                move.amount,
                now=now,
                rate_per_s=move.rate_per_s,
                capacity=move.capacity,
            )
        spent = [self._own.add_spend(s.key, s.period, s.usd) for s in post.spends]
        return counted, spent

    def _posted(self, post: RatePost, posted: RatePosted) -> RatePosted:
        for (key, period), count in zip(post.counts, posted.counts, strict=True):
            self._seen_requests[key] = (period, count)
        for each, total in zip(post.spends, posted.totals, strict=True):
            self._seen_spend[each.key] = (each.period, total)
        return posted

    def _post_down(self, post: RatePost, own: tuple[list[int], list[float]]) -> RatePosted:
        counted, spent = own
        return RatePosted(
            tuple(
                self._counted_down(key, period, mine)
                for (key, period), mine in zip(post.counts, counted, strict=True)
            ),
            tuple(
                self._spent_down(each.key, each.period, each.usd, mine)
                for each, mine in zip(post.spends, spent, strict=True)
            ),
        )

    # while the store is down

    def _counted_down(self, key: str, period: str, mine: int) -> int:
        """The count after one more request, ``mine`` being this copy's own: at least one
        more than the last total the store gave, which this call isn't in."""
        seen = self._seen(self._seen_requests, key, period)
        if seen is not None:
            self._seen_requests[key] = (period, int(seen) + 1)
        return max(mine * self._parts(key), 0 if seen is None else int(seen) + 1)

    def _requests_down(self, key: str, period: str) -> int:
        seen = self._seen(self._seen_requests, key, period)
        mine = self._own.requests(key, period) * self._parts(key)
        return max(mine, int(seen or 0))

    def _spent_down(self, key: str, period: str, usd: float, mine: float) -> float:
        """The spend after adding ``usd``, ``mine`` being this copy's own total."""
        seen = self._seen(self._seen_spend, key, period)
        if seen is not None:
            seen = max(seen + usd, 0.0)
            self._seen_spend[key] = (period, seen)
        return max(mine * self._parts(key), seen or 0.0)

    def _spend_down(self, key: str, period: str) -> float:
        seen = self._seen(self._seen_spend, key, period)
        mine = self._own.spend(key, period) * self._parts(key)
        return max(mine, seen or 0.0, 0.0)

    @staticmethod
    def _seen(
        table: dict[str, tuple[str, int]] | dict[str, tuple[str, float]], key: str, period: str
    ) -> float | None:
        held = table.get(key)
        if held is None or held[0] != period or not math.isfinite(held[1]):
            return None
        return held[1]


class AwaitableFallbackRateStore(FallbackRateStore):
    """The :class:`~guardrail_engine.gateway.token_rate.AwaitableRateStore` over a store that
    offers the check path's operations without holding the event loop (``awaited``). The
    synchronous operations are still there, for the few callers off that path."""

    def __init__(
        self,
        shared: TokenRateStore,
        link: StoreLink,
        *,
        copies: int,
        awaited: AwaitableRateSteps,
        timeout_s: float,
    ) -> None:
        super().__init__(shared, link, copies=copies)
        self._awaited = awaited
        self._timeout_s = timeout_s

    async def _try_awaited(self, op: Callable[[], Awaitable[T]]) -> tuple[bool, T | None]:
        try:
            return True, await self._link.call_async(op, self._timeout_s)
        except SharedStoreUnavailable:
            return False, None

    async def take_async(self, take: RateTake, *, now: float) -> RateTaken:
        answered, taken = await self._try_awaited(lambda: self._awaited.take_async(take, now=now))
        return self._took(take, taken, now) if answered else self._take_down(take, now)

    async def post_async(self, post: RatePost, *, now: float) -> RatePosted:
        mine = self._post_own(post, now)  # before the wait, so a fall-back meanwhile sees it
        answered, posted = await self._try_awaited(lambda: self._awaited.post_async(post, now=now))
        return self._posted(post, posted) if answered else self._post_down(post, mine)

    async def level_async(
        self, project_id: str, *, now: float, rate_per_s: float, capacity: float
    ) -> float:
        kwargs = {"now": now, "rate_per_s": rate_per_s, "capacity": capacity}
        answered, level = await self._try_awaited(
            lambda: self._awaited.level_async(project_id, **kwargs)
        )
        return level if answered else self._buckets(project_id).level(project_id, **kwargs)


__all__ = ["AwaitableFallbackRateStore", "AwaitableRateSteps", "FallbackRateStore"]
