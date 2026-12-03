"""M8-04 step 6 end to end, offline: host code gets a run-start token from the test authorization
server, starts a run on the issuer's second listener, and sends the handle with its calls to the
MCP server. Needs the ``mcp`` extra."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp", reason="needs the mcp extra: uv sync --extra mcp")
pytest.importorskip("uvicorn")

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx
from test_m8_04_http import INPUT, MCP_CLIENT, message, post, world

from guardrail_engine.issuer import wire
from guardrail_engine.issuer.service import handle_hash
from guardrail_engine.mcp_server.context_cache import ContextCache, ExchangeLimit
from guardrail_engine.mcp_server.tools import RUN_META
from guardrail_engine.signing.adapters.client_assertion import (
    ASSERTION_TYPE,
    ClientAssertionSigner,
)


@pytest.fixture
async def w():
    async with world(run_start=True) as built:
        yield built


async def agent_token(w, client, resource):
    """What the agent's host code asks the authorization server, with the agent's own key."""
    assertion = ClientAssertionSigner(
        client.keys.pem,
        kid=client.keys.kid,
        client_id=client.client_id,
        audience=w.auth.issuer,
    ).assertion()
    form = {
        "grant_type": "client_credentials",
        "client_assertion_type": ASSERTION_TYPE,
        "client_assertion": assertion,
        "resource": resource,
    }
    async with httpx.AsyncClient(trust_env=False) as http:
        response = await http.post(f"{w.auth.issuer}/token", data=form)
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


async def start_run(w, token):
    async with httpx.AsyncClient(trust_env=False) as http:
        return await http.post(w.run_url, headers={"Authorization": f"Bearer {token}"})


async def new_run(w, client) -> str:
    response = await start_run(w, await agent_token(w, client, w.run_url))
    assert response.status_code == 200, response.text
    return response.json()["run_handle"]


async def check(w, token, handle=None, content="hello"):
    params = {"name": INPUT, "arguments": {"content": content}}
    if handle is not None:
        params["_meta"] = {RUN_META: handle}
    response = await post(w, token, body=message(params=params))
    assert response.status_code == 200, response.text
    return response.json()["result"]


def run_of(w):
    """The run of the context the guard service got last."""
    verified = w.verified(w.spy.seen[-1][0])
    return verified.run_id, verified.run_started_at, verified.agent_id


def exchanges(w) -> int:
    return w.issuer_app.paths.count(wire.TOKEN_PATH)


async def host_agent(w, name="payer"):
    client = await w.agent(name, caller="host-only")
    return client, await agent_token(w, client, w.url)


async def test_a_call_with_a_handle_is_in_that_run_and_one_without_is_in_none(w):
    client, token = await host_agent(w)
    handle = await new_run(w, client)
    result = await check(w, token, handle)
    assert result["structuredContent"]["decision"] == "allow"
    run_id, started, agent = run_of(w)
    assert run_id.startswith("run_") and agent == client.agent_id
    assert (await w.runs.scoped(_scope(client)).by_hash(handle_hash(handle))).run_id == run_id

    await check(w, token)
    assert run_of(w)[:2] == (None, None)
    await check(w, token, handle, content="again")
    assert run_of(w) == (run_id, started, agent)

    other = await new_run(w, client)
    await check(w, token, other)
    assert run_of(w)[0] not in (None, run_id)


def _scope(client):
    from guardrail_engine.tenant_scope import issue_scope

    return issue_scope(client.tenant_id)


async def test_the_context_is_held_for_the_token_and_the_handle_together(w):
    client, token = await host_agent(w)
    one, two = await new_run(w, client), await new_run(w, client)
    seen = []
    for handle in (None, one, two, None, one, two):
        await check(w, token, handle)
        seen.append(run_of(w)[0])
    assert exchanges(w) == 3
    assert seen[:3] == seen[3:] and len(set(seen[:3])) == 3
    # the same handle with another token of the same agent is asked for again
    await check(w, await agent_token(w, client, w.url), one)
    assert exchanges(w) == 4 and run_of(w)[0] == seen[1]


async def test_the_cache_key_cannot_be_made_from_another_pair():
    cache, asked = ContextCache(), []

    def answer(name):
        async def exchange():
            asked.append(name)
            return name, 120

        return exchange

    pairs = [("ab", None), ("a", "b"), ("abb", None), ("ab", "b"), ("a", "bb"), ("b", "a")]
    for i, (token, handle) in enumerate(pairs):
        assert await cache.get(token, answer(f"c{i}"), run_handle=handle) == f"c{i}"
    assert len(asked) == len(pairs)
    for i, (token, handle) in enumerate(pairs):
        assert await cache.get(token, answer("never"), run_handle=handle) == f"c{i}"


async def test_concurrent_calls_of_two_runs_never_cross(w):
    client, token = await host_agent(w)
    handles = [await new_run(w, client) for _ in range(2)]
    ids = {}
    for handle in handles:
        found = await w.runs.scoped(_scope(client)).by_hash(handle_hash(handle))
        ids[handle] = found.run_id
    calls = [(handles[i % 2], f"call {i}") for i in range(8)]
    await asyncio.gather(*(check(w, token, handle, content) for handle, content in calls))
    for ctx, _, content in w.spy.seen:
        index = int(content.rsplit(" ", 1)[1]) if isinstance(content, str) else None
        assert w.verified(ctx).run_id == ids[handles[index % 2]]
    assert len(w.spy.seen) == 8 and exchanges(w) == 2


async def test_the_handle_reaches_the_issuer_and_nothing_else_and_no_log(w, caplog):
    client, token = await host_agent(w)
    with caplog.at_level(logging.DEBUG):
        handle = await new_run(w, client)
        await check(w, token, handle)
        await check(w, token, wire.RUN_HANDLE_PREFIX + "A" * 43)  # refused: unknown
        await check(w, token, "mrh_not-a-handle")  # refused: sent nowhere
    secret = handle.encode()
    for elsewhere in (w.guard_app, w.auth_app):
        assert secret not in b"".join(elsewhere.heard)
    assert secret in b"".join(w.issuer_app.heard)
    assert b"mrh_not-a-handle" not in b"".join(w.issuer_app.heard)
    assert handle not in caplog.text and "A" * 43 not in caplog.text
    assert handle_hash(handle) in caplog.text


async def test_a_model_agent_cannot_use_a_handle_or_start_a_run(w):
    client = await w.agent("helper", caller="model")
    token = await agent_token(w, client, w.url)
    refused = await start_run(w, await agent_token(w, client, w.run_url))
    assert (refused.status_code, refused.json()) == (401, {"error": "invalid_token"})
    host, _ = await host_agent(w)
    result = await check(w, token, await new_run(w, host))
    assert result["isError"] is True and "host-only" in result["content"][0]["text"]
    assert exchanges(w) == 0 and w.spy.seen == []


async def test_another_agents_handle_gets_no_context(w):
    one, _ = await host_agent(w, "payer")
    _two, token = await host_agent(w, "auditor")
    theirs = await new_run(w, one)
    result = await check(w, token, theirs)
    assert result["isError"] is True and "structuredContent" not in result
    assert exchanges(w) == 1 and w.spy.seen == []  # asked, refused, and nothing checked


async def test_a_taken_over_mcp_server_cannot_start_a_run(w):
    """It sees every agent's token for itself, and has its own key. Neither starts a run."""
    client, token = await host_agent(w)
    for sent in (token, w.mcp_keys.sign({"iss": MCP_CLIENT, "sub": MCP_CLIENT})):
        refused = await start_run(w, sent)
        assert (refused.status_code, refused.json()) == (401, {"error": "invalid_token"})
    both = w.auth.token(client, aud=[w.run_url, w.url])
    assert (await start_run(w, both)).status_code == 401
    assert w.runs._runs == {}


async def test_the_run_start_token_gets_nothing_from_the_mcp_server(w):
    client, _ = await host_agent(w)
    response = await post(w, await agent_token(w, client, w.run_url))
    assert response.status_code == 401 and exchanges(w) == 0


async def test_each_application_has_its_own_route_only(w):
    async with httpx.AsyncClient(trust_env=False) as http:
        assert (await http.post(f"{w.issuer_url}{wire.RUN_PATH}")).status_code == 404
        run_base = w.run_url.removesuffix(wire.RUN_PATH)
        assert (await http.post(f"{run_base}{wire.TOKEN_PATH}")).status_code == 404


async def test_by_default_nothing_serves_run_start_and_a_handle_gets_no_context():
    async with world() as w:
        assert w.runs is None and not hasattr(w, "run_url")
        client = await w.agent("payer", caller="host-only")
        token = w.auth.token(client)
        result = await check(w, token, wire.RUN_HANDLE_PREFIX + "A" * 43)
        assert result["isError"] is True and w.spy.seen == []
        assert (await check(w, token))["structuredContent"]["decision"] == "allow"


async def test_many_live_runs_are_not_held_to_the_limit_for_other_exchanges():
    """One exchange for each run: the limit of 30 a minute for calls in no run isn't theirs."""
    async with world(run_start=True, exchange_limit=ExchangeLimit(1)) as w:
        client, token = await host_agent(w)
        for _ in range(35):
            result = await check(w, token, await new_run(w, client))
            assert result["structuredContent"]["decision"] == "allow", json.dumps(result)
        assert exchanges(w) == 35
        await check(w, token)  # the one for calls in no run
        assert (await check(w, await agent_token(w, client, w.url)))["isError"] is True


async def test_run_exchanges_have_their_own_limit():
    async with world(run_start=True, run_exchange_limit=ExchangeLimit(2)) as w:
        client, token = await host_agent(w)
        handles = [await new_run(w, client) for _ in range(3)]
        results = [await check(w, token, handle) for handle in handles]
        assert [r["isError"] for r in results] == [False, False, True]
        assert exchanges(w) == 2
