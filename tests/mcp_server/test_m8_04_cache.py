"""M8-04 without the MCP library (it runs in the base install too): the HTTP server's context
cache, its exchange limit and its per-agent limits."""

from __future__ import annotations

import asyncio

import pytest

from guardrail_engine.mcp_server.context_cache import (
    REFRESH_MARGIN_S,
    ContextCache,
    ExchangeLimit,
    ExchangeLimitedError,
)
from guardrail_engine.mcp_server.limits import PerAgentLimiters
from guardrail_engine.mcp_server.tools import Refused


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class Exchange:
    def __init__(self, lives=120, delay=0.0) -> None:
        self.asked = 0
        self.lives, self.delay = lives, delay
        self.fails = False

    async def __call__(self):
        self.asked += 1
        number = self.asked
        await asyncio.sleep(self.delay)
        if self.fails:
            raise ConnectionError("issuer down")
        return f"v3.context-{number}", self.lives


async def test_a_context_is_held_for_the_token_that_got_it_and_no_other():
    cache, ex = ContextCache(), Exchange()
    first = await cache.get("token-a", ex)
    assert await cache.get("token-a", ex) == first and ex.asked == 1
    other = await cache.get("token-b", ex)
    assert other != first and ex.asked == 2
    assert await cache.get("token-a", ex) == first and await cache.get("token-b", ex) == other


async def test_it_is_not_used_in_its_last_seconds():
    clock, ex = Clock(), Exchange(lives=120)
    cache = ContextCache(clock=clock)
    first = await cache.get("t", ex)
    clock.now += 120 - REFRESH_MARGIN_S - 0.1
    assert await cache.get("t", ex) == first
    clock.now += 0.1
    assert await cache.get("t", ex) != first and ex.asked == 2


async def test_a_context_that_lives_less_than_the_margin_is_used_once_and_not_kept():
    cache, ex = ContextCache(), Exchange(lives=int(REFRESH_MARGIN_S))
    await cache.get("t", ex)
    await cache.get("t", ex)
    assert ex.asked == 2 and len(cache) == 0


async def test_concurrent_first_calls_make_one_exchange():
    cache, ex = ContextCache(), Exchange(delay=0.02)
    got = await asyncio.gather(*(cache.get("t", ex) for _ in range(25)))
    assert ex.asked == 1 and set(got) == {"v3.context-1"}


async def test_a_failure_reaches_everyone_waiting_and_is_not_kept():
    cache, ex = ContextCache(), Exchange(delay=0.02)
    ex.fails = True
    got = await asyncio.gather(*(cache.get("t", ex) for _ in range(5)), return_exceptions=True)
    assert ex.asked == 1 and all(isinstance(e, ConnectionError) for e in got)
    ex.fails = False
    assert await cache.get("t", ex) == "v3.context-2"


async def test_one_caller_leaving_does_not_cancel_the_exchange_for_the_others():
    cache, ex = ContextCache(), Exchange(delay=0.05)
    leaving = asyncio.ensure_future(cache.get("t", ex))
    staying = asyncio.ensure_future(cache.get("t", ex))
    await asyncio.sleep(0.01)
    leaving.cancel()
    assert await staying == "v3.context-1" and ex.asked == 1
    with pytest.raises(asyncio.CancelledError):
        await leaving


async def test_if_everyone_leaves_a_failure_is_not_reported_as_unread():
    unread = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _, context: unread.append(context))
    try:
        cache, ex = ContextCache(), Exchange(delay=0.01)
        ex.fails = True
        waiting = asyncio.ensure_future(cache.get("t", ex))
        await asyncio.sleep(0)
        waiting.cancel()
        await asyncio.sleep(0.05)
        del waiting
        import gc

        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(None)
    assert unread == []


async def test_the_cache_is_bounded_and_drops_the_least_recently_used():
    cache, ex = ContextCache(max_entries=2), Exchange()
    a = await cache.get("a", ex)
    await cache.get("b", ex)
    assert await cache.get("a", ex) == a  # now b is the oldest
    await cache.get("c", ex)
    assert len(cache) == 2 and await cache.get("a", ex) == a and ex.asked == 3
    await cache.get("b", ex)
    assert ex.asked == 4


def test_a_cache_never_shows_a_context():
    from guardrail_engine.mcp_server.context_cache import _Held

    assert "v3.secret" not in repr(_Held("v3.secret", 1.0))


def test_exchanges_are_limited_per_client_a_minute():
    clock = Clock()
    limit = ExchangeLimit(2, clock=clock)
    limit.take("t_a", "a")
    limit.take("t_a", "a")
    for _ in range(3):
        with pytest.raises(ExchangeLimitedError):
            limit.take("t_a", "a")
    limit.take("t_a", "b")
    limit.take("t_b", "a")  # another tenant's client of the same name is another client
    clock.now += 60
    limit.take("t_a", "a")


def test_a_running_count_is_never_forgotten_to_make_room():
    clock = Clock()
    limit = ExchangeLimit(1, max_clients=2, clock=clock)
    limit.take("t_a", "a")
    limit.take("t_a", "b")
    with pytest.raises(ExchangeLimitedError):
        limit.take("t_a", "c")
    with pytest.raises(ExchangeLimitedError):
        limit.take("t_a", "a")  # still counted
    clock.now += 60
    limit.take("t_a", "c")  # a and b are idle now


def test_one_tenants_clients_never_take_anothers_room():
    clock = Clock()
    limit = ExchangeLimit(1, max_clients=2, clock=clock)
    for tenant in ("t_a", "t_b", "t_c", "t_d"):
        limit.take(tenant, "a")
        limit.take(tenant, "b")
    limit.take("t_new", "a")  # however full the others are
    for tenant in ("t_a", "t_d"):
        with pytest.raises(ExchangeLimitedError):
            limit.take(tenant, "a")  # and none of theirs was forgotten for it


def test_a_tenant_nobody_has_counted_for_a_minute_is_forgotten():
    clock = Clock()
    limit = ExchangeLimit(5, clock=clock)
    limit.take("t_old", "a")
    clock.now += 30
    limit.take("t_recent", "a")
    clock.now += 30
    limit.take("t_new", "a")
    assert list(limit._window._tenants) == ["t_recent", "t_new"]
    clock.now += 30
    limit.take("t_recent", "a")  # counted again, so it is the later of the two now
    clock.now += 45
    limit.take("t_newest", "a")  # which lets the one behind it go
    assert list(limit._window._tenants) == ["t_recent", "t_newest"]


def test_one_agent_at_its_limit_leaves_the_others_alone():
    limiters = PerAgentLimiters(max_in_flight=1, max_per_minute=2, clock=Clock())
    held = limiters.for_agent("t_a", "ag_one").slot()
    held.__enter__()
    with pytest.raises(Refused, match="in flight"), limiters.for_agent("t_a", "ag_one").slot():
        pass
    with limiters.for_agent("t_a", "ag_two").slot():
        pass
    with limiters.for_agent("t_b", "ag_one").slot():  # another tenant's agent
        pass
    held.__exit__(None, None, None)
    with limiters.for_agent("t_a", "ag_one").slot():
        pass
    with pytest.raises(Refused, match="minute"), limiters.for_agent("t_a", "ag_one").slot():
        pass


def test_the_copy_has_a_cap_on_what_it_does_at_once_and_none_a_minute():
    limiters = PerAgentLimiters(max_in_flight=8, max_per_minute=1000, max_in_flight_total=2)
    first, second = limiters.for_agent("t_a", "ag_1"), limiters.for_agent("t_a", "ag_2")
    third = limiters.for_agent("t_a", "ag_3")
    with first.slot(), second.slot(), pytest.raises(Refused), third.slot():
        pass
    for n in range(300):
        with limiters.for_agent("t_a", f"ag_{n}").slot():
            pass


def test_a_refusal_by_the_copy_counts_nothing_for_the_agent():
    limiters = PerAgentLimiters(max_per_minute=1, max_in_flight_total=1)
    first, second = limiters.for_agent("t_a", "ag_1"), limiters.for_agent("t_a", "ag_2")
    with first.slot(), pytest.raises(Refused), second.slot():
        pass
    with limiters.for_agent("t_a", "ag_2").slot():
        pass


def test_only_an_idle_agent_is_forgotten_to_make_room():
    clock = Clock()
    limiters = PerAgentLimiters(max_agents=2, clock=clock)
    with limiters.for_agent("t_a", "ag_1").slot():
        pass
    with limiters.for_agent("t_a", "ag_2").slot():
        pass
    with pytest.raises(Refused, match="counting"):
        limiters.for_agent("t_a", "ag_3")
    clock.now += 60
    with limiters.for_agent("t_a", "ag_3").slot():
        pass


def test_one_tenants_agents_never_take_anothers_room():
    clock = Clock()
    limiters = PerAgentLimiters(max_agents=2, clock=clock)
    held = limiters.for_agent("t_busy", "ag_1").slot()
    held.__enter__()
    with limiters.for_agent("t_busy", "ag_2").slot():
        pass
    with pytest.raises(Refused, match="counting"):
        limiters.for_agent("t_busy", "ag_3")
    for agent in ("ag_1", "ag_2"):  # its own two, whatever the other tenant counts
        with limiters.for_agent("t_quiet", agent).slot():
            pass
    held.__exit__(None, None, None)


def test_a_tenant_is_forgotten_only_once_none_of_its_agents_is_counted():
    clock = Clock()
    limiters = PerAgentLimiters(max_in_flight=1, max_per_minute=5, clock=clock)
    held = limiters.for_agent("t_long", "ag_running").slot()
    held.__enter__()
    with limiters.for_agent("t_long", "ag_done").slot():  # asked for later, and idle first
        pass
    with limiters.for_agent("t_done", "ag_1").slot():
        pass
    clock.now += 60
    limiters.for_agent("t_new", "ag_1")
    assert list(limiters._tenants) == ["t_long", "t_done", "t_new"], "the oldest still counts"
    with (
        pytest.raises(Refused, match="in flight"),
        limiters.for_agent("t_long", "ag_running").slot(),
    ):
        pass
    held.__exit__(None, None, None)
    clock.now += 60
    limiters.for_agent("t_newer", "ag_1")
    assert list(limiters._tenants) == ["t_newer"]


@pytest.mark.parametrize("field", ["max_in_flight", "max_per_minute", "max_in_flight_total"])
def test_limits_under_one_are_refused(field):
    with pytest.raises(ValueError):
        PerAgentLimiters(**{field: 0})
