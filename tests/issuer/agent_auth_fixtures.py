"""A test authorization server's keys and tokens (M8-04). **For tests only**: nothing here is a
real authorization server, and every key is made afresh."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

AS_ISSUER = "https://as.test.invalid/realms/mute"
RESOURCE = "https://mcp.test.invalid/mcp"
TENANT, OTHER_TENANT = "t_dogfood", "t_otherco"
AGENT, OTHER_AGENT = "ag_claims0001", "ag_billing002"
CLIENT, OTHER_CLIENT = "agent-claims", "agent-billing"


def private_pem(key: Any) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


class Keys:
    """One RSA or P-256 signing key and its public JWK."""

    def __init__(self, kid: str = "as-1", algorithm: str = "RS256") -> None:
        self.kid, self.algorithm = kid, algorithm
        self.key = (
            rsa.generate_private_key(public_exponent=65537, key_size=2048)
            if algorithm == "RS256"
            else ec.generate_private_key(ec.SECP256R1())
        )

    @property
    def pem(self) -> bytes:
        return private_pem(self.key)

    def jwk(self) -> dict[str, Any]:
        algorithm = (
            jwt.algorithms.RSAAlgorithm if self.algorithm == "RS256" else jwt.algorithms.ECAlgorithm
        )
        public = json.loads(algorithm.to_jwk(self.key.public_key()))
        return {**public, "kid": self.kid, "use": "sig", "alg": self.algorithm}

    def sign(self, claims: dict[str, Any], **headers: Any) -> str:
        headers = {"kid": self.kid, "typ": "at+jwt", **headers}
        return jwt.encode(
            claims,
            self.key,
            algorithm=self.algorithm,
            headers={k: v for k, v in headers.items() if v is not None},
        )


class Jwks:
    """A key set that can change, fail and count how often it is read."""

    def __init__(self, *keys: Keys) -> None:
        self.keys = list(keys)
        self.reads = 0
        self.down = False

    async def fetch(self) -> dict[str, Any]:
        self.reads += 1
        if self.down:
            raise ConnectionError("the key set can't be read")
        return {"keys": [k.jwk() for k in self.keys]}


def claims(now: float | None = None, **changes: Any) -> dict[str, Any]:
    """A good agent access token's claims. A change to None leaves the claim out."""
    now = int(time.time() if now is None else now)
    body = {
        "iss": AS_ISSUER,
        "aud": RESOURCE,
        "sub": CLIENT,
        "client_id": CLIENT,
        "iat": now,
        "exp": now + 300,
        "jti": uuid.uuid4().hex,
        "scope": "mute:check",
        "mute_tenant": TENANT,
        "mute_agent": AGENT,
        "mute_caller": "model",
        **changes,
    }
    return {k: v for k, v in body.items() if v is not None}
