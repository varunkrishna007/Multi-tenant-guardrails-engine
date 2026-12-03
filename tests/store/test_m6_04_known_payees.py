"""M6-04 step 4: the tenant's list of known payees, in memory and on Postgres (the service
connected as its own role): who may write it, the second person where a tenant needs two, what is
shown and kept, and what the Guard Service reads of it."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from registrar_env import OPTED_IN, PLAIN, REGULATED, Clock, person, profiles
from test_m8_04_agent_registry import _role_pool

from guardrail_engine.admin import known_payees as module
from guardrail_engine.admin.approvals import (
    OperatorApprovalError,
    SelfApprovalError,
    ServiceAccountApprovalError,
    ServiceAccountRequestError,
)
from guardrail_engine.admin.known_payees import (
    ADD,
    APPROVE,
    LIST,
    PENDING_TTL,
    REMOVE,
    AlreadyListedError,
    InMemoryKnownPayeeStore,
    KnownPayeeExpiredError,
    KnownPayeeMismatchError,
    KnownPayeeNotFoundError,
    KnownPayeeNotPendingError,
    KnownPayeeService,
    KnownPayeesFullError,
    KnownPayeesUnavailableError,
)
from guardrail_engine.admin.service import DecisionError, DraftInvalidError
from guardrail_engine.authz.authorizer import Authorizer, InMemoryAuthzAudit
from guardrail_engine.authz.model import Role
from guardrail_engine.deterministic.money import normalise_payee, payee_hash
from guardrail_engine.guard.known_payees import (
    FAILURE_TTL_S,
    CachedKnownPayees,
    payee_key_check,
)
from guardrail_engine.tenant_scope import issue_scope

KEY = b"a test payee key of thirty-two bytes."
OTHER_KEY = b"another payee key of thirty-two bytes."
IBAN = "GB29NWBK60161331926819"
SECOND = "DE89370400440532013000"
THIRD = "FR1420041010050500013M02606"
WIDE_NAME = "".join(chr(ord(c) + 0xFEE0) for c in "ACME") + " Corp"
ALICE = person("alice", PLAIN, Role.GUARDRAIL_ADMIN)


def who(name, tenant, *roles, **more):
    return person(name, tenant, *roles, **more)


@pytest.fixture
async def pg_known_payees(pg_env):
    from guardrail_engine.store.adapters.postgres import apply_app_role_grants
    from guardrail_engine.store.adapters.postgres_known_payees import PostgresKnownPayeeStore

    role, pool = await _role_pool(pg_env, "m604k", apply_app_role_grants)
    try:
        yield PostgresKnownPayeeStore(pool)
    finally:
        await pool.close()
        await pg_env.pool.execute(f'DROP OWNED BY "{role}"')
        await pg_env.pool.execute(f'DROP ROLE "{role}"')


@pytest.fixture(params=["memory", "postgres"])
def env(request):
    if request.param == "memory":
        store = InMemoryKnownPayeeStore()
    else:
        store = request.getfixturevalue("pg_known_payees")
    made = Env(store)
    made.kind = request.param
    return made


class Env:
    def __init__(self, store, key=KEY) -> None:
        self.store = store
        self.clock = Clock()
        self.changed: list[str] = []
        self.authorizer = Authorizer(InMemoryAuthzAudit())
        self.service = KnownPayeeService(
            store, profiles(), payee_key=key, clock=self.clock, on_change=self.changed.append
        )

    async def decision(self, who, route, tenant):
        decision = await self.authorizer.authorize(who, *route, tenant_id=tenant)
        assert decision.allowed, decision.reason
        return decision

    async def add(self, who, tenant, payee=IBAN, **more):
        body = json.dumps({"payee": payee, **more}).encode()
        return await self.service.add(await self.decision(who, ADD, tenant), who, body)

    async def approve(self, who, tenant, entry, payee=IBAN):
        """The approver types the payee from their own records."""
        body = json.dumps({"payee": payee}).encode()
        decision = await self.decision(who, APPROVE, tenant)
        return await self.service.approve(decision, who, entry.id, body)

    async def remove(self, who, tenant, entry):
        return await self.service.remove(await self.decision(who, REMOVE, tenant), who, entry.id)

    async def listed(self, who, tenant):
        return await self.service.list_entries(await self.decision(who, LIST, tenant))

    async def reads(self, tenant, key=KEY):
        scope = issue_scope(tenant)
        return await self.store.scoped(scope).hashes(scope, payee_key_check(key))

    async def events(self, tenant):
        return await self.store.scoped(issue_scope(tenant)).events(tenant)


def admin(name, tenant, **more):
    return who(name, tenant, Role.GUARDRAIL_ADMIN, **more)


# --------------------------------------------------------------------------- a tenant of one person


async def test_an_entry_on_a_one_person_tenant_is_active_at_once_and_read_by_the_guard(env):
    entry, status = await env.add(admin("alice", PLAIN), PLAIN, label="Acme's account")
    assert (status, entry.status, entry.hint, entry.label) == (
        "active",
        "active",
        "6819",
        "Acme's account",
    )
    assert entry.id.startswith("kp_") and entry.expires_at is None
    assert await env.reads(PLAIN) == {payee_hash(KEY, PLAIN, normalise_payee(IBAN))}
    assert env.changed == [PLAIN]


async def test_two_writings_of_one_iban_are_one_entry(env):
    first, _ = await env.add(admin("alice", PLAIN), PLAIN, payee=IBAN)
    for again in ("gb29 nwbk 6016 1331 9268 19", " GB29NWBK60161331926819 "):
        with pytest.raises(AlreadyListedError):
            await env.add(admin("alice", PLAIN), PLAIN, payee=again)
    assert len(await env.reads(PLAIN)) == 1
    assert first.hint == "6819"


async def test_the_hash_is_the_one_a_run_keeps_and_depends_on_tenant_and_key(env):
    await env.add(admin("alice", PLAIN), PLAIN)
    [held] = await env.reads(PLAIN)
    assert held == payee_hash(KEY, PLAIN, normalise_payee(IBAN))
    assert held != payee_hash(KEY, REGULATED, normalise_payee(IBAN))
    assert held != payee_hash(OTHER_KEY, PLAIN, normalise_payee(IBAN))


@pytest.mark.parametrize(
    ("payee", "code"),
    [
        ("Acme Corp", "known_payees.payee_not_an_iban"),
        (WIDE_NAME, "known_payees.payee_not_an_iban"),
        ("GB29", "known_payees.payee_not_an_iban"),
        ("", "known_payees.payee"),
        ("   ", "known_payees.payee"),
        (5, "known_payees.payee"),
        (None, "known_payees.payee"),
        ("G" * 129, "known_payees.payee"),
    ],
    ids=repr,
)
async def test_only_a_payee_shaped_like_an_iban_is_taken(env, payee, code):
    with pytest.raises(DraftInvalidError) as refused:
        await env.add(admin("alice", PLAIN), PLAIN, payee=payee)
    assert [e.code for e in refused.value.errors] == [code]
    assert str(payee) not in str(refused.value.errors) or payee in ("", "   ", None, 5)
    assert await env.reads(PLAIN) == frozenset()


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"[]",
        b'{"label": "x"}',
        b'{"payee": "GB29NWBK60161331926819", "extra": 1}',
        b'{"payee": "GB29NWBK60161331926819", "label": 5}',
        b'{"payee": "GB29NWBK60161331926819", "label": "' + b"x" * 65 + b'"}',
        b'{"payee": "GB29NWBK60161331926819", "label": "a\\nb"}',
        b'{"payee": "GB29NWBK60161331926819", "payee": "x"}',
    ],
)
async def test_a_request_that_isnt_the_contract_is_refused(env, body):
    who_ = admin("alice", PLAIN)
    with pytest.raises(DraftInvalidError):
        await env.service.add(await env.decision(who_, ADD, PLAIN), who_, body)
    assert await env.reads(PLAIN) == frozenset()


async def test_nothing_shown_or_recorded_holds_the_payee_or_its_hash(env):
    entry, _ = await env.add(admin("alice", PLAIN), PLAIN, label="Acme")
    [held] = await env.reads(PLAIN)
    rows = await env.listed(admin("alice", PLAIN), PLAIN)
    events = await env.events(PLAIN)
    shown = repr(rows) + repr(events) + repr(entry)
    for secret in (IBAN, normalise_payee(IBAN), held):
        assert secret not in shown
    assert [(e.action, e.actor, e.hint) for e in events] == [
        ("added", "https://idp.test.invalid/#alice", "6819")
    ]


async def test_a_removal_takes_one_person_and_the_guard_stops_reading_it(env):
    entry, _ = await env.add(admin("alice", PLAIN), PLAIN)
    await env.remove(admin("bob", PLAIN), PLAIN, entry)
    assert await env.reads(PLAIN) == frozenset()
    assert [e.action for e in await env.events(PLAIN)] == ["added", "removed"]
    with pytest.raises(KnownPayeeNotFoundError):
        await env.remove(admin("bob", PLAIN), PLAIN, entry)
    await env.add(admin("alice", PLAIN), PLAIN)  # the payee can be listed again


# --------------------------------------------------------------------------- a tenant of two


@pytest.mark.parametrize("tenant", [REGULATED, OPTED_IN])
async def test_on_a_two_person_tenant_an_entry_waits_and_the_guard_reads_nothing(env, tenant):
    entry, status = await env.add(admin("alice", tenant), tenant)
    assert (status, entry.status) == ("pending", "pending")
    assert entry.expires_at == env.clock.now + PENDING_TTL
    assert await env.reads(tenant) == frozenset()
    done, status = await env.approve(admin("bob", tenant), tenant, entry)
    assert (status, done.status, done.approved_by) == (
        "active",
        "active",
        "https://idp.test.invalid/#bob",
    )
    assert done.expires_at is None
    assert await env.reads(tenant) == {payee_hash(KEY, tenant, normalise_payee(IBAN))}
    assert [e.action for e in await env.events(tenant)] == ["added", "approved"]


async def test_nobody_approves_their_own_entry(env):
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED)
    with pytest.raises(SelfApprovalError):
        await env.approve(admin("alice", REGULATED), REGULATED, entry)
    assert await env.reads(REGULATED) == frozenset()


async def test_a_platform_operator_and_a_service_account_cant_approve(env):
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED)
    with pytest.raises(OperatorApprovalError):
        await env.approve(
            who("ops", REGULATED, Role.GUARDRAIL_ADMIN, operator=True), REGULATED, entry
        )
    with pytest.raises(ServiceAccountApprovalError):
        await env.approve(admin("robot", REGULATED, machine=True), REGULATED, entry)
    assert await env.reads(REGULATED) == frozenset()


async def test_a_service_account_cant_add_where_two_people_are_needed_but_can_where_one_is(env):
    with pytest.raises(ServiceAccountRequestError):
        await env.add(admin("robot", REGULATED, machine=True), REGULATED)
    _, status = await env.add(admin("robot", PLAIN, machine=True), PLAIN)
    assert status == "active"


async def test_an_entry_that_waited_too_long_cant_be_approved_and_its_payee_can_be_added_again(env):
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED)
    env.clock.forward(hours=72, seconds=1)
    [(_, shown, _counts)] = await env.listed(admin("alice", REGULATED), REGULATED)
    assert shown == "expired"
    with pytest.raises(KnownPayeeExpiredError):
        await env.approve(admin("bob", REGULATED), REGULATED, entry)
    again, status = await env.add(admin("alice", REGULATED), REGULATED)
    assert status == "pending" and again.id != entry.id
    await env.approve(admin("bob", REGULATED), REGULATED, again)
    assert len(await env.reads(REGULATED)) == 1


async def test_a_waiting_entry_is_counted_once_and_an_approved_one_isnt_approved_again(env):
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED)
    with pytest.raises(AlreadyListedError):
        await env.add(admin("alice", REGULATED), REGULATED)
    await env.approve(admin("bob", REGULATED), REGULATED, entry)
    with pytest.raises(KnownPayeeNotPendingError):
        await env.approve(admin("carol", REGULATED), REGULATED, entry)


async def test_a_removal_takes_one_person_even_where_two_are_needed(env):
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED)
    await env.approve(admin("bob", REGULATED), REGULATED, entry)
    await env.remove(admin("alice", REGULATED), REGULATED, entry)  # even the one who added it
    assert await env.reads(REGULATED) == frozenset()
    waiting, _ = await env.add(admin("alice", REGULATED), REGULATED, payee=SECOND)
    await env.remove(admin("bob", REGULATED), REGULATED, waiting)  # a pending one is withdrawn
    with pytest.raises(KnownPayeeNotFoundError):
        await env.approve(admin("carol", REGULATED), REGULATED, waiting)


async def test_an_approval_that_isnt_an_entry_is_not_found(env):
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED)
    await env.remove(admin("alice", REGULATED), REGULATED, entry)
    with pytest.raises(KnownPayeeNotFoundError):
        await env.approve(admin("bob", REGULATED), REGULATED, entry)


# --------------------------------------------------------------------------- limits and tenants


async def test_the_list_holds_no_more_than_its_limit_and_a_lapsed_entry_counts_for_nothing(
    env, monkeypatch
):
    monkeypatch.setattr(module, "MAX_ENTRIES", 2)
    from guardrail_engine.store.adapters import postgres_known_payees as pg

    monkeypatch.setattr(pg, "MAX_ENTRIES", 2)
    await env.add(admin("alice", REGULATED), REGULATED, payee=IBAN)
    await env.add(admin("alice", REGULATED), REGULATED, payee=SECOND)
    with pytest.raises(KnownPayeesFullError):
        await env.add(admin("alice", REGULATED), REGULATED, payee=THIRD)
    env.clock.forward(hours=73)  # both lapsed
    await env.add(admin("alice", REGULATED), REGULATED, payee=THIRD)
    await env.add(admin("alice", PLAIN), PLAIN)  # another tenant has its own list


async def test_one_tenants_entries_are_never_another(env):
    mine, _ = await env.add(admin("alice", PLAIN), PLAIN)
    assert await env.reads(REGULATED) == frozenset()
    assert await env.listed(admin("bob", REGULATED), REGULATED) == []
    with pytest.raises(KnownPayeeNotFoundError):
        await env.remove(admin("bob", REGULATED), REGULATED, mine)
    assert len(await env.reads(PLAIN)) == 1


async def test_an_entry_written_under_another_key_is_not_read(env):
    await env.add(admin("alice", PLAIN), PLAIN)
    assert await env.reads(PLAIN, key=OTHER_KEY) == frozenset()


async def test_a_view_of_one_tenant_cant_be_used_for_another(env):
    from guardrail_engine.store.port import ScopeMismatchError

    _entry, _ = await env.add(admin("alice", PLAIN), PLAIN)
    view = env.store.scoped(issue_scope(PLAIN))
    with pytest.raises(ScopeMismatchError):
        await view.entries(REGULATED)
    with pytest.raises(ScopeMismatchError):
        await view.hashes(issue_scope(REGULATED), payee_key_check(KEY))


async def test_without_a_payee_key_every_write_is_refused(env):
    keyless = KnownPayeeService(env.store, profiles(), payee_key=None, clock=env.clock)
    who_ = admin("alice", PLAIN)
    with pytest.raises(KnownPayeesUnavailableError):
        await keyless.add(
            await env.decision(who_, ADD, PLAIN), who_, json.dumps({"payee": IBAN}).encode()
        )


def test_a_key_that_is_too_short_is_refused():
    with pytest.raises(ValueError, match="at least"):
        KnownPayeeService(InMemoryKnownPayeeStore(), profiles(), payee_key=b"short")


async def test_a_decision_made_for_another_route_is_refused(env):
    who_ = admin("alice", PLAIN)
    with pytest.raises(DecisionError):
        await env.service.add(await env.decision(who_, LIST, PLAIN), who_, b"{}")


# --------------------------------------------------------------------------- what the guard reads


class Counting:
    def __init__(self, source) -> None:
        self.source, self.calls, self.down = source, 0, False

    async def hashes(self, scope, key_check):
        self.calls += 1
        if self.down:
            raise ConnectionError("down")
        return await self.source.scoped(scope).hashes(scope, key_check)


class Now:
    now = 100.0

    def __call__(self):
        return self.now


async def test_the_guard_reads_a_tenants_list_once_a_while_and_after_a_change(env):
    source, now = Counting(env.store), Now()
    cache = CachedKnownPayees(source, KEY, ttl_s=15.0, clock=now)
    scope = issue_scope(PLAIN)
    assert await cache.hashes(scope) == frozenset()
    entry, _ = await env.add(admin("alice", PLAIN), PLAIN)
    assert await cache.hashes(scope) == frozenset() and source.calls == 1  # still held
    now.now += 16
    assert len(await cache.hashes(scope)) == 1 and source.calls == 2
    await env.remove(admin("alice", PLAIN), PLAIN, entry)
    assert len(await cache.hashes(scope)) == 1  # until it is told, or the time runs out
    cache.forget(PLAIN)
    assert await cache.hashes(scope) == frozenset()


async def test_a_list_that_cant_be_read_is_empty_and_tried_again_soon(env):
    source, now = Counting(env.store), Now()
    cache = CachedKnownPayees(source, KEY, ttl_s=15.0, clock=now)
    await env.add(admin("alice", PLAIN), PLAIN)
    scope = issue_scope(PLAIN)
    source.down = True
    assert await cache.hashes(scope) == frozenset()
    assert await cache.hashes(scope) == frozenset() and source.calls == 1  # not asked again at once
    source.down = False
    now.now += FAILURE_TTL_S + 0.1
    assert len(await cache.hashes(scope)) == 1


def test_a_cache_needs_a_positive_time():
    with pytest.raises(ValueError):
        CachedKnownPayees(Counting(InMemoryKnownPayeeStore()), KEY, ttl_s=0)


def test_the_cache_does_not_print_its_key():
    assert KEY.decode() not in repr(CachedKnownPayees(Counting(InMemoryKnownPayeeStore()), KEY))
    assert timedelta(hours=72) == PENDING_TTL


def test_the_authorizer_has_the_routes_and_their_roles():
    from guardrail_engine.authz.model import ENDPOINTS

    found = {(e.method, e.route): e.required for e in ENDPOINTS}
    assert found[LIST] is Role.VIEWER
    assert found[ADD] is found[APPROVE] is found[REMOVE] is Role.GUARDRAIL_ADMIN


# --------------------------------------------------------------------------- the database itself


@pytest.fixture
def pg_only(env):
    if env.kind != "postgres":
        pytest.skip("this is the database's own rule")
    return env


async def _owner_run(pg_env, sql, tenant, *args):
    async with pg_env.pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT set_config('app.tenant_id', $1, true)", tenant)
        return await conn.execute(sql, *args)


async def test_the_database_refuses_what_the_service_never_does(pg_only, pg_env):
    import asyncpg

    entry, _ = await pg_only.add(admin("alice", REGULATED), REGULATED)
    refused = (
        asyncpg.RaiseError,
        asyncpg.CheckViolationError,
        asyncpg.exceptions.RestrictViolationError,
    )
    for sql in (
        "UPDATE tenant_known_payees SET payee_hash = repeat('0', 64) WHERE id = $1",
        "UPDATE tenant_known_payees SET label = 'other' WHERE id = $1",
        "UPDATE tenant_known_payees SET status = 'active' WHERE id = $1",  # no approver
        "UPDATE tenant_known_payees SET status = 'active', approved_by = added_by, "
        "approved_at = now(), expires_at = NULL WHERE id = $1",  # the adder itself
    ):
        with pytest.raises(refused):
            await _owner_run(pg_env, sql, REGULATED, entry.id)
    with pytest.raises(refused):
        await _owner_run(pg_env, "TRUNCATE tenant_known_payees", REGULATED)
    for table in ("tenant_known_payee_audit",):
        with pytest.raises(refused):
            await _owner_run(pg_env, f"DELETE FROM {table}", REGULATED)
        with pytest.raises(refused):
            await _owner_run(pg_env, f"UPDATE {table} SET hint = 'x'", REGULATED)


async def test_the_service_role_can_do_nothing_but_what_it_is_granted(pg_only):
    import asyncpg

    entry, _ = await pg_only.add(admin("alice", REGULATED), REGULATED)
    pool = pg_only.store._pool
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT set_config('app.tenant_id', $1, true)", REGULATED)
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("UPDATE tenant_known_payees SET label = 'x' WHERE id = $1", entry.id)
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT set_config('app.tenant_id', $1, true)", REGULATED)
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("DELETE FROM tenant_known_payee_audit")


async def test_one_tenants_connection_sees_none_of_anothers_rows(pg_only):
    await pg_only.add(admin("alice", PLAIN), PLAIN)
    pool = pg_only.store._pool
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT set_config('app.tenant_id', $1, true)", REGULATED)
        assert await conn.fetchval("SELECT count(*) FROM tenant_known_payees") == 0
        assert await conn.fetchval("SELECT count(*) FROM tenant_known_payee_audit") == 0


async def test_two_at_once_on_a_full_list_let_exactly_one_in(pg_only, monkeypatch):
    import asyncio

    from guardrail_engine.store.adapters import postgres_known_payees as pg

    monkeypatch.setattr(pg, "MAX_ENTRIES", 1)
    results = await asyncio.gather(
        pg_only.add(admin("alice", PLAIN), PLAIN, payee=IBAN),
        pg_only.add(admin("alice", PLAIN), PLAIN, payee=SECOND),
        return_exceptions=True,
    )
    assert sum(isinstance(r, KnownPayeesFullError) for r in results) == 1
    assert len(await pg_only.reads(PLAIN)) == 1


async def test_two_approvals_at_once_make_one_entry_active_once(pg_only):
    import asyncio

    entry, _ = await pg_only.add(admin("alice", REGULATED), REGULATED)
    results = await asyncio.gather(
        pg_only.approve(admin("bob", REGULATED), REGULATED, entry),
        pg_only.approve(admin("carol", REGULATED), REGULATED, entry),
        return_exceptions=True,
    )
    assert sum(isinstance(r, KnownPayeeNotPendingError) for r in results) == 1
    assert [e.action for e in await pg_only.events(REGULATED)].count("approved") == 1


async def test_an_add_waits_for_the_lists_lock(pg_only, pg_env):
    """The count that bounds the list and the entry are one step: another write holding the lock
    makes an add wait."""
    import asyncio

    async with pg_env.pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", "known_payees:" + PLAIN)
        adding = asyncio.ensure_future(pg_only.add(admin("alice", PLAIN), PLAIN))
        await asyncio.sleep(0.4)
        assert not adding.done(), "the add went on without the lock"
    await asyncio.wait_for(adding, 5)


# --------------------------------------------------------------------------- the approver types it


async def test_the_second_person_approves_only_the_payee_they_type(env):
    """The entry shows an approver four characters, which an admin could match to an account of
    their own. So the approver types the account from their own records, and it has to be the
    entry's."""
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED, label="our supplier")
    other = "GB82WEST12345698766819"  # the same last four characters, another account
    assert other[-4:] == IBAN[-4:] and other != IBAN
    with pytest.raises(KnownPayeeMismatchError):
        await env.approve(admin("bob", REGULATED), REGULATED, entry, payee=other)
    assert await env.reads(REGULATED) == frozenset()
    with pytest.raises(KnownPayeeMismatchError):
        await env.approve(admin("bob", REGULATED), REGULATED, entry, payee="Acme Corp")
    _, status = await env.approve(admin("bob", REGULATED), REGULATED, entry, payee=IBAN)
    assert status == "active" and len(await env.reads(REGULATED)) == 1


@pytest.mark.parametrize("written", ["gb29 nwbk 6016 1331 9268 19", " GB29NWBK60161331926819 "])
async def test_the_same_account_written_another_way_is_approved(env, written):
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED)
    await env.approve(admin("bob", REGULATED), REGULATED, entry, payee=written)
    assert len(await env.reads(REGULATED)) == 1


async def test_a_refused_approval_is_in_the_trail_with_the_hint_only_and_changes_nothing(env):
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED)
    with pytest.raises(KnownPayeeMismatchError):
        await env.approve(admin("bob", REGULATED), REGULATED, entry, payee=SECOND)
    events = await env.events(REGULATED)
    assert [(e.action, e.entry_id, e.hint) for e in events] == [
        ("added", entry.id, "6819"),
        ("refused", entry.id, "6819"),
    ]
    assert events[1].actor.endswith("#bob")
    shown = repr(events)
    for secret in (IBAN, SECOND, normalise_payee(SECOND)):
        assert secret not in shown
    [(held, status, _)] = await env.listed(admin("bob", REGULATED), REGULATED)
    assert (held.status, status) == ("pending", "pending")  # still waiting; a right one works
    await env.approve(admin("bob", REGULATED), REGULATED, entry)


async def test_what_is_typed_is_checked_after_who_may_approve(env):
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED)
    with pytest.raises(SelfApprovalError):  # the adder, with the right payee or a wrong one
        await env.approve(admin("alice", REGULATED), REGULATED, entry, payee=SECOND)
    with pytest.raises(OperatorApprovalError):
        await env.approve(
            who("ops", REGULATED, Role.GUARDRAIL_ADMIN, operator=True), REGULATED, entry, SECOND
        )
    assert [e.action for e in await env.events(REGULATED)] == ["added"], "no refusal was written"


@pytest.mark.parametrize(
    "body",
    [b"", b"{}", b"[]", b'{"payee": 5}', b'{"payee": ""}', b'{"payee": "x", "other": 1}'],
)
async def test_the_approval_has_to_carry_the_payee(env, body):
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED)
    who_ = admin("bob", REGULATED)
    with pytest.raises(DraftInvalidError):
        await env.service.approve(
            await env.decision(who_, APPROVE, REGULATED), who_, entry.id, body
        )
    assert await env.reads(REGULATED) == frozenset()


async def test_an_entry_under_another_key_cant_be_approved_by_typing_its_payee(env):
    entry, _ = await env.add(admin("alice", REGULATED), REGULATED)
    changed = KnownPayeeService(env.store, profiles(), payee_key=OTHER_KEY, clock=env.clock)
    who_ = admin("bob", REGULATED)
    body = json.dumps({"payee": IBAN}).encode()
    with pytest.raises(KnownPayeeMismatchError):
        await changed.approve(await env.decision(who_, APPROVE, REGULATED), who_, entry.id, body)


async def test_the_list_marks_an_entry_that_counts_and_one_that_cant(env):
    await env.add(admin("alice", PLAIN), PLAIN)
    await env.add(admin("alice", REGULATED), REGULATED)
    [(_, _, counts)] = await env.listed(admin("alice", PLAIN), PLAIN)
    assert counts is True
    [(_, status, counts)] = await env.listed(admin("alice", REGULATED), REGULATED)
    assert (status, counts) == ("pending", False)
    changed = KnownPayeeService(env.store, profiles(), payee_key=OTHER_KEY, clock=env.clock)
    who_ = admin("alice", PLAIN)
    [(_, status, counts)] = await changed.list_entries(await env.decision(who_, LIST, PLAIN))
    assert (status, counts) == ("active", False), "listed, and counted for nothing"
    keyless = KnownPayeeService(env.store, profiles(), payee_key=None, clock=env.clock)
    [(_, _, counts)] = await keyless.list_entries(await env.decision(who_, LIST, PLAIN))
    assert counts is False


async def test_a_long_lapsed_pending_entry_is_not_listed_and_the_next_add_sweeps_it(env):
    await env.add(admin("alice", REGULATED), REGULATED, payee=IBAN)
    env.clock.forward(hours=73)
    assert [s for _, s, _ in await env.listed(admin("bob", REGULATED), REGULATED)] == ["expired"]
    env.clock.forward(days=7)
    assert await env.listed(admin("bob", REGULATED), REGULATED) == []
    rows = await env.store.scoped(issue_scope(REGULATED)).entries(REGULATED)
    assert len(rows) == 1, "still stored until an add"
    await env.add(admin("alice", REGULATED), REGULATED, payee=SECOND)
    rows = await env.store.scoped(issue_scope(REGULATED)).entries(REGULATED)
    assert [r.hint for r in rows] == [SECOND[-4:]]
