"""M8-06 step 2 over the stores: **where publishes need two people, a way in for an agent that any
stored version has loosened waits for the second one;** a registry write and a publish take one
lock; and the publish reads the registry again in the step that spends its approval.

Every case runs in memory and, with ``GUARDRAIL_TEST_PG_DSN``, on Postgres, the registrar's
cases as the service's own role under row-level security."""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from registrar_env import (
    OPTED_IN,
    OTHER,
    PLAIN,
    REGULATED,
    Registrar,
    lifecycle_beside,
    public_jwk,
    thumbprint,
)
from test_m8_04_registrar import amy, bo, env, pg_registrar, registered  # noqa: F401

from guardrail_engine.admin.approvals import (
    Approval,
    ApprovalEvent,
    ApprovalStaleError,
    ApprovalUse,
    ServiceAccountRequestError,
    loosened_snapshot,
    new_approval_id,
)
from guardrail_engine.admin.lifecycle import InMemoryLifecycleStore, RollbackNeedsApprovalError
from guardrail_engine.guard.tenants import TenantProfile, ToolInfo
from guardrail_engine.registrar.adapters.postgres import PostgresRegistrarStore
from guardrail_engine.registrar.memory import InMemoryRegistrarStore
from guardrail_engine.store.adapters.postgres import PostgresLifecycleStore
from guardrail_engine.store.memory import InMemoryPolicyStore
from guardrail_engine.tenant_scope import issue_scope

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))


class Versions:
    """What the in-memory registrar reads of a lifecycle store."""

    in_memory = True

    def __init__(self) -> None:
        self.documents: dict[tuple[str, int], dict] = {}

    def scoped(self, scope):
        documents = self.documents

        class Scoped:
            async def versions(self, tenant):
                return [SimpleNamespace(version=v) for t, v in sorted(documents) if t == tenant]

            async def document(self, tenant, version):
                return documents.get((tenant, version))

        return Scoped()


@pytest.fixture
def made(env):  # noqa: F811
    env.versions = Versions()
    if env.postgres is None:
        env.flaky.real.versions = env.service._lifecycle = env.versions
    return env


WIDE = {"loosens": {"tools": ["pay.send"]}}


def version(tenant, number, agents, **profiles) -> dict:
    return {
        "schema_version": 3,
        "tenant_id": tenant,
        "version": number,
        "extends": ["platform/floor@1"],
        "agent_profiles": {
            "unlisted_agents": "tenant_policy",
            "profiles": profiles or {"wide": WIDE},
            "agents": agents,
        },
    }


async def store(reg, document) -> None:
    """A stored version, as any publish leaves one: active or not."""
    tenant, number = document["tenant_id"], document["version"]
    if reg.postgres is None:
        reg.versions.documents[(tenant, number)] = document
        return
    await reg.postgres.pool.execute(
        "INSERT INTO policy_bundle_versions (tenant_id, version, document, bundle_hash) "
        "VALUES ($1, $2, $3, $4)",
        tenant, number, json.dumps(document, sort_keys=True), "sha256:" + "0" * 64,
    )  # fmt: skip


async def model_agent(reg, tenant):
    return (await registered(reg, tenant, "model"))[0].agent_id


async def way_in(reg, tenant, agent, way):
    """Add a key, or disable and enable again."""
    if way == "enable":
        await reg.call("disable", amy(tenant), tenant, agent)
        return await reg.call("enable", amy(tenant), tenant, agent)
    return await reg.add_key(amy(tenant), tenant, agent, public_jwk())


# --------------------------------------------------------------------------- what waits


@pytest.mark.parametrize("way", ["add_key", "enable"])
@pytest.mark.parametrize("tenant", [REGULATED, OPTED_IN])
async def test_a_loosened_model_agents_way_in_waits_for_a_second_person(made, way, tenant):
    agent = await model_agent(made, tenant)
    await store(made, version(tenant, 1, {agent: "wide"}))
    before = await made.record(tenant, agent)
    sent = len(made.authority.calls)
    outcome = await way_in(made, tenant, agent, way)
    assert outcome.agent is None
    change = outcome.change
    assert (change.kind, change.agent_id, change.caller) == (way, agent, "model")
    waiting = await made.record(tenant, agent)
    assert waiting.thumbprints() == before.thumbprints()
    assert len(made.authority.calls) == sent + (way == "enable"), "only the disable was sent"
    assert len(change.thumbprints) == (2 if way == "add_key" else 1)
    after = await made.approve(bo(tenant), tenant, change)
    assert after.registration.enabled and after.thumbprints() == change.thumbprints


@pytest.mark.parametrize(
    ("case", "waits"),
    [
        ("assigned a profile that loosens", True),
        ("assigned a profile that doesn't", False),
        ("assigned one whose loosens is null", False),
        ("another agent has the loosening", False),
        ("a profile loosens and nobody has it", False),
        ("the word is only in a rule", False),
        ("another tenant's version names the id", False),
        ("no profiles", False),
    ],
)
async def test_what_counts_as_a_loosening(made, case, waits):
    agent = await model_agent(made, REGULATED)
    other = await model_agent(made, REGULATED)
    document = version(REGULATED, 1, {agent: "wide"})
    section = document["agent_profiles"]
    if case == "assigned a profile that doesn't":
        section["profiles"] = {"wide": {"tools": ["pay.send"]}, "spare": WIDE}
    elif case == "assigned one whose loosens is null":
        section["profiles"] = {"wide": {"loosens": None}}
    elif case == "another agent has the loosening":
        section["agents"] = {other: "wide"}
    elif case == "a profile loosens and nobody has it":
        section["agents"] = {}
    elif case == "the word is only in a rule":
        section["profiles"] = {"wide": {}}
        document["rules"] = [{"id": "r", "question": 'Is "loosens" said?'}]
    elif case == "another tenant's version names the id":
        document["tenant_id"] = OTHER
    elif case == "no profiles":
        del document["agent_profiles"]
    await store(made, document)
    outcome = await way_in(made, REGULATED, agent, "add_key")
    assert (outcome.change is not None) is waits, case


async def test_the_operators_change_reads_only_this_tenants_versions(made):
    """The operator's database role sees every tenant's versions (007), so the query names the
    tenant."""
    from registrar_env import person

    agent = await model_agent(made, REGULATED)
    if made.postgres is not None:  # an operator's pool that row-level security doesn't narrow
        from guardrail_engine.registrar.adapters.postgres import PostgresRegistrarStore

        made.flaky.real = PostgresRegistrarStore(made.flaky.real._pool, made.postgres.pool)
        made.service._lifecycle = lifecycle_beside(made.flaky.real)
    await store(made, version(OTHER, 1, {agent: "wide"}))
    operator = person("ops", REGULATED, operator=True)
    assert (await made.add_key(operator, REGULATED, agent, public_jwk())).agent is not None
    await store(made, version(REGULATED, 1, {agent: "wide"}))
    assert (await made.add_key(operator, REGULATED, agent, public_jwk())).change is not None


async def test_any_stored_version_counts_not_only_the_latest(made):
    agent = await model_agent(made, REGULATED)
    await store(made, version(REGULATED, 1, {agent: "wide"}))
    await store(made, version(REGULATED, 2, {agent: "wide"}, wide={}))
    await store(made, version(REGULATED, 3, {}))
    assert (await way_in(made, REGULATED, agent, "add_key")).change is not None


async def test_where_publishes_need_one_person_nothing_waits_until_the_tenant_takes_two(made):
    agent = await model_agent(made, PLAIN)
    await store(made, version(PLAIN, 1, {agent: "wide"}))
    assert (await way_in(made, PLAIN, agent, "add_key")).agent is not None
    assert (await way_in(made, PLAIN, agent, "enable")).agent is not None
    attributes = (await made.directory.get(PLAIN)).attributes
    made.directory._profiles[PLAIN] = TenantProfile.build(
        attributes, "insurance", slug="plainco", require_two_person=True
    )
    assert (await way_in(made, PLAIN, agent, "add_key")).change is not None


async def test_a_machine_cannot_ask_for_a_loosened_agents_key(made):
    from registrar_env import person

    agent = await model_agent(made, REGULATED)
    await store(made, version(REGULATED, 1, {agent: "wide"}))
    machine = person("bot", REGULATED, machine=True)
    with pytest.raises(ServiceAccountRequestError):
        await made.add_key(machine, REGULATED, agent, public_jwk())
    assert len((await made.record(REGULATED, agent)).keys) == 1


async def test_what_takes_away_applies_at_once(made):
    agent = (await registered(made, REGULATED, "host-only"))[0].agent_id
    await store(made, version(REGULATED, 1, {agent: "wide"}))
    spare = public_jwk()
    change = (await made.add_key(amy(REGULATED), REGULATED, agent, spare)).change
    await made.approve(bo(REGULATED), REGULATED, change)
    outcome = await made.set_caller(amy(REGULATED), REGULATED, agent, "model")
    assert outcome.agent.caller == "model"
    await made.call("remove_key", amy(REGULATED), REGULATED, agent, thumbprint(spare))
    off = await made.call("disable", amy(REGULATED), REGULATED, agent)
    assert not off.registration.enabled and len(off.keys) == 1


# --------------------------------------------------------------------------- one lock


def tenant_lock(reg, tenant):
    from guardrail_engine.store.adapters.postgres import PostgresLifecycleStore

    lifecycle = PostgresLifecycleStore(reg.postgres.pool, catalog=None)
    return lifecycle.scoped(issue_scope(tenant)).exclusive(tenant)


async def still_waiting(task) -> bool:
    done, _ = await asyncio.wait([task], timeout=0.4)
    return not done


async def test_a_key_waits_for_a_publish_in_flight_and_then_sees_its_version(made):
    """The publish holds the lock and hasn't committed. The key change waits for it, and reads
    the version it left."""
    if made.postgres is None:
        pytest.skip("one process, and nothing in memory yields between the read and the write")
    agent = await model_agent(made, REGULATED)
    async with tenant_lock(made, REGULATED):
        adding = asyncio.create_task(way_in(made, REGULATED, agent, "add_key"))
        assert await still_waiting(adding)
        await store(made, version(REGULATED, 1, {agent: "wide"}))
    outcome = await asyncio.wait_for(adding, 10)
    assert outcome.change is not None
    assert len((await made.record(REGULATED, agent)).keys) == 1


@pytest.mark.parametrize("write", ["create", "replace", "confirm", "approve_change"])
async def test_each_write_of_an_agent_takes_the_tenants_lock(made, write):
    """Each on the store itself: the service makes more than one write for one request."""
    if made.postgres is None:
        pytest.skip("Postgres only")
    host = (await registered(made, REGULATED, "host-only"))[0].agent_id
    change = (await made.add_key(amy(REGULATED), REGULATED, host, public_jwk())).change
    registry = made.flaky.real.scoped_for_registrar(issue_scope(REGULATED))
    record = await made.record(REGULATED, host)
    changed = replace(record, version=record.version + 1)
    new = replace(
        record,
        registration=replace(
            record.registration, agent_id="ag_brandnew01", client_id="mute-ag_brandnew01",
            enabled=False,
        ),
        enabling=True, version=1, applied_version=0,
    )  # fmt: skip
    writes = {
        "create": lambda: registry.create(new, [], max_agents=500),
        "replace": lambda: registry.replace(changed, expected_version=record.version, events=[]),
        "confirm": lambda: registry.confirm(
            host, version=record.version, actor="i#amy", at=datetime.now(UTC),
            cross_tenant=False, platform_operator=False,
        ),
        "approve_change": lambda: registry.approve_change(
            change.id, approved_by="i#bo", record=changed, expected_version=record.version,
            events=[], max_agents=500,
        ),
    }  # fmt: skip
    async with tenant_lock(made, REGULATED):
        task = asyncio.create_task(writes[write]())
        assert await still_waiting(task), write
    await asyncio.wait_for(task, 10)


async def test_another_tenants_lock_holds_no_write_up(made):
    if made.postgres is None:
        pytest.skip("Postgres only")
    agent = await model_agent(made, REGULATED)
    async with tenant_lock(made, OTHER):
        await asyncio.wait_for(way_in(made, REGULATED, agent, "add_key"), 10)


# --------------------------------------------------------------------------- spending


async def snapshot(reg, tenant, ids):
    records = await reg.flaky.real.scoped_for_registrar(issue_scope(tenant)).records()
    return loosened_snapshot(records, ids)


async def test_the_approvals_store_keeps_the_agents_and_lets_nobody_change_them(made):
    if made.postgres is None:
        pytest.skip("Postgres only")
    import asyncpg

    from guardrail_engine.store.adapters.approval_sql import consume
    from guardrail_engine.store.adapters.postgres import tenant_connection
    from guardrail_engine.store.adapters.postgres_approvals import PostgresApprovalStore

    app = made.flaky.real._pool  # the service's role
    scope = issue_scope(REGULATED)
    approvals = PostgresApprovalStore(app).scoped(scope)
    agents = sorted([await model_agent(made, REGULATED) for _ in range(3)])
    held = await snapshot(made, REGULATED, agents[:2])
    assert [a.agent_id for a in held] == agents[:2]
    now = datetime.now(UTC)
    hashed = "sha256:" + "1" * 64

    async def an_approval():
        approval = Approval(
            id=new_approval_id(), tenant_id=REGULATED, action="publish", draft_hash=hashed,
            version=None, requested_by="i#amy", requested_at=now,
            expires_at=now.replace(year=now.year + 1), loosened=held,
        )  # fmt: skip
        event = ApprovalEvent(now, "i#amy", REGULATED, "requested", approval.id, hashed)
        await approvals.request(REGULATED, approval, event)
        await approvals.approve(
            REGULATED, approval.id, approver="i#bo", at=now, expires_at=approval.expires_at,
            event=ApprovalEvent(now, "i#bo", REGULATED, "approved", approval.id, hashed),
        )  # fmt: skip
        return approval.id

    async def spend(approval_id, ids):
        use = ApprovalUse(
            approval_id, "publish", hashed, None, "i#amy", now, loosened_ids=tuple(ids)
        )
        async with tenant_connection(app, scope) as conn:
            await consume(conn, REGULATED, use)

    first = await an_approval()
    assert (await approvals.get(REGULATED, first)).loosened == held
    changed = "UPDATE tenant_approvals SET loosened_agents = '[]'::jsonb WHERE id = $1"
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        async with tenant_connection(app, scope) as conn:
            await conn.execute(changed, first)
    with pytest.raises(asyncpg.exceptions.RestrictViolationError):
        await made.postgres.pool.execute(changed, first)  # the owner, whom the grant can't hold

    with pytest.raises(ApprovalStaleError):  # one agent fewer than it names
        await spend(first, agents[:1])
    with pytest.raises(ApprovalStaleError):  # one more
        await spend(first, agents)
    await spend(first, [*agents[:2], "ag_nobody"])  # an id the registry doesn't have
    assert (await approvals.get(REGULATED, first)).status == "consumed"

    second = await an_approval()
    await made.add_key(amy(REGULATED), REGULATED, agents[1], public_jwk())
    with pytest.raises(ApprovalStaleError):
        await spend(second, agents[:2])
    assert (await approvals.get(REGULATED, second)).status == "approved"


def test_a_snapshot_is_in_order_whatever_order_the_registry_gives():
    """The approval's and the publish's lists may come from two reads, one of them the
    database's own."""

    def record(agent, *keys):
        return SimpleNamespace(agent_id=agent, caller="model", version=3, thumbprints=lambda: keys)

    found = loosened_snapshot(
        [record("ag_b", "k2", "K3", "k1"), record("ag_a", "z"), record("ag_c", "y")],
        ("ag_b", "ag_a"),
    )
    assert [(a.agent_id, a.keys) for a in found] == [("ag_a", ("z",)), ("ag_b", ("K3", "k1", "k2"))]


async def test_a_snapshot_holds_the_caller_keys_and_version(made):
    """Each is compared: a change to any makes an approval stale."""
    agent = await model_agent(made, REGULATED)
    [held] = await snapshot(made, REGULATED, [agent])
    record = await made.record(REGULATED, agent)
    assert (held.keys, held.version, held.caller) == (
        record.thumbprints(), record.version, "model"
    )  # fmt: skip


# --------------------------------------------------------------------------- in the engine


@pytest.fixture(params=["memory", "postgres"])
def engine_database(request):
    """None for the in-memory stores, else the test database."""
    return None if request.param == "memory" else request.getfixturevalue("pg_env")


async def test_the_engine_carries_a_loosening_from_request_to_key(engine_database):
    """The engine's own stores: the approval's agents, the consuming publish, the audit's flags
    and the next key."""
    from engine_fixtures import TENANT, bundle, directory, settings, verifier
    from registrar_env import FakeAuthority, person
    from test_engine_propagation import BASE, draft_and_publish

    from guardrail_engine.admin.lifecycle import ApprovalRequiredError
    from guardrail_engine.audit.store import InMemoryDecisionRecords
    from guardrail_engine.authz import InMemoryAuthzAudit
    from guardrail_engine.decision import FakeDecisionModel
    from guardrail_engine.engine import build_engine
    from guardrail_engine.policy import TenantAttributes
    from guardrail_engine.policy.loosening import LooseningChange

    tools = [ToolInfo("crm.read")]

    def tenant(two: bool):
        return TenantProfile.build(
            TenantAttributes(tenant_id=TENANT, tier="standard"), "insurance", tools,
            slug="dogfood", require_two_person=two,
        )  # fmt: skip

    people = directory(tenant(False))
    more = {"decision_records": InMemoryDecisionRecords()}
    sections = {}
    if engine_database is not None:
        more = {"pg_pool": engine_database.pool}
        sections = {"store": {"kind": "postgres"}}
    engine = await build_engine(
        settings("test", **sections), verifier=verifier(), tenants=people,
        model=FakeDecisionModel(), authz_audit=InMemoryAuthzAudit(),
        client_authority=FakeAuthority(), **more,
    )  # fmt: skip
    amy_, bo_ = person("alice", TENANT), person("bo", TENANT)

    async def decide(route, who=amy_):
        method, path = route if isinstance(route, tuple) else ("POST", BASE + route)
        return await engine.authorizer.authorize(who, method, path, tenant_id=TENANT)

    try:
        from guardrail_engine.admin import agents as routes

        body = {"name": "n", "caller": "model", "key": public_jwk()}
        agent = (
            await engine.agent_service.register(
                await decide(routes.REGISTER), amy_, json.dumps(body).encode()
            )
        ).agent.agent_id
        await draft_and_publish(engine, bundle(TENANT))
        people._profiles[TENANT] = tenant(True)
        document = {
            **bundle(TENANT),
            "schema_version": 3,
            "agent_profiles": {
                "unlisted_agents": "tenant_policy",
                "profiles": {"wide": {"loosens": {"tools": ["crm.read"]}}},
                "agents": {agent: "wide"},
            },
        }
        with pytest.raises(ApprovalRequiredError):
            await draft_and_publish(engine, document, "enforce")

        async def ask_and_approve():
            scope = (await decide(("PUT", BASE + "/draft"))).scope
            draft = await engine.draft_service._drafts.scoped(scope).get(TENANT)
            asked = await engine.approval_service.request(
                await decide("/draft/approvals"), amy_, b"", draft.etag
            )
            approved = await engine.approval_service.approve(
                await decide("/draft/approvals/{id}/approve", bo_), bo_, asked.id
            )
            return approved, draft.etag

        async def publish_with(approval, etag):
            body = {"mode": "enforce", "rollout_percent": 100, "approval_id": approval.id}
            return await engine.publish_service.publish(
                await decide("/draft/publish"), amy_, json.dumps(body).encode(), etag
            )

        async def add_key():
            return await engine.agent_service.add_key(
                await decide(routes.ADD_KEY), amy_, agent,
                json.dumps({"key": public_jwk()}).encode(),
            )  # fmt: skip

        stale, etag = await ask_and_approve()
        assert [a.agent_id for a in stale.loosened] == [agent]
        assert (await add_key()).agent is not None, "no stored version loosens it yet"
        with pytest.raises(ApprovalStaleError):
            await publish_with(stale, etag)
        approval, etag = await ask_and_approve()
        assert len(approval.loosened[0].keys) == 2
        assert (await publish_with(approval, etag)).version == 2
        scope = issue_scope(TENANT)
        events = await engine.publish_service._lifecycle.scoped(scope).events(TENANT)
        assert events[-1].loosening == (LooseningChange(agent, None, "wide"),)
        assert events[0].loosening == ()
        assert (await add_key()).change is not None, "and now its keys take two"
        await rollbacks(engine, decide, amy_, bo_, TENANT)
    finally:
        await engine.shutdown()


async def rollbacks(engine, decide, amy_, bo_, tenant):
    """Version 2 loosens the agent. Going back to 1 takes one person. Going to 2 again takes
    two, the second time as the re-pinned copy that a floor below the minimum comes back as."""
    store_ = engine.publish_service._lifecycle.scoped(issue_scope(tenant))

    async def back(to, approval=None):
        body = b"" if approval is None else json.dumps({"approval_id": approval.id}).encode()
        decision = await decide("/versions/{v}/rollback")
        return await engine.publish_service.rollback(decision, amy_, to, body)

    async def agreed(to):
        body = json.dumps({"action": "rollback", "version": to}).encode()
        asked = await engine.approval_service.request(
            await decide("/draft/approvals"), amy_, body, None
        )
        return await engine.approval_service.approve(
            await decide("/draft/approvals/{id}/approve", bo_), bo_, asked.id
        )

    async def status(approval):
        approvals_ = engine.approval_service._approvals.scoped(issue_scope(tenant))
        return (await approvals_.get(tenant, approval.id)).status

    if (await store_.state(tenant)).candidate is not None:  # make 2 the active one
        asked = await engine.approval_service.request(
            await decide("/draft/approvals"), amy_, b'{"action": "promote"}', None
        )
        promote = await engine.approval_service.approve(
            await decide("/draft/approvals/{id}/approve", bo_), bo_, asked.id
        )
        await engine.publish_service.promote(
            await decide("/candidate/promote"),
            amy_,
            json.dumps({"approval_id": promote.id}).encode(),
        )
    assert (await store_.state(tenant)).active == 2

    for made_version, repinned in ((2, False), (3, True)):
        assert (await back(1)).version == 1
        with pytest.raises(RollbackNeedsApprovalError):
            await back(2)
        approval = await agreed(2)
        if repinned:
            engine.publish_service._floor_below_minimum = lambda document: True
        assert (await back(2, approval)).version == made_version
        assert await status(approval) == "consumed"
        assert (await store_.state(tenant)).active == made_version
        event = (await store_.events(tenant))[-1]
        assert event.note.endswith(f"two-person approval {approval.id}")


# --------------------------------------------------------------------------- one database


def in_memory_lifecycle():
    return InMemoryLifecycleStore(InMemoryPolicyStore(catalog=None))


def test_which_stores_share_the_publishes_lock():
    """No database is needed: the answer is about which objects the two were given."""
    app, operator, other = object(), object(), object()

    def on(pool, operator_pool=None):
        return PostgresLifecycleStore(pool, catalog=None, operator_pool=operator_pool)

    registry = PostgresRegistrarStore(app, operator)
    assert registry.shares_publish_lock(on(app, operator))
    assert not registry.shares_publish_lock(on(other, operator))
    assert not registry.shares_publish_lock(on(app, other))
    assert not registry.shares_publish_lock(on(app)), "the registry's operator pool is unknown"
    assert PostgresRegistrarStore(app).shares_publish_lock(on(app))
    assert PostgresRegistrarStore(app).shares_publish_lock(on(app, operator))
    assert not registry.shares_publish_lock(in_memory_lifecycle())
    assert not registry.shares_publish_lock(None)

    mine, theirs = in_memory_lifecycle(), in_memory_lifecycle()
    memory = InMemoryRegistrarStore()
    assert not memory.shares_publish_lock(mine), "it wasn't given the versions"
    memory.versions = mine
    assert memory.shares_publish_lock(mine)
    assert not memory.shares_publish_lock(theirs)
    assert not memory.shares_publish_lock(None)
    memory.versions = beside = on(app)
    assert not memory.shares_publish_lock(beside), "it takes no lock Postgres knows of"


@pytest.mark.parametrize("way", ["add_key", "enable"])
@pytest.mark.parametrize("how", ["no lifecycle store", "another one"])
async def test_where_the_versions_cannot_be_read_under_the_lock_every_agent_waits(made, how, way):
    """No version loosens the agent: the service can't know that, so it takes two."""
    agent = await model_agent(made, REGULATED)
    plain = await model_agent(made, PLAIN)
    made.service._lifecycle = None if how == "no lifecycle store" else in_memory_lifecycle()
    assert (await way_in(made, REGULATED, agent, way)).change is not None
    assert (await way_in(made, PLAIN, plain, way)).agent is not None, "one person publishes"


def opts_in(made, tenant) -> None:
    found = made.directory._profiles[tenant]
    made.directory._profiles[tenant] = TenantProfile.build(
        found.attributes, found.domain, slug=found.slug, require_two_person=True
    )


@pytest.mark.parametrize("way", ["add_key", "enable"])
@pytest.mark.parametrize("agent_is", ["loosened", "host-only"])
async def test_an_opt_in_between_the_check_and_the_write_is_seen_in_the_write(made, way, agent_is):
    if agent_is == "host-only":  # no version loosens it
        agent = (await registered(made, PLAIN, "host-only"))[0].agent_id
    else:
        agent = await model_agent(made, PLAIN)
        await store(made, version(PLAIN, 1, {agent: "wide"}))

    async def opt_in():
        opts_in(made, PLAIN)

    if way == "enable":
        await made.call("disable", amy(PLAIN), PLAIN, agent)
    made.flaky.first["replace"] = opt_in
    args = (public_jwk(),) if way == "add_key" else ()
    if way == "add_key":
        outcome = await made.add_key(amy(PLAIN), PLAIN, agent, *args)
    else:
        outcome = await made.call("enable", amy(PLAIN), PLAIN, agent)
    assert outcome.agent is None and outcome.change is not None
    assert len((await made.record(PLAIN, agent)).keys) == 1


class Cached:
    """A directory that answers from what it last read until told to read again."""

    def __init__(self, real) -> None:
        self.real, self.held = real, {}

    def invalidate(self, tenant) -> None:
        self.held.pop(tenant, None)

    async def get(self, tenant):
        if tenant not in self.held:
            self.held[tenant] = await self.real.get(tenant)
        return self.held[tenant]


async def test_the_read_inside_the_write_is_not_a_cached_one(made):
    agent = await model_agent(made, PLAIN)
    await store(made, version(PLAIN, 1, {agent: "wide"}))
    made.service._tenants = cached = Cached(made.directory)
    assert (await cached.get(PLAIN)).require_two_person is False
    opts_in(made, PLAIN)  # the cache still says one person
    assert (await made.add_key(amy(PLAIN), PLAIN, agent, public_jwk())).change is not None


@pytest.mark.parametrize("fault", ["too slow", "fails"])
async def test_a_tenant_that_cannot_be_read_in_the_write_counts_as_two_people(made, fault):
    """The write holds a connection and the tenant's lock, so it doesn't wait long."""
    agent = await model_agent(made, PLAIN)
    await store(made, version(PLAIN, 1, {agent: "wide"}))
    made.service._directory_timeout_s = 0.05
    real = made.directory.get

    async def broken(tenant):
        if fault == "too slow":
            await asyncio.sleep(30)
        raise ConnectionError("the directory is down")

    async def then_break():
        made.directory.get = broken

    made.flaky.first["replace"] = then_break
    outcome = await asyncio.wait_for(made.add_key(amy(PLAIN), PLAIN, agent, public_jwk()), 10)
    made.directory.get = real
    assert outcome.change is not None
    assert len((await made.record(PLAIN, agent)).keys) == 1


async def test_an_agent_no_version_loosens_does_not_wait_when_the_tenant_cannot_be_read(made):
    """Nothing is asked of the directory for it inside the write."""
    agent = await model_agent(made, PLAIN)

    async def broken(tenant):
        raise ConnectionError("the directory is down")

    async def then_break():
        made.directory.get = broken

    made.flaky.first["replace"] = then_break
    assert (await made.add_key(amy(PLAIN), PLAIN, agent, public_jwk())).agent is not None


# ---------------------------------------------------------------- a registry somewhere else


@pytest.fixture
async def elsewhere(pg_env):
    """A pool on a schema of its own with every migration applied, as ``apply_schema`` leaves
    one: its own ``policy_bundle_versions``, empty."""
    import asyncpg

    from guardrail_engine.store.adapters.postgres import apply_schema

    schema = f"{pg_env.schema}_own"
    await pg_env.pool.execute(f'CREATE SCHEMA "{schema}"')
    try:
        pool = await asyncpg.create_pool(
            pg_env.dsn, min_size=1, max_size=4, server_settings={"search_path": schema}
        )
        try:
            await apply_schema(pool)
            yield pool
        finally:
            await pool.close()
    finally:
        await pg_env.pool.execute(f'DROP SCHEMA "{schema}" CASCADE')


@pytest.mark.parametrize("way", ["add_key", "enable"])
async def test_a_registry_with_its_own_tables_lets_nobody_in_alone(pg_env, elsewhere, way):
    """The loosening is stored where the policy store is. The registry reads its own empty
    table, so a service wired to the two must not take its answer."""
    apart = Registrar(
        PostgresRegistrarStore(elsewhere),
        lifecycle=PostgresLifecycleStore(pg_env.pool, catalog=None),
    )
    agent = (await registered(apart, REGULATED, "model"))[0].agent_id
    await pg_env.pool.execute(
        "INSERT INTO policy_bundle_versions (tenant_id, version, document, bundle_hash) "
        "VALUES ($1, 1, $2, $3)",
        REGULATED, json.dumps(version(REGULATED, 1, {agent: "wide"})), "sha256:" + "0" * 64,
    )  # fmt: skip
    if way == "enable":
        await apart.call("disable", amy(REGULATED), REGULATED, agent)
        outcome = await apart.call("enable", amy(REGULATED), REGULATED, agent)
    else:
        outcome = await apart.add_key(amy(REGULATED), REGULATED, agent, public_jwk())
    assert outcome.agent is None and outcome.change is not None


async def start(**more):
    from engine_fixtures import directory, settings, verifier
    from registrar_env import FakeAuthority

    from guardrail_engine.authz import InMemoryAuthzAudit
    from guardrail_engine.decision import FakeDecisionModel
    from guardrail_engine.engine import build_engine

    sections = {"store": {"kind": "postgres"}} if "pg_pool" in more else {}
    return await build_engine(
        settings("test", **sections), verifier=verifier(), tenants=directory(),
        model=FakeDecisionModel(), authz_audit=InMemoryAuthzAudit(),
        client_authority=FakeAuthority(), **more,
    )  # fmt: skip


@pytest.mark.parametrize("registry", ["on another pool", "with no way to tell", "beside Postgres"])
async def test_the_engine_refuses_a_registry_that_is_somewhere_else(registry):
    from guardrail_engine.engine import EngineStartError

    class Mine:
        def scoped_for_registrar(self, scope):
            raise AssertionError("never asked")

    more = {"registrar_store": PostgresRegistrarStore(object())}
    if registry == "with no way to tell":
        more = {"registrar_store": Mine()}
    elif registry == "beside Postgres":  # a Postgres lifecycle store and a memory registrar
        more = {
            "registrar_store": InMemoryRegistrarStore(),
            "lifecycle_store": PostgresLifecycleStore(object(), catalog=None),
        }
    with pytest.raises(EngineStartError, match="policy store's own database"):
        await start(**more)


@pytest.mark.parametrize("registry", ["its own tables", "in memory", "the same pool"])
async def test_on_postgres_the_engine_takes_only_a_registry_on_its_pool(
    pg_env, elsewhere, registry
):
    from guardrail_engine.engine import EngineStartError

    store_ = {
        "its own tables": PostgresRegistrarStore(elsewhere),
        "in memory": InMemoryRegistrarStore(),
        "the same pool": PostgresRegistrarStore(pg_env.pool),
    }[registry]
    if registry != "the same pool":
        with pytest.raises(EngineStartError, match="policy store's own database"):
            await start(pg_pool=pg_env.pool, registrar_store=store_)
        return
    engine = await start(pg_pool=pg_env.pool, registrar_store=store_)
    try:
        assert engine.agent_service._reads_versions()
    finally:
        await engine.shutdown()
