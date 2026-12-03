"""M6-04 step 5 on the issuer's store: the pseudonym a run keeps, and the one row that says since
when the end-user key in use has been in use. In memory and (with ``GUARDRAIL_TEST_PG_DSN``) on
Postgres (migrations 074 to 076), the issuer and the service connected as their own roles."""
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import uuid

import pytest
from test_m8_04_run_store import ACME, AGENT, NOW, env, memory_runs, pg_runs  # noqa: F401

from guardrail_engine.issuer.end_users import EndUserKeys
from guardrail_engine.issuer.memory import InMemoryKeyEpoch
from guardrail_engine.issuer.model import AgentRun

PSEUDONYM = "0123456789abcdef0123456789abcdef"
KEYCHECK = "89abcdef"


def run_for(user=PSEUDONYM) -> AgentRun:
    return AgentRun(
        ACME,
        AGENT,
        "run_" + uuid.uuid4().hex,
        NOW,
        NOW + 600,
        user,
        None if user is None else KEYCHECK,
    )


async def test_a_run_keeps_the_pseudonym_it_was_begun_for_and_is_found_with_it(env):
    handle, made = await env.add(run_for())
    found = await env.runs().by_hash(handle)
    assert found == made and found.end_user == PSEUDONYM


async def test_a_run_for_nobody_keeps_none(env):
    handle, _ = await env.add(run_for(None))
    assert (await env.runs().by_hash(handle)).end_user is None


# --------------------------------------------------------------------------- the key's row


@pytest.fixture
async def epochs(env):
    if env.kind == "memory":
        return InMemoryKeyEpoch()
    from guardrail_engine.issuer.adapters.postgres import PostgresKeyEpoch

    await env.pg_env.pool.execute("DELETE FROM end_user_key_epoch")
    return PostgresKeyEpoch(env.issuer_pool)


async def test_the_first_key_creates_the_row_with_time_zero(epochs):
    assert await epochs.epoch("aaaaaaaa", 1_000) == (0, "created")
    assert await epochs.epoch("aaaaaaaa", 2_000) == (0, "same")


async def test_another_key_moves_the_time_to_now_and_the_old_key_moving_back_does_too(epochs):
    await epochs.epoch("aaaaaaaa", 1_000)
    assert await epochs.epoch("bbbbbbbb", 2_000) == (2_000, "changed")
    assert await epochs.epoch("bbbbbbbb", 2_500) == (2_000, "same")
    assert await epochs.epoch("aaaaaaaa", 3_000) == (3_000, "changed")  # a rollback
    assert await epochs.epoch("aaaaaaaa", 3_100) == (3_000, "same")


async def test_two_copies_with_two_keys_at_once_leave_one_row_of_one_of_them(epochs):
    results = await asyncio.gather(
        *(epochs.epoch("aaaaaaaa" if i % 2 else "bbbbbbbb", 5_000 + i) for i in range(40))
    )
    outcomes = {r[1] for r in results}
    assert outcomes <= {"created", "same", "changed"} and "changed" in outcomes
    last = await epochs.epoch("aaaaaaaa", 9_000)
    assert last[1] in ("same", "changed")


async def test_the_end_user_keys_read_the_row_through_a_store(epochs):
    clock = [10_000.0]
    old = EndUserKeys(b"k" * 32, epochs, clock=lambda: clock[0], refresh_s=0)
    new = EndUserKeys(b"j" * 32, epochs, clock=lambda: clock[0], refresh_s=0)
    assert await old.begin() == 0
    clock[0] += 60
    assert await new.begin() == 10_060
    assert await new.since_for(new.key_check) == (10_060, False)
    assert await old.since_for(old.key_check) == (10_060, True)  # reads, writes nothing; outdated
    assert (await epochs.current())[0] == new.key_check


# --------------------------------------------------------------------------- Postgres itself


async def test_a_pseudonym_is_32_lowercase_hex_characters_or_the_database_refuses(pg_runs):
    for bad in ("A" * 32, "a" * 31, "a" * 33, "customer-4711", ""):
        with pytest.raises(Exception, match="check"):
            await pg_runs.add(run_for(bad))


async def test_a_run_is_still_never_edited_and_its_pseudonym_cant_be_moved(pg_runs):
    await pg_runs.add(run_for())
    with pytest.raises(Exception, match="never edited"):
        await pg_runs.pg_env.pool.execute("UPDATE agent_runs SET end_user = NULL")


async def test_the_row_is_one_and_only_one(pg_runs):
    pool = pg_runs.pg_env.pool
    await pool.execute("DELETE FROM end_user_key_epoch")
    await pool.execute("INSERT INTO end_user_key_epoch (key_check, since) VALUES ('aaaaaaaa', 0)")
    with pytest.raises(Exception, match=r"duplicate|unique"):
        await pool.execute(
            "INSERT INTO end_user_key_epoch (key_check, since) VALUES ('bbbbbbbb', 1)"
        )
    for key_check, since in (("short", 0), ("AAAAAAAA", 0), ("aaaaaaaa", -1)):
        with pytest.raises(Exception, match="check"):
            await pool.execute(
                "UPDATE end_user_key_epoch SET key_check = $1, since = $2", key_check, since
            )


async def test_the_issuers_role_reads_and_writes_the_row_and_removes_nothing(pg_runs):
    pool = pg_runs.issuer_pool
    await pg_runs.pg_env.pool.execute("DELETE FROM end_user_key_epoch")
    await pool.execute("INSERT INTO end_user_key_epoch (key_check, since) VALUES ('aaaaaaaa', 0)")
    await pool.execute("UPDATE end_user_key_epoch SET since = 5")
    assert await pool.fetchval("SELECT since FROM end_user_key_epoch") == 5
    with pytest.raises(Exception, match="permission denied"):
        await pool.execute("DELETE FROM end_user_key_epoch")
    with pytest.raises(Exception, match="permission denied"):
        await pool.execute("TRUNCATE end_user_key_epoch")


async def test_the_services_role_reads_the_row_and_writes_nothing(pg_runs):
    app = pg_runs.app_pool
    await pg_runs.pg_env.pool.execute("DELETE FROM end_user_key_epoch")
    await pg_runs.pg_env.pool.execute(
        "INSERT INTO end_user_key_epoch (key_check, since) VALUES ('aaaaaaaa', 7)"
    )
    assert await app.fetchval("SELECT since FROM end_user_key_epoch WHERE only_row") == 7
    for statement in (
        "UPDATE end_user_key_epoch SET since = 8",
        "DELETE FROM end_user_key_epoch",
        "INSERT INTO end_user_key_epoch (key_check, since) VALUES ('bbbbbbbb', 1)",
    ):
        with pytest.raises(Exception, match="permission denied"):
            await app.execute(statement)


async def test_the_row_names_no_person_tenant_or_key(pg_runs):
    columns = await pg_runs.pg_env.pool.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'end_user_key_epoch'"
    )
    assert {c["column_name"] for c in columns} == {"only_row", "key_check", "since"}


async def test_the_row_can_be_read_without_writing_it(epochs):
    assert await epochs.current() is None
    await epochs.epoch("aaaaaaaa", 1_000)
    assert await epochs.current() == ("aaaaaaaa", 0)
    assert await epochs.current() == ("aaaaaaaa", 0)


async def test_a_run_keeps_its_pseudonym_with_the_key_it_is_of_or_neither(env):
    handle, _ = await env.add(run_for())
    assert (await env.runs().by_hash(handle)).end_user_key == KEYCHECK
    if env.kind == "postgres":
        pool = env.pg_env.pool
        for user, key in (
            (PSEUDONYM, None),
            (None, KEYCHECK),
            (PSEUDONYM, "ABCDEF01"),
            (PSEUDONYM, "abc"),
        ):
            with pytest.raises(Exception, match="check"):
                await env.add(
                    AgentRun(ACME, AGENT, "run_" + uuid.uuid4().hex, NOW, NOW + 600, user, key)
                )
        assert await pool.fetchval("SELECT count(*) FROM agent_runs") == 1
