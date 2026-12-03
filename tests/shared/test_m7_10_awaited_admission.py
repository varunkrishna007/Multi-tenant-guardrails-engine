"""M7-10 step 5: admission with a rate store that is awaited. A check's tokens come from a store
over a network, so things can happen while it answers: other checks arrive, the caller goes
away, the breaker opens, the budget runs out. The key's slots, its queue and what was taken from
the store must come out right every time."""

from __future__ import annotations

import asyncio
import time

import pytest
from shared_store_fake import FakeSharedStore
from test_gateway import QUESTIONS, Harness, VirtualTime, settled

from guardrail_engine.decision import Answered, Failed, FakeDecisionModel
from guardrail_engine.gateway import (
    REASON_ADMISSION_QUEUE_FULL,
    REASON_ADMISSION_WAIT,
    REASON_PROVIDER_DEGRADED,
    DecisionGateway,
    GatewayConfig,
)
from guardrail_engine.gateway.tenant_quota import QuotaConfig, TierQuota
from guardrail_engine.gateway.token_rate import AwaitableRateStore, TokenRateConfig
from guardrail_engine.shared.link import StoreLink
from guardrail_engine.shared.stores import shared_state

PROJECT = "default"
# one attempt a check, and a short expected call, so that a queue isn't refused in advance
ONE = {"budget_margin_s": 60.0, "expected_latency_s": 0.01}


def quota_config(checks_per_minute: int = 1_000, chunks: int = 8) -> QuotaConfig:
    tier = TierQuota(
        weight=1,
        tokens_per_minute=1_000_000,
        checks_per_minute=checks_per_minute,
        requests_per_day=10_000,
    )
    return QuotaConfig(
        tiers={"standard": tier}, largest_check_tokens=10_000, largest_check_calls=chunks
    )


class Admission:
    def __init__(self, *, slots: int = 4, queue: int = 64, quotas=None, rate=None) -> None:
        self.vt = VirtualTime()
        self.fake = FakeSharedStore(self.vt.now)
        self.fake.pause = self.vt.sleep  # the store's lag is on the test's clock
        config = GatewayConfig(
            **ONE,
            max_in_flight_per_key=slots,
            max_queued_per_key=queue,
            token_rate=rate or TokenRateConfig(),
            quotas=quotas or quota_config(),
        )
        self.h = Harness(config, vt=self.vt)
        state = shared_state(
            self.fake.backend(), StoreLink(clock=self.vt.now), copies=1, timeout_s=60.0
        )
        assert isinstance(state.rate, AwaitableRateStore)
        self.h.gateway.use_shared_state(state.rate)
        self.rate = self.h.gateway.token_rate_limiter

    def waiters(self) -> list:
        return [w for state in self.gateway._keys.values() for w in state.waiters]

    @property
    def gateway(self) -> DecisionGateway:
        return self.h.gateway

    def start(self, tenant: str = "t_a", **kwargs):
        return asyncio.create_task(
            self.gateway.decide_timed(
                tenant_id=tenant,
                guard_point="output",
                input="Move your savings into the Growth Fund.",
                questions=QUESTIONS,
                **kwargs,
            )
        )

    def hold_reservations(self) -> None:
        """The step that takes the project's tokens (the one with a slot about to be taken)
        is made by the store but not answered until :meth:`release`."""
        self.fake.held = lambda name, asked: (
            name == "take_step" and any(d.key == PROJECT for d in asked.draws)
        )

    def hold_charges(self) -> None:
        self.fake.held = lambda name, asked: (
            name == "take_step" and any(d.key.startswith("tq:t:") for d in asked.draws)
        )

    def release(self) -> None:
        self.fake.held = None
        self.fake.release.set()

    async def pending(self, n: int = 1) -> None:
        for _ in range(2_000):
            if self.fake.waiting >= n:
                await settled()
                return
            await asyncio.sleep(0)
        raise AssertionError(f"{self.fake.waiting} steps are held, not {n}")

    def taken(self) -> dict[str, float]:
        """What is missing from each bucket and counter of the store, rounded."""
        store = self.fake._rate
        quotas = self.gateway.quota_limiter
        tokens, checks = quotas._tenant_buckets(quotas.config.limits_for("t_a", None))
        capacity = {"t": tokens["capacity"], "c": checks["capacity"]}
        found = {}
        for key in list(store._buckets):
            level, _ = store._buckets[key]
            if key == PROJECT:
                found["project tokens"] = round(self.rate.config.capacity - level)
            else:
                kind = key.split(":")[1]
                found[kind] = round(found.get(kind, 0) + capacity[kind] - level)
        spend = sum(total for _, total in store._spend.values())
        found["spend"] = round(spend, 9)
        found["requests"] = sum(count for _, count in store._requests.values())
        return {name: value for name, value in found.items() if value}

    async def until(self, true) -> None:
        for _ in range(2_000):
            if true():
                await settled()
                return
            await asyncio.sleep(0)
        raise AssertionError("it never happened")

    async def written(self) -> None:
        """Every call of the store has been answered."""
        await self.until(lambda: all(task.done() for task in self.gateway._store_tasks))

    async def aclose(self) -> None:
        self.release()
        await self.gateway.aclose()


@pytest.fixture
async def make():
    made: list[Admission] = []

    def build(**kwargs) -> Admission:
        made.append(Admission(**kwargs))
        return made[-1]

    yield build
    for case in made:
        await case.aclose()


def nothing_left_on_the_key(case: Admission) -> None:
    assert case.gateway._keys == {}, case.gateway._keys


# ------------------------------------------------------------------------ one start at a time


async def test_while_one_start_waits_no_other_call_on_the_key_starts(make):
    case = make(slots=4)
    case.hold_reservations()
    first = case.start()
    await case.pending()
    others = [case.start(f"t_{n}") for n in range(3)]
    await case.until(lambda: case.gateway.queued() == 3)
    assert case.h.model.started == 0 and case.fake.waiting == 1  # one reservation asked for
    assert case.gateway.queued() == 3
    case.release()
    results = await asyncio.gather(first, *others)
    assert all(isinstance(r.result, Answered) for r in results)
    nothing_left_on_the_key(case)


@pytest.mark.parametrize("slots", [1, 2, 4])
async def test_never_more_calls_than_slots_however_slowly_the_store_answers(make, slots):
    case = make(slots=slots)
    case.fake.lag_s = 0.002
    case.h.model.latency_s = 0.05
    # six calls a slot: well inside the queue allowance
    results = await asyncio.gather(*(case.start(f"t_{n % 5}") for n in range(6 * slots)))
    assert all(isinstance(r.result, Answered) for r in results), [r.result for r in results]
    assert case.h.model.peak == slots
    nothing_left_on_the_key(case)


async def test_a_refusal_on_the_key_meanwhile_does_not_let_a_second_start_slip_in(make):
    """A refused check tidies the key's state away when it is empty. While a start waits it
    isn't, or the next check would begin a new one and take the slot too."""
    case = make(slots=1, quotas=quota_config(checks_per_minute=1))
    case.h.model.latency_s = 0.05
    await case.start("t_full")  # t_full's one check a minute is spent
    case.hold_reservations()
    first = case.start("t_a")
    await case.pending()
    refused = await case.start("t_full")
    assert isinstance(refused.result, Failed)
    third = case.start("t_c")
    await settled()
    assert case.fake.waiting == 1
    case.release()
    assert all(isinstance(r.result, Answered) for r in await asyncio.gather(first, third))
    assert case.h.model.peak == 1
    nothing_left_on_the_key(case)


# ------------------------------------------------------------------------ the caller goes away


@pytest.mark.parametrize("step", ["charge", "reservation"])
async def test_a_check_cancelled_while_the_store_takes_gets_everything_back(make, step):
    case = make(slots=1)
    (case.hold_charges if step == "charge" else case.hold_reservations)()
    task = case.start()
    await case.pending()
    assert case.taken()  # the store has made the step
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    case.release()
    await case.written()
    assert case.taken() == {}, "tokens or money stayed taken"
    assert case.h.model.started == 0
    nothing_left_on_the_key(case)
    assert isinstance((await case.start()).result, Answered)


async def test_a_cancelled_start_lets_the_one_behind_it_go(make):
    case = make(slots=1)
    case.hold_reservations()
    first = case.start("t_a")
    await case.pending()
    second = case.start("t_b")
    await settled()
    case.fake.held = None
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert isinstance((await asyncio.wait_for(second, 2)).result, Answered)
    nothing_left_on_the_key(case)


# ------------------------------------------------------------------------ the world moves on


async def test_a_breaker_that_opens_meanwhile_stops_the_call_and_gives_the_tokens_back(make):
    case = make()
    case.hold_reservations()
    task = case.start()
    await case.pending()
    case.gateway.force_degraded(True)
    case.release()
    answer = await task
    assert isinstance(answer.result, Failed)
    assert answer.result.reason == REASON_PROVIDER_DEGRADED
    await case.written()
    assert case.h.model.started == 0 and case.taken() == {}
    nothing_left_on_the_key(case)


async def test_a_budget_that_runs_out_meanwhile_sends_nothing(make):
    case = make()
    case.hold_reservations()
    task = case.start()
    await case.pending()
    case.vt.advance(30.0)
    case.release()
    answer = await task
    assert isinstance(answer.result, Failed) and answer.result.reason == REASON_ADMISSION_WAIT
    await case.written()
    assert case.h.model.started == 0
    # the bucket has refilled meanwhile; no money or request stays counted
    assert "spend" not in case.taken() and "requests" not in case.taken()
    nothing_left_on_the_key(case)


async def test_a_waiter_pushed_out_while_it_starts_is_refused_and_gives_back(make):
    case = make(slots=1, queue=1)
    case.h.model.latency_s = 0.1
    holder = case.start("t_holder")
    await settled()
    from guardrail_engine.gateway.tenant_quota import usage_class

    with usage_class("calibration"):
        waiter = case.start("t_tests")
    await case.until(lambda: case.gateway.queued() == 1)
    case.hold_reservations()
    await holder  # the slot is free: the waiter starts, and the store doesn't answer yet
    await case.pending()
    case.fake.held = None
    newcomer = case.start("t_production")
    await case.until(lambda: any(w.tenant_id == "t_production" for w in case.waiters()))
    case.fake.release.set()
    pushed, served = await asyncio.gather(waiter, newcomer)
    assert isinstance(pushed.result, Failed)
    assert pushed.result.reason == REASON_ADMISSION_QUEUE_FULL
    assert isinstance(served.result, Answered)
    assert case.h.model.started == 2
    nothing_left_on_the_key(case)


async def test_tokens_that_come_back_while_a_short_answer_is_on_its_way_are_not_missed(make):
    """The waiter isn't asleep yet, so the return can't wake it. Sleeping until the bucket
    would have refilled, or refusing on that wait, would pass over tokens already back."""
    # a bucket of about 200 tokens at 40 a second; a call reserves 137 and uses 55
    case = make(rate=TokenRateConfig(tokens_per_minute=3_823))
    answer_first = asyncio.Event()
    decide = case.h.model.decide
    calls: list[int] = []

    async def first_waits_to_be_told(input, questions):
        calls.append(1)
        if len(calls) == 1:
            await answer_first.wait()
        return await decide(input, questions)

    case.h.model.decide = first_waits_to_be_told
    first = case.start("t_a")
    await case.until(lambda: len(calls) == 1)
    asked: list[bool] = []
    real_take = case.fake._rate.take
    short: list[bool] = []

    def noting(take, *, now):
        taken = real_take(take, now=now)
        if any(d.key == PROJECT for d in take.draws):
            short.append(taken.short is not None)
        return taken

    case.fake._rate.take = noting

    def the_second_time_the_waiter_asks(name, take) -> bool:
        if name != "take_step" or not any(d.key == PROJECT for d in take.draws):
            return False
        asked.append(True)
        return len(asked) == 2  # on arrival, and again from the queue

    case.fake.held = the_second_time_the_waiter_asks
    second = case.start("t_b")
    await case.pending()
    assert short == [True, True], "both answers to the second check say: not enough yet"
    asked_at = case.vt.now()
    case.fake.held = None
    answer_first.set()  # the first call ends, and 82 tokens come back
    assert isinstance((await first).result, Answered)
    case.fake.release.set()
    answer = await second
    assert isinstance(answer.result, Answered), answer.result
    # at once: not when a timer set from the old answer fires
    assert case.vt.now() - asked_at < 0.01, f"it waited {case.vt.now() - asked_at:.3f} s"


# ------------------------------------------------------------------------ the writes


async def test_a_checks_writes_are_made_before_it_returns(make):
    case = make()
    case.fake.lag_s, case.fake.late_writes = 0.01, True
    answer = await case.start()
    assert isinstance(answer.result, Answered)
    counted = case.taken()
    assert counted["requests"] == 2  # the project's day and the tenant's
    assert counted["c"] == 1  # one check of the tenant's


async def test_a_groups_chunks_are_charged_once_and_all_or_none(make):
    case = make(quotas=quota_config(checks_per_minute=4, chunks=4))
    case.fake.lag_s = 0.002
    inputs = ["chunk one", "chunk two", "chunk three"]

    async def chunks():
        group = case.gateway.check_group(inputs, QUESTIONS)
        return await asyncio.gather(
            *(
                case.gateway.decide_timed(
                    tenant_id="t_a",
                    guard_point="tool_result",
                    input=text,
                    questions=QUESTIONS,
                    group=group,
                    group_index=index,
                )
                for index, text in enumerate(inputs)
            )
        )

    assert all(isinstance(r.result, Answered) for r in await chunks())
    after_one = case.taken()["c"]
    assert after_one == 3
    refused = await chunks()  # one check left of four: three can't be taken
    assert all(isinstance(r.result, Failed) for r in refused)
    assert case.taken()["c"] <= after_one and case.h.model.started == 3


# ------------------------------------------------------------------------ the loop is free


class Beat:
    def __init__(self) -> None:
        self.worst = 0.0

    async def run(self) -> None:
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.001)
            now = time.perf_counter()
            self.worst, last = max(self.worst, now - last), now


@pytest.mark.parametrize("fault", ["slow", "hung"])
async def test_a_slow_or_hung_store_does_not_hold_the_loop(fault):
    """In real time: while the check path waits for the store, other tasks run."""
    fake = FakeSharedStore(time.monotonic)
    gateway = DecisionGateway(
        FakeDecisionModel(),
        config=GatewayConfig(**ONE, token_rate=TokenRateConfig(), quotas=quota_config()),
    )
    state = shared_state(fake.backend(), StoreLink(), copies=1, timeout_s=0.25)
    gateway.use_shared_state(state.rate)
    if fault == "slow":
        fake.lag_s = 0.03
    else:
        fake.hang = True
    beat = Beat()
    beating = asyncio.create_task(beat.run())
    try:
        await asyncio.sleep(0.02)
        started = time.perf_counter()
        results = await asyncio.gather(
            *(
                gateway.decide(
                    tenant_id=f"t_{n}", guard_point="output", input="hi", questions=QUESTIONS
                )
                for n in range(4)
            )
        )
        took = time.perf_counter() - started
    finally:
        beating.cancel()
        await gateway.aclose()
    assert all(isinstance(r, Answered) for r in results), results
    assert beat.worst < 0.06, f"the loop stood still for {beat.worst:.3f} s"
    if fault == "hung":
        assert state.link.down and 0.2 <= took < 1.5  # the timeout once, not once a step
