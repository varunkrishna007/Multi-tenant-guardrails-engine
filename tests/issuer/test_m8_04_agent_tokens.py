"""M8-04: which agent access tokens verify. The MCP server over HTTP and the context issuer use
these same checks. Offline, with keys made for the test."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json

import jwt
import pytest
from agent_auth_fixtures import (
    AGENT,
    AS_ISSUER,
    CLIENT,
    RESOURCE,
    TENANT,
    Jwks,
    Keys,
    claims,
)

from guardrail_engine.issuer.model import AgentTokenError
from guardrail_engine.signing.adapters.agent_token import (
    JWKS_MAX_AGE_S,
    JwtAgentTokenVerifier,
)
from guardrail_engine.signing.adapters.client_assertion import ClientAssertionVerifier
from guardrail_engine.signing.adapters.oidc import DEFAULT_KEYS_MAX_HELD_S

RSA = Keys("as-rsa", "RS256")
EC = Keys("as-ec", "ES256")


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def verifier(jwks=None, clock=None) -> JwtAgentTokenVerifier:
    return JwtAgentTokenVerifier(AS_ISSUER, RESOURCE, jwks or Jwks(RSA, EC), clock=clock or Clock())


async def reason(token, **kw) -> str:
    with pytest.raises(AgentTokenError) as refused:
        await verifier(**kw).verify(token)
    return refused.value.reason


@pytest.mark.parametrize("keys", [RSA, EC], ids=["RS256", "ES256"])
async def test_a_good_token_gives_its_claims(keys):
    body = claims()
    got = await verifier().verify(keys.sign(body))
    assert (got.tenant_id, got.agent_id, got.client_id, got.caller) == (
        TENANT,
        AGENT,
        CLIENT,
        "model",
    )
    assert got.scopes == {"mute:check"} and got.expires_at == body["exp"]
    assert got.scope.tenant_id == TENANT


@pytest.mark.parametrize("typ", ["at+jwt", "application/at+jwt", "AT+JWT"])
async def test_the_access_token_types(typ):
    await verifier().verify(RSA.sign(claims(), typ=typ))


@pytest.mark.parametrize("typ", ["JWT", "id_token+jwt", None, "at+jwt2"])
async def test_anything_not_typed_as_an_access_token_is_refused(typ):
    token = RSA.sign(claims(), typ=typ)
    if typ is None:  # the library writes its own default
        assert jwt.get_unverified_header(token).get("typ") in (None, "JWT")
    assert await reason(token) == "not_an_access_token"


async def test_an_audience_alone_in_a_list_is_the_same_audience():
    await verifier().verify(RSA.sign(claims(aud=[RESOURCE])))


@pytest.mark.parametrize(
    "aud",
    [
        "https://other.test.invalid/mcp",
        RESOURCE + "/",
        [RESOURCE, "https://issuer.test.invalid/runs"],
        ["https://issuer.test.invalid/runs", RESOURCE],
        [RESOURCE, RESOURCE],
    ],
)
async def test_the_audience_is_exactly_this_one_and_no_other(aud):
    assert await reason(RSA.sign(claims(aud=aud))) == "wrong_audience"


async def test_an_empty_audience_is_no_audience():
    assert await reason(RSA.sign(claims(aud=[]))) == "missing_claim"


@pytest.mark.parametrize(
    "missing",
    ["exp", "iat", "iss", "aud", "sub", "client_id", "mute_tenant", "mute_agent", "mute_caller"],
)
async def test_a_token_lacking_a_claim_is_refused(missing):
    assert await reason(RSA.sign(claims(**{missing: None}))) == "missing_claim"


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"iss": "https://elsewhere.test.invalid"}, "wrong_issuer"),
        ({"mute_tenant": "dogfood"}, "bad_claim"),
        ({"mute_tenant": ["t_dogfood"]}, "bad_claim"),
        ({"mute_agent": "claims"}, "bad_claim"),
        ({"mute_caller": "host_only"}, "bad_claim"),
        ({"mute_caller": ""}, "bad_claim"),
        ({"mute_caller": True}, "bad_claim"),
        ({"client_id": "two words"}, "bad_claim"),
        ({"client_id": "x" * 257}, "bad_claim"),
        ({"client_id": 7}, "bad_claim"),
        ({"scope": ["mute:check"]}, "bad_claim"),
    ],
)
async def test_a_badly_formed_claim_is_refused(change, expected):
    assert await reason(RSA.sign(claims(**change))) == expected


async def test_times_are_checked_and_a_token_lives_ten_minutes_at_most():
    import time

    now = int(time.time())
    assert await reason(RSA.sign(claims(iat=now - 400, exp=now - 100))) == "expired"
    assert await reason(RSA.sign(claims(nbf=now + 600))) == "not_yet_valid"
    assert await reason(RSA.sign(claims(iat=now, exp=now + 601))) == "lifetime"
    await verifier().verify(RSA.sign(claims(iat=now, exp=now + 600)))


async def test_the_scope_is_returned_not_judged():
    assert (await verifier().verify(RSA.sign(claims(scope=None)))).scopes == frozenset()
    got = await verifier().verify(RSA.sign(claims(scope="openid mute:check")))
    assert got.scopes == {"openid", "mute:check"}


def unsigned(header, body) -> str:
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part(header)}.{part(body)}."


async def test_no_signature_and_shared_secret_algorithms_are_refused():
    header = {"alg": "none", "typ": "at+jwt", "kid": RSA.kid}
    assert await reason(unsigned(header, claims())) == "unsupported_algorithm"
    # The classic confusion: HMAC with the public key as the secret.
    signed = unsigned({"alg": "HS256", "typ": "at+jwt", "kid": RSA.kid}, claims())[:-1]
    secret = json.dumps(RSA.jwk()).encode()
    mac = hmac.new(secret, signed.encode(), hashlib.sha256).digest()
    token = signed + "." + base64.urlsafe_b64encode(mac).rstrip(b"=").decode()
    assert await reason(token) == "unsupported_algorithm"


async def test_keys_are_pinned_by_their_id_and_type():
    assert await reason(RSA.sign(claims(), kid=None)) == "unknown_key"
    assert await reason(RSA.sign(claims(), kid="as-unknown")) == "unknown_key"
    assert await reason(RSA.sign(claims(), kid=EC.kid)) == "unsupported_algorithm"
    stranger = Keys(RSA.kid, "RS256")  # another key under the same id
    assert await reason(stranger.sign(claims())) == "bad_signature"


@pytest.mark.parametrize("token", ["", "not.a.token", "a.b.c", "x" * 8193, None])
async def test_rubbish_is_refused(token):
    assert await reason(token) in {"missing", "malformed", "too_long", "unsupported_algorithm"}


async def test_a_refusal_never_holds_the_token():
    token = RSA.sign(claims(aud="https://other.test.invalid"))
    with pytest.raises(AgentTokenError) as refused:
        await verifier().verify(token)
    assert token not in str(refused.value) and token.split(".")[1] not in repr(refused.value)


async def test_many_first_requests_wait_for_one_read_of_the_keys():
    class Slow(Jwks):
        async def fetch(self):
            await asyncio.sleep(0.05)
            return await super().fetch()

    jwks = Slow(RSA)
    v = verifier(jwks)
    got = await asyncio.gather(*(v.verify(RSA.sign(claims())) for _ in range(20)))
    assert len(got) == 20 and jwks.reads == 1


async def why(v, token) -> str:
    with pytest.raises(AgentTokenError) as refused:
        await v.verify(token)
    return refused.value.reason


async def test_with_no_keys_yet_every_caller_hears_the_key_set_is_unavailable():
    """Not just the one whose call read it: told its token is bad, a client fetches another,
    and adds to the load on the server that is down."""

    class Slow(Jwks):
        async def fetch(self):
            await asyncio.sleep(0.02)
            return await super().fetch()

    clock, jwks = Clock(), Slow(RSA)
    jwks.down = True
    v = verifier(jwks, clock)
    together = await asyncio.gather(*(why(v, RSA.sign(claims())) for _ in range(6)))
    assert together == ["jwks_unavailable"] * 6 and jwks.reads == 1
    clock.now += 10  # before it may be read again
    assert await why(v, RSA.sign(claims())) == "jwks_unavailable"
    assert jwks.reads == 1
    jwks.down = False
    clock.now += 21
    await v.verify(RSA.sign(claims()))
    assert jwks.reads == 2


async def test_after_a_failed_read_a_key_not_held_is_unavailable_and_a_held_one_serves():
    clock, jwks = Clock(), Jwks(RSA)
    v = verifier(jwks, clock)
    await v.verify(RSA.sign(claims()))
    clock.now += 31
    jwks.down = True
    assert await why(v, EC.sign(claims())) == "jwks_unavailable"  # this call reads
    assert await why(v, EC.sign(claims())) == "jwks_unavailable"  # this one may not yet
    await v.verify(RSA.sign(claims()))
    jwks.down = False
    clock.now += 31
    assert await why(v, EC.sign(claims())) == "unknown_key"  # read, and it isn't there


async def test_a_read_its_caller_abandoned_does_not_make_the_next_key_unknown():
    started = asyncio.Event()

    class Hangs(Jwks):
        async def fetch(self):
            self.reads += 1
            started.set()
            await asyncio.Event().wait()

    v = verifier(Hangs(RSA), Clock())
    first = asyncio.create_task(v.verify(RSA.sign(claims())))
    await started.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert await why(v, RSA.sign(claims())) == "jwks_unavailable"


async def test_a_removed_key_stops_verifying_once_the_cache_is_old():
    clock, jwks = Clock(), Jwks(RSA, EC)
    v = verifier(jwks, clock)
    token = RSA.sign(claims())
    await v.verify(token)
    jwks.keys.remove(RSA)
    clock.now += JWKS_MAX_AGE_S - 1
    await v.verify(token)
    assert jwks.reads == 1
    clock.now += 2
    with pytest.raises(AgentTokenError, match="unknown_key"):
        await v.verify(token)


async def test_while_the_keys_cannot_be_read_the_ones_held_serve():
    clock, jwks = Clock(), Jwks(RSA)
    v = verifier(jwks, clock)
    await v.verify(RSA.sign(claims()))
    jwks.down = True
    clock.now += JWKS_MAX_AGE_S + 1
    await v.verify(RSA.sign(claims()))
    with pytest.raises(AgentTokenError, match="jwks_unavailable"):
        clock.now += 60
        await v.verify(EC.sign(claims()))


# ------------------------------------------------------------ how long kept keys serve


async def test_keys_kept_while_the_key_set_cannot_be_read_stop_at_an_hour():
    clock, jwks = Clock(), Jwks(RSA)
    v = verifier(jwks, clock)
    token = RSA.sign(claims())
    await v.verify(token)
    jwks.down = True
    for passed in (JWKS_MAX_AGE_S + 1, 1_800, DEFAULT_KEYS_MAX_HELD_S - 1):
        clock.now = 1_000.0 + passed
        await v.verify(token)
    clock.now = 1_000.0 + DEFAULT_KEYS_MAX_HELD_S
    assert await why(v, token) == "jwks_unavailable"
    clock.now += 10  # inside the wait between reads: still nothing
    assert await why(v, token) == "jwks_unavailable"
    clock.now += 86_400
    assert await why(v, token) == "jwks_unavailable"
    jwks.down = False
    clock.now += 31
    await v.verify(token)  # a read that succeeds starts the hour again
    jwks.down = True
    clock.now += DEFAULT_KEYS_MAX_HELD_S - 1
    await v.verify(token)


async def test_a_removed_key_stops_at_the_cap_while_the_key_set_cannot_be_read():
    """A stolen key taken out of the key set: no read shows that, so the cap ends it."""
    clock, jwks = Clock(), Jwks(RSA, EC)
    v = verifier(jwks, clock)
    stolen = RSA.sign(claims())
    await v.verify(stolen)
    jwks.keys.remove(RSA)
    jwks.down = True
    clock.now += DEFAULT_KEYS_MAX_HELD_S - 1
    await v.verify(stolen)
    clock.now += 1
    assert await why(v, stolen) == "jwks_unavailable"
    jwks.down = False
    clock.now += 31
    assert await why(v, stolen) == "unknown_key"  # read again: it is gone
    await v.verify(EC.sign(claims()))


async def test_a_long_quiet_spell_refuses_nothing_while_the_key_set_can_be_read():
    clock, jwks = Clock(), Jwks(RSA)
    v = verifier(jwks, clock)
    await v.verify(RSA.sign(claims()))
    clock.now += 5 * DEFAULT_KEYS_MAX_HELD_S
    await v.verify(RSA.sign(claims()))
    assert jwks.reads == 2


async def test_the_cap_is_a_setting():
    clock, jwks = Clock(), Jwks(RSA)
    v = JwtAgentTokenVerifier(AS_ISSUER, RESOURCE, jwks, clock=clock, keys_max_held_s=600)
    token = RSA.sign(claims())
    await v.verify(token)
    jwks.down = True
    clock.now += 599
    await v.verify(token)
    clock.now += 1
    assert await why(v, token) == "jwks_unavailable"
    assert DEFAULT_KEYS_MAX_HELD_S == 3600


@pytest.mark.parametrize("bad", [None, 0, -1, 299, float("inf"), float("nan")])
def test_the_cap_is_at_least_the_time_between_reads_and_never_off(bad):
    with pytest.raises(ValueError, match="keys can be held"):
        JwtAgentTokenVerifier(AS_ISSUER, RESOURCE, Jwks(RSA), keys_max_held_s=bad)
    with pytest.raises(ValueError, match="keys can be held"):
        ClientAssertionVerifier("a-client", "https://issuer.test.invalid", Jwks(RSA),
                                keys_max_held_s=bad)  # fmt: skip


async def test_an_unknown_key_rereads_at_most_every_thirty_seconds():
    clock, jwks = Clock(), Jwks(RSA)
    v = verifier(jwks, clock)
    await v.verify(RSA.sign(claims()))
    for _ in range(5):
        with pytest.raises(AgentTokenError):
            await v.verify(EC.sign(claims()))
    assert jwks.reads == 1
    jwks.keys.append(EC)  # rotated in
    clock.now += 31
    await v.verify(EC.sign(claims()))
    assert jwks.reads == 2
