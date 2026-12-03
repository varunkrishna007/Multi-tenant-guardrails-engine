"""M8-04 steps 1 to 3 end to end, offline: a test authorization server, the real context
issuer, a guard service with the fake model, and the MCP server over Streamable HTTP, each on
its own loopback port in the test's process. Needs the ``mcp`` extra."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("mcp", reason="needs the mcp extra: uv sync --extra mcp")
uvicorn = pytest.importorskip("uvicorn")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "engine"))
sys.path.insert(0, str(HERE.parent / "issuer"))

import httpx  # noqa: E402
import httpx2  # noqa: E402
from agent_auth_fixtures import Keys  # noqa: E402
from engine_fixtures import bundle, directory, profile, settings  # noqa: E402
from mcp import Client  # noqa: E402
from mcp.client.auth.extensions.client_credentials import (  # noqa: E402
    PrivateKeyJWTOAuthProvider,
    SignedJWTParameters,
)
from mcp.client.streamable_http import streamable_http_client  # noqa: E402
from oauth_test_server import OAuthClient, TestAuthServer  # noqa: E402
from registry_helpers import register_agent, set_agent_enabled  # noqa: E402

from guardrail_engine.decision import FakeDecisionModel  # noqa: E402
from guardrail_engine.engine import build_engine  # noqa: E402
from guardrail_engine.guard.audit import InMemoryAuditSink  # noqa: E402
from guardrail_engine.guard.signed_context import (  # noqa: E402
    Ed25519ContextSigner,
    Ed25519ContextVerifier,
    KeyEntry,
    Keyset,
)
from guardrail_engine.issuer import wire  # noqa: E402
from guardrail_engine.issuer.adapters.http_app import create_issuer_app  # noqa: E402
from guardrail_engine.issuer.adapters.run_app import create_run_start_app  # noqa: E402
from guardrail_engine.issuer.memory import InMemoryAgentRegistry, InMemoryRunStore  # noqa: E402
from guardrail_engine.issuer.model import AgentRegistration  # noqa: E402
from guardrail_engine.issuer.runs import RunStarter  # noqa: E402
from guardrail_engine.issuer.service import ContextIssuer  # noqa: E402
from guardrail_engine.mcp_server import skills  # noqa: E402
from guardrail_engine.mcp_server.adapters.exchange import ExchangeClient  # noqa: E402
from guardrail_engine.mcp_server.adapters.http import (  # noqa: E402
    CLIENT_CREDENTIALS_EXTENSION,
    check_resource_url,
    create_http_app,
    metadata_url,
)
from guardrail_engine.mcp_server.adapters.server import guard_client  # noqa: E402
from guardrail_engine.mcp_server.context_cache import ExchangeLimit  # noqa: E402
from guardrail_engine.mcp_server.limits import PerAgentLimiters  # noqa: E402
from guardrail_engine.mcp_server.tools import META_PREFIX, REQUEST_ID_META, TOOLS  # noqa: E402
from guardrail_engine.registrar.memory import InMemoryRegistrarStore  # noqa: E402
from guardrail_engine.sdk.adapters.remote import connect  # noqa: E402
from guardrail_engine.service.adapters.fastapi_app import create_check_app  # noqa: E402
from guardrail_engine.service.adapters.uvicorn_server import open_listener  # noqa: E402
from guardrail_engine.signing.adapters.agent_token import JwtAgentTokenVerifier  # noqa: E402
from guardrail_engine.signing.adapters.client_assertion import (  # noqa: E402
    ClientAssertionSigner,
    ClientAssertionVerifier,
)
from guardrail_engine.signing.adapters.ed25519 import Ed25519Key  # noqa: E402
from guardrail_engine.signing.adapters.service_http import HttpJwks, service_client  # noqa: E402

MODERN, LEGACY = "2026-07-28", "2025-11-25"
INPUT = "mute_check_input"
TENANTS = ("t_dogfood", "t_otherco")
ISSUER_NAME = "context-issuer"
ISSUER_ID = "https://issuer.test.invalid"
MCP_CLIENT = "mute-mcp-server"
ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": MODERN,
    "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


class Recorder:
    """An ASGI wrapper that keeps every byte sent to the service behind it."""

    def __init__(self, app) -> None:
        self.app = app
        self.heard: list[bytes] = []
        self.paths: list[str] = []
        self.delay = 0.0
        self.answer: tuple[int, bytes] | None = None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        self.paths.append(scope["path"])
        self.heard.append(repr(scope["headers"]).encode() + scope["query_string"])

        async def listen():
            message = await receive()
            if message["type"] == "http.request":
                self.heard.append(message.get("body", b""))
            return message

        await asyncio.sleep(self.delay)
        if self.answer is not None:
            status, body = self.answer
            await send({"type": "http.response.start", "status": status, "headers": []})
            return await send({"type": "http.response.body", "body": body})
        await self.app(scope, listen, send)


class Spy:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.seen: list[tuple] = []
        self.cancelled = 0

    async def check(self, ctx, guard_point, content):
        self.seen.append((ctx, guard_point, content))
        try:
            return await self.engine.check(ctx, guard_point, content)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


class _Uvicorn(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):
        yield


@contextlib.asynccontextmanager
async def served(app, listener):
    server = _Uvicorn(uvicorn.Config(app, log_config=None, access_log=False))
    task = asyncio.ensure_future(server.serve(sockets=[listener.sock]))
    try:
        while not server.started and not task.done():
            await asyncio.sleep(0.01)
        assert server.started
        yield
    finally:
        server.should_exit = True
        await task
        listener.close()


class World:
    """The four parts, and what each was sent."""

    async def agent(
        self, client_id, tenant=TENANTS[0], agent_id=None, caller="model", register=True
    ) -> OAuthClient:
        agent_id = agent_id or "ag_" + client_id.replace("-", "")
        client = self.auth.add(
            OAuthClient(client_id, Keys(f"k-{client_id}", "ES256"), tenant, agent_id, caller)
        )
        if register:
            await register_agent(
                self.registrar, AgentRegistration(tenant, agent_id, client_id, caller)
            )
        return client

    async def disable(self, client: OAuthClient) -> None:
        await set_agent_enabled(self.registrar, client.tenant_id, client.agent_id, False)

    def verified(self, ctx):
        return self.contexts.verify(ctx.signed_context)


@contextlib.asynccontextmanager
async def world(*, serve_mcp=True, run_start=False, **http_options):
    """``serve_mcp=False`` leaves the MCP server's port free, for a server run as a process.
    ``run_start=True`` also serves the issuer's run-start application, which is off by
    default."""
    w = World()
    auth_listener, issuer_listener, guard_listener, mcp_listener = (
        open_listener("127.0.0.1", 0, None) for _ in range(4)
    )
    w.url = f"{mcp_listener.url}/mcp"
    w.auth = TestAuthServer(auth_listener.url, w.url)
    w.auth_app = Recorder(w.auth.app())

    key = Ed25519Key.generate()
    signer = Ed25519ContextSigner(key, "ci-1", ISSUER_NAME)
    w.contexts = Ed25519ContextVerifier(
        Keyset([KeyEntry("ci-1", key.verifier(), time.time() - 60)]), [ISSUER_NAME]
    )
    w.model = FakeDecisionModel()
    w.audit = InMemoryAuditSink()
    engine = await build_engine(
        settings("test"),
        verifier=w.contexts,
        tenants=directory(*(profile(t) for t in TENANTS)),
        model=w.model,
        audit=w.audit,
    )
    for tenant in TENANTS:
        await engine.bootstrap_publish(bundle(tenant))
    w.spy = Spy(engine)
    w.guard_app = Recorder(create_check_app(w.spy))

    w.registry = InMemoryAgentRegistry()
    w.registrar = InMemoryRegistrarStore(w.registry)
    w.active = set(TENANTS)

    async def is_active(tenant_id):
        return tenant_id in w.active

    clients = [service_client(auth_listener.url, max_connections=8) for _ in range(3)]
    w.runs = InMemoryRunStore(w.registry) if run_start else None
    issuer = ContextIssuer(
        JwtAgentTokenVerifier(
            auth_listener.url, w.url, HttpJwks(f"{auth_listener.url}/jwks", clients[0])
        ),
        w.registry,
        is_active,
        signer,
        runs=w.runs,
    )
    run_listener = open_listener("127.0.0.1", 0, None) if run_start else None
    run_app = None
    if run_listener is not None:
        w.run_url = w.auth.run_start_resource = f"{run_listener.url}{wire.RUN_PATH}"
        clients.append(service_client(auth_listener.url, max_connections=8))
        starter = RunStarter(
            JwtAgentTokenVerifier(
                auth_listener.url, w.run_url, HttpJwks(f"{auth_listener.url}/jwks", clients[-1])
            ),
            w.registry,
            is_active,
            w.runs,
            mcp_resource=w.url,
        )
        w.run_app = run_app = Recorder(create_run_start_app(starter))
    mcp_keys = w.mcp_keys = Keys("mcp-1", "ES256")
    w.guard_url, w.issuer_url = guard_listener.url, issuer_listener.url
    w.port = int(mcp_listener.url.rsplit(":", 1)[1])
    w.issuer_app = Recorder(
        create_issuer_app(
            issuer,
            ClientAssertionVerifier(MCP_CLIENT, ISSUER_ID, _Static(mcp_keys)),
        )
    )
    checks = guard_client(guard_listener.url, 64)
    clients.append(checks)  # a client that is passed in is its maker's to close
    guard = connect(guard_listener.url, environ={}, client=checks)
    exchange = ExchangeClient(
        issuer_listener.url,
        ClientAssertionSigner(
            mcp_keys.pem, kid=mcp_keys.kid, client_id=MCP_CLIENT, audience=ISSUER_ID
        ),
        clients[1],
    )
    w.mcp_app = app = create_http_app(
        guard,
        resource_url=w.url,
        authorization_server=auth_listener.url,
        verifier=JwtAgentTokenVerifier(
            auth_listener.url, w.url, HttpJwks(f"{auth_listener.url}/jwks", clients[2])
        ),
        exchange=exchange,
        **http_options,
    )
    if not serve_mcp:
        mcp_listener.close()
    try:
        async with (
            served(w.auth_app, auth_listener),
            served(w.issuer_app, issuer_listener),
            served(w.guard_app, guard_listener),
            served(app, mcp_listener) if serve_mcp else contextlib.nullcontext(),
            served(run_app, run_listener) if run_app else contextlib.nullcontext(),
        ):
            yield w
    finally:
        await guard.aclose()
        for client in clients:
            await client.aclose()
        await engine.shutdown()


class _Static:
    def __init__(self, *keys) -> None:
        self.keys = keys

    async def fetch(self):
        return {"keys": [k.jwk() for k in self.keys]}


@pytest.fixture
async def w():
    async with world() as built:
        yield built


@contextlib.asynccontextmanager
async def client_with(url, token, mode="auto"):
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(url, http_client=http), mode=mode) as client,
    ):
        yield client


def message(method="tools/call", params=None, *, ident=1):
    body = dict(params or {})
    body["_meta"] = {**ENVELOPE, **body.get("_meta", {})}
    return {"jsonrpc": "2.0", "id": ident, "method": method, "params": body}


def mcp_headers(token, method="tools/call", name=INPUT, **more):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MODERN,
        "Mcp-Method": method,
        "Mcp-Name": name,
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return {k: v for k, v in {**headers, **more}.items() if v is not None}


async def post(w, token, *, content="hello", headers=None, body=None, url=None, **kw):
    body = body or message(params={"name": INPUT, "arguments": {"content": content}})
    async with httpx.AsyncClient(trust_env=False) as http:
        return await http.post(
            url or w.url, content=json.dumps(body), headers=headers or mcp_headers(token), **kw
        )


def nothing_went_further(w) -> bool:
    return w.issuer_app.paths == [] and w.guard_app.paths == [] and w.spy.seen == []


# --------------------------------------------------------------------------- metadata, challenge


async def test_a_request_with_no_token_is_told_where_to_get_one(w):
    response = await post(w, None)
    challenge = response.headers["www-authenticate"]
    assert response.status_code == 401 and challenge.startswith("Bearer ")
    assert f'resource_metadata="{metadata_url(w.url)}"' in challenge
    assert 'scope="mute:check"' in challenge and "error=" not in challenge
    assert nothing_went_further(w)
    async with httpx.AsyncClient(trust_env=False) as http:
        found = await http.get(metadata_url(w.url))
    assert found.status_code == 200
    assert found.json() == {
        "resource": w.url,
        "authorization_servers": [w.auth.issuer],
        "scopes_supported": ["mute:check"],
        "bearer_methods_supported": ["header"],
        "resource_name": "Mute",
    }
    assert metadata_url("https://h.example/a/mcp") == (
        "https://h.example/.well-known/oauth-protected-resource/a/mcp"
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"aud": "https://other.test.invalid/mcp"},
        {"aud": ["{url}", "https://issuer.test.invalid/runs"]},
        {"iss": "https://elsewhere.test.invalid"},
        {"iat": 1_000, "exp": 1_300},
        {"mute_tenant": None},
        {"mute_agent": None},
        {"mute_caller": None},
        {"mute_caller": "both"},
        {"client_id": None},
    ],
    ids=lambda c: "-".join(c),
)
async def test_a_bad_token_gets_401_and_goes_no_further(w, changes):
    agent = await w.agent("claims")
    if isinstance(changes.get("aud"), list):
        changes = {"aud": [w.url, changes["aud"][1]]}
    response = await post(w, w.auth.token(agent, **changes))
    assert response.status_code == 401
    assert 'error="invalid_token"' in response.headers["www-authenticate"]
    assert 'scope="mute:check"' in response.headers["www-authenticate"]
    assert nothing_went_further(w)


@pytest.mark.parametrize("kind", ["unsigned", "shared-secret", "no-kid", "id-token", "strangers"])
async def test_a_token_signed_the_wrong_way_goes_no_further(w, kind):
    import jwt

    agent = await w.agent("claims")
    good = jwt.decode(w.auth.token(agent), options={"verify_signature": False})
    if kind == "unsigned":
        token = jwt.encode(good, None, algorithm="none", headers={"typ": "at+jwt", "kid": "as-1"})
    elif kind == "shared-secret":
        headers = {"typ": "at+jwt", "kid": "as-1"}
        token = jwt.encode(good, "s" * 64, algorithm="HS256", headers=headers)
    elif kind == "no-kid":
        token = w.auth.keys.sign(good, kid=None)
    elif kind == "id-token":
        token = w.auth.keys.sign(good, typ="JWT")
    else:
        token = Keys("as-1").sign(good)
    response = await post(w, token)
    assert response.status_code == 401 and nothing_went_further(w)


async def test_without_the_scope_it_is_403_and_says_which(w):
    agent = await w.agent("claims")
    response = await post(w, w.auth.token(agent, scope="openid"))
    challenge = response.headers["www-authenticate"]
    assert response.status_code == 403 and 'error="insufficient_scope"' in challenge
    assert 'scope="mute:check"' in challenge and "resource_metadata=" in challenge
    assert nothing_went_further(w)


async def test_where_a_token_is_read_from(w):
    token = w.auth.token(await w.agent("claims"))
    base = mcp_headers(None)
    for headers in (
        {**base, "Authorization": "Basic abc"},
        {**base, "Authorization": "Bearer"},
        {**base, "Authorization": f"Bearer {token} extra"},
        [*base.items(), ("Authorization", f"Bearer {token}"), ("Authorization", "Bearer x")],
    ):
        assert (await post(w, None, headers=headers)).status_code == 401
    in_url = await post(w, None, url=f"{w.url}?access_token={token}")
    assert in_url.status_code == 401 and nothing_went_further(w)
    lower = await post(w, None, headers={**base, "Authorization": f"bearer {token}"})
    assert lower.status_code == 200


async def test_only_post_and_only_the_known_paths(w):
    token = w.auth.token(await w.agent("claims"))
    root = w.url.removesuffix("/mcp")
    async with httpx.AsyncClient(trust_env=False) as http:
        auth = {"Authorization": f"Bearer {token}"}
        for method in ("GET", "DELETE", "PUT"):
            response = await http.request(method, w.url, headers=auth)
            assert (response.status_code, response.headers["allow"]) == (405, "POST")
            assert (await http.request(method, w.url)).status_code == 401
        assert (await http.get(f"{root}/healthz")).json() == {"status": "ok"}
        for path in ("/", "/mcp/", "/token", "/.well-known/oauth-protected-resource"):
            assert (await http.get(root + path, headers=auth)).status_code == 404
        assert (await http.post(metadata_url(w.url))).status_code == 405
    assert nothing_went_further(w)


async def test_an_origin_not_allowed_is_403_even_with_a_good_token(w):
    token = w.auth.token(await w.agent("claims"))
    for origin in ("http://evil.example", "null", w.url.removesuffix("/mcp")):
        headers = mcp_headers(token, Origin=origin)
        assert (await post(w, None, headers=headers)).status_code == 403
    async with httpx.AsyncClient(trust_env=False) as http:
        for url in (metadata_url(w.url), w.url.removesuffix("/mcp") + "/healthz"):
            assert (
                await http.get(url, headers={"Origin": "http://evil.example"})
            ).status_code == 403
    wrong_host = await post(w, None, headers=mcp_headers(token, Host="evil.example"))
    assert wrong_host.status_code == 421 and nothing_went_further(w)


async def test_an_origin_on_the_list_is_let_in():
    async with world(allowed_origins=["https://console.test.invalid"]) as w:
        token = w.auth.token(await w.agent("claims"))
        headers = mcp_headers(token, Origin="https://console.test.invalid")
        assert (await post(w, None, headers=headers)).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"Mcp-Method": "tools/list"},
        {"Mcp-Name": "mute_check_output"},
        {"MCP-Protocol-Version": "2025-06-18"},
        {"MCP-Protocol-Version": "2025-11-25"},
        {"MCP-Protocol-Version": None},
        {"Mcp-Method": None},
    ],
)
async def test_headers_that_do_not_match_the_body_are_refused(w, headers):
    token = w.auth.token(await w.agent("claims"))
    response = await post(w, None, headers=mcp_headers(token, **headers))
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == -32020
    assert w.guard_app.paths == [] and w.spy.seen == []


async def test_a_version_header_sent_twice_is_a_mismatch(w):
    token = w.auth.token(await w.agent("claims"))
    headers = [*mcp_headers(token).items(), ("MCP-Protocol-Version", LEGACY)]
    response = await post(w, None, headers=headers)
    assert response.status_code == 400 and response.json()["error"]["code"] == -32020
    assert w.spy.seen == []


async def test_a_body_over_the_limit_is_refused():
    async with world(max_request_bytes=2000) as w:
        token = w.auth.token(await w.agent("claims"))
        assert (await post(w, token, content="x" * 5000)).status_code == 413
        assert nothing_went_further(w)


@pytest.mark.parametrize(
    "url",
    [
        "http://mcp.example.com/mcp",
        "https://mcp.example.com",
        "https://mcp.example.com/",
        "https://mcp.example.com/mcp/",
        "https://mcp.example.com/mcp#x",
        "https://mcp.example.com/mcp?a=1",
        "https://mcp.example.com/.well-known/x",
    ],
)
def test_the_resource_url(url):
    with pytest.raises(ValueError):
        check_resource_url(url)


# --------------------------------------------------------------------------- a check


@pytest.mark.parametrize(("mode", "version"), [("auto", MODERN), ("legacy", LEGACY)])
async def test_both_protocol_eras_check_with_no_session(w, mode, version):
    agent = await w.agent("claims")
    async with client_with(w.url, w.auth.token(agent), mode) as client:
        assert client.session.protocol_version == version
        listed = [t.name for t in (await client.list_tools()).tools]
        result = await client.call_tool(INPUT, {"content": "hello"})
        skill = await client.read_resource(skills.SKILL_URI)
        extensions = client.server_capabilities.extensions
    assert listed == list(TOOLS) and result.structured_content["decision"] == "allow"
    assert skill.contents[0].text == skills.load_files()[skills.SKILL_URI].text
    if mode == "auto":
        assert extensions == {skills.EXTENSION_ID: {}, CLIENT_CREDENTIALS_EXTENSION: {}}
    [(ctx, point, content)] = w.spy.seen
    verified = w.verified(ctx)
    assert (verified.tenant_id, verified.agent_id) == (agent.tenant_id, agent.agent_id)
    assert (point, content) == ("input", "hello")
    record = w.audit.records[-1]
    assert (record.tenant_id, record.agent_id) == (agent.tenant_id, agent.agent_id)


async def test_no_session_id_is_ever_given(w):
    token = w.auth.token(await w.agent("claims"))
    response = await post(w, token)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert "mcp-session-id" not in response.headers
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": LEGACY,
            "capabilities": {},
            "clientInfo": {"name": "old", "version": "1"},
        },
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    old = await post(w, None, body=initialize, headers=headers)
    assert old.status_code == 200 and "mcp-session-id" not in old.headers


async def test_the_agents_token_goes_to_the_issuer_and_nowhere_else(w, caplog):
    caplog.set_level(logging.DEBUG)
    agent = await w.agent("claims")
    token = w.auth.token(agent)
    signature = token.rsplit(".", 1)[1].encode()
    async with client_with(w.url, token) as client:
        await client.call_tool(INPUT, {"content": "hello"})
        await client.call_tool(INPUT, {"content": "x", "MARKER": 1})
    await post(w, w.auth.token(agent, scope="openid"))
    assert signature in b"".join(w.issuer_app.heard)
    assert signature not in b"".join(w.guard_app.heard)
    [(ctx, _, _)] = w.spy.seen
    assert token not in repr(ctx)
    ours = "\n".join(
        r.getMessage() for r in caplog.records if r.name.startswith("guardrail_engine")
    )
    assert signature.decode() not in ours and ctx.signed_context not in ours


async def test_the_issuer_is_asked_with_only_the_exchanges_parameters(w):
    from urllib.parse import parse_qs

    token = w.auth.token(await w.agent("claims"))
    await post(w, token)
    [body] = [h for h in w.issuer_app.heard if h.startswith(b"grant_type=")]
    sent = parse_qs(body.decode())
    assert set(sent) == wire.PARAMETERS and sent["subject_token"] == [token]
    assert not any(t in body.decode() for t in TENANTS)  # no tenant is ever named


@pytest.mark.parametrize(
    "arguments",
    [
        {"content": "x", "tenant_id": TENANTS[1]},
        {"content": "x", "agent_id": "ag_other"},
        {"content": "x", "agent": "ag_other"},
    ],
)
async def test_no_argument_names_a_tenant_or_an_agent(w, arguments):
    agent = await w.agent("claims", caller="host-only")
    async with client_with(w.url, w.auth.token(agent)) as client:
        result = await client.call_tool(INPUT, arguments)
        extra = await client.call_tool(
            INPUT, {"content": "x"}, meta={META_PREFIX + "agent_id": "ag_other"}
        )
        ignored = await client.call_tool(
            INPUT, {"content": "x"}, meta={"tenant_id": TENANTS[1], "agent_id": "ag_other"}
        )
    assert result.is_error and extra.is_error and not ignored.is_error
    [(ctx, _, _)] = w.spy.seen
    assert (w.verified(ctx).tenant_id, w.verified(ctx).agent_id) == (TENANTS[0], agent.agent_id)


async def test_the_caller_setting_is_each_agents_own_on_one_server(w):
    host = await w.agent("host-code", caller="host-only")
    model = await w.agent("model-tools", caller="model")
    meta = {REQUEST_ID_META: "req-77"}
    results = {}
    for name, agent in (("host", host), ("model", model)):
        async with client_with(w.url, w.auth.token(agent)) as client:
            results[name] = await client.call_tool(INPUT, {"content": "x"}, meta=meta)
    assert results["host"].structured_content["request_id"] == "req-77"
    refusal = results["model"]
    assert refusal.is_error and refusal.structured_content is None
    assert "nothing was sent" in refusal.content[0].text
    assert len(w.spy.seen) == 1


async def test_a_token_that_claims_to_be_host_only_when_the_registry_says_model_gets_nothing(w):
    agent = await w.agent("model-tools", caller="model")
    token = w.auth.token(agent, mute_caller="host-only")
    async with client_with(w.url, token) as client:
        result = await client.call_tool(INPUT, {"content": "x"}, meta={REQUEST_ID_META: "req-1"})
    assert result.is_error and result.structured_content is None
    assert w.spy.seen == [] and w.guard_app.paths == []


# --------------------------------------------------------------------------- cutting off


async def assert_held(w, token, sent=0):
    async with client_with(w.url, token) as client:
        result = await client.call_tool(INPUT, {"content": "x"})
    assert result.is_error and result.structured_content is None
    assert "not allowed" in result.content[0].text
    assert len(w.spy.seen) == sent


async def test_disabling_one_agent_leaves_the_tenants_other_agents(w):
    one, two = await w.agent("one"), await w.agent("two")
    await w.disable(one)
    await assert_held(w, w.auth.token(one))
    async with client_with(w.url, w.auth.token(two)) as client:
        assert (await client.call_tool(INPUT, {"content": "x"})).is_error is False


@pytest.mark.parametrize("why", ["unregistered", "suspended", "wrong-agent", "wrong-tenant"])
async def test_what_the_issuer_will_not_sign_is_withheld(w, why):
    agent = await w.agent("claims", register=why != "unregistered")
    changes = {
        "wrong-agent": {"mute_agent": "ag_someoneelse"},
        "wrong-tenant": {"mute_tenant": TENANTS[1]},
    }.get(why, {})
    if why == "suspended":
        w.active.discard(agent.tenant_id)
    await assert_held(w, w.auth.token(agent, **changes))
    assert w.guard_app.paths == []


@pytest.mark.parametrize(
    "fault", ["slow", "500", "not-json", "an-allow", "a-v2-context", "wrong-type"]
)
async def test_an_exchange_that_does_not_work_withholds_in_good_time(w, fault):
    token = w.auth.token(await w.agent("claims"))
    good = {
        "access_token": "v3.a.b.c",
        "issued_token_type": wire.CONTEXT_TOKEN_TYPE,
        "token_type": "N_A",
        "expires_in": 120,
    }
    if fault == "slow":
        w.issuer_app.delay = 3.0
    else:
        w.issuer_app.answer = {
            "500": (500, json.dumps(good).encode()),
            "not-json": (200, b"<html>"),
            "an-allow": (200, b'{"decision": "allow"}'),
            "a-v2-context": (200, json.dumps({**good, "access_token": "v2.a.b.c"}).encode()),
            "wrong-type": (200, json.dumps({**good, "token_type": "Bearer"}).encode()),
        }[fault]
    started = time.monotonic()
    await assert_held(w, token)
    assert time.monotonic() - started < 2.5
    assert w.issuer_app.paths == ["/token"] and w.guard_app.paths == []  # asked once


async def test_exchanges_that_keep_failing_stop_reaching_the_issuer():
    async with world(exchange_limit=ExchangeLimit(3)) as w:
        agent = await w.agent("claims")
        await w.disable(agent)
        token = w.auth.token(agent)
        for _ in range(8):
            assert (await post(w, token)).json()["result"]["isError"] is True
        assert len(w.issuer_app.paths) == 3 and w.spy.seen == []


# --------------------------------------------------------------------------- the cache


async def test_one_exchange_serves_a_token_until_its_context_is_old(w):
    agent = await w.agent("claims")
    first, second = w.auth.token(agent), w.auth.token(agent)
    assert first != second
    await asyncio.gather(*(post(w, first) for _ in range(8)))  # an agent's limit at once
    assert len(w.issuer_app.paths) == 1 and len(w.spy.seen) == 8
    assert len({ctx.signed_context for ctx, _, _ in w.spy.seen}) == 1
    await post(w, second)
    assert len(w.issuer_app.paths) == 2


async def test_with_many_tenants_and_agents_at_once_no_request_gets_anothers_context(w):
    agents = [
        await w.agent(f"agent-{n}", tenant=TENANTS[n % 2], caller="host-only") for n in range(8)
    ]
    tokens = {a.client_id: w.auth.token(a) for a in agents}

    async def one(agent, n):
        body = message(
            params={
                "name": INPUT,
                "arguments": {"content": f"from {agent.client_id}"},
                "_meta": {REQUEST_ID_META: f"{agent.client_id}.{n}"},
            }
        )
        return await post(w, tokens[agent.client_id], body=body)

    asked = [(a, n) for n in range(6) for a in agents]
    responses = await asyncio.gather(*(one(a, n) for a, n in asked))
    for (agent, n), response in zip(asked, responses, strict=True):
        answer = response.json()["result"]["structuredContent"]
        assert answer["request_id"] == f"{agent.client_id}.{n}"  # each got its own answer
        # With this many at once the engine's own capacity limit may turn some away.
        assert answer["decision"] == "allow" or answer["capacity_limited"], answer
    by_client = {a.client_id: a for a in agents}
    assert len(w.spy.seen) == 48
    for ctx, _, content in w.spy.seen:
        sender = by_client[content.removeprefix("from ")]
        verified = w.verified(ctx)
        assert (verified.tenant_id, verified.agent_id) == (sender.tenant_id, sender.agent_id)
        assert ctx.request_id.startswith(sender.client_id + ".")
    assert len(w.issuer_app.paths) == 8


# --------------------------------------------------------------------------- limits, cancel


async def test_one_agent_at_its_limit_does_not_stop_another():
    async with world(limiters=PerAgentLimiters(max_in_flight=1)) as w:
        busy, quiet = await w.agent("busy"), await w.agent("quiet")
        w.model.latency_s = 0.4
        mine, theirs = w.auth.token(busy), w.auth.token(quiet)
        results = await asyncio.gather(post(w, mine), post(w, mine), post(w, theirs))
        errors = [r.json()["result"]["isError"] for r in results]
        assert sorted(errors[:2]) == [False, True] and errors[2] is False
        assert len(w.spy.seen) == 2


async def test_a_dropped_connection_cancels_the_check(w):
    token = w.auth.token(await w.agent("claims"))
    await post(w, token)  # the context is held, so the next call goes straight to the check
    w.model.latency_s = 3.0
    with pytest.raises(httpx.ReadTimeout):
        await post(w, token, timeout=0.5)
    async with asyncio.timeout(1.5):  # well before the model would have answered
        while not w.spy.cancelled:
            await asyncio.sleep(0.01)
    assert w.spy.cancelled == 1


async def test_a_dropped_connection_cancels_an_older_clients_check_too(w):
    token = w.auth.token(await w.agent("claims"))
    await post(w, token)
    w.model.latency_s = 3.0
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": LEGACY,
    }
    body = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": INPUT, "arguments": {"content": "old"}},
    }
    with pytest.raises(httpx.ReadTimeout):
        await post(w, None, headers=headers, body=body, timeout=0.5)
    async with asyncio.timeout(1.5):
        while not w.spy.cancelled:
            await asyncio.sleep(0.01)
    assert w.spy.cancelled == 1 and w.spy.seen[-1][2] == "old"


async def test_the_sdks_client_cancelling_a_call_cancels_the_check(w):
    token = w.auth.token(await w.agent("claims"))
    async with client_with(w.url, token) as client:
        await client.call_tool(INPUT, {"content": "x"})
        w.model.latency_s = 3.0
        task = asyncio.ensure_future(client.call_tool(INPUT, {"content": "y"}))
        while len(w.spy.seen) < 2:
            await asyncio.sleep(0.01)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        async with asyncio.timeout(1.5):
            while not w.spy.cancelled:
                await asyncio.sleep(0.01)
        w.model.latency_s = 0.0


# --------------------------------------------------------------------------- end to end


async def test_the_sdks_private_key_client_end_to_end(w):
    """The client finds the authorization server from the 401, signs its own assertion, asks
    for a token for this server, and checks."""
    agent = await w.agent("sdk-agent")

    class Storage:
        tokens = None
        info = None

        async def get_tokens(self):
            return self.tokens

        async def set_tokens(self, tokens):
            self.tokens = tokens

        async def get_client_info(self):
            return self.info

        async def set_client_info(self, info):
            self.info = info

    parameters = SignedJWTParameters(
        issuer=agent.client_id,
        subject=agent.client_id,
        signing_key=agent.keys.pem.decode(),
        signing_algorithm="ES256",
        lifetime_seconds=60,
    )
    provider = PrivateKeyJWTOAuthProvider(
        server_url=w.url,
        storage=Storage(),
        client_id=agent.client_id,
        assertion_provider=parameters.create_assertion_provider(),
        issuer=w.auth.issuer,
        scope="mute:check",
    )
    async with (
        httpx2.AsyncClient(auth=provider) as http,
        Client(streamable_http_client(w.url, http_client=http)) as client,
    ):
        result = await client.call_tool(INPUT, {"content": "hello"})
    assert result.structured_content["decision"] == "allow"
    assert [r["resource"] for r in w.auth.requests] == [w.url]
    assert w.auth.requests[0]["grant_type"] == "client_credentials"
    assert [a["aud"] for a in w.auth.assertions] == [w.auth.issuer]  # RFC 10070: only it
    assert w.audit.records[-1].agent_id == agent.agent_id


# --------------------------------------------------------------------------- the process


def process_args(w, key_file, **changes) -> list[str]:
    values = {
        "resource-url": w.url,
        "port": str(w.port),
        "authorization-server": w.auth.issuer,
        "jwks-url": f"{w.auth.issuer}/jwks",
        "context-issuer-url": w.issuer_url,
        "context-issuer-id": ISSUER_ID,
        "client-id": MCP_CLIENT,
        "client-key-id": w.mcp_keys.kid,
        "client-key-file": str(key_file),
        "guard-url": w.guard_url,
        **{k.replace("_", "-"): v for k, v in changes.items()},
    }
    flat = [part for name, value in values.items() for part in (f"--{name}", value)]
    return ["-m", "guardrail_engine.mcp_server.serve_http", *flat]


def key_file(tmp_path, keys, mode=0o600) -> Path:
    path = tmp_path / "mcp-key.pem"
    path.write_bytes(keys.pem)
    path.chmod(mode)
    return path


async def spawn(args, **env):
    return await asyncio.create_subprocess_exec(
        sys.executable,
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={"PATH": os.environ.get("PATH", ""), **env},
    )


async def test_the_command_serves_a_check_and_logs_nothing_of_it(tmp_path):
    async with world(serve_mcp=False) as w:
        agent = await w.agent("claims")
        token = w.auth.token(agent)
        process = await spawn(process_args(w, key_file(tmp_path, w.mcp_keys)))
        try:
            health = w.url.removesuffix("/mcp") + "/healthz"
            async with asyncio.timeout(20), httpx.AsyncClient(trust_env=False) as http:
                while True:
                    assert process.returncode is None, (await process.stderr.read()).decode()
                    try:
                        if (await http.get(health)).status_code == 200:
                            break
                    except httpx.TransportError:
                        await asyncio.sleep(0.05)
            allowed = await post(w, token, content="MARKER-content")
            refused = await post(w, w.auth.token(agent, scope="openid"))
            await post(w, "MARKER-token")
        finally:
            process.terminate()
            out, err = await asyncio.wait_for(process.communicate(), 20)
        assert allowed.json()["result"]["structuredContent"]["decision"] == "allow"
        assert refused.status_code == 403
        [(ctx, _, content)] = w.spy.seen
        assert content == "MARKER-content" and w.verified(ctx).agent_id == agent.agent_id
        logged = out.decode() + err.decode()
        for secret in ("MARKER", token, token.rsplit(".", 1)[1], ctx.signed_context):
            assert secret not in logged
        assert "PRIVATE KEY" not in logged


@pytest.mark.parametrize(
    ("case", "says"),
    [
        ("open-key-file", "owner-only"),
        ("not-a-key", "PEM private key"),
        ("provider-key", "GEMINI_API_KEY"),
        ("public-bind", "loopback"),
        ("plain-http-resource", "https"),
        ("remote-issuer", "https"),
        ("keys-held-too-briefly", "--keys-max-held-s"),
        ("keys-held-for-ever", "--keys-max-held-s"),
    ],
)
async def test_the_command_refuses_to_start(tmp_path, case, says):
    async with world(serve_mcp=False) as w:
        path = key_file(tmp_path, w.mcp_keys, 0o644 if case == "open-key-file" else 0o600)
        if case == "not-a-key":
            path.write_text("not a key")
        changes = {
            "public-bind": {"host": "0.0.0.0"},
            "plain-http-resource": {"resource_url": "http://mcp.example.com/mcp"},
            "remote-issuer": {"context_issuer_url": "http://issuer.example.com"},
            "keys-held-too-briefly": {"keys_max_held_s": "299"},
            "keys-held-for-ever": {"keys_max_held_s": "inf"},
        }.get(case, {})
        env = {"GEMINI_API_KEY": "sentinel-value-93"} if case == "provider-key" else {}
        process = await spawn(process_args(w, path, **changes), **env)
        out, err = await asyncio.wait_for(process.communicate(), 20)
        assert process.returncode == 2, err.decode()
        assert says in err.decode() and "sentinel-value-93" not in (out + err).decode()
