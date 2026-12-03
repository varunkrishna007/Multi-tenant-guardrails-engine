"""M6-04 step 5 at the issuer: a run begun for an end user keeps the person's pseudonym, signs it
in a ``v4`` context with when the end-user key last changed, and **never keeps or signs the id**.
Offline."""

from __future__ import annotations

import logging
import re

import pytest
from agent_auth_fixtures import AGENT, TENANT
from test_m8_04_run_start import (
    RunKit,
    bearer,
    not_exchanged,
    not_started,
    run_token,
    send,
    token,
)

from guardrail_engine.issuer.adapters.run_app import create_run_start_app  # noqa: F401
from guardrail_engine.issuer.end_users import EndUserKeys, is_end_user_id
from guardrail_engine.issuer.memory import InMemoryKeyEpoch
from guardrail_engine.issuer.runs import EndUserNotTakenError
from guardrail_engine.issuer.service import (
    ContextIssuer,
    ExchangeRefused,
    IssuerUnavailableError,
    handle_hash,
)

KEY = b"an end user key of thirty-two bytes!"
PERSON = "customer-4711"
PSEUDONYM = re.compile(r"[0-9a-f]{32}")


class UserKit(RunKit):
    def __init__(self, key=KEY, epochs=None) -> None:
        super().__init__()
        self.epochs = epochs or InMemoryKeyEpoch()
        self.keys = EndUserKeys(key, self.epochs, clock=self.clock)
        self.starter = self.make_starter(end_users=self.keys)
        self.issuer = ContextIssuer(
            self.issuer._verifier, self.registry, self.is_active, self.signer,
            clock=self.clock, runs=self.runs, end_users=self.keys,
        )  # fmt: skip


@pytest.fixture
async def kit():
    k = UserKit()
    await k.register(caller="host-only")
    return k


# --------------------------------------------------------------------------- the id


@pytest.mark.parametrize(
    ("value", "ok"),
    [("a", True), ("A-b_c.d~e", True), ("x" * 128, True), ("x" * 129, False), ("", False),
     ("a b", False), ("a/b", False), ("ünï", False), ("a\n", False), (None, False), (5, False)],
)  # fmt: skip
def test_what_may_be_called_a_person(value, ok):
    assert is_end_user_id(value) is ok


# --------------------------------------------------------------------------- starting


async def test_a_run_begun_for_a_person_keeps_a_pseudonym_and_never_the_id(kit, caplog):
    with caplog.at_level(logging.DEBUG):
        started = await kit.starter.start(run_token(), PERSON)
    [run] = kit.runs._runs.values()
    assert PSEUDONYM.fullmatch(run.end_user)
    assert PERSON not in repr(run) and PERSON not in repr(kit.runs._runs)
    assert PERSON not in caplog.text and started.handle not in caplog.text


async def test_the_pseudonym_is_the_same_for_the_same_person_and_tenant_every_time(kit):
    await kit.starter.start(run_token(), PERSON)
    await kit.starter.start(run_token(), PERSON)
    await kit.starter.start(run_token(), "someone-else")
    one, two, three = (r.end_user for r in kit.runs._runs.values())
    assert one == two != three


def test_the_pseudonym_depends_on_the_tenant_and_the_key():
    keys = EndUserKeys(KEY, InMemoryKeyEpoch())
    other = EndUserKeys(KEY + b"!", InMemoryKeyEpoch())
    assert keys.pseudonym(TENANT, PERSON) != keys.pseudonym("t_other", PERSON)
    assert keys.pseudonym(TENANT, PERSON) != other.pseudonym(TENANT, PERSON)
    assert PERSON not in keys.pseudonym(TENANT, PERSON)


def test_the_key_is_at_least_32_bytes_and_never_shown():
    with pytest.raises(ValueError, match="32"):
        EndUserKeys(b"short", InMemoryKeyEpoch())
    assert KEY.decode() not in repr(EndUserKeys(KEY, InMemoryKeyEpoch()))


async def test_without_a_key_a_person_can_not_be_named(kit):
    plain = kit.make_starter()
    with pytest.raises(EndUserNotTakenError):
        await plain.start(run_token(), PERSON)
    assert kit.runs._runs == {}
    assert (await plain.start(run_token())).handle  # a run for nobody is as before


async def test_a_run_begun_for_nobody_has_no_pseudonym_and_signs_a_v3_context(kit):
    started = await kit.starter.start(run_token())
    issued = await kit.issuer.exchange(token(), started.handle)
    assert issued.context.startswith("v3.")
    verified = kit.contexts.verify(issued.context)
    assert (verified.end_user, verified.end_user_key_since) == (None, None)


# --------------------------------------------------------------------------- the context


async def test_the_context_of_a_run_for_a_person_is_v4_with_the_pseudonym_and_the_keys_time(kit):
    started = await kit.starter.start(run_token(), PERSON)
    issued = await kit.issuer.exchange(token(), started.handle)
    assert issued.context.startswith("v4.")
    verified = kit.contexts.verify(issued.context)
    [run] = kit.runs._runs.values()
    assert (verified.end_user, verified.end_user_key_since) == (run.end_user, 0)
    assert (verified.run_id, verified.agent_id) == (run.run_id, AGENT)
    assert PERSON not in issued.context


async def test_the_id_is_nowhere_in_what_is_signed(kit):
    import base64

    started = await kit.starter.start(run_token(), PERSON)
    issued = await kit.issuer.exchange(token(), started.handle)
    payload = issued.context.split(".")[2]
    assert PERSON not in base64.urlsafe_b64decode(payload + "==").decode()


async def test_a_run_for_a_person_gets_no_context_from_an_issuer_without_the_key(kit):
    started = await kit.starter.start(run_token(), PERSON)
    plain = ContextIssuer(
        kit.issuer._verifier, kit.registry, kit.is_active, kit.signer,
        clock=kit.clock, runs=kit.runs,
    )  # fmt: skip
    with pytest.raises(ExchangeRefused) as why:
        await plain.exchange(token(), started.handle)
    assert why.value.reason == "end_user_not_taken"


async def test_a_context_is_not_signed_when_the_keys_epoch_cant_be_read(kit):
    started = await kit.starter.start(run_token(), PERSON)

    class Down:
        async def epoch(self, key_check, now):
            raise ConnectionError("down")

        async def current(self):
            raise ConnectionError("down")

    kit.keys._epochs = Down()
    kit.keys._cached = None
    with pytest.raises(IssuerUnavailableError):
        await kit.issuer.exchange(token(), started.handle)


async def test_another_agents_handle_is_still_refused(kit):
    started = await kit.starter.start(run_token(), PERSON)
    assert await not_exchanged(kit, token(mute_agent="ag_nobody"), started.handle)


# --------------------------------------------------------------------------- the key's epoch


async def test_the_first_key_holds_nothing_and_a_change_of_it_is_the_time_of_the_change(kit):
    now = int(kit.clock())
    assert await kit.keys.begin() == 0  # no row: nothing came before
    assert kit.epochs.row[1] == 0
    changed = EndUserKeys(KEY + b"2", kit.epochs, clock=kit.clock)
    since = await changed.begin()
    assert since >= now and kit.epochs.row[1] == since


async def test_a_rollback_to_the_old_key_is_a_change_too():
    epochs = InMemoryKeyEpoch()
    clock = [1_000_000.0]
    old = EndUserKeys(KEY, epochs, clock=lambda: clock[0], refresh_s=0)
    new = EndUserKeys(KEY + b"2", epochs, clock=lambda: clock[0], refresh_s=0)
    assert await old.begin() == 0
    clock[0] += 500
    assert await new.begin() == 1_000_500
    clock[0] += 500
    assert await old.begin() == 1_001_000  # back to the old key: the window starts again
    assert await old.begin() == 1_001_000  # and stays while it is the one in use


async def test_two_keys_at_once_keep_moving_the_time_and_each_copy_says_so(caplog):
    epochs = InMemoryKeyEpoch()
    clock = [2_000_000.0]
    a = EndUserKeys(KEY, epochs, clock=lambda: clock[0], refresh_s=0)
    b = EndUserKeys(KEY + b"2", epochs, clock=lambda: clock[0], refresh_s=0)
    await a.begin()
    seen = []
    with caplog.at_level(logging.WARNING, logger="guardrail_engine.issuer"):
        for _ in range(3):
            clock[0] += 10
            seen += [await b.begin(), await a.begin()]
    assert seen == sorted(seen) and len(set(seen)) == 3  # later with every round
    assert "two end-user keys are in use" in caplog.text


async def test_a_start_always_asks_the_row_and_an_exchange_asks_at_most_every_ten_seconds():
    class Counting(InMemoryKeyEpoch):
        writes = reads = 0

        async def epoch(self, key_check, now):
            Counting.writes += 1
            return await super().epoch(key_check, now)

        async def current(self):
            Counting.reads += 1
            return await super().current()

    clock = [1_000_000.0]
    keys = EndUserKeys(KEY, Counting(), clock=lambda: clock[0])
    for _ in range(3):
        await keys.begin()
    assert Counting.writes == 3, "a flip by another copy must be seen by the next start"
    for _ in range(5):
        await keys.since_for(keys.key_check)
    assert Counting.reads == 0, "the start just read it"
    clock[0] += 11
    await keys.since_for(keys.key_check)
    await keys.since_for(keys.key_check)
    assert Counting.reads == 1


def test_the_row_names_no_person_tenant_or_key():
    row = InMemoryKeyEpoch()
    keys = EndUserKeys(KEY, row)
    import asyncio

    asyncio.run(keys.begin())
    check, since = row.row
    assert re.fullmatch(r"[0-9a-f]{8}", check) and since == 0
    assert KEY.hex()[:8] != check


# --------------------------------------------------------------------------- a rolling change


class Copy:
    """One copy of the issuer: its own key, over the registry, runs and row every copy shares."""

    def __init__(self, kit, key) -> None:
        self.keys = EndUserKeys(key, kit.epochs, clock=kit.clock)
        self.starter = kit.make_starter(end_users=self.keys)
        self.issuer = ContextIssuer(
            kit.issuer._verifier, kit.registry, kit.is_active, kit.signer,
            clock=kit.clock, runs=kit.runs, end_users=self.keys,
        )  # fmt: skip


async def eks_of(kit, copy, handle):
    return kit.contexts.verify((await copy.issuer.exchange(token(), handle)).context)


async def test_a_run_made_on_a_new_key_copy_and_exchanged_on_an_old_one_is_signed_with_the_change(
    kit,
):
    old, new = Copy(kit, KEY), Copy(kit, KEY + b"2")
    first = await old.starter.start(run_token(), PERSON)
    assert (await eks_of(kit, old, first.handle)).end_user_key_since == 0
    second = await new.starter.start(run_token(), PERSON)  # a new key's first use moves the row
    changed = kit.epochs.row[1]
    assert changed > 0 and kit.epochs.row[0] == new.keys.key_check
    for copy in (old, new):  # whichever copy exchanges it, the pseudonym comes with the change
        verified = await eks_of(kit, copy, second.handle)
        assert verified.end_user_key_since == changed
        assert verified.end_user == kit.runs._runs[(TENANT, handle_hash(second.handle))].end_user


async def test_the_new_keys_pseudonym_is_never_signed_with_an_older_time_in_either_order(kit):
    old, new = Copy(kit, KEY), Copy(kit, KEY + b"2")
    await old.starter.start(run_token(), PERSON)
    for first, second in ((old, new), (new, old)):
        run = await first.starter.start(run_token(), PERSON)
        since = kit.epochs.row[1]
        # the other copy's cache is warm with the row as it was
        await second.keys.since_for(second.keys.key_check)
        assert (await eks_of(kit, second, run.handle)).end_user_key_since == since


async def test_a_run_begun_under_an_older_key_is_signed_outdated_at_every_exchange(kit):
    """After a change of key, the old key's run keeps its pseudonym for its life, so the guard is
    told to hold it for that long: on either copy, fresh or cached, as often as it is exchanged."""
    old, new = Copy(kit, KEY), Copy(kit, KEY + b"2")
    before = await old.starter.start(run_token(), PERSON)
    after = await new.starter.start(run_token(), PERSON)  # the key's change
    kit.clock.by += 11  # a copy that read the row itself ten seconds ago signs from that read
    for _ in range(3):  # the first read is fresh, the next are cached
        for copy in (old, new):
            assert (await eks_of(kit, copy, before.handle)).end_user_key_outdated is True
            assert (await eks_of(kit, copy, after.handle)).end_user_key_outdated is False


async def test_a_rollback_makes_the_middle_keys_runs_outdated_and_the_first_keys_not(kit):
    first, second = Copy(kit, KEY), Copy(kit, KEY + b"2")
    a = await first.starter.start(run_token(), PERSON)
    b = await second.starter.start(run_token(), PERSON)
    again = await first.starter.start(run_token(), PERSON)  # back to the first key
    flags = {
        name: (await eks_of(kit, first, run.handle)).end_user_key_outdated
        for name, run in (("a", a), ("b", b), ("again", again))
    }
    assert flags == {"a": False, "b": True, "again": False}


async def test_a_run_with_a_key_and_no_row_is_signed_outdated(kit):
    copy = Copy(kit, KEY)
    run = await copy.starter.start(run_token(), PERSON)
    kit.epochs.row = None  # the row is gone or was restored by hand
    signed = await eks_of(kit, Copy(kit, KEY), run.handle)  # a copy that has not read it yet
    assert (signed.end_user_key_since, signed.end_user_key_outdated) == (0, True)


async def test_an_exchange_never_writes_the_row(kit):
    old, new = Copy(kit, KEY), Copy(kit, KEY + b"2")
    run = await old.starter.start(run_token(), PERSON)
    before = kit.epochs.row
    await eks_of(kit, new, run.handle)  # a copy of another key exchanges an old key's run
    assert kit.epochs.row == before, "only a run start, which makes a pseudonym, moves it"


async def test_a_run_keeps_the_check_of_the_key_its_pseudonym_is_of(kit):
    new = Copy(kit, KEY + b"2")
    await new.starter.start(run_token(), PERSON)
    [run] = kit.runs._runs.values()
    assert run.end_user_key == new.keys.key_check and re.fullmatch(r"[0-9a-f]{8}", run.end_user_key)
    await kit.starter.start(run_token())  # a run for nobody keeps neither
    assert [r.end_user_key for r in kit.runs._runs.values()].count(None) == 1


async def test_a_run_is_not_started_when_the_row_cant_be_written(kit):
    class Down(InMemoryKeyEpoch):
        async def epoch(self, key_check, now):
            raise ConnectionError("down")

    kit.keys._epochs = Down()
    with pytest.raises(IssuerUnavailableError):
        await kit.starter.start(run_token(), PERSON)
    assert kit.runs._runs == {}


# --------------------------------------------------------------------------- over HTTP


async def test_the_entry_takes_one_member_the_persons_id(kit):
    response = await send(kit, headers=bearer(), json={"end_user": PERSON})
    assert response.status_code == 200 and set(response.json()) == {"run_handle", "expires_in"}
    [run] = kit.runs._runs.values()
    assert PSEUDONYM.fullmatch(run.end_user)
    assert PERSON not in response.text


@pytest.mark.parametrize(
    "more",
    [
        {"json": {}},
        {"json": {"end_user": ""}},
        {"json": {"end_user": "has space"}},
        {"json": {"end_user": 5}},
        {"json": {"end_user": None}},
        {"json": {"end_user": ["a"]}},
        {"json": {"end_user": PERSON, "agent_id": "ag_other"}},
        {"json": {"end_user": PERSON, "tenant_id": "t_other"}},
        {"json": {"end_user": PERSON, "lifetime": 99}},
        {"json": ["end_user"]},
        {"json": "x"},
        {"content": b"end_user=x"},
        {"content": b'{"end_user": "' + b"x" * 2000 + b'"}'},
        {"data": {"end_user": PERSON}},
        {"params": {"end_user": PERSON}},
    ],
    ids=str,
)
async def test_nothing_but_the_persons_id_is_taken_in_the_body(kit, more):
    response = await send(kit, headers=bearer(), **more)
    assert (response.status_code, response.json()) == (400, {"error": "invalid_request"})
    assert kit.runs._runs == {}


async def test_an_issuer_without_the_key_answers_400_to_a_body_naming_a_person(kit):
    response = await send(
        kit, headers=bearer(), json={"end_user": PERSON}, starter=kit.make_starter()
    )
    assert (response.status_code, response.json()) == (400, {"error": "invalid_request"})
    assert kit.runs._runs == {}


async def test_no_body_is_a_run_for_nobody_as_before(kit):
    assert (await send(kit, headers=bearer())).status_code == 200
    [run] = kit.runs._runs.values()
    assert run.end_user is None


async def test_a_body_sent_with_a_bad_token_is_still_401_and_starts_nothing(kit):
    response = await send(kit, headers=bearer("rubbish"), json={"end_user": PERSON})
    assert response.status_code == 401 and kit.runs._runs == {}
    assert await not_started(kit, token(), kit.starter)


async def test_with_no_row_a_run_with_a_key_is_outdated_and_one_with_none_is_not():
    keys = EndUserKeys(KEY, InMemoryKeyEpoch())
    assert await keys.since_for(keys.key_check) == (0, True)  # nothing says its key is in use
    assert await keys.since_for(None) == (0, False)
