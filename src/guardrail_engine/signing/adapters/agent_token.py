"""Verifying an agent's OAuth access token on PyJWT (M8-04). The MCP server over HTTP and the
context issuer each run these checks, with their own copy of the authorization server's keys.

A token verifies only if **all** hold:

* signed with RS256 or ES256 by the key its ``kid`` names in that server's JWKS (the rules of
  :mod:`~guardrail_engine.signing.adapters.oidc`, whose key cache this uses). A cached key set
  is re-read after :data:`JWKS_MAX_AGE_S`, so a removed key stops verifying;
* the header's ``typ`` is ``at+jwt`` or ``application/at+jwt`` (RFC 9068), so an ID token
  can't pass;
* ``iss`` is the one configured issuer;
* ``aud`` is **exactly the one configured audience and nothing beside it**;
* ``exp``, ``iat``, ``iss``, ``aud``, ``sub`` and ``client_id`` are there; it is not expired
  (30 s of leeway), and ``exp - iat`` is at most :data:`MAX_LIFETIME_S`, since cutting an agent
  off relies on short tokens;
* the tenant, agent and caller claims are there and well formed. **There is no default.**

The scope is returned, not judged. A failure carries a fixed reason, never the token.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Final

import jwt

from guardrail_engine.agent_ids import CALLERS, is_valid_agent_id
from guardrail_engine.authz.authentication import AuthenticationError
from guardrail_engine.issuer.model import AgentClaims, AgentTokenError, is_valid_client_id
from guardrail_engine.signing.adapters.oidc import (
    ALGORITHMS,
    DEFAULT_KEYS_MAX_HELD_S,
    KEY_TYPES,
    LEEWAY_S,
    MAX_TOKEN_CHARS,
    JwksKeys,
    JwksSource,
)
from guardrail_engine.tenant_ids import is_valid_tenant_id
from guardrail_engine.tenant_scope import issue_scope

TENANT_CLAIM: Final = "mute_tenant"
AGENT_CLAIM: Final = "mute_agent"
CALLER_CLAIM: Final = "mute_caller"
"""The authorization server sets these three from the client's registration. A client can ask
for none of them."""
TOKEN_TYPES: Final = ("at+jwt", "application/at+jwt")
REQUIRED_CLAIMS: Final = ("exp", "iat", "iss", "aud", "sub", "client_id")
MAX_LIFETIME_S: Final = 600
"""Twice the five minutes the authorization server is to be set to."""
JWKS_MAX_AGE_S: Final = 300.0


class JwtAgentTokenVerifier:
    """The :class:`~guardrail_engine.issuer.model.AgentTokenVerifier`."""

    def __init__(
        self,
        issuer: str,
        audience: str,
        jwks: JwksSource,
        *,
        clock: Callable[[], float] = time.monotonic,
        keys_max_held_s: float = DEFAULT_KEYS_MAX_HELD_S,
    ) -> None:
        """``keys_max_held_s``: how long the keys held still verify while the JWKS can't be
        read; then every token is ``jwks_unavailable`` until a read succeeds."""
        if not issuer or not audience:
            raise ValueError("an agent token verifier needs an issuer and an audience")
        if keys_max_held_s is None:  # which would mean no cap to the key cache
            raise ValueError("keys can be held for a time, never for ever: give keys_max_held_s")
        self.issuer = issuer
        self.audience = audience
        self._keys = JwksKeys(
            jwks, clock=clock, max_age_s=JWKS_MAX_AGE_S, max_held_s=keys_max_held_s
        )

    def __repr__(self) -> str:
        return "JwtAgentTokenVerifier()"

    async def verify(self, token: str) -> AgentClaims:
        if not isinstance(token, str) or not token:
            raise AgentTokenError("missing")
        if len(token) > MAX_TOKEN_CHARS:
            raise AgentTokenError("too_long")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AgentTokenError("malformed") from None
        algorithm = header.get("alg")
        if algorithm not in ALGORITHMS:
            raise AgentTokenError("unsupported_algorithm")
        kind = header.get("typ")
        if not isinstance(kind, str) or kind.lower() not in TOKEN_TYPES:
            raise AgentTokenError("not_an_access_token")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise AgentTokenError("unknown_key")
        try:
            key, jwk_alg = await self._keys.key(kid)
        except AuthenticationError as exc:
            raise AgentTokenError(exc.reason) from None
        if key.key_type != KEY_TYPES[algorithm] or (jwk_alg is not None and jwk_alg != algorithm):
            raise AgentTokenError("unsupported_algorithm")
        return self._claims(self._decode(token, key.key, algorithm))

    def _decode(self, token: str, key: Any, algorithm: str) -> dict[str, Any]:
        try:
            return jwt.decode(
                token,
                key,
                algorithms=[algorithm],
                audience=self.audience,
                issuer=[self.issuer],
                leeway=LEEWAY_S,
                options={"require": list(REQUIRED_CLAIMS)},
            )
        except jwt.ExpiredSignatureError:
            raise AgentTokenError("expired") from None
        except jwt.ImmatureSignatureError:
            raise AgentTokenError("not_yet_valid") from None
        except jwt.InvalidIssuerError:
            raise AgentTokenError("wrong_issuer") from None
        except jwt.InvalidAudienceError:
            raise AgentTokenError("wrong_audience") from None
        except jwt.MissingRequiredClaimError:
            raise AgentTokenError("missing_claim") from None
        except jwt.InvalidSignatureError:
            raise AgentTokenError("bad_signature") from None
        except jwt.PyJWTError:
            raise AgentTokenError("malformed") from None

    def _claims(self, claims: dict[str, Any]) -> AgentClaims:
        # The library accepts a list that merely contains the audience: here it must be alone.
        if claims["aud"] not in (self.audience, [self.audience]):
            raise AgentTokenError("wrong_audience")
        issued, expires = claims["iat"], claims["exp"]
        if (
            type(issued) not in (int, float)
            or type(expires) not in (int, float)
            or not 0 < expires - issued <= MAX_LIFETIME_S
        ):
            raise AgentTokenError("lifetime")
        scopes = claims.get("scope", "")
        if not isinstance(scopes, str):
            raise AgentTokenError("bad_claim")
        client_id = claims["client_id"]
        if not is_valid_client_id(client_id):
            raise AgentTokenError("bad_claim")
        for name in (TENANT_CLAIM, AGENT_CLAIM, CALLER_CLAIM):
            if name not in claims:
                raise AgentTokenError("missing_claim")
        tenant, agent, caller = (claims[n] for n in (TENANT_CLAIM, AGENT_CLAIM, CALLER_CLAIM))
        if not (is_valid_tenant_id(tenant) and is_valid_agent_id(agent) and caller in CALLERS):
            raise AgentTokenError("bad_claim")
        return AgentClaims(
            tenant_id=tenant,
            agent_id=agent,
            client_id=client_id,
            caller=caller,
            scopes=frozenset(scopes.split()),
            expires_at=float(expires),
            scope=issue_scope(tenant),
        )
