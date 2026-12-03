"""M7-10 step 5: the link to the shared store. A dead or slow store is left alone, and tried
again away from the event loop."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import threading

import pytest
from shared_store_fake import Clock

from guardrail_engine.shared.link import MAX_SLOW_RETRY_S, SharedStoreUnavailable, StoreLink


def boom():
    raise ConnectionError("redis://:hunter2@store.internal:6379 refused")


class Op:
    """A store call that takes ``takes`` seconds of the link's clock and counts itself."""

    def __init__(self, clock: Clock, takes: float = 0.0, fails: bool = False) -> None:
        self.clock, self.takes, self.fails, self.runs = clock, takes, fails, 0

    def __call__(self) -> str:
        self.runs += 1
        self.clock.now += self.takes
        if self.fails:
            boom()
        return "answer"


def link(clock: Clock, **kwargs) -> tuple[StoreLink, list]:
    changes: list[tuple[bool, str]] = []
    made = StoreLink(
        retry_after_s=2.0,
        slow_after_s=0.010,
        clock=clock,
        on_change=lambda down, detail: changes.append((down, detail)),
        **kwargs,
    )
    return made, changes


def unavailable(store_link: StoreLink, op) -> None:
    with pytest.raises(SharedStoreUnavailable):
        store_link.call(op)


# ------------------------------------------------------------------------ down


def test_a_failed_call_takes_the_store_out_and_nothing_touches_it():
    clock = Clock()
    made, changes = link(clock)
    op = Op(clock, fails=True)
    unavailable(made, op)
    for _ in range(50):
        unavailable(made, op)
    assert (op.runs, made.down, changes) == (1, True, [(True, "ConnectionError")])


def test_the_error_carries_nothing_of_the_stores_own(caplog):
    made, _ = link(Clock())
    with caplog.at_level(logging.DEBUG), pytest.raises(SharedStoreUnavailable) as raised:
        made.call(boom)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert "hunter2" not in str(raised.value) and "hunter2" not in caplog.text


def test_without_a_probe_one_call_per_interval_tries_it_again():
    clock = Clock()
    made, changes = link(clock)
    op = Op(clock, fails=True)
    unavailable(made, op)
    clock.now += 2.0
    unavailable(made, op)
    unavailable(made, op)
    assert op.runs == 2
    clock.now += 2.0
    op.fails = False
    assert made.call(op) == "answer"
    assert not made.down and changes[-1] == (False, "")


def test_with_a_probe_no_call_touches_the_store_until_the_probe_has_passed():
    clock = Clock()
    release = threading.Event()
    probed: list[str] = []

    def probe():
        probed.append(threading.current_thread().name)
        assert release.wait(5)

    made, changes = link(clock, probe=probe)
    op = Op(clock, fails=True)
    unavailable(made, op)
    unavailable(made, op)
    assert probed == []  # not before the interval
    clock.now += 2.0
    op.fails = False
    unavailable(made, op)  # starts the probe, and doesn't wait for it
    thread = made.probing
    assert thread is not None and thread is not threading.current_thread()
    unavailable(made, op)  # still probing: one probe, no calls
    release.set()
    thread.join(5)
    assert probed == ["shared-store-probe"] and op.runs == 1
    assert made.call(op) == "answer"
    assert (op.runs, made.down, changes[-1]) == (2, False, (False, ""))


def take_in(made: StoreLink) -> None:
    """Wait for the probe running, if one is, and let a call take its result in."""
    thread = made.probing
    if thread is not None:
        thread.join(5)
    with contextlib.suppress(SharedStoreUnavailable):
        made.call(lambda: None)


def test_a_probe_that_fails_is_tried_again_after_the_same_wait():
    clock = Clock()
    probes: list[str] = []

    def probe():
        probes.append(threading.current_thread().name)
        boom()

    made, changes = link(clock, probe=probe)
    unavailable(made, Op(clock, fails=True))
    op = Op(clock)
    for expected in (1, 2, 3, 4):
        clock.now += 2.0
        unavailable(made, op)
        take_in(made)
        assert len(probes) == expected
    # a store that doesn't answer is only ever tried away from the calling thread
    assert set(probes) == {"shared-store-probe"}
    assert (op.runs, made.down, len(changes)) == (0, True, 1)


def test_a_store_that_only_looks_slow_from_the_probes_thread_comes_back():
    """On a busy copy the probe's thread waits for the interpreter's lock; the same write on
    the calling thread shows the store's own time."""
    clock = Clock()
    ran: list[str] = []

    def probe():
        on_its_thread = threading.current_thread().name == "shared-store-probe"
        ran.append("thread" if on_its_thread else "caller")
        clock.now += 0.04 if on_its_thread else 0.001

    made, changes = link(clock, probe=probe)
    unavailable(made, Op(clock, fails=True))
    clock.now += 2.0
    unavailable(made, Op(clock))
    thread = made.probing
    if thread is not None:
        thread.join(5)
    assert made.call(Op(clock)) == "answer"
    assert ran == ["thread", "caller"] and not made.down and changes[-1] == (False, "")


def test_a_store_that_is_slow_is_tried_less_and_less_often_but_at_least_each_minute():
    clock = Clock()
    judged: list[float] = []

    def probe():
        if threading.current_thread().name != "shared-store-probe":
            judged.append(clock.now)
        clock.now += 0.05

    made, changes = link(clock, probe=probe)
    unavailable(made, Op(clock, fails=True))
    for _ in range(1_200):  # ten minutes, a call each half second
        clock.now += 0.5
        take_in(made)
    # one call starts the probe and the next takes it in: each gap is its wait and about 1 s
    gaps = [round(b - a) for a, b in itertools.pairwise(judged)]
    assert [gap - 1 for gap in gaps[:5]] == [2, 4, 8, 16, 32], gaps
    assert len(gaps) > 8 and set(gaps[5:]) <= {61, 62}, gaps
    assert made.down and len(changes) == 1  # one page, however long it stays out


def test_a_store_that_goes_slow_again_soon_after_it_is_back_does_not_come_and_go():
    clock = Clock()
    made, _ = link(clock, probe=lambda: None)
    waits = []
    for _ in range(7):
        for _ in range(3):
            if not made.down:
                made.call(Op(clock, takes=0.03))
        assert made.down
        lost = clock.now
        while made.down:
            clock.now += 0.5
            take_in(made)
        waits.append(round(clock.now - lost))
    assert waits[:3] == [2, 4, 8] and max(waits) <= 61 and waits == sorted(waits), waits
    # once it has stayed in a minute, the next time starts over
    clock.now += 61
    for _ in range(20):
        made.call(Op(clock))
    for _ in range(3):
        made.call(Op(clock, takes=0.03))
    assert made.down
    lost = clock.now
    while made.down:
        clock.now += 0.5
        take_in(made)
    assert round(clock.now - lost) <= 3


# ------------------------------------------------------------------------ slow


@pytest.mark.parametrize("cause", ["an error", "slowness"])
def test_after_a_long_healthy_spell_the_waits_start_over_whatever_takes_it_out(cause):
    clock = Clock()
    store = Op(clock, takes=0.050)
    made, _ = link(clock, probe=store)

    def tried_after(seconds: float) -> int:
        """``seconds`` later, a call that may start a probe and one that takes it in."""
        before = store.runs
        clock.now += seconds
        with contextlib.suppress(SharedStoreUnavailable):
            made.call(lambda: None)
        take_in(made)
        return store.runs - before

    unavailable(made, Op(clock, fails=True))
    for _ in range(8):  # found slow again and again, until the wait is the longest
        assert tried_after(MAX_SLOW_RETRY_S)
    assert made.down and not tried_after(MAX_SLOW_RETRY_S / 2)
    store.takes = 0.0
    assert tried_after(MAX_SLOW_RETRY_S) and not made.down
    clock.now += 3_600  # healthy for an hour
    for _ in range(20):
        made.call(Op(clock))
    if cause == "an error":
        unavailable(made, Op(clock, fails=True))
    else:
        for _ in range(3):
            made.call(Op(clock, takes=0.050))
    assert made.down
    store.takes = 0.050  # the first try back looks slow, on the thread and then here
    assert tried_after(2) and made.down
    store.takes = 0.0
    # a loss for slowness has had its first wait already, so its next is twice that
    assert tried_after(2 if cause == "an error" else 4), "seconds, not a minute"
    assert not made.down


def test_three_slow_calls_among_quick_ones_take_the_store_out():
    clock = Clock()
    made, changes = link(clock)
    slow, quick = Op(clock, takes=0.03), Op(clock)
    for _ in range(2):
        assert made.call(slow) == "answer"
        for _ in range(4):
            made.call(quick)
    assert not made.down
    assert made.call(slow) == "answer"  # the third in twenty: its answer is still good
    assert made.down and changes == [(True, "slow")]
    unavailable(made, quick)


def test_slow_calls_further_apart_than_the_window_do_not():
    clock = Clock()
    made, _ = link(clock)
    for _ in range(10):
        made.call(Op(clock, takes=0.03))
        for _ in range(10):
            made.call(Op(clock))
    assert not made.down


def test_just_after_a_recovery_one_slow_call_is_enough():
    clock = Clock()
    made, _ = link(clock, probe=lambda: None)
    unavailable(made, Op(clock, fails=True))
    clock.now += 2.0
    unavailable(made, Op(clock))
    thread = made.probing
    if thread is not None:
        thread.join(5)
    made.call(Op(clock))
    assert not made.down
    made.call(Op(clock, takes=0.03))
    assert made.down


# ------------------------------------------------------------------------ asynchronous calls


async def test_an_asynchronous_call_that_does_not_answer_is_cut_and_takes_it_out():
    made = StoreLink(retry_after_s=60)

    async def hangs():
        await asyncio.Event().wait()

    started = asyncio.get_running_loop().time()
    with pytest.raises(SharedStoreUnavailable):
        await made.call_async(hangs, 0.05)
    assert 0.04 <= asyncio.get_running_loop().time() - started < 1.0
    assert made.down
    ran: list[int] = []

    async def op():
        ran.append(1)

    with pytest.raises(SharedStoreUnavailable):
        await made.call_async(op, 0.05)
    assert ran == []


async def test_a_cancelled_caller_does_not_take_the_store_out():
    made = StoreLink()

    async def hangs():
        await asyncio.Event().wait()

    task = asyncio.create_task(made.call_async(hangs, 60))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not made.down


@pytest.mark.parametrize("probed", [True, False])
async def test_a_call_made_before_it_went_down_does_not_bring_it_back(probed):
    """Calls in flight when the store is taken out are answered afterwards. Taking each as a
    recovery would put the store back at once, and page again at the next failure."""
    clock = Clock()
    made, changes = link(clock, probe=(lambda: None) if probed else None)
    answer = asyncio.Event()

    async def slow_but_answered():
        await answer.wait()
        return "late"

    late = asyncio.create_task(made.call_async(slow_but_answered, 5))
    await asyncio.sleep(0)
    for _ in range(3):
        made.call(Op(clock, takes=0.03))
    assert made.down
    answer.set()
    assert await late == "late"  # its answer is used
    assert made.down and changes == [(True, "slow")]
    unavailable(made, Op(clock))


def test_a_reporter_that_fails_changes_nothing():
    def reporter(down, detail):
        raise RuntimeError("no")

    made = StoreLink(on_change=reporter)
    unavailable(made, boom)
    assert made.down


@pytest.mark.parametrize(
    "bad", [{"retry_after_s": 0}, {"slow_after_s": 0}, {"slow_limit": 0}, {"slow_window": 2}]
)
def test_its_settings_are_checked(bad):
    with pytest.raises(ValueError):
        StoreLink(**bad)
