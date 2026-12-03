"""M8-04: the exchange and its endpoint. An agent's token in, a short ``v3`` context out, only
if the registry and the directory agree; the MCP server can't choose anything. Offline."""

from __future__ import annotations

import logging
import time
from urllib.parse import urlencode

import httpx
import jwt
import pytest
from agent_auth_fixtures import (
    AGENT,
    AS_ISSUER,
    CLIENT,
    OTHER_AGENT,
    OTHER_CLIENT,
    OTHER_TENANT,
    RESOURCE,
    TENANT,
    Jwks,
    Keys,
    claims,
)
from registry_helpers import register_agent, set_agent_enabled

from guardrail_engine.directory.cached import CachedTenantDirectory
from guardrail_engine.directory.memory import InMemoryDirectoryStore
from guardrail_engine.directory.model import TenantRecord
from guardrail_engine.guard.signed_context import (
    Ed25519ContextSigner,
    Ed25519ContextVerifier,
    KeyEntry,
    Keyset,
)
from guardrail_engine.issuer import wire
from guardrail_engine.issuer.adapters.http_app import MAX_BODY_BYTES, create_issuer_app
from guardrail_engine.issuer.memory import InMemoryAgentRegistry
from guardrail_engine.issuer.model import AgentRegistration
from guardrail_engine.issuer.service import (
    ContextIssuer,
    ExchangeRefused,
    IssuerUnavailableError,
)
from guardrail_engine.registrar.memory import InMemoryRegistrarStore
from guardrail_engine.signing.adapters.agent_token import JwtAgentTokenVerifier
from guardrail_engine.signing.adapters.client_assertion import (
    ASSERTION_TYPE,
    ClientAssertionSigner,
    ClientAssertionVerifier,
)
from guardrail_engine.signing.adapters.ed25519 import Ed25519Key
from guardrail_engine.tenant_scope import issue_scope

AS_KEYS = Keys("as-1")
MCP_KEYS = Keys("mcp-1", "ES256")
ISSUER_ID = "https://issuer.test.invalid"
MCP_CLIENT = "mute-mcp-server"
CONTEXT_ISSUER = "context-issuer"


def registration(**changes) -> AgentRegistration:
    values = {"tenant_id": TENANT, "agent_id": AGENT, "client_id": CLIENT, "caller": "model"}
    return AgentRegistration(**{**values, **changes})


class Kit:
    """An issuer with its own verifier, registry and directory, and the key it signs with."""

    def __init__(self) -> None:
        self.key = Ed25519Key.generate()
        self.signer = Ed25519ContextSigner(self.key, "ci-1", CONTEXT_ISSUER)
        self.contexts = Ed25519ContextVerifier(
            Keyset([KeyEntry("ci-1", self.key.verifier(), time.time() - 60)]), [CONTEXT_ISSUER]
        )
        self.registry = InMemoryAgentRegistry()
        self.registrar = InMemoryRegistrarStore(self.registry)
        self.active: set[str] = {TENANT, OTHER_TENANT}
        self.directory_down = False
        self.verified: list[str] = []
        outer = self

        class Verifier(JwtAgentTokenVerifier):
            async def verify(self, token):
                outer.verified.append(token)
                return await super().verify(token)

        self.issuer = ContextIssuer(
            Verifier(AS_ISSUER, RESOURCE, Jwks(AS_KEYS)), self.registry, self.is_active, self.signer
        )

    async def is_active(self, tenant_id: str) -> bool:
        if self.directory_down:
            raise ConnectionError("directory down")
        return tenant_id in self.active

    def agents(self, tenant: str = TENANT):
        return self.registry.scoped(issue_scope(tenant))

    async def register(self, **changes) -> None:
        await register_agent(self.registrar, registration(**changes), actor="op#ana")

    async def set_enabled(self, agent_id: str, enabled: bool) -> None:
        await set_agent_enabled(self.registrar, TENANT, agent_id, enabled, actor="admin#bo")


@pytest.fixture
async def kit():
    k = Kit()
    await k.register()
    return k


def token(**changes) -> str:
    return AS_KEYS.sign(claims(**changes))


async def refused(kit, subject) -> str:
    with pytest.raises(ExchangeRefused) as why:
        await kit.issuer.exchange(subject)
    return why.value.reason


# --------------------------------------------------------------------------- the exchange


async def test_the_context_names_the_tenant_and_agent_of_the_token(kit):
    issued = await kit.issuer.exchange(token())
    assert issued.context.startswith("v3.")
    verified = kit.contexts.verify(issued.context)
    assert (verified.tenant_id, verified.agent_id, verified.run_id) == (TENANT, AGENT, None)
    assert issued.expires_in == 120
    assert 118 <= verified.expires_at - time.time() <= 120
    assert issued.context not in repr(issued)


async def test_a_context_never_outlives_the_token(kit):
    now = int(time.time())
    issued = await kit.issuer.exchange(token(iat=now - 260, exp=now + 40))
    verified = kit.contexts.verify(issued.context)
    assert issued.expires_in <= 40 and verified.expires_at <= now + 40


async def test_a_token_in_its_last_second_or_in_the_leeway_gets_nothing(kit):
    now = int(time.time())
    for exp in (now, now - 5):
        assert await refused(kit, token(iat=now - 300, exp=exp)) == "expiring"


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"client_id": "agent-unknown"}, "not_registered"),
        ({"mute_tenant": OTHER_TENANT}, "not_registered"),  # the client is not that tenant's
        ({"mute_agent": OTHER_AGENT}, "agent_mismatch"),
        ({"mute_caller": "host-only"}, "caller_mismatch"),
        ({"scope": "openid"}, "insufficient_scope"),
        ({"aud": ISSUER_ID}, "wrong_audience"),
        ({"aud": [RESOURCE, ISSUER_ID]}, "wrong_audience"),
        ({"iss": "https://elsewhere.test.invalid"}, "wrong_issuer"),
    ],
)
async def test_a_token_the_registry_does_not_bear_out_gets_nothing(kit, changes, expected):
    assert await refused(kit, token(**changes)) == expected


async def test_a_drift_of_the_caller_setting_in_either_direction_is_refused(kit):
    await kit.register(agent_id=OTHER_AGENT, client_id=OTHER_CLIENT, caller="host-only")
    drifted = token(client_id=OTHER_CLIENT, mute_agent=OTHER_AGENT, mute_caller="model")
    assert await refused(kit, drifted) == "caller_mismatch"


async def test_disabling_one_agent_leaves_the_tenants_others(kit):
    await kit.register(agent_id=OTHER_AGENT, client_id=OTHER_CLIENT)
    theirs = token(client_id=OTHER_CLIENT, mute_agent=OTHER_AGENT)
    await kit.set_enabled(AGENT, False)
    assert await refused(kit, token()) == "disabled"
    assert (await kit.issuer.exchange(theirs)).context
    await kit.set_enabled(AGENT, True)
    assert (await kit.issuer.exchange(token())).context


async def test_a_tenant_that_is_not_active_gets_nothing(kit):
    kit.active.remove(TENANT)
    assert await refused(kit, token()) == "tenant_not_active"


async def test_the_real_directorys_answer_is_what_counts(kit):
    store = InMemoryDirectoryStore()
    directory = CachedTenantDirectory(store, ttl_s=0.0)
    record = TenantRecord(TENANT, "dogfood", "insurance")
    store._records[TENANT] = record

    async def is_active(tenant_id):
        return await directory.get(tenant_id) is not None

    issuer = ContextIssuer(
        JwtAgentTokenVerifier(AS_ISSUER, RESOURCE, Jwks(AS_KEYS)),
        kit.registry,
        is_active,
        kit.signer,
    )
    assert (await issuer.exchange(token())).context
    from dataclasses import replace

    for status in ("suspended", "offboarded", "terminating", "terminated"):
        store._records[TENANT] = replace(record, status=status)
        with pytest.raises(ExchangeRefused, match="tenant_not_active"):
            await issuer.exchange(token())


@pytest.mark.parametrize("part", ["directory", "registry", "signer"])
async def test_if_a_part_cannot_be_used_nothing_is_signed(kit, part):
    def broken(*a, **k):
        raise ConnectionError("down")

    if part == "directory":
        kit.directory_down = True
    elif part == "registry":
        kit.registry.scoped = broken
    else:
        kit.signer.issue_for_agent = broken
    with pytest.raises(IssuerUnavailableError):
        await kit.issuer.exchange(token())


async def test_the_log_names_who_and_what_happened_and_no_credential(kit, caplog):
    caplog.set_level(logging.INFO, logger="guardrail_engine.issuer")
    good = token()
    issued = await kit.issuer.exchange(good)
    await refused(kit, token(mute_agent=OTHER_AGENT))
    await refused(kit, "rubbish-MARKER")
    text = caplog.text
    assert CLIENT in text and TENANT in text and AGENT in text and "agent_mismatch" in text
    for secret in (good, good.split(".")[1], issued.context, "MARKER"):
        assert secret not in text


def test_a_context_cannot_be_set_to_live_longer():
    with pytest.raises(ValueError):
        ContextIssuer(None, None, None, None, max_ttl_s=121)


# --------------------------------------------------------------------------- the endpoint


def assertion(keys=MCP_KEYS, client_id=MCP_CLIENT, audience=ISSUER_ID) -> str:
    return ClientAssertionSigner(
        keys.pem, kid=keys.kid, client_id=client_id, audience=audience
    ).assertion()


def form(**changes) -> dict[str, str]:
    values = {
        "grant_type": wire.GRANT_TYPE,
        "subject_token": token(),
        "subject_token_type": wire.SUBJECT_TOKEN_TYPE,
        "requested_token_type": wire.CONTEXT_TOKEN_TYPE,
        "client_id": MCP_CLIENT,
        "client_assertion_type": ASSERTION_TYPE,
        "client_assertion": assertion(),
        **changes,
    }
    return {k: v for k, v in values.items() if v is not None}


async def post(kit, data=None, *, content=None, headers=None) -> httpx.Response:
    app = create_issuer_app(
        kit.issuer, ClientAssertionVerifier(MCP_CLIENT, ISSUER_ID, Jwks(MCP_KEYS))
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER_ID) as client:
        return await client.post(
            wire.TOKEN_PATH,
            content=content if content is not None else urlencode(data or form()),
            headers=headers or {"Content-Type": "application/x-www-form-urlencoded"},
        )


async def test_the_endpoint_answers_as_a_token_exchange(kit):
    response = await post(kit)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"access_token", "issued_token_type", "token_type", "expires_in"}
    assert (body["issued_token_type"], body["token_type"]) == (wire.CONTEXT_TOKEN_TYPE, "N_A")
    assert kit.contexts.verify(body["access_token"]).agent_id == AGENT


@pytest.mark.parametrize(
    "changes",
    [
        {"client_assertion": None},
        {"client_assertion": "rubbish"},
        {"client_assertion_type": "urn:other"},
        {"client_id": "someone-else"},
        {"client_id": None},
        {"client_assertion": assertion(Keys("mcp-1", "ES256"))},  # not the server's key
        {"client_assertion": assertion(client_id="someone-else")},
        {"client_assertion": assertion(audience=ISSUER_ID + "/token")},
    ],
    ids=lambda c: next(iter(c)) + ":" + str(next(iter(c.values())))[:12],
)
async def test_only_the_mcp_server_may_ask(kit, changes):
    response = await post(kit, form(**changes))
    assert (response.status_code, response.json()) == (401, {"error": "invalid_client"})
    assert kit.verified == []  # the subject token was not even read


@pytest.mark.parametrize(
    "body",
    [
        {"aud": [ISSUER_ID, "https://elsewhere.test.invalid"]},
        {"aud": "https://elsewhere.test.invalid"},
        {"exp_in": -100},
        {"exp_in": 121},
        {"sub": "someone-else"},
        {"iat": None},
    ],
)
async def test_the_servers_assertion_follows_the_audience_and_lifetime_rules(kit, body):
    now = int(time.time())
    values = {"iss": MCP_CLIENT, "sub": MCP_CLIENT, "aud": ISSUER_ID, "iat": now}
    values["exp"] = now + body.pop("exp_in", 60)
    values.update(body)
    signed = MCP_KEYS.sign({k: v for k, v in values.items() if v is not None})
    response = await post(kit, form(client_assertion=signed))
    assert response.status_code == 401 and kit.verified == []


async def test_a_shared_secret_assertion_is_not_taken(kit):
    now = int(time.time())
    body = {"iss": MCP_CLIENT, "sub": MCP_CLIENT, "aud": ISSUER_ID, "iat": now, "exp": now + 60}
    signed = jwt.encode(body, "s" * 64, algorithm="HS256", headers={"kid": MCP_KEYS.kid})
    assert (await post(kit, form(client_assertion=signed))).status_code == 401


# --------------------------------------------------------------------- the keys unreadable


class KeyTime:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize("which", ["the agent tokens' keys", "the MCP server's keys"])
@pytest.mark.parametrize("since", ["an hour after the last good read", "from the start"])
async def test_with_no_usable_keys_the_endpoint_says_unavailable_not_refused(kit, which, since):
    """503: nothing is wrong with what was sent, and nothing is signed."""
    clock, agents, server = KeyTime(), Jwks(AS_KEYS), Jwks(MCP_KEYS)
    kit.issuer._verifier = JwtAgentTokenVerifier(AS_ISSUER, RESOURCE, agents, clock=clock)
    app = create_issuer_app(
        kit.issuer, ClientAssertionVerifier(MCP_CLIENT, ISSUER_ID, server, clock=clock)
    )
    failing = agents if which.startswith("the agent") else server

    async def ask() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ISSUER_ID) as client:
            return await client.post(
                wire.TOKEN_PATH,
                content=urlencode(form()),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )

    if since.startswith("an hour"):
        assert (await ask()).status_code == 200
        failing.down = True
        clock.now += 3_599
        assert (await ask()).status_code == 200  # the keys held still serve
        clock.now += 1
    else:
        failing.down = True
    for _ in range(2):  # the second within the wait between reads
        answer = await ask()
        assert (answer.status_code, answer.json()) == (503, {"error": "temporarily_unavailable"})
    failing.down = False
    clock.now += 31
    assert (await ask()).status_code == 200


async def test_the_exchange_itself_calls_unusable_keys_unavailable(kit):
    agents = Jwks(AS_KEYS)
    agents.down = True
    kit.issuer._verifier = JwtAgentTokenVerifier(AS_ISSUER, RESOURCE, agents)
    with pytest.raises(IssuerUnavailableError):
        await kit.issuer.exchange(token())


@pytest.mark.parametrize(
    "extra",
    [
        "tenant_id",
        "tenant",
        "mute_tenant",
        "agent_id",
        "scope",
        "audience",
        "resource",
        "actor_token",
        "expires_in",
        "run",
    ],
)
async def test_nothing_else_can_be_passed_in(kit, extra):
    response = await post(kit, {**form(), extra: OTHER_TENANT})
    assert (response.status_code, response.json()) == (400, {"error": "invalid_request"})
    assert kit.verified == []


async def test_a_repeated_parameter_is_refused(kit):
    twice = urlencode(form()) + "&subject_token=" + token(mute_agent=OTHER_AGENT)
    response = await post(kit, content=twice)
    assert response.status_code == 400 and kit.verified == []


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"grant_type": "client_credentials"}, "unsupported_grant_type"),
        (
            {"subject_token_type": "urn:ietf:params:oauth:token-type:access_token"},
            "invalid_request",
        ),
        ({"requested_token_type": "urn:ietf:params:oauth:token-type:jwt"}, "invalid_request"),
        ({"requested_token_type": None}, "invalid_request"),
        ({"subject_token": None}, "invalid_request"),
        ({"subject_token": "rubbish"}, "invalid_request"),
        ({"subject_token": token(mute_agent=OTHER_AGENT)}, "invalid_request"),
        ({"subject_token": token(scope="openid")}, "invalid_request"),
    ],
)
async def test_a_request_that_gets_no_context_says_no_more_than_that(kit, changes, error):
    response = await post(kit, form(**changes))
    assert (response.status_code, response.json()) == (400, {"error": error})


async def test_the_wrong_content_type_a_large_body_and_rubbish(kit):
    assert (
        await post(kit, content="{}", headers={"Content-Type": "application/json"})
    ).status_code == 415
    assert (await post(kit, content="a=" + "x" * MAX_BODY_BYTES)).status_code == 413
    for content in (b"\xff\xfe", b"&&&", b"=" * 100):
        assert (await post(kit, content=content)).status_code in (400, 401)


async def test_when_the_issuer_cannot_decide_it_says_so(kit):
    kit.directory_down = True
    response = await post(kit)
    assert (response.status_code, response.json()) == (503, {"error": "temporarily_unavailable"})


@pytest.mark.parametrize(
    "key",
    [
        b"not a key",
        b"-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n",  # not-a-real-key
    ],
)
def test_a_client_key_that_cannot_sign_is_refused(key):
    with pytest.raises(ValueError) as refusal:
        ClientAssertionSigner(key, kid="k", client_id="c", audience="a")
    assert "AAAA" not in str(refusal.value)
