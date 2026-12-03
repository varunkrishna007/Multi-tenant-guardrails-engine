"""M7-10 step 5: the rate store of a copy that shares one. While the store answers the limits are
exact across copies; while it is down the project's are each copy's own, and every share is
divided by the declared number of copies."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from shared_store_fake import Clock, FakeSharedStore

from guardrail_engine.gateway.tenant_quota import (
    SHARE_PREFIX,
    QuotaCharge,
    QuotaConfig,
    QuotaLimiter,
    QuotaRefusal,
    TierQuota,
)
from guardrail_engine.gateway.token_rate import (
    BucketAmount,
    CapRefusal,
    RateTake,
    Reservation,
    TokenRateConfig,
    TokenRateLimiter,
)
from guardrail_engine.shared.link import StoreLink
from guardrail_engine.shared.rate import FallbackRateStore

NOON = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
DAY, MONTH = "2026-12-01", "2026-12"


class Copies:
    """``n`` copies' rate stores over one fake store, on one clock."""

    def __init__(self, n: int, declared: int | None = None) -> None:
        self.clock = Clock()
        self.fake = FakeSharedStore(self.clock)
        self.links = [StoreLink(retry_after_s=1.0, clock=self.clock) for _ in range(n)]
        backend = self.fake.backend()
        self.stores = [
            FallbackRateStore(backend.rate, link, copies=declared or n) for link in self.links
        ]

    def bucket(self, rate=1.0, capacity=100.0) -> dict:
        return {"now": self.clock.now, "rate_per_s": rate, "capacity": capacity}


SHARE = f"{SHARE_PREFIX}t:default:t_a"
SHARE_DAY = f"{SHARE_PREFIX}d:default:t_a"
SHARE_SPEND = f"{SHARE_PREFIX}nm:default:test"


# ------------------------------------------------------------------------ the store answers


def test_while_the_store_answers_the_copies_have_one_bucket_and_one_count():
    two = Copies(2)
    a, b = two.stores
    assert a.acquire("p", 70, **two.bucket()) == 0.0
    assert b.acquire("p", 40, **two.bucket()) > 0
    assert b.acquire("p", 30, **two.bucket()) == 0.0
    assert [a.count_request("p", DAY), b.count_request("p", DAY)] == [1, 2]
    assert a.requests("p", DAY) == 2
    a.add_spend("p", MONTH, 1.0)
    assert b.add_spend("p", MONTH, 2.0) == pytest.approx(3.0)
    assert a.spend("p", MONTH) == pytest.approx(3.0)


# ------------------------------------------------------------------------ the project, down


def test_down_the_projects_limits_are_each_copys_own_use():
    two = Copies(2)
    a, b = two.stores
    a.acquire("p", 70, **two.bucket())  # shared: also noted as a's own
    b.acquire("p", 20, **two.bucket())
    for _ in range(3):
        a.count_request("p", "2026-11-30")
    two.fake.down = True
    assert a.level("p", **two.bucket()) == pytest.approx(30.0)
    assert b.level("p", **two.bucket()) == pytest.approx(80.0)
    assert a.acquire("p", 40, **two.bucket()) > 0
    assert b.acquire("p", 40, **two.bucket()) == 0.0
    assert a.count_request("p", DAY) == 1  # a new day, its own count


# ------------------------------------------------------------------------ shares, down


@pytest.mark.parametrize("copies", [1, 2, 4])
def test_down_each_copy_allows_its_part_of_a_shares_burst_and_rate(copies):
    many = Copies(copies)
    many.fake.down = True
    clock = many.clock
    taken = [0] * copies
    for _second in range(1_000):
        for index, store in enumerate(many.stores):
            while store.acquire(SHARE, 5, **many.bucket(rate=10.0, capacity=200.0)) == 0.0:
                taken[index] += 5
        clock.now += 1.0
    # one burst between them, and the share's rate between them
    assert sum(taken) <= 200 + 10 * 1_000
    assert sum(taken) >= 10 * 1_000 - 5 * copies
    assert max(taken) - min(taken) <= 5


def test_down_a_call_larger_than_this_copys_part_goes_from_a_full_bucket_and_is_paid_for():
    four = Copies(4)
    four.fake.down = True
    store = four.stores[0]
    # 100 is the whole share's bucket: this copy's part is 25, and the call is 60.
    assert store.acquire(SHARE, 60, **four.bucket()) == 0.0
    wait = store.acquire(SHARE, 1, **four.bucket())
    # 240 taken of 100 (60 for each copy): 140 in debt, and 4 wanted, at 1 a second
    assert wait == pytest.approx(144.0)
    four.clock.now += wait - 1
    assert store.acquire(SHARE, 1, **four.bucket()) > 0
    four.clock.now += 1
    assert store.acquire(SHARE, 1, **four.bucket()) == 0.0


def test_down_a_shares_level_is_what_this_copy_could_take():
    four = Copies(4)
    four.fake.down = True
    store = four.stores[0]
    assert store.level(SHARE, **four.bucket()) == 100.0  # full: any call goes
    store.acquire(SHARE, 5, **four.bucket())
    assert store.level(SHARE, **four.bucket()) == pytest.approx(20.0)


def test_down_a_shares_day_and_month_count_this_copys_use_as_each_copys():
    four = Copies(4)
    four.fake.down = True
    store = four.stores[0]
    assert [store.count_request(SHARE_DAY, DAY) for _ in range(3)] == [4, 8, 12]
    assert store.requests(SHARE_DAY, DAY) == 12
    assert store.add_spend(SHARE_SPEND, MONTH, 0.5) == pytest.approx(2.0)
    assert store.spend(SHARE_SPEND, MONTH) == pytest.approx(2.0)


# ------------------------------------------------------------------------ what was last seen


def test_a_cap_used_up_does_not_open_again_because_the_store_went_away():
    two = Copies(2)
    a, b = two.stores
    for _ in range(10):
        b.count_request("p", DAY)
    b.add_spend("p", MONTH, 250.0)
    assert (a.requests("p", DAY), a.spend("p", MONTH)) == (10, 250.0)  # a has seen both
    two.fake.down = True
    assert (a.requests("p", DAY), a.spend("p", MONTH)) == (10, 250.0)
    assert a.count_request("p", DAY) == 11
    assert a.requests("p", DAY) == 11
    assert a.add_spend("p", MONTH, 1.0) == pytest.approx(251.0)
    # a new period starts from this copy's own again
    assert (a.requests("p", "2026-12-02"), a.spend("p", "2027-01")) == (0, 0.0)


def test_what_was_used_while_down_is_not_added_to_the_store():
    two = Copies(2)
    a = two.stores[0]
    a.count_request("p", DAY)
    two.fake.down = True
    a.count_request("p", DAY)
    two.fake.down = False
    two.clock.now += 2.0
    assert a.requests("p", DAY) == 1


def test_a_store_that_lost_its_data_reads_as_empty():
    two = Copies(2)
    a = two.stores[0]
    a.count_request("p", DAY)
    two.fake.lose_everything()
    assert a.requests("p", DAY) == 0  # persistence is what keeps counts; see the adapter


@pytest.mark.parametrize("copies", [0, -1, True, 1.5])
def test_the_number_of_copies_is_checked(copies):
    with pytest.raises(ValueError):
        FallbackRateStore(FakeSharedStore().backend().rate, StoreLink(), copies=copies)


# ------------------------------------------------------------------------ the limiters' steps


def test_down_a_step_over_two_shares_takes_both_or_neither():
    two = Copies(2)
    two.fake.down = True
    store = two.stores[0]
    other = f"{SHARE_PREFIX}c:default:t_a"
    first = RateTake(draws=(BucketAmount(SHARE, 40, 1.0, 100.0),
                            BucketAmount(other, 40, 1.0, 100.0)))  # fmt: skip
    assert store.take(first, now=two.clock.now).ok
    # this copy's part of each bucket is 50: 10 left in each
    second = RateTake(draws=(BucketAmount(SHARE, 5, 1.0, 100.0),
                             BucketAmount(other, 20, 1.0, 100.0)))  # fmt: skip
    taken = store.take(second, now=two.clock.now)
    assert (taken.short, taken.wait_s) == (1, pytest.approx(20.0))
    assert store.level(SHARE, **two.bucket()) == pytest.approx(10.0)


# ------------------------------------------------------------------------ through the limiters


def quotas() -> QuotaConfig:
    tier = TierQuota(weight=1, tokens_per_minute=6_000, checks_per_minute=60, requests_per_day=12)
    return QuotaConfig(tiers={"standard": tier}, largest_check_tokens=500, largest_check_calls=1)


def limiter(store) -> QuotaLimiter:
    return QuotaLimiter(quotas(), lambda: store, wall_clock=lambda: NOON)


def sent_today(limiters, clock, *, tries: int) -> int:
    """Checks charged and sent, spread over the copies and over time enough for the minute
    buckets, so only the day's share can stop them."""
    sent = 0
    for n in range(tries):
        each = limiters[n % len(limiters)]
        charge = each.charge(
            tenant_id="t_a", tier="standard", consumer="check", tokens=100, now=clock.now
        )
        if isinstance(charge, QuotaCharge):
            each.count_sent(charge)
            sent += 1
        else:
            assert isinstance(charge, QuotaRefusal)
        clock.now += 60.0
    return sent


@pytest.mark.parametrize("copies", [2, 3, 4])
def test_a_tenants_day_is_exact_across_copies_while_the_store_answers(copies):
    many = Copies(copies)
    assert sent_today([limiter(s) for s in many.stores], many.clock, tries=40) == 12


@pytest.mark.parametrize("copies", [2, 3, 4])
def test_a_tenants_day_is_divided_while_the_store_is_down(copies):
    many = Copies(copies)
    many.fake.down = True
    assert sent_today([limiter(s) for s in many.stores], many.clock, tries=40) == 12


def test_the_projects_caps_refuse_across_copies():
    config = TokenRateConfig(requests_per_day=3)
    two = Copies(2)
    a, b = (TokenRateLimiter(config, s, wall_clock=lambda: NOON) for s in two.stores)
    for each in (a, b, a):
        assert isinstance(each.reserve(10, now=two.clock.now), Reservation)
        each.count_sent()
    assert isinstance(b.reserve(10, now=two.clock.now), CapRefusal)
    two.fake.down = True
    # b last saw the cap reached, and stays refused; so does a
    assert isinstance(b.reserve(10, now=two.clock.now), CapRefusal)
