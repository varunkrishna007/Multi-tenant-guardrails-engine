"""M8-04: **the bar for an authorization server's adapter**
(:class:`~guardrail_engine.registrar.model.ClientAuthority`). The registrar's safety rests on
these. There is no real adapter yet; here they run against the tests' fake and against the test
authorization server.

The contract sees a server only as an agent does, **by asking its token endpoint** with a key:
a token and its claims, or nothing. So a real adapter is added as one more :class:`Harness`: the
adapter, and a token request to the running server. It is to be run against the server itself,
not a stand-in."""

from __future__ import annotations

import asyncio
import contextlib
import random
import sys
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import jwt
import pytest
from registrar_env import PLAIN, REGULATED, FakeAuthority
from test_m8_04_registrar_issuer import AS_URL, RESOURCE, AgentKey, ManagedServer, request_token

for folder in ("mcp_server", "issuer"):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / folder))

from oauth_test_server import TestAuthServer  # noqa: E402

from guardrail_engine.registrar.keys import parse_public_key  # noqa: E402
from guardrail_engine.registrar.model import (  # noqa: E402
    AuthorityError,
    ClientAuthority,
    ClientState,
)

CLAIMS = ("mute_tenant", "mute_agent", "mute_caller")


@dataclass
class Harness:
    adapter: ClientAuthority
    token_claims: Any
    """``async (client_id, key) -> dict | None``: the claims of the token the server gives a
    client that signs with ``key``, or None if it gives none."""

    def client(self, **changes) -> ClientState:
        """A first state for a client no run has used."""
        unique = uuid.uuid4().hex[:12]
        values = {
            "version": 1,
            "client_id": f"mute-ag_{unique}",
            "tenant_id": PLAIN,
            "agent_id": f"ag_{unique}",
            "caller": "model",
            "enabled": True,
            "keys": (),
        }
        return ClientState(**{**values, **changes})

    async def works(self, state: ClientState, *keys: AgentKey) -> list[bool]:
        """Which of ``keys`` get a token. A token must carry exactly ``state``'s claims."""
        out = []
        for key in keys:
            claims = await self.token_claims(state.client_id, key)
            if claims is not None:
                assert [claims[name] for name in CLAIMS] == [
                    state.tenant_id,
                    state.agent_id,
                    state.caller,
                ]
            out.append(claims is not None)
        return out

    async def may_refuse(self, state: ClientState) -> None:
        """An older state: the adapter may take it and do nothing, or say it didn't."""
        with contextlib.suppress(AuthorityError):
            await self.adapter.apply(state)


def fake() -> Harness:
    authority = FakeAuthority()

    async def token_claims(client_id, key):
        held = authority.clients.get(client_id)
        if held is None or not held.enabled or key.thumbprint not in authority.live_keys(client_id):
            return None
        return {
            "mute_tenant": held.tenant_id,
            "mute_agent": held.agent_id,
            "mute_caller": held.caller,
        }

    return Harness(authority, token_claims)


def offline_server() -> Harness:
    server = TestAuthServer(AS_URL, RESOURCE)

    async def token_claims(client_id, key):
        token = await request_token(server, client_id, key)
        return None if token is None else jwt.decode(token, options={"verify_signature": False})

    return Harness(ManagedServer(server), token_claims)


@pytest.fixture(params=[fake, offline_server], ids=["the fake", "the test server"])
def harness(request) -> Harness:
    return request.param()


def listing(state: ClientState, *keys: AgentKey, **changes) -> ClientState:
    return replace(state, keys=tuple(parse_public_key(k.jwk) for k in keys), **changes)


FIRST, SECOND = AgentKey(), AgentKey()


async def test_a_state_makes_the_client_with_these_keys_and_claims_and_no_other_key(harness):
    state = listing(harness.client(tenant_id=REGULATED, caller="host-only"), FIRST)
    assert await harness.works(state, FIRST, SECOND) == [False, False]  # not there yet
    await harness.adapter.apply(state)
    assert await harness.works(state, FIRST, SECOND) == [True, False]


async def test_the_same_state_may_be_sent_again_and_changes_nothing(harness):
    state = listing(harness.client(), FIRST)
    for _ in range(3):
        await harness.adapter.apply(state)
    assert await harness.works(state, FIRST, SECOND) == [True, False]


async def test_a_newer_state_replaces_the_whole_of_the_older(harness):
    first = listing(harness.client(), FIRST)
    await harness.adapter.apply(first)
    both = listing(first, FIRST, SECOND, version=2)
    await harness.adapter.apply(both)
    assert await harness.works(both, FIRST, SECOND) == [True, True]
    only_second = listing(both, SECOND, version=3, caller="host-only")
    await harness.adapter.apply(only_second)
    assert await harness.works(only_second, FIRST, SECOND) == [False, True]
    none = listing(only_second, version=4)
    await harness.adapter.apply(none)
    assert await harness.works(none, FIRST, SECOND) == [False, False]


async def test_a_disabled_client_gets_no_token_with_any_key_until_it_is_enabled(harness):
    on = listing(harness.client(), FIRST, SECOND)
    await harness.adapter.apply(on)
    await harness.adapter.apply(replace(on, version=2, enabled=False))
    assert await harness.works(on, FIRST, SECOND) == [False, False]
    await harness.adapter.apply(replace(on, version=3))
    assert await harness.works(on, FIRST, SECOND) == [True, True]


@pytest.mark.parametrize("newer", ["a key removed", "disabled", "the caller changed"])
async def test_an_older_state_that_arrives_after_a_newer_one_changes_nothing(harness, newer):
    """A write that timed out and landed late. It must not bring back what has been taken
    away."""
    old = listing(harness.client(caller="host-only"), FIRST, SECOND)
    await harness.adapter.apply(old)
    new = {
        "a key removed": listing(old, FIRST, version=2),
        "disabled": replace(old, version=2, enabled=False),
        "the caller changed": replace(old, version=2, caller="model"),
    }[newer]
    await harness.adapter.apply(new)
    expected = await harness.works(new, FIRST, SECOND)
    await harness.may_refuse(old)
    assert await harness.works(new, FIRST, SECOND) == expected
    await harness.adapter.apply(new)  # and the newest may still be sent again


async def test_an_older_state_never_makes_a_client_over(harness):
    """The first write of all arrives late, after the client was disabled."""
    first = listing(harness.client(), FIRST)
    off = replace(first, version=2, enabled=False)
    await harness.adapter.apply(off)  # the first was lost on its way, so far
    await harness.may_refuse(first)
    assert await harness.works(first, FIRST) == [False]


@pytest.mark.parametrize("seed", range(6))
async def test_states_sent_at_once_and_out_of_order_leave_the_newest(harness, seed):
    first = listing(harness.client(), FIRST)
    await harness.adapter.apply(first)
    later = [
        listing(first, FIRST, SECOND, version=2),
        listing(first, SECOND, version=3),
        listing(first, FIRST, version=4, enabled=False),
        listing(first, FIRST, SECOND, version=5, caller="host-only"),
        listing(first, SECOND, version=6, caller="host-only"),
    ]
    newest = later[-1]
    random.Random(seed).shuffle(later)
    await asyncio.gather(*(harness.may_refuse(state) for state in later))
    assert await harness.works(newest, FIRST, SECOND) == [False, True]


async def test_one_clients_state_is_not_anothers(harness):
    mine, theirs = (
        listing(harness.client(), FIRST),
        listing(harness.client(tenant_id=REGULATED), SECOND),
    )
    await harness.adapter.apply(mine)
    await harness.adapter.apply(theirs)
    assert await harness.works(mine, FIRST, SECOND) == [True, False]
    await harness.adapter.apply(replace(mine, version=2, enabled=False))
    assert await harness.works(theirs, SECOND, FIRST) == [True, False]
