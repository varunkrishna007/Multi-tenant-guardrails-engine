"""M8-04 step 6: where started runs are kept, in memory and (with ``GUARDRAIL_TEST_PG_DSN``) on
Postgres (migrations 064 and 065), the context issuer connected as its own role."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from test_m8_04_agent_registry import _role_pool, register_agent, set_agent_enabled

from guardrail_engine.issuer.memory import InMemoryAgentRegistry, InMemoryRunStore
from guardrail_engine.issuer.model import (
    AgentNotAdmittedError,
    AgentRegistration,
    AgentRun,
    TooManyRunsError,
)
from guardrail_engine.registrar.memory import InMemoryRegistrarStore
from guardrail_engine.store.port import ScopeMismatchError
from guardrail_engine.tenant_scope import issue_scope

ACME, OTHER = "t_acmeins", "t_otherco"
AGENT, SECOND = "ag_claims0001", "ag_billing002"
NOW = 1_800_000_000


def run(agent=AGENT, tenant=ACME, *, lives=600, started=NOW) -> AgentRun:
    return AgentRun(tenant, agent, "run_" + uuid.uuid4().hex, started, started + lives)


def digest() -> str:
    return uuid.uuid4().hex * 2


class Env:
    def __init__(self, kind, store, pg_env=None, app=None, issuer=None) -> None:
        self.kind, self.store = kind, store
        self.pg_env, self.app_pool, self.issuer_pool = pg_env, app, issuer

    def runs(self, tenant=ACME):
        return self.store.scoped(issue_scope(tenant))

    async def add(self, made=None, *, now=NOW, per_agent=10, per_tenant=20, handle=None):
        made = made or run()
        handle = handle or digest()
        await self.runs(made.tenant_id).add(
            handle, made, now=now, max_per_agent=per_agent, max_per_tenant=per_tenant
        )
        return handle, made

    async def held(self, tenant=ACME) -> int:
        if self.kind == "memory":
            return sum(t == tenant for t, _ in self.store._runs)
        return await self.pg_env.pool.fetchval(
            "SELECT count(*) FROM agent_runs WHERE tenant_id = $1", tenant
        )


@pytest.fixture
async def pg_runs(pg_env):
    from guardrail_engine.issuer.adapters.postgres import PostgresRunStore
    from guardrail_engine.registrar.adapters.postgres import PostgresRegistrarStore
    from guardrail_engine.store.adapters.postgres import (
        apply_app_role_grants,
        apply_issuer_role_grants,
        apply_schema,
    )

    await apply_schema(pg_env.pool)  # safe to run again
    app_role, app = await _role_pool(pg_env, "m804r6_app", apply_app_role_grants)
    issuer_role, issuer = await _role_pool(pg_env, "m804r6_iss", apply_issuer_role_grants)
    registrar = PostgresRegistrarStore(app)
    for tenant in (ACME, OTHER):
        for agent in (AGENT, SECOND):
            await register_agent(
                registrar, AgentRegistration(tenant, agent, f"{tenant}-{agent}", "host-only")
            )
    try:
        made = Env("postgres", PostgresRunStore(issuer), pg_env, app, issuer)
        made.registrar = registrar
        yield made
    finally:
        for pool in (app, issuer):
            await pool.close()
        for role in (app_role, issuer_role):
            await pg_env.pool.execute(f'DROP OWNED BY "{role}"')
            await pg_env.pool.execute(f'DROP ROLE "{role}"')


@pytest.fixture
async def memory_runs():
    registry = InMemoryAgentRegistry()
    made = Env("memory", InMemoryRunStore(registry))
    made.registrar = InMemoryRegistrarStore(registry)
    for tenant in (ACME, OTHER):
        for agent in (AGENT, SECOND):
            await register_agent(
                made.registrar,
                AgentRegistration(tenant, agent, f"{tenant}-{agent}", "host-only"),
            )
    return made


@pytest.fixture(params=["memory", "postgres"])
def env(request):
    return request.getfixturevalue("memory_runs" if request.param == "memory" else "pg_runs")


async def test_a_run_is_found_by_its_handles_hash_and_only_under_its_tenant(env):
    handle, made = await env.add()
    assert await env.runs().by_hash(handle) == made
    assert await env.runs().by_hash(digest()) is None
    assert await env.runs(OTHER).by_hash(handle) is None


async def test_a_run_cannot_be_added_under_another_tenant(env):
    with pytest.raises(ScopeMismatchError):
        await env.runs(OTHER).add(
            digest(), run(tenant=ACME), now=NOW, max_per_agent=5, max_per_tenant=5
        )
    assert await env.held(ACME) == await env.held(OTHER) == 0


async def test_the_limits_are_per_agent_and_per_tenant_and_only_live_runs_count(env):
    for _ in range(2):
        await env.add(per_agent=2, per_tenant=3)
    with pytest.raises(TooManyRunsError):
        await env.add(per_agent=2, per_tenant=3)
    await env.add(run(SECOND), per_agent=2, per_tenant=3)
    with pytest.raises(TooManyRunsError):
        await env.add(run(SECOND), per_agent=2, per_tenant=3)
    await env.add(run(tenant=OTHER), per_agent=2, per_tenant=3)  # another tenant's room
    assert await env.held() == 3
    # at the second a run expires it counts no more, and the next start clears it away
    await env.add(run(started=NOW + 600), now=NOW + 600, per_agent=2, per_tenant=3)
    assert await env.held() == 1


async def test_a_live_run_is_never_removed_to_make_room(env):
    short, _ = await env.add(run(lives=10), per_agent=2, per_tenant=2)
    long, kept = await env.add(run(lives=900), per_agent=2, per_tenant=2)
    await env.add(run(started=NOW + 10), now=NOW + 10, per_agent=2, per_tenant=2)
    assert await env.runs().by_hash(long) == kept and await env.runs().by_hash(short) is None


async def test_starts_at_once_cannot_pass_a_limit_between_them(env):
    async def attempt(agent):
        try:
            await env.add(run(agent), per_agent=4, per_tenant=5)
        except TooManyRunsError:
            return False
        return True

    results = await asyncio.gather(*(attempt(AGENT if i % 2 else SECOND) for i in range(24)))
    assert sum(results) == 5 == await env.held()


async def test_with_slow_inserts_starts_at_once_still_cannot_pass_a_limit(pg_runs):
    """Each insert is held open, so starts that didn't wait for one another would all count
    before any of them was committed."""
    await pg_runs.pg_env.pool.execute(
        "CREATE FUNCTION slow_run() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN PERFORM pg_sleep(0.2); RETURN NEW; END $$"
    )
    await pg_runs.pg_env.pool.execute(
        "CREATE TRIGGER slow_run BEFORE INSERT ON agent_runs "
        "FOR EACH ROW EXECUTE FUNCTION slow_run()"
    )
    results = await asyncio.gather(
        *(pg_runs.add(per_agent=1, per_tenant=1) for _ in range(4)), return_exceptions=True
    )
    refused = [r for r in results if isinstance(r, TooManyRunsError)]
    assert len(refused) == 3 and await pg_runs.held() == 1, results


async def test_expired_runs_not_yet_cleared_take_no_room(pg_runs, monkeypatch):
    """A start clears only so many expired runs; the rest still don't count."""
    monkeypatch.setattr("guardrail_engine.issuer.adapters.postgres._EXPIRED_PER_START", 1)
    for _ in range(3):
        await pg_runs.add(run(lives=10), per_agent=3, per_tenant=3)
    await pg_runs.add(run(started=NOW + 10), now=NOW + 10, per_agent=1, per_tenant=1)
    assert await pg_runs.held() == 3  # one cleared, two expired still there, one new


# --------------------------------------------------------------------------- cut off


async def test_cutting_an_agent_off_ends_its_runs_and_nobody_elses(env):
    mine, _ = await env.add()
    colleague, _ = await env.add(run(SECOND))
    stranger, _ = await env.add(run(tenant=OTHER))
    await set_agent_enabled(env.registrar, ACME, AGENT, False)
    assert await env.runs().by_hash(mine) is None
    assert await env.runs().by_hash(colleague) and await env.runs(OTHER).by_hash(stranger)
    assert (await env.held(), await env.held(OTHER)) == (1, 1)
    await set_agent_enabled(env.registrar, ACME, AGENT, True)
    assert await env.runs().by_hash(mine) is None  # gone for good
    await env.add()


async def test_no_run_is_kept_for_an_agent_that_is_cut_off(env):
    await set_agent_enabled(env.registrar, ACME, AGENT, False)
    with pytest.raises(AgentNotAdmittedError):
        await env.add()
    with pytest.raises(AgentNotAdmittedError):
        await env.add(run("ag_nobody00001"))
    assert await env.held() == 0
    await env.add(run(SECOND))


async def test_a_start_under_way_when_the_agent_is_cut_off_is_ended_with_it(pg_runs):
    """The insert is held open while the disable comes: the disable waits for it, then deletes
    it. Without waiting, it would delete before the run was committed, and the run would
    live."""
    await pg_runs.pg_env.pool.execute(
        "CREATE FUNCTION slow_run() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN PERFORM pg_sleep(0.6); RETURN NEW; END $$"
    )
    await pg_runs.pg_env.pool.execute(
        "CREATE TRIGGER slow_run BEFORE INSERT ON agent_runs "
        "FOR EACH ROW EXECUTE FUNCTION slow_run()"
    )

    async def cut_off_meanwhile():
        await asyncio.sleep(0.2)
        await set_agent_enabled(pg_runs.registrar, ACME, AGENT, False)

    await asyncio.gather(pg_runs.add(), cut_off_meanwhile())
    assert await pg_runs.held() == 0


async def test_a_start_that_comes_while_a_cut_off_is_being_written_sees_it(pg_runs):
    """The disable's transaction is open: the start waits for it and then reads the agent as
    cut off. Without waiting it would read the agent as it was, and add a run."""
    app = pg_runs.app_pool
    async with app.acquire() as conn:
        transaction = conn.transaction()
        await transaction.start()
        await conn.execute("SELECT set_config('app.tenant_id', $1, true)", ACME)
        await conn.execute(
            "UPDATE agent_registrations SET enabled = false, version = version + 1 "
            "WHERE tenant_id = $1 AND agent_id = $2",
            ACME,
            AGENT,
        )
        start = asyncio.ensure_future(pg_runs.add())
        await asyncio.sleep(0.4)
        assert not start.done(), "the start waits for the cut-off"
        await transaction.commit()
    with pytest.raises(AgentNotAdmittedError):
        await start
    assert await pg_runs.held() == 0


async def test_the_runs_end_where_the_functions_owner_is_bound_by_row_security(pg_runs):
    """As deployed, the tables' owner is no superuser, and row security is forced on it too. An
    update by a session that has set no tenant still ends the agent's runs."""
    await pg_runs.add()
    pool, schema = pg_runs.pg_env.pool, pg_runs.pg_env.schema
    owner = f"m804_owner_{uuid.uuid4().hex[:12]}"
    await pool.execute(f'CREATE ROLE "{owner}" NOSUPERUSER NOBYPASSRLS')
    try:
        await pool.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO "{owner}"')
        await pool.execute(f'GRANT SELECT, DELETE ON agent_runs TO "{owner}"')
        await pool.execute(f'ALTER FUNCTION agent_runs_end_with_cut_off() OWNER TO "{owner}"')
        await pool.execute(
            "UPDATE agent_registrations SET enabled = false, version = version + 1 "
            "WHERE tenant_id = $1 AND agent_id = $2",
            ACME,
            AGENT,
        )
        assert await pg_runs.held() == 0
    finally:
        await pool.execute(f'DROP OWNED BY "{owner}" CASCADE')
        await pool.execute(f'DROP ROLE "{owner}"')


async def test_an_update_that_leaves_the_agent_let_in_ends_nothing(env):
    await env.add()
    await set_agent_enabled(env.registrar, ACME, AGENT, True)  # no change
    scoped = env.registrar.scoped_for_registrar(issue_scope(ACME))
    record = await scoped.record(AGENT)
    from dataclasses import replace

    await scoped.replace(
        replace(record, version=record.version + 1),
        expected_version=record.version,
        events=[],
    )
    await scoped.confirm(
        AGENT, version=record.version + 1, actor="admin#test", at=record_time(),
        cross_tenant=False, platform_operator=False,
    )  # fmt: skip
    assert await env.held() == 1


def record_time():
    from datetime import UTC, datetime

    return datetime.now(UTC)


# --------------------------------------------------------------------------- the database


async def test_the_database_never_edits_a_run(pg_runs):
    import asyncpg

    await pg_runs.add()
    for change in ("agent_id = 'ag_billing002'", "expires_at = expires_at + 1", "started_at = 1"):
        with pytest.raises(asyncpg.exceptions.RestrictViolationError):
            await pg_runs.pg_env.pool.execute(f"UPDATE agent_runs SET {change}")


async def test_the_issuers_role_writes_runs_only_and_the_services_role_nothing_of_them(pg_runs):
    import asyncpg

    await pg_runs.add()
    privileges = (
        "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
        "WHERE grantee = $1 AND table_schema = current_schema() ORDER BY 1, 2"
    )
    issuer_role = await pg_runs.issuer_pool.fetchval("SELECT current_user")
    granted = await pg_runs.pg_env.pool.fetch(privileges, issuer_role)
    assert [tuple(r) for r in granted] == [
        ("agent_registrations", "SELECT"),
        ("agent_runs", "DELETE"),
        ("agent_runs", "INSERT"),
        ("agent_runs", "SELECT"),
        ("end_user_key_epoch", "INSERT"),
        ("end_user_key_epoch", "SELECT"),
        ("end_user_key_epoch", "UPDATE"),
    ]
    app_role = await pg_runs.app_pool.fetchval("SELECT current_user")
    assert not [r for r in await pg_runs.pg_env.pool.fetch(privileges, app_role)
                if r["table_name"] == "agent_runs"]  # fmt: skip
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        await pg_runs.app_pool.fetch("SELECT * FROM agent_runs")
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        await pg_runs.issuer_pool.execute("UPDATE agent_runs SET expires_at = expires_at")


async def test_row_security_shows_no_run_without_the_tenant_set(pg_runs):
    await pg_runs.add()
    assert await pg_runs.issuer_pool.fetchval("SELECT count(*) FROM agent_runs") == 0
    assert await pg_runs.held() == 1


async def test_a_run_is_only_a_registered_agents(pg_runs):
    """The store refuses it, and the database would too."""
    import asyncpg

    with pytest.raises(AgentNotAdmittedError):
        await pg_runs.add(run("ag_nobody00001"))
    with pytest.raises(asyncpg.exceptions.ForeignKeyViolationError):
        await pg_runs.pg_env.pool.execute(
            "INSERT INTO agent_runs (tenant_id, handle_hash, agent_id, run_id, started_at, "
            "expires_at) VALUES ($1, $2, 'ag_nobody00001', 'run_x', 1, 2)",
            ACME,
            digest(),
        )
