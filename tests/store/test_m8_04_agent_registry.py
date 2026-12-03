"""M8-04: the agent registry as the context issuer reads it, in memory and (with
``GUARDRAIL_TEST_PG_DSN``) on Postgres (migrations 059 to 061 and 066), where the service's role
and the issuer's own role each connect as themselves. The writes are the registrar's; what the
database itself holds them to is tested here."""

import sys
import uuid
from pathlib import Path

import pytest

from guardrail_engine.issuer.memory import InMemoryAgentRegistry
from guardrail_engine.issuer.model import AgentExistsError, AgentRegistration
from guardrail_engine.registrar.memory import InMemoryRegistrarStore
from guardrail_engine.store.port import ScopeMismatchError
from guardrail_engine.tenant_scope import issue_scope

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "issuer"))

from registry_helpers import event, register_agent, set_agent_enabled

ACME, OTHER = "t_acmeins", "t_otherco"
AGENT, SECOND = "ag_claims0001", "ag_billing002"
ADMIN = "https://i/#amy"


def agent(tenant=ACME, agent_id=AGENT, client_id="agent-claims", **kw) -> AgentRegistration:
    return AgentRegistration(tenant, agent_id, client_id, kw.pop("caller", "model"), **kw)


class MemoryEnv:
    kind = "memory"

    def __init__(self) -> None:
        self.registry = InMemoryAgentRegistry()
        self.registrar = InMemoryRegistrarStore(self.registry)

    def scoped(self, tenant=ACME):
        return self.registry.scoped(issue_scope(tenant))

    def writes(self, tenant=ACME):
        return self.registrar.scoped_for_registrar(issue_scope(tenant))


class PgRegistryEnv:
    kind = "postgres"

    def __init__(self, pg_env, app_pool, issuer_pool) -> None:
        from guardrail_engine.issuer.adapters.postgres import PostgresAgentRegistry
        from guardrail_engine.registrar.adapters.postgres import PostgresRegistrarStore

        self.pg_env, self.app_pool, self.issuer_pool = pg_env, app_pool, issuer_pool
        self.registry = PostgresAgentRegistry(app_pool)
        self.reading = PostgresAgentRegistry(issuer_pool)
        self.registrar = PostgresRegistrarStore(app_pool)

    def scoped(self, tenant=ACME):
        return self.registry.scoped(issue_scope(tenant))

    def writes(self, tenant=ACME):
        return self.registrar.scoped_for_registrar(issue_scope(tenant))


async def _role_pool(pg_env, prefix, grants):
    import asyncpg

    role = f"{prefix}_{uuid.uuid4().hex[:12]}"
    password = uuid.uuid4().hex
    await pg_env.pool.execute(f"CREATE ROLE \"{role}\" LOGIN PASSWORD '{password}'")
    await pg_env.pool.execute(f'GRANT USAGE ON SCHEMA "{pg_env.schema}" TO "{role}"')
    await grants(pg_env.pool, role)
    pool = await asyncpg.create_pool(
        pg_env.dsn,
        user=role,
        password=password,
        min_size=1,
        max_size=4,
        server_settings={"search_path": pg_env.schema},
    )
    return role, pool


@pytest.fixture
async def pg_registry(pg_env):
    from guardrail_engine.store.adapters.postgres import (
        apply_app_role_grants,
        apply_issuer_role_grants,
    )

    app_role, app = await _role_pool(pg_env, "m804_app", apply_app_role_grants)
    issuer_role, issuer = await _role_pool(pg_env, "m804_iss", apply_issuer_role_grants)
    try:
        yield PgRegistryEnv(pg_env, app, issuer)
    finally:
        for pool in (app, issuer):
            await pool.close()
        for role in (app_role, issuer_role):
            await pg_env.pool.execute(f'DROP OWNED BY "{role}"')
            await pg_env.pool.execute(f'DROP ROLE "{role}"')


@pytest.fixture(params=["memory", "postgres"])
def env(request):
    if request.param == "memory":
        return MemoryEnv()
    return request.getfixturevalue("pg_registry")


async def test_a_registration_round_trips_by_client_and_by_agent(env):
    mine = agent(caller="host-only")
    await register_agent(env.registrar, mine, actor=ADMIN)
    assert await env.scoped().by_client("agent-claims") == mine
    assert await env.scoped().get(AGENT) == mine
    assert await env.scoped().by_client("agent-none") is None


async def test_the_issuers_registry_has_no_way_to_write(env):
    for name in ("register", "set_enabled", "create", "replace"):
        assert not hasattr(env.scoped(), name), name


async def test_one_tenant_never_sees_or_changes_anothers_agents(env):
    await register_agent(env.registrar, agent(), actor=ADMIN)
    assert await env.scoped(OTHER).by_client("agent-claims") is None
    assert await env.scoped(OTHER).get(AGENT) is None
    assert await env.writes(OTHER).record(AGENT) is None
    record = await env.writes().record(AGENT)
    with pytest.raises(ScopeMismatchError):
        await env.writes(OTHER).replace(
            record, expected_version=record.version, events=[event(record, "disabled", ADMIN)]
        )
    assert (await env.scoped().get(AGENT)).enabled is True


async def test_a_client_belongs_to_one_agent_across_all_tenants(env):
    await register_agent(env.registrar, agent(), actor=ADMIN)
    for taken in (
        agent(agent_id=SECOND),
        agent(client_id="agent-new"),
        agent(OTHER, SECOND, "agent-claims"),
    ):
        with pytest.raises(AgentExistsError):
            await register_agent(env.registrar, taken, actor=ADMIN)
    assert await env.scoped(OTHER).get(SECOND) is None


async def test_the_issuer_reads_what_the_registrar_disables_and_enables(env):
    await register_agent(env.registrar, agent(enabled=False), actor=ADMIN)
    for enabled in (True, True, False, False, True):
        await set_agent_enabled(env.registrar, ACME, AGENT, enabled, actor=ADMIN)
        assert (await env.scoped().get(AGENT)).enabled is enabled
    actions = [e.action for e in await env.writes().agent_events()]
    assert actions == [
        "registered",
        "enable_started",
        "enabled",
        "disabled",
        "enable_started",
        "enabled",
    ]


async def test_a_change_without_its_event_does_not_happen(env):
    await register_agent(env.registrar, agent(), actor=ADMIN)
    with pytest.raises(Exception):  # noqa: B017 - a ValueError or the database's check
        await set_agent_enabled(env.registrar, ACME, AGENT, False, actor="")
    with pytest.raises(Exception):  # noqa: B017
        await register_agent(env.registrar, agent(agent_id=SECOND, client_id="b"), actor="")
    assert (await env.scoped().get(AGENT)).enabled is True
    assert await env.scoped().get(SECOND) is None


@pytest.mark.parametrize(
    "change",
    [
        {"tenant": "acme"},
        {"agent_id": "claims"},
        {"client_id": ""},
        {"client_id": "two words"},
        {"client_id": "x" * 257},
        {"caller": "both"},
        {"enabled": "yes"},
    ],
)
def test_a_registration_is_well_formed(change):
    with pytest.raises(ValueError):
        agent(**change)


async def test_the_database_keeps_a_registration_as_it_was_made(env):
    if env.kind != "postgres":
        pytest.skip("a database rule")
    import asyncpg

    await register_agent(env.registrar, agent(), actor=ADMIN)
    owner = env.pg_env.pool
    for statement in (
        "UPDATE agent_registrations SET caller = 'host-only'",
        "UPDATE agent_registrations SET client_id = 'other'",
        "UPDATE agent_registrations SET agent_id = 'ag_other'",
        "UPDATE agent_registrations SET tenant_id = 't_otherco'",
        "DELETE FROM agent_registrations",
        "TRUNCATE agent_registrations",
        "UPDATE agent_registry_audit SET actor = 'someone'",
        "DELETE FROM agent_registry_audit",
        "TRUNCATE agent_registry_audit",
    ):
        with pytest.raises(
            (
                asyncpg.exceptions.RestrictViolationError,
                asyncpg.InsufficientPrivilegeError,
                asyncpg.exceptions.FeatureNotSupportedError,  # truncating a referenced table
            )
        ):
            await owner.execute(statement)
    # The service's role may change what the registrar changes, never an id, never a caller
    # setting without a new version, and removes nothing.
    for statement in (
        "UPDATE agent_registrations SET client_id = 'other'",
        "UPDATE agent_registrations SET tenant_id = 't_otherco'",
        "DELETE FROM agent_registrations",
        "DELETE FROM agent_registry_audit",
        "UPDATE agent_registry_audit SET actor = 'someone'",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await env.app_pool.execute(statement)
    for statement in (
        "UPDATE agent_registrations SET caller = 'host-only'",
        "UPDATE agent_registrations SET version = version - 1",
    ):
        await _refused(env, statement)


async def _as_the_service(env, statement):
    async with env.app_pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT set_config('app.tenant_id', $1, true)", ACME)
        return await conn.execute(statement)


async def _refused(env, statement):
    import asyncpg

    with pytest.raises(asyncpg.exceptions.RestrictViolationError):
        await _as_the_service(env, statement)


async def _row(env):
    return dict(
        await env.pg_env.pool.fetchrow(
            "SELECT enabled, enabling, version, applied_version FROM agent_registrations"
        )
    )


async def test_the_database_takes_no_agent_that_is_enabled_from_the_start(env):
    if env.kind != "postgres":
        pytest.skip("a database rule")
    insert = (
        "INSERT INTO agent_registrations (tenant_id, agent_id, client_id, caller, enabled, "
        "enabling, applied_version) VALUES ('t_acmeins', 'ag_straight01', 'straight', "
        "'host-only', true, false, 1)"
    )
    await _refused(env, insert)
    assert await env.scoped().by_client("straight") is None
    await _as_the_service(env, insert.replace("true, false, 1", "false, true, 0"))


@pytest.mark.parametrize(
    ("start", "change"),
    [
        # not let in at all
        ("false, false, 3, 3", "enabled = true"),
        ("false, false, 3, 3", "enabled = true, version = 4, applied_version = 4"),
        ("false, false, 3, 3", "enabled = true, enabling = false, applied_version = version"),
        # on its way in, and not by a confirmation
        ("false, true, 3, 2", "enabled = true"),
        ("false, true, 3, 2", "enabled = true, enabling = false"),
        ("false, true, 3, 2", "enabled = true, applied_version = 3"),
        ("false, true, 3, 2", "enabled = true, enabling = false, applied_version = 4"),
        (
            "false, true, 3, 2",
            "enabled = true, enabling = false, version = 4, applied_version = 4",
        ),
        # cut off, or put on the way in, with no new version
        ("false, true, 3, 2", "enabling = false"),
        ("false, false, 3, 3", "enabling = true"),
    ],
    ids=str,
)
async def test_the_database_enables_only_by_a_confirmation_and_else_wants_a_new_version(
    env, start, change
):
    if env.kind != "postgres":
        pytest.skip("a database rule")
    await _as_the_service(
        env,
        "INSERT INTO agent_registrations (tenant_id, agent_id, client_id, caller, enabled, "
        f"enabling, version, applied_version) VALUES ('t_acmeins', '{AGENT}', 'c', 'model', "
        f"{start})",
    )
    before = await _row(env)
    await _refused(env, f"UPDATE agent_registrations SET {change}")
    assert await _row(env) == before


async def test_the_database_takes_a_confirmation_and_a_cut_off_that_raises_the_version(env):
    if env.kind != "postgres":
        pytest.skip("a database rule")
    await register_agent(env.registrar, agent(), actor=ADMIN)  # made, then confirmed
    assert await _row(env) == {
        "enabled": True,
        "enabling": False,
        "version": 1,
        "applied_version": 1,
    }
    await _refused(env, "UPDATE agent_registrations SET enabled = false")  # the old path's write
    await _as_the_service(env, "UPDATE agent_registrations SET enabled = false, version = 2")
    await _refused(env, "UPDATE agent_registrations SET enabled = true")
    await _as_the_service(env, "UPDATE agent_registrations SET enabling = true, version = 3")
    await _as_the_service(
        env,
        "UPDATE agent_registrations SET enabled = true, enabling = false, applied_version = 3",
    )
    assert (await env.scoped().get(AGENT)).enabled is True


async def test_the_memory_store_refuses_what_the_database_would(env):
    if env.kind != "memory":
        pytest.skip("the memory store's own checks")
    from dataclasses import replace

    await register_agent(env.registrar, agent(enabled=False), actor=ADMIN)
    record = await env.writes().record(AGENT)
    for changed in (
        replace(record, registration=replace(record.registration, enabled=True), version=2),
        replace(record, enabling=True),
    ):
        with pytest.raises(ValueError):
            await env.writes().replace(
                changed,
                expected_version=record.version,
                events=[event(changed, "enabled", ADMIN)],
            )
    assert await env.writes().record(AGENT) == record


async def test_the_issuers_role_reads_the_registry_and_changes_nothing(env):
    if env.kind != "postgres":
        pytest.skip("a database role")
    import asyncpg

    await register_agent(env.registrar, agent(), actor=ADMIN)
    reading = env.reading.scoped(issue_scope(ACME))
    assert (await reading.by_client("agent-claims")).agent_id == AGENT
    assert await env.reading.scoped(issue_scope(OTHER)).by_client("agent-claims") is None
    assert await env.issuer_pool.fetchval("SELECT count(*) FROM agent_registrations") == 0
    for statement in (
        "UPDATE agent_registrations SET enabled = false, version = version + 1",
        "INSERT INTO agent_registrations (tenant_id, agent_id, client_id, caller, enabled) "
        "VALUES ('t_acmeins', 'ag_billing002', 'b', 'model', false)",
        "DELETE FROM agent_registrations",
        "SELECT * FROM agent_registry_audit",
        "SELECT * FROM decision_records",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await env.issuer_pool.execute(statement)
