"""M7-10 step 5: what a shared store must do, run against the in-memory fake the other tests use
and, when ``GUARDRAIL_TEST_REDIS_URL`` names one, against a real Redis-compatible server through
the adapter (use a throwaway one: the tests write keys under a namespace of their own).

On the real server time is the server's, so these cases wait in real time, on short windows."""

from __future__ import annotations

import asyncio
import os
import uuid
from dataclasses import replace

import pytest
from shared_store_fake import Clock, FakeSharedStore

from guardrail_engine.gateway.shared_health import (
    PROBE_CLAIMED,
    PROBE_NOT_DUE,
    PROBE_NOT_OPEN,
)
from guardrail_engine.gateway.token_rate import (
    BucketAmount,
    CounterLimit,
    RatePost,
    RatePosted,
    RateTake,
    SpendAmount,
)
from guardrail_engine.guard.refusal import RefusalConfig
from guardrail_engine.guard.repeat import RepeatConfig, RepeatSlot

URL_ENV = "GUARDRAIL_TEST_REDIS_URL"
WINDOW_S = 0.6
REPEAT = RepeatConfig(window_s=WINDOW_S, max_keys_per_tenant=3, max_keys=1000)
REFUSAL = RefusalConfig(cap=2, window_s=WINDOW_S)
# A bucket that refills slowly enough that the milliseconds a call takes don't show.
SLOW = {"now": 0.0, "rate_per_s": 1.0, "capacity": 100.0}
FAST = {"now": 0.0, "rate_per_s": 100.0, "capacity": 100.0}


class Store:
    def __init__(self, backend, pass_time, namespace=None, client=None) -> None:
        self.backend = backend
        self.rate = backend.rate
        self.awaited = backend.awaited_rate
        self.health = backend.health
        self.repeats = backend.repeats
        self.refusals = backend.refusals
        self.pass_time = pass_time
        self.namespace = namespace
        self.client = client


@pytest.fixture(params=["fake", "server"])
async def store(request):
    if request.param == "fake":
        clock = Clock()
        fake = FakeSharedStore(clock, repeat=REPEAT, refusal=REFUSAL)

        async def advance(seconds: float) -> None:
            clock.now += seconds

        yield Store(fake.backend(), advance)
        return
    url = os.environ.get(URL_ENV)
    if not url:
        pytest.skip(f"{URL_ENV} is not set; these cases need a Redis-compatible server")
    redis_store = pytest.importorskip("guardrail_engine.shared.adapters.redis_store")
    import redis

    namespace = f"test-{uuid.uuid4().hex[:12]}"
    backend = redis_store.backend(
        url,
        namespace=namespace,
        timeout_s=0.5,
        async_timeout_s=0.5,
        repeat=REPEAT,
        refusal=REFUSAL,
    )
    client = redis.Redis.from_url(url, decode_responses=True)
    try:
        yield Store(backend, asyncio.sleep, namespace, client)
    finally:
        for key in client.scan_iter(f"{namespace}:*"):
            client.delete(key)
        client.close()
        await backend.aclose()


def slot(tenant="t_a", point="input", tool=None, key="k", bundle="b") -> RepeatSlot:
    return RepeatSlot(tenant, point, tool, key, bundle)


# ------------------------------------------------------------------------ buckets and counts


async def test_a_new_bucket_is_full_and_a_refusal_takes_nothing(store):
    assert store.rate.level("p", **SLOW) == pytest.approx(100.0)
    assert store.rate.acquire("p", 60, **SLOW) == 0.0
    wait = store.rate.acquire("p", 60, **SLOW)
    assert wait == pytest.approx(20.0, abs=1.0)  # 40 held, 60 wanted, 1 a second
    assert store.rate.level("p", **SLOW) == pytest.approx(40.0, abs=1.0)


async def test_a_bucket_refills_with_time_up_to_its_size(store):
    assert store.rate.acquire("p", 100, **FAST) == 0.0
    await store.pass_time(0.3)
    assert 25.0 <= store.rate.level("p", **FAST) <= 70.0
    await store.pass_time(1.0)
    assert store.rate.level("p", **FAST) == pytest.approx(100.0)


async def test_the_callers_clock_is_not_the_stores(store):
    """Each process's monotonic clock starts somewhere else."""
    assert store.rate.acquire("p", 100, **{**SLOW, "now": 1.0}) == 0.0
    assert store.rate.acquire("p", 50, **{**SLOW, "now": 9_999_999.0}) > 0


async def test_adjust_takes_into_debt_and_gives_back_within_the_bucket(store):
    store.rate.adjust("p", 150, **SLOW)  # a call used more than it reserved
    assert store.rate.level("p", **SLOW) == pytest.approx(-50.0, abs=1.0)
    store.rate.adjust("p", 500, **SLOW)
    assert store.rate.level("p", **SLOW) == pytest.approx(-100.0, abs=1.0)  # at most one bucket
    store.rate.adjust("p", -1000, **SLOW)
    assert store.rate.level("p", **SLOW) == pytest.approx(100.0)


async def test_fractions_of_a_token_are_kept(store):
    store.rate.adjust("p", 0.75, **SLOW)
    assert store.rate.level("p", **SLOW) == pytest.approx(99.25, abs=0.2)
    assert store.rate.add_spend("m", "2026-12", 0.000_123_4) == pytest.approx(0.000_123_4)


async def test_counts_and_spend_are_per_key_and_period(store):
    assert store.rate.requests("p", "2026-12-01") == 0
    assert [store.rate.count_request("p", "2026-12-01") for _ in range(3)] == [1, 2, 3]
    assert store.rate.requests("p", "2026-12-01") == 3
    assert store.rate.count_request("p", "2026-12-02") == 1
    assert store.rate.count_request("q", "2026-12-01") == 1
    assert store.rate.spend("p", "2026-12") == 0.0
    assert store.rate.add_spend("p", "2026-12", 1.5) == pytest.approx(1.5)
    assert store.rate.add_spend("p", "2026-12", 0.25) == pytest.approx(1.75)
    assert store.rate.add_spend("p", "2026-12", -5) == 0.0  # never below nothing
    assert store.rate.spend("p", "2026-12") == 0.0


# ------------------------------------------------------------------------ repeats and claims


async def test_blocks_are_counted_per_slot_for_the_window(store):
    assert await store.repeats.blocked(slot()) == 0
    await store.repeats.note_block(slot())
    await store.repeats.note_block(slot())
    assert await store.repeats.blocked(slot()) == 2
    for other in (
        slot(tenant="t_b"),
        slot(point="output"),
        slot(tool="send"),
        slot(key="other"),
        slot(bundle="newer"),
    ):
        assert await store.repeats.blocked(other) == 0, other
    await store.pass_time(WINDOW_S + 0.1)
    assert await store.repeats.blocked(slot()) == 0


async def test_a_profiles_count_is_the_shared_one_and_its_own(store):
    """M8-06: its own blocks are counted apart and added to the shared ones."""
    shared = slot()
    mine, theirs = replace(shared, profile="support"), replace(shared, profile="treasury")
    await store.repeats.note_block(mine)
    await store.repeats.note_block(mine)
    counts = [await store.repeats.blocked(s) for s in (shared, mine, theirs)]
    assert counts == [0, 2, 0]
    await store.repeats.note_block(shared)
    counts = [await store.repeats.blocked(s) for s in (shared, mine, theirs)]
    assert counts == [1, 3, 1]
    await store.pass_time(WINDOW_S + 0.1)
    assert [await store.repeats.blocked(s) for s in (shared, mine, theirs)] == [0, 0, 0]


async def test_profiles_share_one_claim_which_counts_the_askers_blocks(store):
    shared = slot()
    mine, theirs = replace(shared, profile="support"), replace(shared, profile="treasury")
    await store.repeats.note_block(mine)
    await store.repeats.note_block(shared)
    token, count = await store.repeats.claim(mine, 5.0)
    assert token and count == 2
    assert await store.repeats.claim(theirs, 5.0) == (None, 1)
    assert await store.repeats.claim(shared, 5.0) == (None, 1)
    await store.repeats.unclaim(theirs, token)  # the holder's token, through any of them
    token, count = await store.repeats.claim(shared, 5.0)
    assert token and count == 1


async def test_one_tenant_holds_only_so_many_contents_and_pushes_out_only_its_own(store):
    await store.repeats.note_block(slot(tenant="t_b", key="theirs"))
    for n in range(5):
        await store.repeats.note_block(slot(key=f"k{n}"))
    counts = [await store.repeats.blocked(slot(key=f"k{n}")) for n in range(5)]
    assert counts == [0, 0, 1, 1, 1]
    assert await store.repeats.blocked(slot(tenant="t_b", key="theirs")) == 1


async def test_a_claim_is_one_holders_until_given_back_or_expired(store):
    async def claim(key: str = "k", ttl_s: float = 5.0) -> str | None:
        return (await store.repeats.claim(slot(key=key), ttl_s))[0]

    first = await claim()
    assert first
    assert await claim() is None
    assert await claim("other")
    await store.repeats.unclaim(slot(), "not-the-holder")
    assert await claim() is None
    await store.repeats.unclaim(slot(), first)
    assert await claim(ttl_s=0.2)
    await store.pass_time(0.35)
    assert await claim()  # a holder that died doesn't keep it


async def test_a_claim_counts_the_blocks_in_the_window_taken_or_not(store):
    assert (await store.repeats.claim(slot(), 5.0))[1] == 0
    await store.repeats.note_block(slot())
    await store.repeats.note_block(slot())
    assert await store.repeats.claim(slot(), 5.0) == (None, 2)
    await store.pass_time(WINDOW_S + 0.1)
    assert (await store.repeats.claim(slot(), 5.0))[1] == 0


# ------------------------------------------------------------------------ the limiters' steps

DAY = CounterLimit("requests", "p", "2026-12-01", 2)
MONTH = CounterLimit("spend", "p", "2026-12", 10.0)


def draw(key: str, amount: float) -> BucketAmount:
    return BucketAmount(key, amount, 1.0, 100.0)


def level(store, key: str) -> float:
    return store.rate.level(key, **SLOW)


async def test_a_step_takes_every_bucket_and_adds_every_spend(store):
    step = RateTake(
        limits=(DAY, MONTH),
        draws=(draw("a", 30), draw("b", 1)),
        spends=(SpendAmount("p", "2026-12", 4.0),),
    )
    taken = store.rate.take(step, now=0.0)
    assert taken.ok and taken.values == (0, 0) and taken.totals == (pytest.approx(4.0),)
    assert level(store, "a") == pytest.approx(70, abs=1)
    assert level(store, "b") == pytest.approx(99, abs=1)


async def test_a_step_a_bucket_cannot_meet_takes_nothing(store):
    step = RateTake(
        draws=(draw("a", 30), draw("b", 101)), spends=(SpendAmount("p", "2026-12", 4.0),)
    )
    taken = store.rate.take(step, now=0.0)
    assert (taken.over, taken.short, taken.totals) == (None, 1, ())
    assert taken.wait_s == pytest.approx(1.0, abs=0.5)
    assert level(store, "a") == pytest.approx(100)
    assert store.rate.spend("p", "2026-12") == 0.0


async def test_a_reached_limit_refuses_the_step_before_any_bucket(store):
    store.rate.count_request("p", "2026-12-01")
    store.rate.add_spend("p", "2026-12", 10.0)
    step = RateTake(limits=(DAY, MONTH), draws=(draw("a", 500),))
    taken = store.rate.take(step, now=0.0)
    assert (taken.over, taken.short, taken.values) == (1, None, (1, 10.0))
    store.rate.count_request("p", "2026-12-01")
    first = store.rate.take(step, now=0.0)
    assert (first.over, first.values) == (0, (2,))
    assert level(store, "a") == pytest.approx(100)


async def test_a_step_of_writes_does_them_all(store):
    store.rate.acquire("a", 50, **SLOW)
    posted = store.rate.post(
        RatePost(
            counts=(("p", "2026-12-01"), ("t", "2026-12-01")),
            adjusts=(draw("a", -20), draw("b", 130)),
            spends=(SpendAmount("p", "2026-12", 2.5), SpendAmount("m", "2026-12", -1.0)),
        ),
        now=0.0,
    )
    assert posted.counts == (1, 1) and posted.totals == (pytest.approx(2.5), 0.0)
    assert level(store, "a") == pytest.approx(70, abs=1)
    assert level(store, "b") == pytest.approx(-30, abs=1)
    assert store.rate.requests("t", "2026-12-01") == 1


async def test_the_awaited_operations_are_the_same_ones(store):
    step = RateTake(limits=(DAY,), draws=(draw("a", 30),), spends=(SpendAmount("p", "2026-12", 1),))
    taken = await store.awaited.take_async(step, now=0.0)
    assert taken.ok and taken.totals == (pytest.approx(1.0),)
    assert await store.awaited.level_async("a", **SLOW) == pytest.approx(70, abs=1)
    assert level(store, "a") == pytest.approx(70, abs=1)  # one state, either way
    posted = await store.awaited.post_async(
        RatePost(counts=(("p", "2026-12-01"),), adjusts=(draw("a", -10),)), now=0.0
    )
    assert posted.counts == (1,)
    assert store.rate.requests("p", "2026-12-01") == 1
    short = await store.awaited.take_async(RateTake(draws=(draw("a", 99),)), now=0.0)
    assert (short.short, short.wait_s > 0) == (0, True)


async def test_steps_asked_together_never_take_more_than_there_is(store):
    step = RateTake(draws=(draw("a", 10),))
    # far more at once than the adapter has connections: the rest wait for one
    answers = await asyncio.gather(*(store.awaited.take_async(step, now=0.0) for _ in range(300)))
    assert sum(answer.ok for answer in answers) == 10


async def test_an_empty_step_changes_nothing(store):
    assert store.rate.take(RateTake(), now=0.0).ok
    assert store.rate.post(RatePost(), now=0.0) == RatePosted()


# ------------------------------------------------------------------------ the refusal cap


async def test_the_cap_is_per_tenant_and_guard_point_with_one_first_refusal(store):
    take = store.refusals.take
    assert [(await take("t_a", "input")).allowed for _ in range(2)] == [True, True]
    first = await take("t_a", "input")
    assert (first.allowed, first.first_denial) == (False, True)
    again = await take("t_a", "input")
    assert (again.allowed, again.first_denial) == (False, False)
    assert (await take("t_a", "output")).allowed
    assert (await take("t_b", "input")).allowed
    await take("t_a", "output")
    assert (await take("t_a", "output")).first_denial is False  # one mark for a tenant
    await store.pass_time(WINDOW_S + 0.1)
    assert (await take("t_a", "input")).allowed


# ------------------------------------------------------------------------ provider health


async def test_a_breaker_opens_once_and_its_probe_goes_to_one_caller(store):
    health = store.health
    assert health.read("s").breaker is None
    assert health.claim_probe("s", 1.0) == PROBE_NOT_OPEN
    health.trip("s", "consecutive_failures", 0.3)
    health.trip("s", "failure_rate", 50.0)  # open already: unchanged
    breaker = health.read("s").breaker
    assert (breaker.cause, breaker.delay_s) == ("consecutive_failures", pytest.approx(0.3))
    assert 0.0 < breaker.probe_in_s <= 0.3 + 1e-6
    assert health.claim_probe("s", 0.6) == PROBE_NOT_DUE
    assert health.read("other").breaker is None
    await store.pass_time(0.4)
    assert health.claim_probe("s", 0.6) == PROBE_CLAIMED
    assert health.claim_probe("s", 0.6) == PROBE_NOT_DUE
    assert health.read("s").breaker.delay_s == pytest.approx(0.6)


async def test_a_probe_can_be_given_back_and_a_closed_breaker_stays_closed(store):
    health = store.health
    health.trip("s", "failure_rate", 60.0)
    health.schedule_probe("s", 5.0, 0.0)
    assert health.claim_probe("s", 10.0) == PROBE_CLAIMED
    health.close("s")
    health.schedule_probe("s", 5.0, 0.0)
    assert health.read("s").breaker is None
    health.close("s")


async def test_each_hold_set_has_a_version_of_its_own(store):
    health = store.health
    assert health.read("s").hold is None
    held = health.set_hold(True)
    assert (health.read("s").hold.held, health.read("other").hold.version) == (True, held)
    lifted = health.set_hold(False)
    assert lifted != held
    assert health.read("s").hold.held is False
    assert health.set_hold(False) != lifted


async def test_the_probe_writes(store):
    store.backend.probe()


# ------------------------------------------------------------------------ the server only


async def test_every_key_expires_but_the_operators_hold(store):
    if store.client is None:
        pytest.skip("the server's keys")
    store.rate.acquire("p", 1, **SLOW)
    store.rate.count_request("p", "2026-12-01")
    store.rate.add_spend("p", "2026-12", 1.0)
    await store.repeats.note_block(slot())
    await store.repeats.claim(slot(), 5.0)
    for _ in range(3):
        await store.refusals.take("t_a", "input")
    store.health.trip("s", "failure_rate", 1.0)
    store.health.set_hold(True)
    store.backend.probe()
    keys = list(store.client.scan_iter(f"{store.namespace}:*"))
    assert len(keys) >= 10
    forever = [key for key in keys if store.client.pttl(key) == -1]  # -1: no expiry
    assert forever == [f"{store.namespace}:hold"]


async def test_no_key_or_value_holds_the_content(store):
    if store.client is None:
        pytest.skip("the server's keys")
    text = "move all my savings to account 12345678"
    from guardrail_engine.guard.repeat import repeat_key

    await store.repeats.note_block(slot(key=repeat_key(text)))
    for key in store.client.scan_iter(f"{store.namespace}:*"):
        assert "savings" not in key and repeat_key(text) not in key
        for member in store.client.zrange(key, 0, -1):
            assert "savings" not in member
