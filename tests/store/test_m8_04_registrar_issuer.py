"""M8-04 step 5, end to end: the registrar writes to the offline authorization server, the agent
asks it for a token with its own key, and the context issuer exchanges that token. A fault is
put at each step of the order. With ``GUARDRAIL_TEST_PG_DSN`` it also runs on Postgres, the
registrar and the issuer each as their own role.

Two things hold after every step: **whatever key works at the server is on the list an approver
reads**, and **no context is signed that the registry hasn't confirmed**."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx
import jwt
import pytest
from registrar_env import PLAIN, REGULATED, TENANTS, FakeAuthority, Registrar, person
from test_m8_04_agent_registry import _role_pool
from test_m8_04_registrar import Flaky

for folder in ("mcp_server", "issuer"):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / folder))

from agent_auth_fixtures import Jwks, Keys  # noqa: E402
from oauth_test_server import ASSERTION_TYPE, OAuthClient, TestAuthServer  # noqa: E402

from guardrail_engine.admin.agents import AuthorityUnavailableError  # noqa: E402
from guardrail_engine.guard.signed_context import (  # noqa: E402
    Ed25519ContextSigner,
    Ed25519ContextVerifier,
    KeyEntry,
    Keyset,
)
from guardrail_engine.issuer.memory import InMemoryAgentRegistry  # noqa: E402
from guardrail_engine.issuer.service import ContextIssuer, ExchangeRefused  # noqa: E402
from guardrail_engine.registrar.keys import parse_public_key  # noqa: E402
from guardrail_engine.registrar.memory import InMemoryRegistrarStore  # noqa: E402
from guardrail_engine.signing.adapters.agent_token import JwtAgentTokenVerifier  # noqa: E402
from guardrail_engine.signing.adapters.ed25519 import Ed25519Key  # noqa: E402
from guardrail_engine.tenant_scope import issue_scope  # noqa: E402

AS_URL, RESOURCE = "https://as.test.invalid", "https://mcp.test.invalid/mcp"
NO_TOKEN = "the server gave no token"


class ManagedServer(FakeAuthority):
    """The offline server with client management: what :class:`FakeAuthority` takes, with its
    faults and its version rule, becomes the server's own client registration."""

    def __init__(self, server: TestAuthServer) -> None:
        super().__init__()
        self.server = server

    async def _take(self, state) -> None:
        await super()._take(state)
        held = self.clients[state.client_id]
        self.server.add(
            OAuthClient(
                held.client_id,
                None,
                held.tenant_id,
                held.agent_id,
                held.caller,
                held.enabled,
                jwks={k.thumbprint: k.jwk() for k in held.keys},
            )
        )


class AgentKey:
    def __init__(self) -> None:
        self.private = Keys("the agent's own", "ES256")
        self.jwk = self.private.jwk()
        self.thumbprint = parse_public_key(self.jwk).thumbprint


async def request_token(server: TestAuthServer, client_id: str, key: AgentKey) -> str | None:
    """What an agent holding ``key`` gets from the server's token endpoint: a token, or None if
    the server doesn't know it as that client."""
    now = int(time.time())
    assertion = jwt.encode(
        {"iss": client_id, "sub": client_id, "aud": server.issuer, "iat": now, "exp": now + 60},
        key.private.key,
        algorithm="ES256",
        headers={"kid": key.thumbprint},
    )
    form = {
        "grant_type": "client_credentials",
        "client_assertion_type": ASSERTION_TYPE,
        "client_assertion": assertion,
        "resource": server.resource,
    }
    transport = httpx.ASGITransport(app=server.app())
    async with httpx.AsyncClient(transport=transport, base_url=server.issuer) as http:
        response = await http.post("/token", data=form)
    if response.status_code == 401:
        return None
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


class World:
    def __init__(self, store, registry) -> None:
        self.server = TestAuthServer(AS_URL, RESOURCE)
        self.flaky = Flaky(store)
        self.registrar = Registrar(self.flaky)
        self.authority = ManagedServer(self.server)
        self.authority.watch = self.listed_covers_live
        self.registrar.authority = self.authority
        self.registrar.service._authority = self.authority
        key = Ed25519Key.generate()
        self.contexts = Ed25519ContextVerifier(
            Keyset([KeyEntry("ci-1", key.verifier(), time.time() - 60)]), ["context-issuer"]
        )
        self.issuer = ContextIssuer(
            JwtAgentTokenVerifier(AS_URL, RESOURCE, Jwks(self.server.keys)),
            registry,
            self.is_active,
            Ed25519ContextSigner(key, "ci-1", "context-issuer"),
        )

    async def is_active(self, tenant_id: str) -> bool:
        return tenant_id in TENANTS

    async def listed_covers_live(self) -> None:
        for tenant in TENANTS:
            for record in await self.flaky.real.scoped_for_registrar(issue_scope(tenant)).records():
                client = self.server.clients.get(record.registration.client_id)
                if client is not None:
                    unlisted = set(client.jwks) - set(record.thumbprints())
                    assert not unlisted, f"works at the server and not listed: {unlisted}"

    async def token(self, client_id: str, key: AgentKey) -> str | None:
        return await request_token(self.server, client_id, key)

    async def gets(self, agent_id: str, key: AgentKey) -> str:
        """What an agent holding ``key`` ends up with: ``"a context"``, :data:`NO_TOKEN`, or
        the issuer's reason for refusing."""
        token = await self.token("mute-" + agent_id, key)
        if token is None:
            return NO_TOKEN
        try:
            issued = await self.issuer.exchange(token)
        except ExchangeRefused as refused:
            return refused.reason
        verified = self.contexts.verify(issued.context)
        assert verified.agent_id == agent_id
        await self.listed_covers_live()
        return "a context"


@pytest.fixture
async def pg_stores(pg_env):
    from guardrail_engine.issuer.adapters.postgres import PostgresAgentRegistry
    from guardrail_engine.registrar.adapters.postgres import PostgresRegistrarStore
    from guardrail_engine.store.adapters.postgres import (
        apply_app_role_grants,
        apply_issuer_role_grants,
    )

    app_role, app = await _role_pool(pg_env, "m804e_app", apply_app_role_grants)
    issuer_role, issuer = await _role_pool(pg_env, "m804e_iss", apply_issuer_role_grants)
    try:
        yield PostgresRegistrarStore(app, app), PostgresAgentRegistry(issuer)
    finally:
        for pool in (app, issuer):
            await pool.close()
        for role in (app_role, issuer_role):
            await pg_env.pool.execute(f'DROP OWNED BY "{role}"')
            await pg_env.pool.execute(f'DROP ROLE "{role}"')


@pytest.fixture(params=["memory", "postgres"])
def world(request):
    if request.param == "memory":
        registry = InMemoryAgentRegistry()
        return World(InMemoryRegistrarStore(registry), registry)
    return World(*request.getfixturevalue("pg_stores"))


def amy(tenant=PLAIN):
    return person("amy", tenant)


async def register(world, key, tenant=PLAIN, caller="model") -> str:
    outcome = await world.registrar.register(amy(tenant), tenant, caller=caller, key=key.jwk)
    if outcome.change is None:
        return outcome.agent.agent_id
    done = await world.registrar.approve(person("bo", tenant), tenant, outcome.change)
    return done.agent_id


async def with_two_keys(world, tenant=PLAIN):
    first, second = AgentKey(), AgentKey()
    agent_id = await register(world, first, tenant)
    await world.registrar.add_key(amy(tenant), tenant, agent_id, second.jwk)
    return agent_id, first, second


async def test_a_registered_agent_gets_a_context_and_a_disabled_one_none(world):
    key = AgentKey()
    agent_id = await register(world, key)
    assert await world.gets(agent_id, key) == "a context"
    assert await world.gets(agent_id, AgentKey()) == NO_TOKEN  # a key nobody registered
    await world.registrar.call("disable", amy(), PLAIN, agent_id)
    assert await world.gets(agent_id, key) == NO_TOKEN
    await world.registrar.call("enable", amy(), PLAIN, agent_id)
    assert await world.gets(agent_id, key) == "a context"


@pytest.mark.parametrize(
    ("fault", "then"), [("refuse", NO_TOKEN), ("lost", "disabled"), ("late", NO_TOKEN)]
)
async def test_a_first_key_listed_whose_send_fails_gets_no_context(world, fault, then):
    key = AgentKey()
    world.authority.next = [fault]
    with pytest.raises(AuthorityUnavailableError) as failed:
        await register(world, key)
    agent_id = failed.value.agent_id
    assert await world.gets(agent_id, key) == then
    await world.authority.deliver()
    assert await world.gets(agent_id, key) in (NO_TOKEN, "disabled")
    await world.registrar.call("sync", amy(), PLAIN, agent_id)
    assert await world.gets(agent_id, key) == "a context"


async def test_the_enable_failing_last_leaves_a_token_and_no_context(world):
    key = AgentKey()
    world.flaky.failing.add("confirm")
    with pytest.raises(ConnectionError):
        await register(world, key)
    world.flaky.failing.clear()
    [record] = await world.registrar.call("list_agents", amy(), PLAIN)
    assert await world.gets(record.agent_id, key) == "disabled"
    await world.registrar.call("sync", amy(), PLAIN, record.agent_id)
    assert await world.gets(record.agent_id, key) == "a context"


async def test_the_enable_failing_after_an_approval_does_the_same(world):
    key = AgentKey()
    change = (
        await world.registrar.register(amy(REGULATED), REGULATED, caller="host-only", key=key.jwk)
    ).change
    assert await world.gets(change.agent_id, key) == NO_TOKEN  # nothing before the approval
    world.flaky.failing.add("confirm")
    with pytest.raises(ConnectionError):
        await world.registrar.approve(person("bo", REGULATED), REGULATED, change)
    world.flaky.failing.clear()
    assert await world.gets(change.agent_id, key) == "disabled"
    await world.registrar.call("sync", amy(REGULATED), REGULATED, change.agent_id)
    assert await world.gets(change.agent_id, key) == "a context"


@pytest.mark.parametrize(
    ("fault", "at_once", "after_delivery"),
    [
        ("refuse", NO_TOKEN, NO_TOKEN),
        ("lost", "a context", "a context"),
        ("late", NO_TOKEN, "a context"),
    ],
)
async def test_a_second_key_whose_send_fails_works_only_while_listed(
    world, fault, at_once, after_delivery
):
    first, second = AgentKey(), AgentKey()
    agent_id = await register(world, first, REGULATED)
    world.authority.next = [fault]
    with pytest.raises(AuthorityUnavailableError):
        await world.registrar.add_key(amy(REGULATED), REGULATED, agent_id, second.jwk)
    assert await world.gets(agent_id, second) == at_once
    await world.authority.deliver()
    assert await world.gets(agent_id, second) == after_delivery
    asked = await world.registrar.set_caller(amy(REGULATED), REGULATED, agent_id, "host-only")
    assert set(asked.change.thumbprints) == {first.thumbprint, second.thumbprint}


@pytest.mark.parametrize(
    ("fault", "unconfirmed"), [("refuse", "a context"), ("lost", NO_TOKEN), ("late", "a context")]
)
async def test_a_removal_not_confirmed_stays_listed_until_it_is(world, fault, unconfirmed):
    agent_id, first, second = await with_two_keys(world, REGULATED)
    world.authority.next = [fault]
    with pytest.raises(AuthorityUnavailableError):
        await world.registrar.call(
            "remove_key", amy(REGULATED), REGULATED, agent_id, second.thumbprint
        )
    # until the server takes it, the key may work: it is listed, and an approver names it
    assert await world.gets(agent_id, second) == unconfirmed
    record = await world.registrar.record(REGULATED, agent_id)
    assert record.listed(second.thumbprint).removing
    asked = await world.registrar.set_caller(amy(REGULATED), REGULATED, agent_id, "host-only")
    assert second.thumbprint in asked.change.thumbprints
    await world.registrar.call("remove_key", amy(REGULATED), REGULATED, agent_id, second.thumbprint)
    await world.authority.deliver()  # the first try, arriving late, changes nothing
    assert await world.gets(agent_id, second) == NO_TOKEN
    assert await world.gets(agent_id, first) == "a context"
    assert (await world.registrar.record(REGULATED, agent_id)).thumbprints() == (first.thumbprint,)


async def test_disabling_stops_contexts_though_the_server_never_hears(world):
    agent_id, first, second = await with_two_keys(world)
    world.authority.next = ["refuse", "refuse"]
    with pytest.raises(AuthorityUnavailableError):
        await world.registrar.call("remove_key", amy(), PLAIN, agent_id, second.thumbprint)
    with pytest.raises(AuthorityUnavailableError):
        await world.registrar.call("disable", amy(), PLAIN, agent_id)
    assert await world.gets(agent_id, first) == "disabled"
    assert await world.gets(agent_id, second) == "disabled"
    await world.registrar.call("sync", amy(), PLAIN, agent_id)
    assert await world.gets(agent_id, first) == NO_TOKEN


@pytest.mark.parametrize(("fault", "meanwhile"), [("refuse", NO_TOKEN), ("lost", "disabled")])
async def test_enabling_again_whose_send_fails_gets_no_context(world, fault, meanwhile):
    key = AgentKey()
    agent_id = await register(world, key)
    await world.registrar.call("disable", amy(), PLAIN, agent_id)
    world.authority.next = [fault]
    with pytest.raises(AuthorityUnavailableError):
        await world.registrar.call("enable", amy(), PLAIN, agent_id)
    assert await world.gets(agent_id, key) == meanwhile
    await world.registrar.call("sync", amy(), PLAIN, agent_id)
    assert await world.gets(agent_id, key) == "a context"


async def test_a_caller_change_the_server_misses_stops_the_agent_until_it_hears(world):
    key = AgentKey()
    agent_id = await register(world, key)
    world.authority.next = ["refuse"]
    with pytest.raises(AuthorityUnavailableError):
        await world.registrar.set_caller(amy(), PLAIN, agent_id, "host-only")
    assert await world.gets(agent_id, key) == "caller_mismatch"
    await world.registrar.call("sync", amy(), PLAIN, agent_id)
    assert await world.gets(agent_id, key) == "a context"
