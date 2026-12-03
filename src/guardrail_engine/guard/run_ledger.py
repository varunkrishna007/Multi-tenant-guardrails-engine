"""The run ledger (M6-04, docs/m6-04-run-store.md): what the Guard Service asks about a run, over
whichever store keeps it.

The judging is :mod:`guardrail_engine.deterministic.run_state`'s, here in the process, so there
is one judgement of the limits. A store only keeps each run's state as text, and **replaces it
only if it hasn't changed since it was read** (:class:`RunStateStore`). Reserving is: read, judge
with this call added, write if unchanged, and otherwise read again. Within one process the calls
of a run take turns, so only other copies can come in between. **The tries are bounded, and when
they run out the call takes ``run__state``**: it is never judged on a state known to be old.

**What fails closed** (``run__state``, which blocks unless the tenant chose ``escalate``): no run
in the context; a run that started before the store's record is complete, or within 30 s of it,
so its earlier calls may be lost; one past its lifetime, or starting in the future; a start or
an agent that differs from the stored run's; a tenant with as many runs as the store holds (a
live run is never dropped to make room); and a store that can't be reached or read. A run that
holds as many calls as one may always blocks.

**The end user's windows (M6-04 step 5)** are kept beside the runs, in the same store, under a key
no run can have (``u:`` and the pseudonym of the person a verified context names). A call under a
limit for each end user is **reserved there first, then in its run**, and the end user's
reservation is freed if the run's can't be made. What fails closed for a run fails closed for the
person too, and the windows are **held for one window** (``run__state`` with ``run__user_window``)
after the store's record began or the end-user key last changed.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Final, Protocol

from guardrail_engine.deterministic.money import (
    LimitHit,
    Limits,
    MoneyEffect,
    is_iban_shaped,
    limit_hit,
    merged,
    payee_hash,
)
from guardrail_engine.deterministic.rules import RUN_STATE_RULE, DeterministicAction
from guardrail_engine.deterministic.run_state import (
    RunClaim,
    RunState,
    judge_history,
    name_payees,
    reserved,
    resolved,
    settled,
)
from guardrail_engine.deterministic.user_state import (
    UserState,
    expires_after,
    judge_user,
    longest_window,
    no_end_user,
    over_bound,
    reserved_user,
    resolved_user,
    settled_user,
    too_many_currencies,
    window_held,
)

logger = logging.getLogger("guardrail_engine.runs")

CLOCK_SKEW_S: Final = 30.0
"""As the signed context's."""
DEFAULT_LIFETIME_S: Final = 86_400
DEFAULT_MAX_RUNS_PER_TENANT: Final = 10_000
DEFAULT_MAX_CALLS_PER_RUN: Final = 1_000
DEFAULT_ATTEMPTS: Final = 20
"""How often a write that found the state changed is tried again, from reading it."""
DEFAULT_STORE_TIMEOUT_S: Final = 2.0
MAX_UNWRITTEN_MARKS: Final = 10_000
DEFAULT_MARK_RETRY_S: Final = 5.0
"""The least time between two rounds of writing the held steps still owed."""
MIN_PAYEE_KEY_BYTES: Final = 32
DEFAULT_MAX_USERS_PER_TENANT: Final = 100_000
"""Live end-user states of a tenant: **a live state is never dropped to make room.**"""
USER_PREFIX: Final = "u:"
"""What a pseudonym is put after to make the key of an end user's state. No run id starts so."""


class RunStateUnavailable(Exception):
    """The run state can't be reached, or can't be trusted. The message is fixed words."""


class RunStoreFullError(Exception):
    """The tenant has as many runs as the store holds for one."""


class UserStoreFullError(RunStoreFullError):
    """The tenant has as many end-user states as it may."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    """One run as the store has it, at one moment."""

    now: float
    """The store's clock."""
    since: float
    """The store's record is complete from this time on: when it began, or since it last may
    have lost anything."""
    epoch: str
    """Changes whenever anything may have been lost. A write names the one it read under."""
    state: str | None
    version: int
    """0 for a run the store doesn't have."""


class RunStateStore(Protocol):
    """Where runs are kept. **Any failure raises**; none is answered with "no such run"."""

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
    ) -> bool:
        """Keep ``state`` for the run until ``expires_at`` (the store's clock), **if neither the
        run nor the epoch has changed since** ``seen``; each of ``items`` then finds the run
        (:meth:`run_of_item`). False, and nothing written, if either has. A new run when the
        tenant has ``max_runs`` live ones raises :class:`RunStoreFullError`."""
        ...

    async def run_of_item(self, tenant_id: str, item_id: str) -> str | None:
        """The run that reserved a call under this escalation item id, or None."""
        ...


class RunLease(Protocol):
    """An exclusive hold on being the one process whose memory keeps the runs, taken in a
    database every process shares."""

    async def hold(self) -> int:
        """Confirm the lease is held now, taking it if it is free. Returns a number that
        **changes each time it is taken anew**. Raises :class:`RunStateUnavailable` if another
        process has it or the database can't say."""
        ...

    async def close(self) -> None: ...


class NoSharedDatabase:
    """Passed as the run lease to say **there is no shared database to hold one in**: the
    deployment's declaration is then all there is, and nothing checks it. For a caller that
    gives the engine a policy store of its own, which the engine can't look into."""

    async def hold(self) -> int:
        return 1

    async def close(self) -> None:
        return None


SWEEP_EVERY_S: Final = 60.0
"""How often the in-memory store looks through **every tenant's** entries for the ones past
their time."""


class InMemoryRunStateStore:
    """Runs in **one process's memory**: right only where one engine process serves checks,
    which the deployment declares. With ``lease``, it also holds one: without it nothing is
    kept or answered, and once it has been lost and taken again **everything is dropped and the
    record starts over**, since another process may have counted calls in between.

    An entry past its time is never answered. It is **removed** by a sweep of every tenant's
    entries, at most once a minute, run by the next read or write of **any** tenant: a tenant
    that has stopped (offboarded, say) has its entries removed by another's traffic. A process
    nobody uses at all runs no sweep, and its memory goes at its end."""

    def __init__(
        self, *, clock: Callable[[], float] = time.time, lease: RunLease | None = None
    ) -> None:
        self._clock = clock
        self._lease = lease
        self._generation: int | None = None
        self._runs: dict[tuple[str, str], tuple[str, int, float]] = {}
        """``(tenant, run) -> (state, version, expires_at)``."""
        self._items: dict[tuple[str, str], tuple[str, float]] = {}
        self._swept_at = 0.0
        self._begin()

    def _begin(self) -> None:
        self._runs.clear()
        self._items.clear()
        self._epoch = uuid.uuid4().hex
        self._since = self._swept_at = self._clock()

    async def start(self) -> bool:
        """Take the lease, if there is one. False if it isn't held yet: it is asked for again
        whenever the store is used."""
        try:
            await self._holding()
        except RunStateUnavailable as exc:
            logger.error("the run store can't be used yet: %s", exc)
            return False
        return True

    async def _holding(self) -> None:
        if self._lease is None:
            return
        generation = await self._lease.hold()
        if generation != self._generation:
            self._generation = generation
            self._begin()

    async def snapshot(self, tenant_id: str, run_id: str) -> Snapshot:
        if self._lease is not None and self._generation is None:
            await self._holding()
        now = self._clock()
        self._sweep(now)
        found = self._runs.get((tenant_id, run_id))
        if found is not None and now >= found[2]:
            del self._runs[(tenant_id, run_id)]  # past its lifetime: refused by its age now
            found = None
        state, version = (None, 0) if found is None else found[:2]
        return Snapshot(now, self._since, self._epoch, state, version)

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
        await self._holding()  # asked at the write: what is written was held when written
        # No await from here: the check and the write are one step.
        if seen.epoch != self._epoch:
            return False
        key = (tenant_id, run_id)
        held = self._runs.get(key)
        if (0 if held is None else held[1]) != seen.version:
            return False
        now = self._clock()
        self._sweep(now)
        if held is None:
            self._expire(tenant_id, now)
            users = run_id.startswith(USER_PREFIX)
            if (
                sum(t == tenant_id and k.startswith(USER_PREFIX) == users for t, k in self._runs)
                >= max_runs
            ):
                raise RunStoreFullError()
        self._runs[key] = (state, seen.version + 1, expires_at)
        for item in items:
            self._items[(tenant_id, item)] = (run_id, expires_at)
        return True

    def _expire(self, tenant_id: str | None, now: float) -> None:
        """Remove the entries past their time: one tenant's, or (None) every tenant's."""
        for table, at in ((self._runs, 2), (self._items, 1)):
            past = [k for k, v in table.items() if now >= v[at] and tenant_id in (None, k[0])]
            for key in past:
                del table[key]

    def _sweep(self, now: float) -> None:
        """Every tenant's expired entries, at most once in :data:`SWEEP_EVERY_S`. A clock that
        went back counts as due."""
        if self._swept_at <= now < self._swept_at + SWEEP_EVERY_S:
            return
        self._swept_at = now
        self._expire(None, now)

    async def run_of_item(self, tenant_id: str, item_id: str) -> str | None:
        await self._holding()
        self._sweep(self._clock())
        found = self._items.get((tenant_id, item_id))
        if found is None or self._clock() >= found[1]:  # a link past its time is not there
            return None
        return found[0]


@dataclass(frozen=True, slots=True)
class Ticket:
    """A reserved call, to be settled by the check's final decision."""

    claim: RunClaim
    number: int
    user: int | None = None
    """The number of the call's reservation in its end user's state, if it has one."""


@dataclass(frozen=True, slots=True)
class Reservation:
    hits: tuple[LimitHit, ...]
    ticket: Ticket | None
    """None when nothing was reserved."""


def _state_hit(limits: Limits, action: DeterministicAction) -> LimitHit:
    return limit_hit(RUN_STATE_RULE, limits.run_enforcing, action)


def _missing_run_hits(limits: Limits) -> tuple[LimitHit, ...]:
    """What a call takes when its run can't be trusted: each set of limits that judges a run
    says for itself, and the most severe wins."""
    judging = [one for one in limits.sets if one.needs_run] or list(limits.sets)
    return tuple(merged([_state_hit(one, one.missing_run) for one in judging]))


@dataclass(frozen=True, slots=True)
class _Person:
    """What an end user's windows said of one call, and what it takes to reserve it there."""

    hits: list[LimitHit]
    seen: Snapshot | None
    state: UserState | None
    reserve: Callable[[str], tuple[UserState, int]] | None


class _Turn:
    """``async with``: the lock of one run, made on first use and dropped by the last user."""

    def __init__(
        self, turns: dict[tuple[str, str], tuple[asyncio.Lock, int]], key: tuple[str, str]
    ) -> None:
        self._turns = turns
        self._key = key

    async def __aenter__(self) -> None:
        lock, users = self._turns.get(self._key) or (asyncio.Lock(), 0)
        self._turns[self._key] = (lock, users + 1)
        try:
            await lock.acquire()
        except BaseException:
            self._leave()
            raise
        self._lock = lock

    async def __aexit__(self, *exc: object) -> None:
        self._lock.release()
        self._leave()

    def _leave(self) -> None:
        lock, users = self._turns[self._key]
        if users == 1:
            del self._turns[self._key]
        else:
            self._turns[self._key] = (lock, users - 1)


class RunLedger:
    def __init__(
        self,
        store: RunStateStore,
        *,
        payee_key: bytes,
        lifetime_s: int = DEFAULT_LIFETIME_S,
        max_runs_per_tenant: int = DEFAULT_MAX_RUNS_PER_TENANT,
        max_calls_per_run: int = DEFAULT_MAX_CALLS_PER_RUN,
        attempts: int = DEFAULT_ATTEMPTS,
        store_timeout_s: float = DEFAULT_STORE_TIMEOUT_S,
        mark_retry_s: float = DEFAULT_MARK_RETRY_S,
        max_users_per_tenant: int = DEFAULT_MAX_USERS_PER_TENANT,
    ) -> None:
        """``payee_key``: the deployment's secret for the payees' hashes. Copies that share a
        store must share it."""
        if len(payee_key) < MIN_PAYEE_KEY_BYTES:
            raise ValueError(f"the payee key is at least {MIN_PAYEE_KEY_BYTES} bytes")
        if (
            min(lifetime_s, max_runs_per_tenant, max_calls_per_run, attempts, max_users_per_tenant)
            < 1
        ):
            raise ValueError("the run limits are at least 1")
        self._store = store
        self._key = bytes(payee_key)
        self.lifetime_s = lifetime_s
        self._max_runs = max_runs_per_tenant
        self._max_calls = max_calls_per_run
        self._attempts = attempts
        self._timeout_s = store_timeout_s
        self._turns: dict[tuple[str, str], tuple[asyncio.Lock, int]] = {}
        self._unwritten: dict[tuple[str, str], RunClaim] = {}
        """Held steps this process hasn't been able to write down yet."""
        self._lost: dict[str, float] = {}
        """For each tenant with a mark there was no room to keep: the latest start among those
        runs."""
        self._owed = False
        """A mark's own write failed, and it waits for the store to answer again."""
        self._mark_retry_s = mark_retry_s
        self._retry_at = 0.0
        self._retrying: asyncio.Task[None] | None = None
        self._heard: Snapshot | None = None
        """The last answer of the store."""
        self._max_users = max_users_per_tenant
        self._since_seen = 0.0
        """The latest start of the store's record this copy has seen."""
        self._key_since_seen = 0
        """The latest change of the end-user key a verified context has told this copy of."""
        self._longest_hours = 0
        """The longest window of an end-user limit this copy has judged."""
        self.on_reset: Callable[[str, float, int], None] | None = None
        """Called with ``store`` or ``end_user_key``, when the record began, and the longest
        window this copy has judged (0: none yet), each time the record of the end users'
        windows is seen to begin later than this copy had seen. Never raises into a check."""

    def __repr__(self) -> str:
        return "RunLedger()"

    # ------------------------------------------------------------------ helpers

    def _payee_hash(self, tenant_id: str, payee: str) -> str:
        return payee_hash(self._key, tenant_id, payee)

    def _turn(self, tenant_id: str, run_id: str) -> _Turn:
        """One call of a run at a time, in this process."""
        return _Turn(self._turns, (tenant_id, run_id))

    async def _snapshot(self, tenant_id: str, run_id: str) -> Snapshot:
        async with asyncio.timeout(self._timeout_s):
            seen = await self._store.snapshot(tenant_id, run_id)
        self._heard = seen
        if seen.since > self._since_seen:
            self._since_seen = seen.since
            self._reset("store", seen.since)
        if self._owed and self._retrying is None and time.monotonic() >= self._retry_at:
            # the store answers: try the held steps it is owed, apart from this call
            self._retry_at = time.monotonic() + self._mark_retry_s
            self._retrying = asyncio.ensure_future(self._retry_marks(seen))
            self._retrying.add_done_callback(self._retried)
        return seen

    def _retried(self, task: asyncio.Task[None]) -> None:
        self._retrying = None

    async def _commit(
        self, claim: RunClaim, seen: Snapshot, state: RunState, items: Sequence[str] = ()
    ) -> bool:
        async with asyncio.timeout(self._timeout_s):
            return await self._store.commit(
                claim.tenant_id,
                claim.run_id,
                seen,
                state.to_json(),
                expires_at=claim.started_at + self.lifetime_s + CLOCK_SKEW_S,
                max_runs=self._max_runs,
                items=items,
            )

    @staticmethod
    async def _again(attempt: int) -> None:
        """Wait a little before reading again, longer each time and never the same."""
        longest_us = min(1_000 * 2 ** min(attempt, 16), 50_000)
        await asyncio.sleep(secrets.randbelow(longest_us + 1) / 1_000_000)

    def _past_trusting(self, started_at: float, seen: Snapshot) -> bool:
        """A run that started then is too old for this record, now and for good. So is every
        run that started earlier."""
        return started_at < seen.since + CLOCK_SKEW_S or seen.now - started_at >= self.lifetime_s

    def _state(self, claim: RunClaim, seen: Snapshot) -> RunState | None:
        """The run's state, made new if this is the first the store sees of it and it can't
        have a past the store has lost. None if the claim or the record can't be trusted."""
        if claim.started_at > seen.now + CLOCK_SKEW_S or self._past_trusting(
            claim.started_at, seen
        ):
            return None
        if seen.state is None:
            return RunState(claim.agent_id, claim.started_at, user=claim.end_user)
        state = RunState.from_json(seen.state)
        if (state.agent_id, state.started_at, state.user) != (
            claim.agent_id,
            claim.started_at,
            claim.end_user,
        ):
            return None  # a run belongs to one agent, has one start and one end user
        return state

    def _reset(self, reason: str, began: float) -> None:
        """The record of the end users' windows began (again) at ``began``."""
        logger.warning(
            "run_record_reset (%s): the record is whole from %d on; end-user windows are held "
            "for their length after it",
            reason,
            int(began),
        )
        if self.on_reset is not None:
            try:
                self.on_reset(reason, began, self._longest_hours)
            except Exception:
                logger.exception("the run record reset couldn't be told")

    # ------------------------------------------------------------------ the check

    async def reserve(
        self,
        claim: RunClaim | None,
        effect: MoneyEffect | None,
        limits: Limits,
        *,
        item_id: str,
        hold: bool = True,
        known: frozenset[str] = frozenset(),
    ) -> Reservation:
        """Judge one money call against its run with this call added, and reserve it unless a
        hit blocks it. ``effect`` None: the call couldn't be read in full. ``hold`` False:
        something else has blocked the check already, so judge and reserve nothing. ``known``:
        the tenant's known payees, as the keyed hashes this ledger makes. **Under a limit for each
        end user** the call is judged against the person's windows too, and reserved there first.

        Never raises, but for cancellation: what goes wrong is ``run__state``."""
        missing = Reservation(_missing_run_hits(limits), None)
        if claim is None:
            return missing
        try:
            async with self._turn(claim.tenant_id, claim.run_id):
                return await self._reserve(claim, effect, limits, item_id, hold, known) or missing
        except UserStoreFullError:
            logger.warning("tenant %s has as many end-user states as it may", claim.tenant_id)
            return missing
        except RunStoreFullError:
            logger.warning("tenant %s has as many runs as the store holds", claim.tenant_id)
            return missing
        except Exception as exc:
            logger.error("the run state couldn't be used (%s)", type(exc).__name__)
            return missing

    async def _reserve(
        self,
        claim: RunClaim,
        effect: MoneyEffect | None,
        limits: Limits,
        item_id: str,
        hold: bool,
        known: frozenset[str] = frozenset(),
    ) -> Reservation | None:
        if limits.needs_user and claim.end_user is not None:
            # one call of a person at a time in this process, taken after the run's
            async with self._turn(claim.tenant_id, USER_PREFIX + claim.end_user):
                return await self._reserve_in(claim, effect, limits, item_id, hold, known)
        return await self._reserve_in(claim, effect, limits, item_id, hold, known)

    async def _reserve_in(
        self,
        claim: RunClaim,
        effect: MoneyEffect | None,
        limits: Limits,
        item_id: str,
        hold: bool,
        known: frozenset[str],
    ) -> Reservation | None:
        key = (claim.tenant_id, claim.run_id)
        payee = None
        if effect is not None and effect.payee is not None:
            payee = self._payee_hash(claim.tenant_id, effect.payee)
        for attempt in range(self._attempts):
            seen = await self._snapshot(*key)
            state = self._state(claim, seen)
            if state is None:
                return None
            marked = self._maybe_lost(claim, seen) or key in self._unwritten
            hits: list[LimitHit] = []
            if effect is not None:
                hits = judge_history(
                    limits,
                    effect,
                    payee,
                    state,
                    held=marked,
                    known=known,
                    nameable=is_iban_shaped(effect.payee or ""),
                )
            counted = effect or MoneyEffect("payment", "", None, False)
            person = None
            if limits.needs_user:
                person = await self._judge_user(claim, effect, counted, limits)
                if person is None:
                    return None
                hits = merged(hits + person.hits)
            if state.entries >= self._max_calls:
                hits.append(_state_hit(limits, DeterministicAction.BLOCK))
                if not limits.run_enforcing:
                    return Reservation(tuple(hits), None)  # nothing more fits in the state
            if not hold or any(h.action is DeterministicAction.BLOCK for h in hits):
                return Reservation(tuple(hits), None)
            if marked:  # write the mark with the reservation
                state = replace(state, held=True)
            user_number = None
            if person is not None and person.reserve is not None:
                changed_user, user_number = person.reserve(item_id)
                if not await self._commit_user(claim, person, changed_user, limits, item_id):
                    await self._again(attempt)
                    continue
            changed, number = reserved(
                state, counted, payee, item_id,
                nameable=limits.names_payees and is_iban_shaped(counted.payee or ""),
            )  # fmt: skip
            if await self._commit(claim, seen, changed, items=(item_id,)):
                self._unwritten.pop(key, None)
                return Reservation(tuple(hits), Ticket(claim, number, user_number))
            if user_number is not None:  # the run's reservation wasn't made: free the person's
                await self._free_user(claim, user_number)
            await self._again(attempt)
        logger.error("a run kept changing: no reservation after %d tries", self._attempts)
        return None

    # ------------------------------------------------------------------ the end user's windows

    async def _judge_user(
        self, claim: RunClaim, effect: MoneyEffect | None, counted: MoneyEffect, limits: Limits
    ) -> _Person | None:
        """What the end user's windows say of this call. None: they can't be read, so the call
        takes ``run__state``."""
        if claim.end_user is None:  # a run with no end user can't be judged by the person's limits
            return _Person(no_end_user(limits), None, None, None)
        self._note_key(claim.key_since)
        longest = longest_window(limits)
        if longest is not None:
            self._longest_hours = max(self._longest_hours, longest)
        seen = await self._snapshot(claim.tenant_id, USER_PREFIX + claim.end_user)
        state = UserState() if seen.state is None else UserState.from_json(seen.state)
        # the end-user key's epoch is global: hold from the latest change this copy has heard of
        # (this context's included, noted above), whichever context carries it
        since = max(seen.since, float(self._key_since_seen))
        hits = window_held(limits, since, seen.now, CLOCK_SKEW_S, outdated=claim.key_outdated)
        if too_many_currencies(state, counted, seen.now):  # nothing is reserved past the bound
            return _Person(merged(hits + over_bound(limits)), seen, state, None)
        if effect is not None:
            hits = merged(hits + judge_user(limits, effect, state, seen.now))

        def reserve(item_id: str) -> tuple[UserState, int]:
            return reserved_user(state, counted, item_id, seen.now)

        return _Person(hits, seen, state, reserve)

    def _note_key(self, since: int) -> None:
        """A verified context says the end-user key last changed at ``since``."""
        if since > self._key_since_seen:
            self._key_since_seen = since
            self._reset("end_user_key", float(since))

    def _cap_users(self, limits: Limits) -> int:
        for one in limits.sets:
            if one.max_users is not None:
                return one.max_users
        return self._max_users

    async def _commit_user(
        self, claim: RunClaim, person: _Person, state: UserState, limits: Limits, item_id: str
    ) -> bool:
        """Write the person's state with the call reserved in it. The state also keeps the
        decision's way back to it, **as long as it keeps the call** (not as long as the run
        lives), so a decision made after the run has ended still reaches it."""
        assert person.seen is not None and claim.end_user is not None
        try:
            async with asyncio.timeout(self._timeout_s):
                return await self._store.commit(
                    claim.tenant_id,
                    USER_PREFIX + claim.end_user,
                    person.seen,
                    state.to_json(),
                    expires_at=expires_after(state, person.seen.now),
                    max_runs=self._cap_users(limits),
                    items=(USER_PREFIX + item_id,),
                )
        except RunStoreFullError:
            raise UserStoreFullError() from None

    async def _change_user(
        self,
        tenant_id: str,
        person_key: str,
        change: Callable[[UserState, float], UserState | None],
    ) -> bool:
        """Read, ``change`` and write the end user's state (``person_key``: its pseudonym with
        :data:`USER_PREFIX`), until written or nothing is left to change. True if the state is
        there. The caller holds the person's turn."""
        for attempt in range(self._attempts):
            seen = await self._snapshot(tenant_id, person_key)
            if seen.state is None:
                return False
            changed = change(UserState.from_json(seen.state), seen.now)
            if changed is None:
                return True
            async with asyncio.timeout(self._timeout_s):
                if await self._store.commit(
                    tenant_id,
                    person_key,
                    seen,
                    changed.to_json(),
                    expires_at=expires_after(changed, seen.now),
                    max_runs=self._max_users,
                ):
                    return True
            await self._again(attempt)
        raise RunStateUnavailable("the end user's state kept changing")

    async def _free_user(self, claim: RunClaim, number: int) -> None:
        """Best effort: a reservation not freed stays counted, so a total reads high and never
        low. The caller holds the person's turn."""
        assert claim.end_user is not None
        try:
            await self._change_user(
                claim.tenant_id,
                USER_PREFIX + claim.end_user,
                lambda s, now: settled_user(s, number, allowed=False, now=now),
            )
        except Exception as exc:
            logger.error("an end user's reservation couldn't be freed (%s)", type(exc).__name__)

    async def _change(self, claim: RunClaim, change: Callable[[RunState], RunState | None]) -> None:
        """Read, ``change`` and write, until written or nothing is left to change."""
        for attempt in range(self._attempts):
            seen = await self._snapshot(claim.tenant_id, claim.run_id)
            if seen.state is None:
                return
            changed = change(RunState.from_json(seen.state))
            if changed is None or await self._commit(claim, seen, changed):
                return
            await self._again(attempt)
        raise RunStateUnavailable("the run kept changing")

    async def settle(self, ticket: Ticket, *, allowed: bool) -> bool:
        """Count the reserved call (``allowed``) or free it, in its run and in its end user's
        state. False if either couldn't be written: the call then stays reserved, **which still
        counts it**. Never raises, but for cancellation."""
        claim = ticket.claim
        written = True
        try:
            async with self._turn(claim.tenant_id, claim.run_id):
                try:
                    await self._change(claim, lambda s: settled(s, ticket.number, allowed=allowed))
                except Exception as exc:
                    logger.error(
                        "a reserved call couldn't be settled (%s) and stays counted",
                        type(exc).__name__,
                    )
                    written = False
                if ticket.user is not None and claim.end_user is not None:
                    number = ticket.user
                    async with self._turn(claim.tenant_id, USER_PREFIX + claim.end_user):
                        try:
                            await self._change_user(
                                claim.tenant_id,
                                USER_PREFIX + claim.end_user,
                                lambda s, now: settled_user(s, number, allowed=allowed, now=now),
                            )
                        except Exception as exc:
                            logger.error(
                                "an end user's reserved call couldn't be settled (%s) and "
                                "stays counted",
                                type(exc).__name__,
                            )
                            written = False
        except Exception as exc:
            logger.error(
                "a reserved call couldn't be settled (%s) and stays counted", type(exc).__name__
            )
            return False
        return written

    async def resolve(self, tenant_id: str, item_id: str, *, approved: bool) -> bool:
        """A person's decision on an escalation: the calls reserved under its id are counted
        (``approved``) or freed, in the run and in the end user's state. **The two are found
        apart:** the run's link ends with the run, the person's with the person's state, so a
        decision made after the run has ended still reaches the person. Reporting it again
        changes nothing. False if nothing holds anything under it. Raises
        :class:`RunStateUnavailable` if that can't be told or written: what is reserved stays
        counted, and the report can be made again."""
        try:
            async with asyncio.timeout(self._timeout_s):
                run_id = await self._store.run_of_item(tenant_id, item_id)
                person = await self._store.run_of_item(tenant_id, USER_PREFIX + item_id)
            found = False
            if run_id is not None:
                async with self._turn(tenant_id, run_id):
                    seen = await self._snapshot(tenant_id, run_id)
                    if seen.state is not None:
                        found = True
                        state = RunState.from_json(seen.state)
                        claim = RunClaim(
                            tenant_id, state.agent_id, run_id, state.started_at, state.user
                        )
                        await self._change(claim, lambda s: resolved(s, item_id, approved=approved))
                    if person is not None:  # lock order: the run's turn, then the person's
                        found = (
                            await self._resolve_user(tenant_id, person, item_id, approved) or found
                        )
            elif person is not None:
                found = await self._resolve_user(tenant_id, person, item_id, approved)
        except RunStateUnavailable:
            raise
        except Exception as exc:
            logger.error("a decision couldn't be told to its run (%s)", type(exc).__name__)
            raise RunStateUnavailable("the decision couldn't be recorded") from None
        return found

    async def _resolve_user(
        self, tenant_id: str, person_key: str, item_id: str, approved: bool
    ) -> bool:
        if not person_key.startswith(USER_PREFIX):
            return False
        async with self._turn(tenant_id, person_key):
            return await self._change_user(
                tenant_id,
                person_key,
                lambda s, now: resolved_user(s, item_id, approved=approved, now=now),
            )

    # ------------------------------------------------------------------ what the user named

    async def name_payees(self, claim: RunClaim, payees: Sequence[str]) -> bool:
        """The user typed these payees (as :func:`normalise_payee` writes them): keep them as
        named in the run. Never raises, but for cancellation. False if they couldn't be written:
        a payee not written is not named, and its call is held, which is the safe direction, so
        nothing is retried or owed."""
        hashed = {self._payee_hash(claim.tenant_id, p) for p in payees}
        if not hashed:
            return True
        try:
            async with self._turn(claim.tenant_id, claim.run_id):
                for attempt in range(self._attempts):
                    seen = await self._snapshot(claim.tenant_id, claim.run_id)
                    state = self._state(claim, seen)
                    if state is None:
                        return False  # a run that can't be trusted names nothing
                    changed = name_payees(state, hashed)
                    if changed is None or await self._commit(claim, seen, changed):
                        return True
                    await self._again(attempt)
        except RunStoreFullError:
            logger.warning("tenant %s has as many runs as the store holds", claim.tenant_id)
        except Exception as exc:
            logger.warning("payees the user named couldn't be written (%s)", type(exc).__name__)
        return False

    async def record_since(self) -> float | None:
        """When the store's record began, as the store says now (what the route for a tenant's
        windows shows). None if the store can't say."""
        try:
            return (await self._snapshot("t_view", USER_PREFIX + "view")).since
        except Exception as exc:
            logger.warning("the run store's record start couldn't be read (%s)", type(exc).__name__)
            return None

    # ------------------------------------------------------------------ the held step

    async def mark_held(self, claim: RunClaim) -> None:
        """A step of the run was held. Never raises, but for cancellation: a mark that can't
        be written is kept here and written later, when the store next answers or with this
        process's next reservation in the run, which meanwhile is judged as held. **Other copies
        don't see it until then.** With no room to keep it, every run of the tenant that started
        no later than the mark's is judged as held here, until the mark's run is past
        trusting."""
        key = (claim.tenant_id, claim.run_id)
        self._unwritten[key] = claim  # seen by a reservation from now on
        written = False
        try:
            async with self._turn(*key):
                written = await self._write_mark(claim)
                if written:
                    self._unwritten.pop(key, None)
        except Exception as exc:
            logger.error("a held step couldn't be written (%s)", type(exc).__name__)
        finally:  # no await from the turn's end to here: no reservation comes between
            if not written:
                self._keep_or_lose(key, claim)

    def _keep_or_lose(self, key: tuple[str, str], claim: RunClaim) -> None:
        """A mark that wasn't written waits, if there is room once those past trusting (as
        the store last answered) are forgotten."""
        if len(self._unwritten) > MAX_UNWRITTEN_MARKS and self._heard is not None:
            self._forget_over(self._heard)
        if key not in self._unwritten:
            return
        if len(self._unwritten) > MAX_UNWRITTEN_MARKS:
            del self._unwritten[key]
            self._lose(claim)
        else:
            self._owed = True

    def _lose(self, claim: RunClaim) -> None:
        latest = self._lost.get(claim.tenant_id)
        if latest is None:
            logger.error(
                "too many held steps unwritten: until the dropped ones' runs are over, tenant "
                "%s's runs that started no later than theirs are judged as held here",
                claim.tenant_id,
            )
        self._lost[claim.tenant_id] = (
            claim.started_at if latest is None else max(latest, claim.started_at)
        )

    def _maybe_lost(self, claim: RunClaim, seen: Snapshot) -> bool:
        """Whether ``claim``'s run could be one whose mark was dropped, while such a run could
        still pass a call here. Nothing says which they were, but each is of a tenant that lost
        a mark and **started no later than the latest it lost**: a run has one start."""
        latest = self._lost.get(claim.tenant_id)
        if latest is None:
            return False
        if self._past_trusting(latest, seen):
            del self._lost[claim.tenant_id]
            return False
        return claim.started_at <= latest

    def _forget_over(self, seen: Snapshot) -> None:
        """Forget the marks of runs past trusting: their money calls are held without one."""
        over = [k for k, c in self._unwritten.items() if self._past_trusting(c.started_at, seen)]
        for key in over:
            del self._unwritten[key]

    async def _retry_marks(self, seen: Snapshot) -> None:
        """One round: forget the marks that can no longer matter, then write the rest. The
        store's first failure ends it; its next answer starts another."""
        self._owed = False  # set again by whatever is still owed
        self._forget_over(seen)
        for key, claim in list(self._unwritten.items()):
            try:
                async with self._turn(*key):
                    if key not in self._unwritten:
                        continue
                    if await self._write_mark(claim):
                        self._unwritten.pop(key, None)
                    else:
                        self._owed = True
            except RunStoreFullError:  # this tenant's only: go on with the others
                self._owed = True
            except Exception as exc:
                logger.warning("held steps are still unwritten (%s)", type(exc).__name__)
                self._owed = True
                return

    async def _write_mark(self, claim: RunClaim) -> bool:
        """Write the mark. True if it is written or can no longer matter."""
        for attempt in range(self._attempts):
            seen = await self._snapshot(claim.tenant_id, claim.run_id)
            if self._past_trusting(claim.started_at, seen):
                return True  # no money call of this run can pass here anyway
            if claim.started_at > seen.now + CLOCK_SKEW_S:
                return False  # it will be trusted later, and has to be marked then
            state = self._state(claim, seen)
            if state is None or state.held:
                return True  # another agent's claim marks nothing; or it is marked
            if await self._commit(claim, seen, replace(state, held=True)):
                return True
            await self._again(attempt)
        return False

    async def aclose(self) -> None:
        """Wait a little for a round under way, then stop it. A mark still unwritten is lost
        with the process."""
        task = self._retrying
        if task is not None:
            await asyncio.wait([task], timeout=self._timeout_s)
            if not task.done():
                task.cancel()
                await asyncio.wait([task])
        if self._unwritten:
            logger.error("%d held steps were never written to their runs", len(self._unwritten))


__all__ = [
    "CLOCK_SKEW_S",
    "DEFAULT_LIFETIME_S",
    "DEFAULT_MARK_RETRY_S",
    "DEFAULT_MAX_CALLS_PER_RUN",
    "DEFAULT_MAX_RUNS_PER_TENANT",
    "MIN_PAYEE_KEY_BYTES",
    "InMemoryRunStateStore",
    "NoSharedDatabase",
    "Reservation",
    "RunLease",
    "RunLedger",
    "RunStateStore",
    "RunStateUnavailable",
    "RunStoreFullError",
    "Snapshot",
    "Ticket",
    "UserStoreFullError",
]
