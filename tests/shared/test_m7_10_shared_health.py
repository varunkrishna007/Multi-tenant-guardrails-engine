"""M7-10 step 5: the provider-health breaker and the operator's hold across copies. Two gateways
share one fake store on one virtual clock."""

from __future__ import annotations

import asyncio

import pytest
from shared_store_fake import FakeSharedStore
from test_gateway import QUESTIONS, Harness, VirtualTime, settled

from guardrail_engine.decision import Answered, Failed, FailureKind
from guardrail_engine.gateway import (
    ALERT_PROVIDER_DEGRADED,
    ALERT_PROVIDER_RECOVERED,
    ALERT_SHARED_STORE_BACK,
    ALERT_SHARED_STORE_DOWN,
    REASON_PROVIDER_DEGRADED,
    GatewayConfig,
)
from guardrail_engine.gateway.gateway import HEALTH_READ_INTERVAL_S
from guardrail_engine.gateway.tenant_quota import QuotaConfig
from guardrail_engine.shared.link import StoreLink
from guardrail_engine.shared.stores import shared_state

ONE = {"budget_margin_s": 60.0}  # one attempt per check


class Copies:
    def __init__(self, n: int = 2, config: GatewayConfig | None = None) -> None:
        self.vt = VirtualTime()
        self.fake = FakeSharedStore(self.vt.now)
        config = config or GatewayConfig(**ONE)
        self.copies: list[Harness] = []
        self.links: list[StoreLink] = []
        for _ in range(n):
            copy = Harness(config, health=True, vt=self.vt)
            link = StoreLink(retry_after_s=1.0, clock=self.vt.now)
            state = shared_state(self.fake.backend(), link, copies=n, timeout_s=1.0)
            link.probe = None  # no thread under virtual time: a call tries the store again
            link.on_change = copy.gateway.shared_store_changed
            copy.gateway.use_shared_state(state.rate, state.health)
            self.copies.append(copy)
            self.links.append(link)
        self.vt.real_work_pending = lambda: any(c.gateway._busy() for c in self.copies)

    async def aclose(self) -> None:
        for copy in self.copies:
            await copy.gateway.aclose()

    def later(self, seconds: float = HEALTH_READ_INTERVAL_S + 0.01) -> None:
        self.vt.advance(seconds)

    @property
    def calls(self) -> int:
        return sum(c.model.started for c in self.copies)


@pytest.fixture
async def two():
    made = Copies()
    yield made
    await made.aclose()


async def fail(copy: Harness, n: int = 5) -> None:
    copy.fake.fail_next(FailureKind.UNAVAILABLE, n)
    for _ in range(n):
        await copy.decide()


def is_degraded(result) -> bool:
    return isinstance(result, Failed) and result.reason == REASON_PROVIDER_DEGRADED


def alerts(copy: Harness, kind: str) -> list:
    return [a for a in copy.alerts.alerts if a.kind == kind]


async def timed(copy: Harness):
    result = await copy.gateway.decide_timed(
        tenant_id="t_a", guard_point="output", input="hello", questions=QUESTIONS
    )
    await copy.gateway.drain()
    return result


# ------------------------------------------------------------------------ the breaker


async def test_one_copys_breaker_fails_the_others_checks_at_once(two):
    a, b = two.copies
    assert isinstance(await b.decide(), Answered)  # b has read the store once
    await fail(a)
    two.later()
    started = two.calls
    answer = await timed(b)
    assert is_degraded(answer.result) and answer.degraded is True
    assert two.calls == started
    assert answer.retry_after_ms == pytest.approx(5_000 - 510, abs=20)
    # the copy that found it paged; the one that took it over didn't
    assert len(alerts(a, ALERT_PROVIDER_DEGRADED)) == 1
    assert alerts(b, ALERT_PROVIDER_DEGRADED) == []


async def test_a_due_probe_goes_from_one_copy_only(two):
    a, b = two.copies
    await fail(a)
    two.later()
    await b.decide()
    two.later(5.0)
    started = two.calls
    a.model.latency_s = b.model.latency_s = 0.3
    first, second = await asyncio.gather(a.decide(), b.decide())
    assert two.calls == started + 1
    assert sorted(is_degraded(r) for r in (first, second)) == [False, True]


async def test_an_answered_probe_closes_it_for_every_copy_with_one_notice(two):
    a, b = two.copies
    await fail(a)
    two.later()
    await b.decide()
    two.later(5.0)
    assert isinstance(await b.decide(), Answered)
    assert not b.gateway.provider_degraded()
    two.later()
    assert isinstance(await a.decide(), Answered)
    assert not a.gateway.provider_degraded()
    notices = alerts(a, ALERT_PROVIDER_RECOVERED) + alerts(b, ALERT_PROVIDER_RECOVERED)
    assert len(notices) == 1


async def test_a_failed_probe_doubles_the_wait_for_every_copy(two):
    a, b = two.copies
    await fail(a)
    two.later(5.1)
    b.fake.fail_next(FailureKind.UNAVAILABLE)
    probe = await timed(b)
    assert probe.degraded and b.model.started == 1
    two.later(5.0)  # past the first delay, not the doubled one
    started = two.calls
    for copy in (a, b):
        assert is_degraded(await copy.decide())
    assert two.calls == started
    two.later(5.1)
    assert isinstance(await a.decide(), Answered)


async def test_a_probe_cancelled_by_its_caller_gives_the_turn_back(two):
    a, b = two.copies
    await fail(a)
    two.later(5.1)
    b.model.latency_s = 30.0
    probe = asyncio.create_task(b.decide())
    await settled()
    assert b.model.started == 1
    probe.cancel()
    with pytest.raises(asyncio.CancelledError):
        await probe
    two.later(5.1)  # the initial delay again, not the doubled one
    assert isinstance(await a.decide(), Answered)


async def test_the_store_is_read_at_most_twice_a_second(two):
    a = two.copies[0]
    for _ in range(20):
        await a.decide()
    assert two.fake.calls.count("health_read") == 1
    two.later()
    await a.decide()
    assert two.fake.calls.count("health_read") == 2


# ------------------------------------------------------------------------ the operator's hold


async def test_a_hold_set_on_one_copy_reaches_the_others_and_so_does_the_lift(two):
    a, b = two.copies
    await b.decide()
    assert a.gateway.force_degraded(True) is True
    assert a.gateway.hold_shared is True
    two.later()
    started = two.calls
    assert is_degraded(await b.decide()) and b.gateway.degraded_forced
    assert two.calls == started
    a.gateway.force_degraded(False)
    two.later()
    assert isinstance(await b.decide(), Answered)
    assert not b.gateway.degraded_forced


async def test_a_lift_closes_breakers_on_every_copy(two):
    a, b = two.copies
    await fail(b)
    two.later()
    await a.decide()
    assert a.gateway.provider_degraded()
    a.gateway.force_degraded(False)
    two.later()
    assert isinstance(await b.decide(), Answered)
    assert isinstance(await a.decide(), Answered)


async def test_a_copy_that_starts_later_takes_up_the_hold(two):
    a, b = two.copies
    a.gateway.force_degraded(True)
    assert is_degraded(await b.decide())  # its first check
    assert b.gateway.degraded_status()["forced"] is True


async def test_a_gateway_with_no_shared_store_says_the_hold_is_its_own():
    alone = Harness(GatewayConfig(**ONE), health=True)
    try:
        assert alone.gateway.hold_shared is None
        alone.gateway.force_degraded(True)
        assert alone.gateway.hold_shared is None
    finally:
        await alone.gateway.aclose()


# ------------------------------------------------------------------------ the store down


async def test_down_each_copy_goes_by_its_own_calls(two):
    a, b = two.copies
    two.fake.down = True
    await fail(a)
    assert a.gateway.provider_degraded()
    two.later()
    assert isinstance(await b.decide(), Answered)  # b can't know
    await fail(b)
    assert b.gateway.provider_degraded()
    two.later(5.1)
    assert isinstance(await a.decide(), Answered)  # a's own probe
    assert b.gateway.provider_degraded()


async def test_down_a_copy_keeps_what_it_last_read(two):
    a, b = two.copies
    a.gateway.force_degraded(True)
    await b.decide()
    two.fake.down = True
    two.later(3.0)
    assert is_degraded(await b.decide())


@pytest.mark.parametrize("read_before", [True, False])
async def test_a_hold_that_could_not_be_written_is_not_undone_by_the_older_value(read_before):
    two = Copies()
    try:
        a, b = two.copies
        b.gateway.force_degraded(False)  # the store holds "lifted"
        if read_before:
            await a.decide()
        two.fake.down = True
        a.gateway.force_degraded(True)
        assert a.gateway.hold_shared is False
        two.fake.down = False
        two.later(1.5)
        assert is_degraded(await a.decide()), "the old value lifted the operator's hold"
        two.later()
        assert is_degraded(await a.decide())
        assert isinstance(await b.decide(), Answered)  # it never reached b
        # and a newer change made elsewhere is taken up
        b.gateway.force_degraded(False)
        two.later()
        assert isinstance(await a.decide(), Answered)
    finally:
        await two.aclose()


async def test_a_store_that_lost_its_data_lifts_no_hold(two):
    a, b = two.copies
    a.gateway.force_degraded(True)
    await b.decide()
    two.fake.lose_everything()
    two.later()
    assert is_degraded(await a.decide()) and is_degraded(await b.decide())


async def test_the_copy_pages_when_the_store_goes_and_says_when_it_is_back(two):
    a = two.copies[0]
    two.fake.down = True
    for _ in range(3):
        await a.decide()
    two.fake.down = False
    two.later(1.5)
    await a.decide()
    down, back = alerts(a, ALERT_SHARED_STORE_DOWN), alerts(a, ALERT_SHARED_STORE_BACK)
    assert (len(down), down[0].severity.value, down[0].reason) == (1, "page", "ConnectionError")
    assert (len(back), back[0].severity.value) == (1, "warning")
    assert "hunter2" not in down[0].message


async def test_quotas_without_a_token_limiter_are_shared_too():
    two = Copies(config=GatewayConfig(**ONE, quotas=QuotaConfig(
        largest_check_tokens=10_000, largest_check_calls=1)))  # fmt: skip
    try:
        await two.copies[0].decide()
        # the tenant's charge, the count and the settlement
        assert two.fake.calls.count("take_step") >= 1
        assert two.fake.calls.count("post_step") >= 1
    finally:
        await two.aclose()
