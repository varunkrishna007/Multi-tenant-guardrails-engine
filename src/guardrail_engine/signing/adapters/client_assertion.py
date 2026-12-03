"""``private_key_jwt`` client authentication on PyJWT (M8-04): how the MCP server shows the
context issuer who it is (RFC 7523 section 2.2, with RFC 10070's audience rule).

The assertion is signed with the client's own key. ``iss`` and ``sub`` are its client id,
``aud`` is **the server's issuer identifier and nothing else**, and it lives at most
:data:`MAX_LIFETIME_S` seconds. **Replay isn't tracked** (RFC 7523 leaves it optional): a copied
assertion works until it expires, so the hop must be TLS, or loopback in local tests.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable, Mapping
from typing import Any, Final

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from guardrail_engine.authz.authentication import AuthenticationError
from guardrail_engine.signing.adapters.oidc import (
    ALGORITHMS,
    DEFAULT_KEYS_MAX_HELD_S,
    KEY_TYPES,
    MAX_TOKEN_CHARS,
    JwksKeys,
    JwksSource,
)

ASSERTION_TYPE: Final = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
HEADER_TYPE: Final = "client-authentication+jwt"
DEFAULT_LIFETIME_S: Final = 60
MAX_LIFETIME_S: Final = 120
LEEWAY_S: Final = 30


class ClientAssertionSigner:
    """Makes this client's assertions. ``private_key_pem`` is an unencrypted RSA (2048 bits or
    more) or P-256 private key; it is never logged and not part of ``repr``."""

    def __init__(
        self,
        private_key_pem: bytes,
        *,
        kid: str,
        client_id: str,
        audience: str,
        clock: Callable[[], float] = time.time,
    ) -> None:
        try:
            key = load_pem_private_key(private_key_pem, password=None)
        except (ValueError, TypeError):
            raise ValueError("the client key must be an unencrypted PEM private key") from None
        if isinstance(key, rsa.RSAPrivateKey) and key.key_size >= 2048:
            self._algorithm = "RS256"
        elif isinstance(key, ec.EllipticCurvePrivateKey) and key.curve.name == "secp256r1":
            self._algorithm = "ES256"
        else:
            raise ValueError("the client key must be RSA of 2048 bits or more, or P-256")
        if not kid or not client_id or not audience:
            raise ValueError("an assertion needs a key id, a client id and an audience")
        self.__key = key
        self._kid = kid
        self.client_id = client_id
        self._audience = audience
        self._clock = clock

    def __repr__(self) -> str:
        return "ClientAssertionSigner(key=<redacted>)"

    def assertion(self) -> str:
        now = int(self._clock())
        return jwt.encode(
            {
                "iss": self.client_id,
                "sub": self.client_id,
                "aud": self._audience,
                "iat": now,
                "exp": now + DEFAULT_LIFETIME_S,
                "jti": secrets.token_urlsafe(16),
            },
            self.__key,
            algorithm=self._algorithm,
            headers={"kid": self._kid, "typ": HEADER_TYPE},
        )


class ClientAssertionVerifier:
    """Verifies the assertions of **one** client, with that client's public keys."""

    def __init__(
        self,
        client_id: str,
        audience: str,
        jwks: JwksSource,
        *,
        clock: Callable[[], float] = time.monotonic,
        keys_max_held_s: float = DEFAULT_KEYS_MAX_HELD_S,
    ) -> None:
        """``keys_max_held_s``: how long the client's keys held still verify while its JWKS
        can't be read."""
        if not client_id or not audience:
            raise ValueError("client authentication needs a client id and an audience")
        if keys_max_held_s is None:  # which would mean no cap to the key cache
            raise ValueError("keys can be held for a time, never for ever: give keys_max_held_s")
        self.client_id = client_id
        self._audience = audience
        self._keys = JwksKeys(jwks, clock=clock, max_age_s=300.0, max_held_s=keys_max_held_s)

    async def authenticate(self, assertion: str) -> bool:
        """Whether this is the client, now. Raises
        :class:`~guardrail_engine.authz.authentication.AuthenticationError`
        (``jwks_unavailable``) when the client's keys can't be used: that says nothing about the
        assertion."""
        if not isinstance(assertion, str) or not 0 < len(assertion) <= MAX_TOKEN_CHARS:
            return False
        try:
            header = jwt.get_unverified_header(assertion)
            algorithm, kid = header.get("alg"), header.get("kid")
            if algorithm not in ALGORITHMS or not isinstance(kid, str):
                return False
            key, jwk_alg = await self._keys.key(kid)
            if key.key_type != KEY_TYPES[algorithm] or jwk_alg not in (None, algorithm):
                return False
            claims: Mapping[str, Any] = jwt.decode(
                assertion,
                key.key,
                algorithms=[algorithm],
                audience=self._audience,
                issuer=[self.client_id],
                leeway=LEEWAY_S,
                options={"require": ["iss", "sub", "aud", "exp", "iat"]},
            )
        except jwt.PyJWTError:
            return False
        except AuthenticationError as exc:
            if exc.reason == "jwks_unavailable":
                raise
            return False
        return (
            claims["sub"] == self.client_id
            and claims["aud"] in (self._audience, [self._audience])
            and type(claims["exp"]) in (int, float)
            and type(claims["iat"]) in (int, float)
            and 0 < claims["exp"] - claims["iat"] <= MAX_LIFETIME_S
        )


__all__ = [
    "ASSERTION_TYPE",
    "ClientAssertionSigner",
    "ClientAssertionVerifier",
]
