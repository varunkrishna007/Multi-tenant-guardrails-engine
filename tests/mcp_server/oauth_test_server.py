"""A test authorization server (M8-04). **For tests only.** It does what the design's list asks
of a real one, as far as these tests need: client credentials, ``private_key_jwt`` with **the
issuer identifier as the assertion's only audience** (RFC 10070), ``at+jwt`` access tokens for
exactly the ``resource`` asked for, the three claims from the client's registration, metadata
and a key set. It is not an authorization server to run."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "issuer"))

from agent_auth_fixtures import Keys, claims

ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


@dataclass
class OAuthClient:
    client_id: str
    keys: Keys | None
    tenant_id: str
    agent_id: str
    caller: str
    enabled: bool = True
    jwks: dict[str, dict[str, Any]] | None = None
    """Public keys by ``kid``, as client management registers them. When set, an assertion must
    name one of these, and ``keys`` isn't read."""

    def assertion_key(self, assertion: str) -> tuple[Any, str]:
        """The public key and algorithm that must have signed ``assertion``."""
        if self.jwks is None:
            return self.keys.key.public_key(), self.keys.algorithm
        jwk = self.jwks[jwt.get_unverified_header(assertion).get("kid")]
        return jwt.PyJWK(jwk).key, jwk["alg"]


@dataclass
class TestAuthServer:
    issuer: str
    resource: str
    run_start_resource: str | None = None
    """The context issuer's run-start URI. A token is for one resource, the one asked for."""
    keys: Keys = field(default_factory=lambda: Keys("as-1"))
    clients: dict[str, OAuthClient] = field(default_factory=dict)
    requests: list[dict[str, str]] = field(default_factory=list)
    assertions: list[dict[str, Any]] = field(default_factory=list)

    __test__ = False  # not a test class

    def add(self, client: OAuthClient) -> OAuthClient:
        self.clients[client.client_id] = client
        return client

    def token(self, client: OAuthClient, **changes: Any) -> str:
        body = claims(
            iss=self.issuer,
            aud=self.resource,
            sub=client.client_id,
            client_id=client.client_id,
            mute_tenant=client.tenant_id,
            mute_agent=client.agent_id,
            mute_caller=client.caller,
        )
        body.update(changes)
        return self.keys.sign({k: v for k, v in body.items() if v is not None})

    def metadata(self) -> dict[str, Any]:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/authorize",
            "token_endpoint": f"{self.issuer}/token",
            "jwks_uri": f"{self.issuer}/jwks",
            "response_types_supported": ["code"],
            "grant_types_supported": ["client_credentials"],
            "token_endpoint_auth_methods_supported": ["private_key_jwt"],
            "token_endpoint_auth_signing_alg_values_supported": ["RS256", "ES256"],
            "scopes_supported": ["mute:check"],
            "code_challenge_methods_supported": ["S256"],
        }

    def _client_of(self, form: dict[str, str]) -> OAuthClient | None:
        if form.get("client_assertion_type") != ASSERTION_TYPE:
            return None
        assertion = form.get("client_assertion", "")
        try:
            unverified = jwt.decode(assertion, options={"verify_signature": False})
            client = self.clients[unverified["sub"]]
            key, algorithm = client.assertion_key(assertion)
            checked = jwt.decode(
                assertion,
                key,
                algorithms=[algorithm],
                options={"verify_aud": False, "require": ["iss", "sub", "aud", "exp"]},
            )
        except (jwt.PyJWTError, KeyError):
            return None
        self.assertions.append(checked)
        if checked["aud"] not in (self.issuer, [self.issuer]):  # RFC 10070
            return None
        if checked["iss"] != client.client_id or not client.enabled:
            return None
        return client

    def app(self) -> FastAPI:
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

        @app.get("/.well-known/oauth-authorization-server")
        async def metadata() -> Any:
            return self.metadata()

        @app.get("/jwks")
        async def jwks() -> Any:
            return {"keys": [self.keys.jwk()]}

        @app.post("/token")
        async def token(request: Request) -> Any:
            form = dict(parse_qsl((await request.body()).decode()))
            self.requests.append(form)
            client = self._client_of(form)
            if client is None:
                return JSONResponse({"error": "invalid_client"}, status_code=401)
            if form.get("grant_type") != "client_credentials":
                return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
            resource = form.get("resource")
            if resource not in {self.resource, self.run_start_resource} - {None}:
                return JSONResponse({"error": "invalid_target"}, status_code=400)
            now = int(time.time())
            return JSONResponse(
                {
                    "access_token": self.token(client, aud=resource, iat=now, exp=now + 300),
                    "token_type": "Bearer",
                    "expires_in": 300,
                    "scope": "mute:check",
                },
                headers={"Cache-Control": "no-store"},
            )

        return app
