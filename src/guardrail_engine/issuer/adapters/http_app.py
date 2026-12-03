"""The context issuer's one endpoint, ``POST /token`` (M8-04). **Only the MCP server may reach
it**: it authenticates with ``private_key_jwt``, and the deployment gives the issuer no public
entry. Serve it over TLS; plain HTTP is for loopback tests.

Answers (all ``Cache-Control: no-store``):

* 200: ``access_token`` is the signed context, ``issued_token_type`` says so, ``token_type`` is
  ``N_A``, and ``expires_in``;
* 401 ``invalid_client``: the caller isn't the MCP server. Nothing else of the request is read;
* 400 ``invalid_request``: a parameter missing, repeated or unknown, or a subject token that
  gets no context (RFC 8693); ``unsupported_grant_type`` for another grant;
* 413, 415: a body too large or of the wrong type;
* 503 ``temporarily_unavailable``: the registry, the directory or the signer failed, or the
  keys of the MCP server or of the agent tokens can't be used (their JWKS can't be read).

No answer says why a subject token was refused.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import parse_qsl

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from guardrail_engine.authz.authentication import AuthenticationError
from guardrail_engine.issuer import wire
from guardrail_engine.issuer.service import (
    ContextIssuer,
    ExchangeRefused,
    IssuerUnavailableError,
)
from guardrail_engine.signing.adapters.client_assertion import (
    ASSERTION_TYPE,
    ClientAssertionVerifier,
)

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 32 * 1024
_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}
_FORM = "application/x-www-form-urlencoded"


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers=_HEADERS)


async def _body(request: Request) -> bytes | None:
    """The body, or None once it passes the limit: it is never held whole when it is larger."""
    read = bytearray()
    async for chunk in request.stream():
        read += chunk
        if len(read) > MAX_BODY_BYTES:
            return None
    return bytes(read)


def _parameters(body: bytes) -> dict[str, str] | None:
    try:
        pairs = parse_qsl(
            body.decode("ascii"),
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=len(wire.PARAMETERS) * 2,
        )
    except (ValueError, UnicodeDecodeError):
        return None
    out: dict[str, str] = {}
    for name, value in pairs:
        if name in out:
            return None
        out[name] = value
    return out


def create_issuer_app(issuer: ContextIssuer, mcp_server: ClientAssertionVerifier) -> FastAPI:
    app = FastAPI(title="Context issuer", docs_url=None, redoc_url=None, openapi_url=None)

    @app.post(wire.TOKEN_PATH)
    async def token(request: Request) -> Any:
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != _FORM:
            return _error(415, "invalid_request")
        body = await _body(request)
        if body is None:
            return _error(413, "invalid_request")
        params = _parameters(body)
        if params is None:
            return _error(400, "invalid_request")
        # The caller first: nothing else is judged for anyone but the MCP server.
        try:
            from_the_server = (
                params.get("client_id") == mcp_server.client_id
                and params.get("client_assertion_type") == ASSERTION_TYPE
                and await mcp_server.authenticate(params.get("client_assertion", ""))
            )
        except AuthenticationError:  # the server's keys can't be used
            logger.warning("exchange unavailable: the MCP server's keys can't be used")
            return _error(503, "temporarily_unavailable")
        if not from_the_server:
            return _error(401, "invalid_client")
        if params.get("grant_type") != wire.GRANT_TYPE:
            return _error(400, "unsupported_grant_type")
        if (
            set(params) - {wire.RUN_HANDLE_PARAMETER} != wire.PARAMETERS
            or params["subject_token_type"] != wire.SUBJECT_TOKEN_TYPE
            or params["requested_token_type"] != wire.CONTEXT_TOKEN_TYPE
        ):
            return _error(400, "invalid_request")
        try:
            issued = await issuer.exchange(
                params["subject_token"], params.get(wire.RUN_HANDLE_PARAMETER)
            )
        except ExchangeRefused:
            return _error(400, "invalid_request")
        except IssuerUnavailableError:
            return _error(503, "temporarily_unavailable")
        return JSONResponse(
            {
                "access_token": issued.context,
                "issued_token_type": wire.CONTEXT_TOKEN_TYPE,
                "token_type": wire.NOT_AN_ACCESS_TOKEN,
                "expires_in": issued.expires_in,
            },
            headers=_HEADERS,
        )

    return app


__all__ = ["MAX_BODY_BYTES", "create_issuer_app"]
