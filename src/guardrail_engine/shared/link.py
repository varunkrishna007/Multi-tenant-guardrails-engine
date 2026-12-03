"""Whether the shared store can be used right now (M7-10 step 5).

Every call to the store goes through one :class:`StoreLink`. A call that fails marks the store
**down**, and while it is down no call touches it: the caller gets
:class:`SharedStoreUnavailable` at once and applies its own rule for a store that is down.

**Trying it again.** ``retry_after_s`` after it went down, the link runs its ``probe`` **on a
thread of its own**, so that a store that is still dead, a connection that has to be made again
or a name that has to be looked up never stalls the event loop. A probe that fails is tried again
``retry_after_s`` later. **The next call after a probe that succeeded** takes the result in, so
with no calls the store stays out.

**How quick it is can't be judged on that thread.** On a busy copy the thread waits for the
interpreter's lock, and a healthy store looks slow for as long as the copy is busy. So if the
store answered but the thread's time was over ``slow_after_s``, that next call runs the probe
once more **on the event loop**, where the wait is the store's, and the store is back if it is
quick there. (That one call can pause the loop, like any synchronous call.)

**A store that answers slowly is tried less and less often:** each time it is found slow, there or
by being taken out again soon after coming back, the wait doubles, from ``retry_after_s`` to at
most :data:`MAX_SLOW_RETRY_S`. Once it has stayed in that long, the waits start over, whatever
takes it out next. So a store that is always too far away pauses a copy about once a minute, and
one near the limit doesn't come and go, paging, every few seconds.

(Without a ``probe``, one call is let through instead.) **Nothing else brings it back:** a call
made before the store went down may well be answered after, and that says nothing new.

**Slow is down too.** The token-rate store is called synchronously, on the event loop, so while
one call waits, **every request in the copy waits with it**. Once ``slow_limit`` of the last
``slow_window`` synchronous calls each took longer than ``slow_after_s``, the store is treated as
down. Counting over a window, not in a row, means that quick answers in between don't hide the
slow ones. Just after a recovery one slow call is enough. (The asynchronous calls don't block the
loop, and their elapsed time includes whatever else the loop was doing, so only their timeout
counts.)

**A failed call is never repeated.** The store's counters aren't idempotent, and a call that
timed out may have run.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_RETRY_AFTER_S = 2.0
DEFAULT_SLOW_AFTER_S = 0.010
DEFAULT_SLOW_LIMIT = 3
DEFAULT_SLOW_WINDOW = 20
MAX_SLOW_RETRY_S = 60.0
"""The longest a store that answers slowly is left before it is tried again."""

CAUSE_ERROR = "error"
CAUSE_SLOW = "slow"


class SharedStoreUnavailable(RuntimeError):
    """The shared store can't be used for this call. Carries no detail of the store's own
    error, which may name its address."""


class StoreLink:
    """One copy's view of whether the shared store is usable. Used from one event loop.

    ``on_change(down, detail)`` is called once when the store goes down (``detail`` is
    :data:`CAUSE_SLOW` or the error's type name) and once when it answers again."""

    def __init__(
        self,
        *,
        retry_after_s: float = DEFAULT_RETRY_AFTER_S,
        slow_after_s: float = DEFAULT_SLOW_AFTER_S,
        slow_limit: int = DEFAULT_SLOW_LIMIT,
        slow_window: int = DEFAULT_SLOW_WINDOW,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[[bool, str], None] | None = None,
        probe: Callable[[], object] | None = None,
    ) -> None:
        if retry_after_s <= 0 or slow_after_s <= 0 or not 1 <= slow_limit <= slow_window:
            raise ValueError("retry_after_s and slow_after_s > 0, 1 <= slow_limit <= slow_window")
        self._retry_after_s = retry_after_s
        self._slow_after_s = slow_after_s
        self._slow_limit = slow_limit
        self._clock = clock
        self.on_change = on_change
        self._down = False
        self._retry_at = 0.0
        self._slow: deque[bool] = deque(maxlen=slow_window)
        """Whether each of the last synchronous calls was slow."""
        self.probe = probe
        """A cheap call that writes to the store, so that one that only reads doesn't pass."""
        self._probing: threading.Thread | None = None
        self._probe_took: float | None = None
        """How long the thread's probe took, or None if it failed."""
        self._slow_wait = retry_after_s
        """How long to leave the store the next time it is found slow."""
        self._returned_at: float | None = None

    @property
    def down(self) -> bool:
        return self._down

    def call(self, op: Callable[[], T]) -> T:
        """Run a synchronous store call."""
        trial = self._admit()
        started = self._clock()
        try:
            result = op()
        except Exception as exc:
            self._lose(type(exc).__name__)
            raise SharedStoreUnavailable("the shared store call failed") from None
        slow = self._clock() - started > self._slow_after_s
        self._slow.append(slow)
        if slow and (trial or sum(self._slow) >= self._slow_limit):
            self._lose(CAUSE_SLOW)  # this answer is still good; the next calls skip the store
        elif trial:
            self._recover()
        return result

    async def call_async(self, op: Callable[[], Awaitable[T]], timeout_s: float) -> T:
        """Run an asynchronous store call, for at most ``timeout_s``."""
        trial = self._admit()
        try:
            async with asyncio.timeout(timeout_s):
                result = await op()
        except Exception as exc:
            self._lose(type(exc).__name__)
            raise SharedStoreUnavailable("the shared store call failed") from None
        if trial:
            self._recover()
        return result

    @property
    def probing(self) -> threading.Thread | None:
        """The probe running now, if one is (a test joins it)."""
        thread = self._probing
        return thread if thread is not None and thread.is_alive() else None

    def _admit(self) -> bool:
        """Let a call through, or refuse it. True if it is the one call that tries a store
        that is down (without a probe)."""
        if not self._down:
            return False
        if self.probe is not None:
            self._admit_by_probe()
            return False
        now = self._clock()
        if now < self._retry_at:
            raise SharedStoreUnavailable("the shared store is down")
        self._retry_at = now + self._retry_after_s  # this call is the one that tries it
        return True

    def _admit_by_probe(self) -> None:
        """Back up if the last probe shows a quick store; otherwise refuse, starting a probe
        if one is due."""
        if self.probing is None:
            if self._probing is not None:
                self._probing = None
                if self._probe_took is None:
                    self._retry_at = self._clock() + self._retry_after_s
                elif self._probe_took <= self._slow_after_s or self._quick_here():
                    self._recover()
                    # Half way back: one more slow call and it is down again.
                    self._slow.extend([True] * (self._slow_limit - 1))
                    return
            elif self._clock() >= self._retry_at:
                self._probe_took = None
                self._probing = threading.Thread(
                    target=self._run_probe, name="shared-store-probe", daemon=True
                )
                self._probing.start()
        raise SharedStoreUnavailable("the shared store is down")

    def _run_probe(self) -> None:
        probe = self.probe
        assert probe is not None
        started = self._clock()
        try:
            probe()
        except Exception:
            return
        self._probe_took = self._clock() - started

    def _quick_here(self) -> bool:
        """The probe again, on the calling thread, for a store that has just answered one. If
        it isn't quick, sets when to try next."""
        probe = self.probe
        assert probe is not None
        started = self._clock()
        try:
            probe()
        except Exception:
            self._retry_at = self._clock() + self._retry_after_s
            return False
        if self._clock() - started <= self._slow_after_s:
            return True
        self._retry_at = self._clock() + self._wait_for_a_slow_store()
        return False

    def _wait_for_a_slow_store(self) -> float:
        wait = self._slow_wait
        self._slow_wait = min(wait * 2, max(MAX_SLOW_RETRY_S, self._retry_after_s))
        return wait

    def _lose(self, detail: str) -> None:
        now = self._clock()
        wait = self._retry_after_s
        stayed = self._returned_at is None or now - self._returned_at >= MAX_SLOW_RETRY_S
        if not self._down and stayed:
            self._slow_wait = self._retry_after_s  # it stayed in long enough: start over
        if detail == CAUSE_SLOW:
            wait = self._wait_for_a_slow_store()
        self._retry_at = now + wait
        self._slow.clear()
        if self._down:
            return
        self._down = True
        logger.warning("the shared store is unavailable (%s)", detail)
        self._notify(True, detail)

    def _recover(self) -> None:
        if not self._down:
            return
        self._down = False
        self._returned_at = self._clock()
        logger.warning("the shared store answers again")
        self._notify(False, "")

    def _notify(self, down: bool, detail: str) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change(down, detail)
        except Exception:
            logger.exception("the shared store's change could not be reported")


__all__ = ["CAUSE_ERROR", "CAUSE_SLOW", "SharedStoreUnavailable", "StoreLink"]
