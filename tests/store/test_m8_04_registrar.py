"""M8-04 step 5: a tenant's administrators registering, changing and cutting off their agents.
Every case runs on the in-memory store and, with ``GUARDRAIL_TEST_PG_DSN``, on Postgres, with
the service connected as its own role.

**The rule the fault cases hold:** whatever may work at the authorization server is listed in the
registry, which is the list an approver reads; and the issuer takes an agent as enabled only after
the server has answered."""

from __future__ import annotations

import json

import pytest
from registrar_env import (
    OPTED_IN,
    OTHER,
    PLAIN,
    REGULATED,
    ROUTE_NAMES,
    TENANTS,
    Registrar,
    person,
    public_jwk,
    thumbprint,
)
from test_m8_04_agent_registry import _role_pool

from guardrail_engine.admin import agents as routes
from guardrail_engine.admin.agent_profiles import AgentProfileChecks
from guardrail_engine.admin.agents import (
    AgentBusyError,
    AgentLimitError,
    AgentUnknownError,
    ApprovalMismatchError,
    AuthorityUnavailableError,
    ChangeClosedError,
    ChangeExpiredError,
    ChangeStaleError,
    ChangeUnknownError,
    KeyUnknownError,
)
from guardrail_engine.admin.approvals import (
    InvalidApprovalCursorError,
    InvalidApprovalQueryError,
    OperatorApprovalError,
    SelfApprovalError,
    ServiceAccountApprovalError,
    ServiceAccountRequestError,
)
from guardrail_engine.admin.service import DraftInvalidError
from guardrail_engine.authz.model import Role
from guardrail_engine.policy import parse_bundle
from guardrail_engine.registrar.memory import InMemoryRegistrarStore
from guardrail_engine.tenant_scope import issue_scope

TWO_PEOPLE = (REGULATED, OPTED_IN)


class Flaky:
    """A store whose named operations fail while ``failing`` holds their names. ``first`` runs
    something once, just before a named operation: someone else getting there between the
    service's read and its write."""

    def __init__(self, store) -> None:
        self.real, self.failing, self.first = store, set(), {}

    def shares_publish_lock(self, lifecycle):
        return self.real.shares_publish_lock(lifecycle)

    def scoped_for_registrar(self, scope):
        scoped, flaky = self.real.scoped_for_registrar(scope), self

        class Scoped:
            def __getattr__(self, name):
                real = getattr(scoped, name)

                async def run(*args, **kwargs):
                    if name in flaky.failing:
                        raise ConnectionError("the registry is down")
                    if (meanwhile := flaky.first.pop(name, None)) is not None:
                        await meanwhile()
                    return await real(*args, **kwargs)

                return run

        return Scoped()


@pytest.fixture
async def pg_registrar(pg_env):
    from guardrail_engine.registrar.adapters.postgres import PostgresRegistrarStore
    from guardrail_engine.store.adapters.postgres import apply_app_role_grants

    app_role, app = await _role_pool(pg_env, "m804r_app", apply_app_role_grants)
    op_role, operator = await _role_pool(pg_env, "m804r_op", apply_app_role_grants)
    try:
        yield PostgresRegistrarStore(app, operator)
    finally:
        for pool in (app, operator):
            await pool.close()
        for role in (app_role, op_role):
            await pg_env.pool.execute(f'DROP OWNED BY "{role}"')
            await pg_env.pool.execute(f'DROP ROLE "{role}"')


@pytest.fixture(params=["memory", "postgres"])
def env(request):
    postgres = None
    if request.param == "memory":
        store = InMemoryRegistrarStore()
    else:
        postgres = request.getfixturevalue("pg_env")
        store = request.getfixturevalue("pg_registrar")
    flaky = Flaky(store)
    made = Registrar(flaky)
    made.flaky, made.postgres = flaky, postgres
    made.authority.watch = lambda: listed_covers_live(made)
    return made


async def listed_covers_live(env: Registrar) -> None:
    """Every key that works at the authorization server is on the registry's list."""
    for tenant in TENANTS:
        records = await env.flaky.real.scoped_for_registrar(issue_scope(tenant)).records()
        for record in records:
            live = env.authority.live_keys(record.registration.client_id)
            unlisted = live - set(record.thumbprints())
            assert not unlisted, f"live at the server and not listed: {unlisted}"


def amy(tenant):
    return person("amy", tenant)


def bo(tenant):
    return person("bo", tenant)


OPERATOR = person("ops", PLAIN, Role.GUARDRAIL_ADMIN, operator=True)


async def registered(env, tenant=PLAIN, caller="model", key=None):
    """An agent that is registered and enabled, approved by a second person if need be."""
    key = key or public_jwk()
    outcome = await env.register(amy(tenant), tenant, caller=caller, key=key)
    if outcome.change is not None:
        return await env.approve(bo(tenant), tenant, outcome.change), key
    return outcome.agent, key


def at_server(env, agent):
    return env.authority.clients.get(agent.registration.client_id)


# --------------------------------------------------------------------------- registering


async def test_a_model_agent_is_registered_and_enabled_at_once(env):
    key = public_jwk()
    outcome = await env.register(amy(REGULATED), REGULATED, key=key)
    agent = outcome.agent
    assert outcome.change is None
    assert agent.registration.enabled and not agent.unfinished
    assert agent.registration.client_id == "mute-" + agent.agent_id
    held = at_server(env, agent)
    assert (held.tenant_id, held.agent_id, held.caller, held.enabled) == (
        REGULATED,
        agent.agent_id,
        "model",
        True,
    )
    assert [k.thumbprint for k in held.keys] == [thumbprint(key)]
    events = await env.events(REGULATED)
    assert [(e.action, e.enabled) for e in events] == [("registered", False), ("enabled", True)]
    for event in events:
        assert (event.actor, event.agent_id, event.caller) == (
            amy(REGULATED).actor,
            agent.agent_id,
            "model",
        )
        assert event.thumbprints == (thumbprint(key),)


async def test_a_host_only_agent_needs_nobody_where_publishes_need_one_person(env):
    outcome = await env.register(amy(PLAIN), PLAIN, caller="host-only")
    assert outcome.agent is not None and outcome.agent.registration.enabled


@pytest.mark.parametrize("tenant", TWO_PEOPLE)
async def test_a_host_only_agent_waits_for_a_second_person_and_nothing_exists_until_then(
    env, tenant
):
    key = public_jwk()
    outcome = await env.register(amy(tenant), tenant, caller="host-only", key=key, name="payer")
    change = outcome.change
    assert outcome.agent is None and change.kind == "register"
    assert (change.caller, change.thumbprints, change.name) == (
        "host-only",
        (thumbprint(key),),
        "payer",
    )
    assert env.authority.calls == [] and await env.record(tenant, change.agent_id) is None
    agent = await env.approve(bo(tenant), tenant, change)
    assert agent.registration.enabled and agent.caller == "host-only" and agent.name == "payer"
    assert at_server(env, agent).enabled
    events = await env.events(tenant)
    assert [(e.action, e.actor) for e in events] == [
        ("change_requested", amy(tenant).actor),
        ("change_approved", bo(tenant).actor),
        ("registered", bo(tenant).actor),
        ("enabled", bo(tenant).actor),
    ]
    assert all(e.thumbprints == (thumbprint(key),) for e in events)
    assert all(e.caller == "host-only" for e in events)
    assert {e.change_id for e in events[:3]} == {change.id}


# --------------------------------------------------------------------------- the second person


@pytest.mark.parametrize(
    ("who", "error"),
    [
        (amy(REGULATED), SelfApprovalError),
        (OPERATOR, OperatorApprovalError),
        (person("bot", REGULATED, machine=True), ServiceAccountApprovalError),
    ],
    ids=["who asked", "a platform operator", "a service account"],
)
async def test_who_may_not_be_the_second_person(env, who, error):
    change = (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change
    with pytest.raises(error):
        await env.approve(who, REGULATED, change)
    assert env.authority.calls == []
    assert (await changes(env, REGULATED))[0].status == "pending"
    assert (await env.approve(bo(REGULATED), REGULATED, change)).registration.enabled


async def test_a_machine_cannot_be_the_one_who_asks_either(env):
    with pytest.raises(ServiceAccountRequestError):
        await env.register(person("bot", REGULATED, machine=True), REGULATED, caller="host-only")
    assert await changes(env, REGULATED) == ()
    # where nothing waits for a second person, a machine with the role may register
    made = await env.register(person("bot", PLAIN, machine=True), PLAIN, caller="host-only")
    assert made.agent.registration.enabled


async def test_the_operator_waits_like_anyone_and_a_tenant_admin_approves(env):
    outcome = await env.register(OPERATOR, REGULATED, caller="host-only")
    assert outcome.change is not None and env.authority.calls == []
    agent = await env.approve(bo(REGULATED), REGULATED, outcome.change)
    assert agent.registration.enabled
    [asked, approved, *_] = await env.events(REGULATED)
    assert (asked.platform_operator, asked.cross_tenant) == (True, True)
    assert (approved.platform_operator, approved.cross_tenant) == (False, False)


@pytest.mark.parametrize("route", ROUTE_NAMES)
async def test_an_administrator_of_another_tenant_gets_nowhere(env, route):
    outsider = person("mallory", OTHER, Role.GUARDRAIL_ADMIN)
    decision = await env.authorizer.authorize(
        outsider, *getattr(routes, route), tenant_id=REGULATED
    )
    assert (decision.allowed, decision.reason) == (False, "tenant_mismatch")


async def test_another_tenants_agent_and_change_are_unknown_under_ones_own_tenant(env):
    agent, _ = await registered(env, PLAIN)
    change = (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change
    mallory = person("mallory", OTHER)
    for name in ("disable", "enable", "sync"):
        with pytest.raises(AgentUnknownError):
            await env.call(name, mallory, OTHER, agent.agent_id)
    with pytest.raises(AgentUnknownError):
        await env.call("remove_key", mallory, OTHER, agent.agent_id, agent.thumbprints()[0])
    with pytest.raises(AgentUnknownError):
        await env.add_key(mallory, OTHER, agent.agent_id, public_jwk())
    with pytest.raises(ChangeUnknownError):
        await env.approve(person("eve", OTHER), OTHER, change)
    assert await env.call("list_agents", mallory, OTHER) == []
    assert (await env.record(PLAIN, agent.agent_id)).registration.enabled


# --------------------------------------------------------------------------- what is approved


@pytest.mark.parametrize(
    "named",
    [
        {"agent_id": "ag_someoneelse"},
        {"caller": "model"},
        {"keys": []},
        {"keys": "all"},
        {"keys": [1]},
        {"keys": [thumbprint(public_jwk())]},
    ],
    ids=lambda n: f"{next(iter(n))}={str(next(iter(n.values())))[:10]}",
)
async def test_an_approval_that_names_something_else_approves_nothing(env, named):
    change = (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change
    with pytest.raises(ApprovalMismatchError):
        await env.approve(bo(REGULATED), REGULATED, change, **named)
    assert env.authority.calls == []
    assert (await env.approve(bo(REGULATED), REGULATED, change)).registration.enabled


async def test_an_approver_must_name_a_key_slipped_in_while_the_agent_was_a_model_one(env):
    """The way past a second person that naming only a new key would leave open: one admin adds
    their own key to a model agent, which needs nobody, and asks a colleague to approve making
    it host-only."""
    agent, theirs = await registered(env, REGULATED, "model")
    slipped_in = public_jwk()
    added = await env.add_key(amy(REGULATED), REGULATED, agent.agent_id, slipped_in)
    assert added.agent is not None  # at once: a model agent's key needs nobody
    change = (await env.set_caller(amy(REGULATED), REGULATED, agent.agent_id, "host-only")).change
    assert set(change.thumbprints) == {thumbprint(theirs), thumbprint(slipped_in)}
    with pytest.raises(ApprovalMismatchError):  # the colleague who expects the agent's one key
        await env.approve(bo(REGULATED), REGULATED, change, keys=[thumbprint(theirs)])
    assert (await env.record(REGULATED, agent.agent_id)).caller == "model"
    assert at_server(env, agent).caller == "model"


async def host_only(env, tenant=REGULATED):
    agent, key = await registered(env, tenant, "host-only")
    return agent, key


async def ask_each_way_in(env, kind):
    """A pending change of each kind, on an agent in the state that makes it one."""
    who = amy(REGULATED)
    if kind == "set_caller":
        agent, _ = await registered(env, REGULATED, "model")
        outcome = await env.set_caller(who, REGULATED, agent.agent_id, "host-only")
    else:
        agent, _ = await host_only(env)
        if kind == "enable":
            agent = await env.call("disable", who, REGULATED, agent.agent_id)
            outcome = await env.call("enable", who, REGULATED, agent.agent_id)
        else:
            outcome = await env.add_key(who, REGULATED, agent.agent_id, public_jwk())
    return agent, outcome


@pytest.mark.parametrize("kind", ["set_caller", "add_key", "enable"])
async def test_each_way_in_for_a_host_only_agent_waits_and_changes_nothing_meanwhile(env, kind):
    agent, outcome = await ask_each_way_in(env, kind)
    change = outcome.change
    assert outcome.agent is None and (change.kind, change.caller) == (kind, "host-only")
    before = await env.record(REGULATED, agent.agent_id)
    held, calls = at_server(env, agent), len(env.authority.calls)
    expected = set(before.thumbprints()) | (
        {change.new_key.thumbprint} if change.new_key else set()
    )
    assert set(change.thumbprints) == expected, "every key that may then work"
    done = await env.approve(bo(REGULATED), REGULATED, change)
    assert len(env.authority.calls) == calls + 1
    assert done.caller == "host-only" and set(done.thumbprints()) == expected
    assert done.registration.enabled
    assert at_server(env, agent).version > held.version
    actions = [e.action for e in await env.events(REGULATED) if e.change_id == change.id]
    assert actions[:2] == ["change_requested", "change_approved"]


async def change_something(env, agent, how):
    who = person("carol", REGULATED)
    if how == "a key removed":
        await env.call("remove_key", who, REGULATED, agent.agent_id, agent.thumbprints()[0])
    elif how == "disabled":
        record = await env.record(REGULATED, agent.agent_id)
        if record.registration.enabled:
            await env.call("disable", who, REGULATED, agent.agent_id)
        else:
            await env.call("remove_key", who, REGULATED, agent.agent_id, agent.thumbprints()[0])
    else:
        record = await env.record(REGULATED, agent.agent_id)
        if record.caller == "model":
            await env.add_key(who, REGULATED, agent.agent_id, public_jwk())
        else:
            await env.set_caller(who, REGULATED, agent.agent_id, "model")


@pytest.mark.parametrize("how", ["a key removed", "disabled", "another change"])
@pytest.mark.parametrize("kind", ["set_caller", "add_key", "enable"])
async def test_any_change_to_the_agent_makes_a_waiting_request_stale(env, kind, how):
    agent, outcome = await ask_each_way_in(env, kind)
    await change_something(env, agent, how)
    before = await env.record(REGULATED, agent.agent_id)
    calls = len(env.authority.calls)
    with pytest.raises(ChangeStaleError):
        await env.approve(bo(REGULATED), REGULATED, outcome.change)
    assert await env.record(REGULATED, agent.agent_id) == before
    assert len(env.authority.calls) == calls
    with pytest.raises(ChangeClosedError):
        await env.approve(bo(REGULATED), REGULATED, outcome.change)
    statuses = {c.id: c.status for c in await changes(env, REGULATED)}
    assert statuses[outcome.change.id] == "cancelled"


async def test_keys_added_or_left_while_disabled_are_all_named_to_re_enable(env):
    agent, first = await host_only(env)
    who = amy(REGULATED)
    await env.call("disable", who, REGULATED, agent.agent_id)
    # a key for a disabled host-only agent is a way in too: it waits
    second = public_jwk()
    waiting = (await env.add_key(who, REGULATED, agent.agent_id, second)).change
    assert waiting.kind == "add_key"
    added = await env.approve(bo(REGULATED), REGULATED, waiting)
    assert not added.registration.enabled and not at_server(env, agent).enabled
    assert set(added.thumbprints()) == {thumbprint(first), thumbprint(second)}
    # asked to re-enable, both are named, the one left in place and the one added
    again = (await env.call("enable", who, REGULATED, agent.agent_id)).change
    assert set(again.thumbprints) == {thumbprint(first), thumbprint(second)}
    with pytest.raises(ApprovalMismatchError):
        await env.approve(bo(REGULATED), REGULATED, again, keys=[thumbprint(second)])
    enabled = await env.approve(bo(REGULATED), REGULATED, again)
    assert enabled.registration.enabled
    # removing one needs nobody, enabled or not
    gone = await env.call("remove_key", who, REGULATED, agent.agent_id, thumbprint(first))
    assert gone.thumbprints() == (thumbprint(second),)


@pytest.mark.parametrize(
    "what", ["disable", "remove_key", "to model", "model key", "enable a model", "sync"]
)
async def test_what_takes_away_and_what_is_for_a_model_agent_applies_at_once(env, what):
    who = amy(REGULATED)
    if what in ("model key", "enable a model"):
        agent, _ = await registered(env, REGULATED, "model")
    else:
        agent, _ = await host_only(env)
    if what == "disable":
        done = await env.call("disable", who, REGULATED, agent.agent_id)
        assert not done.registration.enabled and not at_server(env, agent).enabled
    elif what == "remove_key":
        done = await env.call("remove_key", who, REGULATED, agent.agent_id, agent.thumbprints()[0])
        assert (
            done.thumbprints() == ()
            and env.authority.live_keys(agent.registration.client_id) == set()
        )
    elif what == "to model":
        done = (await env.set_caller(who, REGULATED, agent.agent_id, "model")).agent
        assert done.caller == "model" and at_server(env, agent).caller == "model"
    elif what == "model key":
        done = (await env.add_key(who, REGULATED, agent.agent_id, public_jwk())).agent
        assert len(done.keys) == 2
    elif what == "enable a model":
        await env.call("disable", who, REGULATED, agent.agent_id)
        done = (await env.call("enable", who, REGULATED, agent.agent_id)).agent
        assert done.registration.enabled
    else:
        done = await env.call("sync", who, REGULATED, agent.agent_id)
    assert not done.unfinished
    waiting = [c for c in await changes(env, REGULATED) if c.status == "pending"]
    assert waiting == []


async def test_asking_again_for_what_already_holds_asks_nobody_and_adds_no_event(env):
    agent, key = await host_only(env)
    who = amy(REGULATED)
    events = len(await env.events(REGULATED))
    assert (await env.call("enable", who, REGULATED, agent.agent_id)).agent is not None
    assert (await env.set_caller(who, REGULATED, agent.agent_id, "host-only")).agent is not None
    assert (await env.add_key(who, REGULATED, agent.agent_id, key)).agent is not None
    assert len(await env.events(REGULATED)) == events
    await env.call("disable", who, REGULATED, agent.agent_id)
    await env.call("disable", who, REGULATED, agent.agent_id)
    assert [e.action for e in await env.events(REGULATED)].count("disabled") == 1


async def test_a_request_lasts_72_hours(env):
    change = (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change
    env.clock.forward(hours=72)
    assert (await changes(env, REGULATED))[0].status == "expired"
    with pytest.raises(ChangeExpiredError):
        await env.approve(bo(REGULATED), REGULATED, change)
    with pytest.raises(ChangeClosedError):
        await env.approve(bo(REGULATED), REGULATED, change)
    assert (await env.events(REGULATED))[-1].action == "change_expired"
    assert env.authority.calls == []


async def test_a_cancelled_request_cannot_be_approved(env):
    change = (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change
    await env.call("cancel", bo(REGULATED), REGULATED, change.id)
    for again in ("approve", "cancel"):
        with pytest.raises(ChangeClosedError):
            if again == "approve":
                await env.approve(bo(REGULATED), REGULATED, change)
            else:
                await env.call("cancel", bo(REGULATED), REGULATED, change.id)
    assert (await env.events(REGULATED))[-1].action == "change_cancelled"


async def test_two_approvals_at_once_make_one_change(env):
    change = (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change
    results = await env.concurrently(
        env.approve(bo(REGULATED), REGULATED, change),
        env.approve(person("carol", REGULATED), REGULATED, change),
    )
    failed = [r for r in results if isinstance(r, BaseException)]
    assert len(failed) == 1 and isinstance(failed[0], ChangeClosedError | ChangeStaleError), results
    assert [e.action for e in await env.events(REGULATED)].count("change_approved") == 1
    assert len(await env.call("list_agents", amy(REGULATED), REGULATED)) == 1


# --------------------------------------------------------------------------- faults, in order


@pytest.mark.parametrize("fault", ["refuse", "lost"])
async def test_a_registration_the_server_does_not_answer_lets_nothing_in(env, fault):
    env.authority.next = [fault]
    with pytest.raises(AuthorityUnavailableError) as failed:
        await env.register(amy(PLAIN), PLAIN)
    record = await env.record(PLAIN, failed.value.agent_id)
    assert not record.registration.enabled and record.enabling and record.unfinished
    assert (record.registration.client_id in env.authority.clients) is (fault == "lost")
    await listed_covers_live(env)
    done = await env.call("sync", amy(PLAIN), PLAIN, record.agent_id)
    assert done.registration.enabled and not done.unfinished
    assert [e.action for e in await env.events(PLAIN)] == ["registered", "enabled"]


async def test_the_enable_failing_last_leaves_the_issuer_saying_no(env):
    env.flaky.failing.add("confirm")
    with pytest.raises(ConnectionError):
        await env.register(amy(PLAIN), PLAIN)
    [record] = await env.call("list_agents", amy(PLAIN), PLAIN)
    assert at_server(env, record).enabled  # the server has it
    assert not record.registration.enabled and record.enabling  # the issuer signs nothing
    await listed_covers_live(env)
    env.flaky.failing.clear()
    assert (await env.call("sync", amy(PLAIN), PLAIN, record.agent_id)).registration.enabled


async def test_an_approval_the_server_does_not_answer_needs_no_second_approval(env):
    change = (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change
    env.authority.next = ["refuse"]
    with pytest.raises(AuthorityUnavailableError):
        await env.approve(bo(REGULATED), REGULATED, change)
    record = await env.record(REGULATED, change.agent_id)
    assert not record.registration.enabled and record.enabling
    assert (await changes(env, REGULATED))[0].status == "approved"
    assert (await env.call("sync", amy(REGULATED), REGULATED, record.agent_id)).registration.enabled


async def test_nothing_reaches_the_server_that_the_registry_has_not_written(env):
    agent, _ = await registered(env, PLAIN)
    calls = len(env.authority.calls)
    env.flaky.failing.add("replace")
    for attempt in (
        env.add_key(amy(PLAIN), PLAIN, agent.agent_id, public_jwk()),
        env.call("disable", amy(PLAIN), PLAIN, agent.agent_id),
        env.call("remove_key", amy(PLAIN), PLAIN, agent.agent_id, agent.thumbprints()[0]),
    ):
        with pytest.raises(ConnectionError):
            await attempt
    assert len(env.authority.calls) == calls


@pytest.mark.parametrize("fault", ["refuse", "lost", "late"])
async def test_a_key_listed_whose_send_fails_is_on_the_list_an_approver_reads(env, fault):
    agent, first = await registered(env, REGULATED, "model")
    added = public_jwk()
    env.authority.next = [fault]
    with pytest.raises(AuthorityUnavailableError):
        await env.add_key(amy(REGULATED), REGULATED, agent.agent_id, added)
    await listed_covers_live(env)
    await env.authority.deliver()
    await listed_covers_live(env)
    change = (await env.set_caller(amy(REGULATED), REGULATED, agent.agent_id, "host-only")).change
    assert set(change.thumbprints) == {thumbprint(first), thumbprint(added)}


@pytest.mark.parametrize("fault", ["refuse", "lost", "late"])
async def test_a_removal_the_server_has_not_confirmed_keeps_the_key_listed(env, fault):
    agent, first = await registered(env, REGULATED, "model")
    second = public_jwk()
    await env.add_key(amy(REGULATED), REGULATED, agent.agent_id, second)
    env.authority.next = [fault]
    with pytest.raises(AuthorityUnavailableError):
        await env.call("remove_key", amy(REGULATED), REGULATED, agent.agent_id, thumbprint(second))
    record = await env.record(REGULATED, agent.agent_id)
    assert record.listed(thumbprint(second)).removing
    await listed_covers_live(env)
    change = (await env.set_caller(amy(REGULATED), REGULATED, agent.agent_id, "host-only")).change
    assert thumbprint(second) in change.thumbprints, "it may still work there"
    done = await env.call(
        "remove_key", amy(REGULATED), REGULATED, agent.agent_id, thumbprint(second)
    )
    assert done.thumbprints() == (thumbprint(first),)
    assert env.authority.live_keys(done.registration.client_id) == {thumbprint(first)}
    await env.authority.deliver()  # a late answer to the first try changes nothing
    await listed_covers_live(env)


async def test_a_late_write_cannot_bring_a_removed_key_back(env):
    """A write that timed out is delivered after the key was removed and the removal
    confirmed. The server must refuse it as older, or the key would work again, listed
    nowhere."""
    agent, first = await registered(env, PLAIN)
    second = public_jwk()
    env.authority.next = ["late"]
    with pytest.raises(AuthorityUnavailableError):
        await env.add_key(amy(PLAIN), PLAIN, agent.agent_id, second)
    done = await env.call("remove_key", amy(PLAIN), PLAIN, agent.agent_id, thumbprint(second))
    assert done.thumbprints() == (thumbprint(first),)
    await env.authority.deliver()
    assert env.authority.live_keys(done.registration.client_id) == {thumbprint(first)}
    await listed_covers_live(env)


@pytest.mark.parametrize("fault", ["refuse", "late"])
async def test_a_disable_the_server_misses_still_stops_the_issuer_at_once(env, fault):
    agent, _ = await registered(env, PLAIN)
    env.authority.next = [fault]
    with pytest.raises(AuthorityUnavailableError):
        await env.call("disable", amy(PLAIN), PLAIN, agent.agent_id)
    record = await env.record(PLAIN, agent.agent_id)
    assert not record.registration.enabled and record.unfinished
    assert at_server(env, agent).enabled  # tokens are still issued; none gets a context
    done = await env.call("disable", amy(PLAIN), PLAIN, agent.agent_id)  # again: finishes it
    assert not at_server(env, agent).enabled and not done.unfinished


async def test_a_disable_while_a_change_is_on_its_way_wins(env):
    agent, _ = await registered(env, PLAIN)
    interfered: list[bool] = []

    async def disable_meanwhile(state):
        if not interfered:
            interfered.append(True)
            await env.call("disable", bo(PLAIN), PLAIN, agent.agent_id)

    env.authority.before = disable_meanwhile
    done = (await env.add_key(amy(PLAIN), PLAIN, agent.agent_id, public_jwk())).agent
    assert not done.registration.enabled and not at_server(env, agent).enabled
    assert len(env.authority.live_keys(done.registration.client_id)) == 2


async def test_a_disable_while_an_enable_is_on_its_way_leaves_it_disabled(env):
    interfered: list[str] = []

    async def disable_meanwhile(state):
        if not interfered and state.enabled:
            interfered.append(state.agent_id)
            await env.call("disable", bo(PLAIN), PLAIN, state.agent_id)

    env.authority.before = disable_meanwhile
    outcome = await env.register(amy(PLAIN), PLAIN)
    assert not outcome.agent.registration.enabled and not outcome.agent.enabling
    assert not at_server(env, outcome.agent).enabled


async def test_an_agent_that_keeps_changing_is_reported_busy_never_enabled_blind(env):
    agent, _ = await registered(env, PLAIN)

    async def keep_changing(state):
        env.authority.before = None
        await env.call("disable", bo(PLAIN), PLAIN, agent.agent_id)
        await env.call("enable", bo(PLAIN), PLAIN, agent.agent_id)
        env.authority.before = keep_changing

    env.authority.before = keep_changing
    with pytest.raises(AgentBusyError):
        await env.call("sync", amy(PLAIN), PLAIN, agent.agent_id)


async def test_a_server_that_does_not_answer_is_given_up_on(env):
    import asyncio

    env.service._authority_timeout_s = 0.05

    async def hang(state):
        await asyncio.Event().wait()

    env.authority.before = hang
    with pytest.raises(AuthorityUnavailableError):
        await env.register(amy(PLAIN), PLAIN)


# --------------------------------------------------------------- someone else, in between


@pytest.mark.parametrize("kind", ["set_caller", "add_key", "enable"])
async def test_a_change_made_while_an_approval_is_being_written_makes_it_stale(env, kind):
    agent, outcome = await ask_each_way_in(env, kind)
    key = agent.thumbprints()[0]

    async def remove_meanwhile():
        await env.call("remove_key", person("carol", REGULATED), REGULATED, agent.agent_id, key)

    env.flaky.first["approve_change"] = remove_meanwhile
    with pytest.raises(ChangeStaleError):
        await env.approve(bo(REGULATED), REGULATED, outcome.change)
    record = await env.record(REGULATED, agent.agent_id)
    assert key not in record.thumbprints(), "the removal was not undone"
    assert env.authority.live_keys(record.registration.client_id) == set(record.thumbprints())


async def on_its_way_in(env, how, agent):
    who = amy(PLAIN)
    if how == "add_key":
        return await env.add_key(who, PLAIN, agent.agent_id, public_jwk())
    if how == "set_caller":
        return await env.set_caller(who, PLAIN, agent.agent_id, "host-only")
    return await env.call("enable", who, PLAIN, agent.agent_id)


@pytest.mark.parametrize("how", ["add_key", "set_caller", "enable"])
async def test_what_lets_in_never_writes_over_a_change_it_did_not_see(env, how):
    agent, key = await registered(env, PLAIN)
    if how == "enable":
        await env.call("disable", amy(PLAIN), PLAIN, agent.agent_id)

    async def meanwhile():
        if how == "enable":
            await env.call("remove_key", bo(PLAIN), PLAIN, agent.agent_id, thumbprint(key))
        else:
            await env.call("disable", bo(PLAIN), PLAIN, agent.agent_id)

    env.flaky.first["replace"] = meanwhile
    with pytest.raises(AgentBusyError):
        await on_its_way_in(env, how, agent)
    record = await env.record(PLAIN, agent.agent_id)
    assert not record.registration.enabled and not at_server(env, agent).enabled
    assert (record.caller, len(record.keys)) == ("model", 0 if how == "enable" else 1)


@pytest.mark.parametrize("how", ["disable", "remove_key"])
async def test_what_cuts_off_is_redone_on_the_agent_as_it_has_become(env, how):
    agent, key = await registered(env, PLAIN)
    added = public_jwk()

    async def meanwhile():
        await env.add_key(bo(PLAIN), PLAIN, agent.agent_id, added)

    env.flaky.first["replace"] = meanwhile
    if how == "disable":
        done = await env.call("disable", amy(PLAIN), PLAIN, agent.agent_id)
        assert not done.registration.enabled and len(done.keys) == 2
    else:
        done = await env.call("remove_key", amy(PLAIN), PLAIN, agent.agent_id, thumbprint(key))
        assert done.thumbprints() == (thumbprint(added),)
    assert env.authority.live_keys(done.registration.client_id) == set(done.thumbprints())


async def test_a_confirmation_of_an_older_state_confirms_nothing(env):
    agent, _ = await registered(env, PLAIN)
    await env.call("disable", amy(PLAIN), PLAIN, agent.agent_id)
    env.authority.next = ["refuse"]
    with pytest.raises(AuthorityUnavailableError):
        await env.call("enable", amy(PLAIN), PLAIN, agent.agent_id)

    async def meanwhile():
        await env.call("disable", bo(PLAIN), PLAIN, agent.agent_id)

    env.flaky.first["confirm"] = meanwhile
    done = await env.call("sync", amy(PLAIN), PLAIN, agent.agent_id)
    assert not done.registration.enabled and not at_server(env, agent).enabled


# --------------------------------------------------------------------------- input and limits


@pytest.mark.parametrize(
    "body",
    [
        {"tenant_id": OTHER},
        {"agent_id": "ag_mine"},
        {"client_id": "mine"},
        {"mute_tenant": OTHER},
        {"scope": "admin"},
        {"enabled": True},
    ],
    ids=lambda b: next(iter(b)),
)
async def test_nothing_sent_chooses_a_tenant_an_id_or_a_claim(env, body):
    decision = await env.decision(amy(PLAIN), routes.REGISTER, PLAIN)
    sent = {"name": "a", "caller": "model", "key": public_jwk(), **body}
    with pytest.raises(DraftInvalidError):
        await env.service.register(decision, amy(PLAIN), json.dumps(sent).encode())
    assert env.authority.calls == []


@pytest.mark.parametrize(
    "change",
    [
        {"name": ""},
        {"name": " padded"},
        {"name": "x" * 81},
        {"name": "two\nlines"},
        {"name": "zero​width"},
        {"name": 5},
        {"caller": "both"},
        {"caller": None},
        {"key": "not an object"},
        {"key": {"kty": "oct", "k": "c2VjcmV0"}},
        {"key": {**public_jwk(), "d": "c2VjcmV0LXByaXZhdGU"}},
    ],
    ids=lambda c: f"{next(iter(c))}={str(next(iter(c.values())))[:16]}",
)
async def test_bad_input_is_refused_and_a_private_key_is_never_repeated(env, change):
    decision = await env.decision(amy(PLAIN), routes.REGISTER, PLAIN)
    sent = {"name": "a", "caller": "model", "key": public_jwk(), **change}
    with pytest.raises(DraftInvalidError) as refused:
        await env.service.register(decision, amy(PLAIN), json.dumps(sent).encode())
    assert "c2VjcmV0" not in json.dumps([e.message for e in refused.value.errors])
    assert env.authority.calls == [] and await env.call("list_agents", amy(PLAIN), PLAIN) == []


async def test_an_agent_lists_four_keys_at_most(env):
    agent, _ = await registered(env, PLAIN)
    for _ in range(3):
        await env.add_key(amy(PLAIN), PLAIN, agent.agent_id, public_jwk())
    with pytest.raises(AgentLimitError, match="4 keys"):
        await env.add_key(amy(PLAIN), PLAIN, agent.agent_id, public_jwk())
    with pytest.raises(KeyUnknownError):
        await env.call("remove_key", amy(PLAIN), PLAIN, agent.agent_id, thumbprint(public_jwk()))


async def test_only_so_many_requests_wait_and_expired_ones_do_not_count(env, monkeypatch):
    monkeypatch.setattr("guardrail_engine.admin.agents.MAX_OPEN_CHANGES", 2)
    for _ in range(2):
        await env.register(amy(REGULATED), REGULATED, caller="host-only")
    with pytest.raises(AgentLimitError):
        await env.register(amy(REGULATED), REGULATED, caller="host-only")
    env.clock.forward(hours=73)
    assert (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change


async def test_a_tenant_registers_only_so_many_agents(env, monkeypatch):
    monkeypatch.setattr("guardrail_engine.admin.agents.MAX_AGENTS_PER_TENANT", 2)
    for _ in range(2):
        await registered(env, PLAIN)
    with pytest.raises(AgentLimitError):
        await env.register(amy(PLAIN), PLAIN)


async def test_the_agent_limit_holds_for_registrations_that_waited(env, monkeypatch):
    monkeypatch.setattr("guardrail_engine.admin.agents.MAX_AGENTS_PER_TENANT", 1)
    first, second = [
        (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change for _ in range(2)
    ]
    await env.approve(bo(REGULATED), REGULATED, first)
    with pytest.raises(AgentLimitError):
        await env.approve(bo(REGULATED), REGULATED, second)
    assert len(await env.call("list_agents", amy(REGULATED), REGULATED)) == 1


async def slow_inserts(env, table):
    """On Postgres, hold every insert open: calls that didn't wait for one another would all
    count before any of them was committed."""
    if env.postgres is None:
        return
    await env.postgres.pool.execute(
        "CREATE OR REPLACE FUNCTION slow_insert() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN PERFORM pg_sleep(0.2); RETURN NEW; END $$"
    )
    await env.postgres.pool.execute(
        f"CREATE TRIGGER slow_insert BEFORE INSERT ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION slow_insert()"
    )


def over_the_limit(results) -> int:
    unexpected = [r for r in results if isinstance(r, BaseException)
                  and not isinstance(r, AgentLimitError)]  # fmt: skip
    assert not unexpected, unexpected
    return sum(isinstance(r, AgentLimitError) for r in results)


async def test_registrations_at_once_cannot_pass_the_agent_limit(env, monkeypatch):
    monkeypatch.setattr("guardrail_engine.admin.agents.MAX_AGENTS_PER_TENANT", 3)
    for _ in range(2):
        await registered(env, PLAIN)
    await slow_inserts(env, "agent_registrations")
    results = await env.concurrently(*(env.register(amy(PLAIN), PLAIN) for _ in range(4)))
    assert over_the_limit(results) == 3, results
    assert len(await env.call("list_agents", amy(PLAIN), PLAIN)) == 3


async def test_requests_at_once_cannot_pass_the_limit_on_waiting_ones(env, monkeypatch):
    monkeypatch.setattr("guardrail_engine.admin.agents.MAX_OPEN_CHANGES", 2)
    await slow_inserts(env, "tenant_agent_changes")
    results = await env.concurrently(
        *(env.register(amy(REGULATED), REGULATED, caller="host-only") for _ in range(8))
    )
    assert over_the_limit(results) == 6, results
    assert len(await changes(env, REGULATED)) == 2


async def test_approvals_at_once_cannot_pass_the_agent_limit(env, monkeypatch):
    waiting = [
        (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change for _ in range(4)
    ]
    monkeypatch.setattr("guardrail_engine.admin.agents.MAX_AGENTS_PER_TENANT", 1)
    await slow_inserts(env, "agent_registrations")
    results = await env.concurrently(
        *(env.approve(bo(REGULATED), REGULATED, change) for change in waiting)
    )
    assert over_the_limit(results) == 3, results
    assert len(await env.call("list_agents", amy(REGULATED), REGULATED)) == 1
    left = await changes(env, REGULATED, status="pending")
    assert len(left) == 3, "a request refused for room is still there to approve later"


# --------------------------------------------------------------------------- the list


async def changes(env, tenant, **query):
    return (await env.call_changes(amy(tenant), tenant, **query)).items


async def test_the_requests_are_read_a_page_at_a_time_newest_first(env):
    made = []
    for _ in range(5):
        env.clock.forward(seconds=1)
        made.append((await env.register(amy(REGULATED), REGULATED, caller="host-only")).change)
    newest = [c.id for c in reversed(made)]
    seen, cursor = [], None
    for expected in (2, 2, 1):
        page = await env.call_changes(amy(REGULATED), REGULATED, limit="2", cursor=cursor)
        assert len(page.items) == expected
        seen += [c.id for c in page.items]
        cursor = page.next_cursor
    assert seen == newest and cursor is None
    assert (await env.call_changes(amy(REGULATED), REGULATED, limit="5")).next_cursor is None
    assert (await env.call_changes(amy(PLAIN), PLAIN)).items == ()


async def test_requests_made_in_the_same_instant_are_each_listed_once(env):
    made = {
        (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change.id
        for _ in range(5)
    }
    seen, cursor = [], None
    while True:
        page = await env.call_changes(amy(REGULATED), REGULATED, limit="2", cursor=cursor)
        seen += [c.id for c in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert sorted(seen) == sorted(made)


async def test_the_status_filter_goes_by_the_status_that_is_shown(env):
    async def ask():
        return (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change

    old = await ask()  # will lapse with nobody closing it
    lapsed = await ask()  # will be closed as expired by an approval too late
    env.clock.forward(hours=73)
    with pytest.raises(ChangeExpiredError):
        await env.approve(bo(REGULATED), REGULATED, lapsed)
    approved, cancelled, waiting = await ask(), await ask(), await ask()
    await env.approve(bo(REGULATED), REGULATED, approved)
    await env.call("cancel", bo(REGULATED), REGULATED, cancelled.id)
    wanted = {
        "pending": {waiting.id},
        "approved": {approved.id},
        "cancelled": {cancelled.id},
        "expired": {old.id, lapsed.id},
    }
    for status, ids in wanted.items():
        shown = await changes(env, REGULATED, status=status)
        assert {c.id for c in shown} == ids and {c.status for c in shown} == {status}, status
    assert len(await changes(env, REGULATED)) == 5


@pytest.mark.parametrize(
    ("query", "error"),
    [
        ({"status": "open"}, InvalidApprovalQueryError),
        ({"status": ""}, InvalidApprovalQueryError),
        ({"limit": "0"}, InvalidApprovalQueryError),
        ({"limit": "101"}, InvalidApprovalQueryError),
        ({"limit": "ten"}, InvalidApprovalQueryError),
        ({"cursor": "nonsense"}, InvalidApprovalCursorError),
        ({"cursor": ""}, InvalidApprovalCursorError),
        ({"cursor": "x" * 500}, InvalidApprovalCursorError),
    ],
    ids=str,
)
async def test_a_query_that_cant_be_meant_is_refused(env, query, error):
    with pytest.raises(error):
        await env.call_changes(amy(REGULATED), REGULATED, **query)


async def test_a_page_holds_50_unless_asked(env):
    for _ in range(55):
        change = (await env.register(amy(REGULATED), REGULATED, caller="host-only")).change
        await env.call("cancel", amy(REGULATED), REGULATED, change.id)
    page = await env.call_changes(amy(REGULATED), REGULATED)
    assert len(page.items) == 50 and page.next_cursor is not None


async def test_no_event_ever_holds_an_agents_name(env):
    name = "Priya's refunds helper"
    outcome = await env.register(amy(REGULATED), REGULATED, caller="host-only", name=name)
    agent = await env.approve(bo(REGULATED), REGULATED, outcome.change)
    await env.call("disable", amy(REGULATED), REGULATED, agent.agent_id)
    events = await env.events(REGULATED)
    assert len(events) >= 5 and all(name not in repr(e) and "Priya" not in repr(e) for e in events)


# --------------------------------------------------------------------------- M8-06


async def test_a_publish_with_profiles_reads_the_agents_the_registrar_keeps(env):
    """What a publish checks about agent profiles, over the registrar's real store (and, with a
    database, as the service's role under row-level security)."""
    host = (await registered(env, PLAIN, "host-only"))[0].agent_id
    model = (await registered(env, PLAIN, "model"))[0].agent_id
    elsewhere = (await registered(env, OTHER, "model"))[0].agent_id
    parsed = parse_bundle(
        {
            "schema_version": 3,
            "tenant_id": PLAIN,
            "version": 1,
            "extends": ["platform/floor@1"],
            "run_limits": {"money_calls": {"mode": "enforce", "block_above": 3}},
            "agent_profiles": {
                "unlisted_agents": "tenant_policy",
                "profiles": {"mine": {}},
                "agents": {host: "mine", model: "mine", elsewhere: "mine"},
            },
        }
    )
    checks = AgentProfileChecks(None, registry=env.flaky.real)
    scope = issue_scope(PLAIN)
    [error] = await checks.registration_errors(scope, parsed)
    assert error.path == f"$.agent_profiles.agents.{elsewhere}"
    [warning] = await checks.warnings(scope, parsed)
    assert model in warning and host not in warning and elsewhere not in warning
