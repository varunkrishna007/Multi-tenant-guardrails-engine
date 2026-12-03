"""Mute's MCP server over Streamable HTTP, **an OAuth 2.1 resource server** (M8-04 steps 0 to
3, docs/m8-04-mcp-http.md). **One copy, for local tests only: it listens on loopback.**

    uv run --extra mcp python -m guardrail_engine.mcp_server.serve_http \
        --resource-url http://127.0.0.1:8081/mcp --port 8081 \
        --authorization-server <issuer> --jwks-url <url> \
        --context-issuer-url <url> --context-issuer-id <identifier> \
        --client-id <id> --client-key-id <kid> --client-key-file <pem> \
        --guard-url http://127.0.0.1:8080

* Every request needs a token issued **for this server and nothing else**. It is verified here,
  every time, and **sent only to the context issuer**, which returns the signed context the
  guard service takes. This server signs no context and names no tenant or agent.
* Whether the agent may send Mute's ``_meta`` keys is the **token's caller claim**, which comes
  from the agent's registration.
* A **run handle** in ``_meta`` is sent to the context issuer with the token, and nowhere else.
  The context it returns is held for that token and handle together.
* No sessions: each request stands alone.
* It holds no provider key and no database credential, and refuses to start beside one.

The tools, the refusal rules and the skill are
:mod:`~guardrail_engine.mcp_server.adapters.server`'s, as over stdio.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import logging
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from guardrail_engine.issuer.model import SCOPE, AgentClaims, AgentTokenError, AgentTokenVerifier
from guardrail_engine.mcp_server.adapters.exchange import ExchangeClient
from guardrail_engine.mcp_server.adapters.server import (
    LOGGER_NAME,
    build_server,
    check_guard_url,
    configure_logging,
    guard_client,
)
from guardrail_engine.mcp_server.context_cache import ContextCache, ExchangeLimit
from guardrail_engine.mcp_server.context_file import read_owner_only
from guardrail_engine.mcp_server.limits import (
    DEFAULT_MAX_IN_FLIGHT,
    DEFAULT_MAX_IN_FLIGHT_TOTAL,
    DEFAULT_MAX_PER_MINUTE,
    PerAgentLimiters,
)
from guardrail_engine.mcp_server.tools import DEFAULT_MAX_REQUEST_BYTES
from guardrail_engine.sdk.adapters.remote import CredentialsInRuntimeError, connect
from guardrail_engine.sdk.client import Guard
from guardrail_engine.signing.adapters.agent_token import (
    JWKS_MAX_AGE_S,
    JwtAgentTokenVerifier,
)
from guardrail_engine.signing.adapters.client_assertion import ClientAssertionSigner
from guardrail_engine.signing.adapters.oidc import DEFAULT_KEYS_MAX_HELD_S
from guardrail_engine.signing.adapters.service_http import (
    HttpJwks,
    check_service_url,
    service_client,
)

# Last: without the extra, the server module above has already said how to install it.
from mcp.server.transport_security import TransportSecuritySettings  # isort: skip

logger = logging.getLogger(LOGGER_NAME)

CLIENT_CREDENTIALS_EXTENSION = "io.modelcontextprotocol/oauth-client-credentials"
PROTOCOL_VERSION_META = "io.modelcontextprotocol/protocolVersion"
HEADER_MISMATCH = -32020
METADATA_PREFIX = "/.well-known/oauth-protected-resource"
HEALTH_PATH = "/healthz"
_AGENT_KEY = "mute.agent"
MAX_KEY_FILE_BYTES = 16 * 1024


@dataclass(frozen=True, slots=True)
class _Agent:
    """The verified caller of one request, held for as long as the request is."""

    claims: AgentClaims
    token: str = field(repr=False)


def metadata_url(resource_url: str) -> str:
    """Where the resource's metadata is (RFC 9728): the well-known path goes between the host
    and the resource's path."""
    parts = urlsplit(resource_url)
    return f"{parts.scheme}://{parts.netloc}{METADATA_PREFIX}{parts.path}"


def check_resource_url(url: str) -> str:
    check_service_url(url, "the resource URL")
    path = urlsplit(url).path
    if not path.startswith("/") or path.endswith("/") or path.startswith("/.well-known"):
        raise ValueError("the resource URL needs a path, such as /mcp, with no final slash")
    return url


class McpHttpApp:
    """The ASGI application: what is checked of every HTTP request, before the MCP library
    sees it."""

    def __init__(
        self,
        inner: Any,
        *,
        resource_url: str,
        authorization_server: str,
        verifier: AgentTokenVerifier,
        allowed_origins: Sequence[str] = (),
        allowed_hosts: Sequence[str] = (),
        max_body_bytes: int = DEFAULT_MAX_REQUEST_BYTES,
    ) -> None:
        self._inner = inner
        self._max_body_bytes = max_body_bytes
        self._verifier = verifier
        parts = urlsplit(check_resource_url(resource_url))
        self._path = parts.path
        self._metadata_path = METADATA_PREFIX + parts.path
        self._metadata_url = metadata_url(resource_url)
        self._metadata = {
            "resource": resource_url,
            "authorization_servers": [authorization_server],
            "scopes_supported": [SCOPE],
            "bearer_methods_supported": ["header"],
            "resource_name": "Mute",
        }
        self._origins = frozenset(allowed_origins)
        self._hosts = frozenset(h.lower() for h in (parts.netloc, *allowed_hosts))

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await self._inner(scope, receive, send)
            return
        if scope["type"] != "http":
            return  # nothing else is served
        headers: dict[bytes, list[bytes]] = {}
        for name, value in scope["headers"]:
            headers.setdefault(name.lower(), []).append(value)
        # Origin first, on every path: a page in a browser must get nothing (DNS rebinding).
        origins = headers.get(b"origin", [])
        if origins and not (len(origins) == 1 and origins[0].decode("latin-1") in self._origins):
            await _answer(send, 403, {"error": "origin_not_allowed"})
            return
        hosts = headers.get(b"host", [])
        if len(hosts) != 1 or hosts[0].decode("latin-1").lower() not in self._hosts:
            await _answer(send, 421, {"error": "wrong_host"})
            return
        path, method = scope["path"], scope["method"]
        if path == HEALTH_PATH:
            await _answer(send, 200, {"status": "ok"})
        elif path == self._metadata_path:
            if method != "GET":
                await _answer(send, 405, {"error": "method_not_allowed"}, [(b"allow", b"GET")])
            else:
                await _answer(send, 200, self._metadata)
        elif path != self._path:
            await _answer(send, 404, {"error": "not_found"})
        else:
            agent = await self._authenticate(headers.get(b"authorization", []), send)
            if agent is None:
                return
            if method != "POST":  # no stream to open and no session to end
                await _answer(send, 405, {"error": "method_not_allowed"}, [(b"allow", b"POST")])
                return
            body = await _read(receive, self._max_body_bytes)
            if body is None:
                await _answer(send, 413, {"error": "request_too_large"})
                return
            if (mismatch := _version_mismatch(body, headers)) is not None:
                await _answer(send, 400, mismatch)
                return
            await self._inner({**scope, _AGENT_KEY: agent}, _replay(body, receive), send)

    async def _authenticate(self, values: list[bytes], send: Any) -> _Agent | None:
        """The verified agent, or None once the refusal is sent. The token is read from one
        ``Authorization`` header only, never from the URL."""
        if not values:
            await self._challenge(send, 401, None)
            return None
        scheme, _, token = values[0].decode("latin-1").partition(" ")
        if len(values) != 1 or scheme.lower() != "bearer" or not token or " " in token:
            await self._challenge(send, 401, "invalid_token")
            return None
        try:
            claims = await self._verifier.verify(token)
        except AgentTokenError as exc:
            logger.info("a token was refused (%s)", exc.reason)
            if exc.reason == "jwks_unavailable":  # ours to fix: a new token wouldn't help
                await _answer(send, 503, {"error": "temporarily_unavailable"})
            else:
                await self._challenge(send, 401, "invalid_token")
            return None
        except Exception as exc:
            logger.error("a token could not be judged (%s)", type(exc).__name__)
            await _answer(send, 503, {"error": "temporarily_unavailable"})
            return None
        if SCOPE not in claims.scopes:
            await self._challenge(send, 403, "insufficient_scope")
            return None
        return _Agent(claims, token)

    async def _challenge(self, send: Any, status: int, error: str | None) -> None:
        parts = [f'error="{error}"'] if error else []
        parts += [f'resource_metadata="{self._metadata_url}"', f'scope="{SCOPE}"']
        header = (b"www-authenticate", ("Bearer " + ", ".join(parts)).encode("ascii"))
        await _answer(send, status, {"error": error or "invalid_token"}, [header])


async def _read(receive: Any, limit: int) -> bytes | None:
    """The request's whole body, or None once it passes ``limit``: it is never held whole when
    it is larger."""
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return bytes(body)  # the client left; the library sees that next
        body += message.get("body", b"")
        if len(body) > limit:
            return None
        if not message.get("more_body", False):
            return bytes(body)


def _replay(body: bytes, receive: Any) -> Any:
    """``receive`` again from the start: the body already read, then whatever comes next, a
    disconnect included."""
    given = False

    async def again() -> Any:
        nonlocal given
        if not given:
            given = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return again


def _version_mismatch(body: bytes, headers: dict[bytes, list[bytes]]) -> dict[str, Any] | None:
    """The protocol requires ``MCP-Protocol-Version`` to match the version in the body's
    ``_meta``. The MCP library chooses its rules by the **header**, and under an older version's
    it compares nothing: so a body that states a version is compared here."""
    try:
        message = json.loads(body)
        stated = message["params"]["_meta"][PROTOCOL_VERSION_META]
    except (ValueError, TypeError, KeyError, RecursionError):
        return None  # states none, or isn't one request: the library judges it
    sent = [v.decode("latin-1") for v in headers.get(b"mcp-protocol-version", [])]
    if sent == [stated]:
        return None
    ident = message.get("id")
    return {
        "jsonrpc": "2.0",
        "id": ident if isinstance(ident, str | int) else None,
        "error": {"code": HEADER_MISMATCH, "message": "Header mismatch: MCP-Protocol-Version"},
    }


async def _answer(
    send: Any, status: int, body: dict[str, Any], headers: Sequence[tuple[bytes, bytes]] = ()
) -> None:
    data = json.dumps(body).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(data)).encode()),
                (b"cache-control", b"no-store"),
                *headers,
            ],
        }
    )
    await send({"type": "http.response.body", "body": data})


def _agent(request_context: Any) -> _Agent:
    """The agent the HTTP request was verified as. A request with none is never served."""
    agent = request_context.request.scope.get(_AGENT_KEY)
    if not isinstance(agent, _Agent):
        raise RuntimeError("a request reached the server unverified")
    return agent


def create_http_app(
    guard: Guard,
    *,
    resource_url: str,
    authorization_server: str,
    verifier: AgentTokenVerifier,
    exchange: Any,
    limiters: PerAgentLimiters | None = None,
    cache: ContextCache | None = None,
    exchange_limit: ExchangeLimit | None = None,
    run_exchange_limit: ExchangeLimit | None = None,
    allowed_origins: Sequence[str] = (),
    allowed_hosts: Sequence[str] = (),
    max_request_bytes: int = DEFAULT_MAX_REQUEST_BYTES,
) -> McpHttpApp:
    """The server as an ASGI application. ``exchange`` takes an access token, and a run handle
    for a call in a run, and returns ``(signed context, seconds it lives)``
    (:class:`ExchangeClient`).

    Exchanges for calls in a run are counted apart (``run_exchange_limit``, by default as many
    a minute as an agent may make checks): a host with many live runs needs one for each, and a
    check has already passed the agent's own limit before any exchange is asked for."""
    limiters = limiters or PerAgentLimiters()
    cache = cache or ContextCache()
    exchange_limit = exchange_limit or ExchangeLimit()
    run_exchange_limit = run_exchange_limit or ExchangeLimit(DEFAULT_MAX_PER_MINUTE)

    async def signed_context(request: Any) -> str:
        agent = _agent(request)

        async def ask() -> tuple[str, int]:
            exchange_limit.take(agent.claims.tenant_id, agent.claims.client_id)
            return await exchange(agent.token)

        return await cache.get(agent.token, ask)

    async def run_context(request: Any, run_handle: str) -> str:
        agent = _agent(request)

        async def ask() -> tuple[str, int]:
            run_exchange_limit.take(agent.claims.tenant_id, agent.claims.client_id)
            return await exchange(agent.token, run_handle)

        return await cache.get(agent.token, ask, run_handle=run_handle)

    def limiter_for(request: Any) -> Any:
        claims = _agent(request).claims
        return limiters.for_agent(claims.tenant_id, claims.agent_id)

    server = build_server(
        guard,
        caller_for=lambda request: _agent(request).claims.caller,
        signed_context=signed_context,
        run_context=run_context,
        limiter_for=limiter_for,
        max_request_bytes=max_request_bytes,
    )
    server.extensions[CLIENT_CREDENTIALS_EXTENSION] = {}
    path = urlsplit(check_resource_url(resource_url)).path
    inner = server.streamable_http_app(
        streamable_http_path=path,
        # Not json_response: in that mode the library doesn't watch for the client leaving, so
        # a dropped connection wouldn't cancel the check. A quick answer is plain JSON anyway.
        json_response=False,
        stateless_http=True,
        # An MCP message may be a little larger than the check request made from it.
        max_request_body_size=max_request_bytes,
        # Origin and Host are checked by McpHttpApp, on every path and before the token.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return McpHttpApp(
        inner,
        resource_url=resource_url,
        authorization_server=authorization_server,
        verifier=verifier,
        allowed_origins=allowed_origins,
        allowed_hosts=allowed_hosts,
        max_body_bytes=max_request_bytes,
    )


# --------------------------------------------------------------------------- the process


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m guardrail_engine.mcp_server.serve_http",
        description="Mute's checks as MCP tools over Streamable HTTP. One copy, local tests "
        "only: it listens on loopback.",
    )
    for name, text in (
        ("--resource-url", "this server's URL as clients use it: the tokens' audience"),
        ("--authorization-server", "the authorization server's issuer identifier"),
        ("--jwks-url", "the authorization server's key set"),
        ("--context-issuer-url", "the context issuer's base URL"),
        ("--context-issuer-id", "the context issuer's identifier: the audience of our assertion"),
        ("--client-id", "this server's client id at the context issuer"),
        ("--client-key-id", "the key id of this server's key"),
        ("--guard-url", "the guard service: https, or http to a loopback address"),
    ):
        p.add_argument(name, required=True, help=text)
    p.add_argument(
        "--client-key-file",
        type=Path,
        required=True,
        help="this server's private key (PEM). Owner-only, no symlink",
    )
    p.add_argument("--host", default="127.0.0.1", help="a loopback address")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--allowed-origin", action="append", default=[], help="none by default")
    p.add_argument(
        "--max-in-flight", type=int, default=DEFAULT_MAX_IN_FLIGHT, help="per agent, this copy"
    )
    p.add_argument(
        "--max-per-minute", type=int, default=DEFAULT_MAX_PER_MINUTE, help="per agent, this copy"
    )
    p.add_argument("--max-in-flight-total", type=int, default=DEFAULT_MAX_IN_FLIGHT_TOTAL)
    p.add_argument("--max-request-bytes", type=int, default=DEFAULT_MAX_REQUEST_BYTES)
    p.add_argument(
        "--keys-max-held-s",
        type=float,
        default=DEFAULT_KEYS_MAX_HELD_S,
        help="how long the keys held still verify tokens while the key set can't be read; "
        "then every request gets 503",
    )
    args = p.parse_args(argv)
    if not JWKS_MAX_AGE_S <= args.keys_max_held_s < math.inf:  # nor a NaN
        p.error(f"--keys-max-held-s must be at least {JWKS_MAX_AGE_S:g}, and finite")
    limits = (
        args.max_in_flight,
        args.max_per_minute,
        args.max_in_flight_total,
        args.max_request_bytes,
    )
    if min(limits) < 1:
        p.error("the limits must be at least 1")
    if args.host != "localhost":
        try:
            loopback = ipaddress.ip_address(args.host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            p.error("this server is for local tests: it listens on a loopback address only")
    try:
        check_resource_url(args.resource_url)
        check_guard_url(args.guard_url)
        check_service_url(args.authorization_server, "the authorization server")
        check_service_url(args.jwks_url, "the key set URL")
        check_service_url(args.context_issuer_url, "the context issuer")
    except ValueError as exc:
        p.error(str(exc))
    return args


async def serve(args: argparse.Namespace) -> None:
    import uvicorn

    key, problem = read_owner_only(args.client_key_file, MAX_KEY_FILE_BYTES)
    if key is None:
        raise SystemExit(f"refused: the client key file {problem}")
    try:
        assertions = ClientAssertionSigner(
            key,
            kid=args.client_key_id,
            client_id=args.client_id,
            audience=args.context_issuer_id,
        )
    except ValueError as exc:
        raise SystemExit(f"refused: {exc}") from None
    checks = guard_client(args.guard_url, args.max_in_flight_total)
    issuer = service_client(args.context_issuer_url, max_connections=args.max_in_flight_total)
    keys = service_client(args.jwks_url, max_connections=4)
    try:
        app = create_http_app(
            connect(args.guard_url, client=checks),
            resource_url=args.resource_url,
            authorization_server=args.authorization_server,
            verifier=JwtAgentTokenVerifier(
                args.authorization_server,
                args.resource_url,
                HttpJwks(args.jwks_url, keys),
                keys_max_held_s=args.keys_max_held_s,
            ),
            exchange=ExchangeClient(args.context_issuer_url, assertions, issuer),
            limiters=PerAgentLimiters(
                args.max_in_flight, args.max_per_minute, args.max_in_flight_total
            ),
            run_exchange_limit=ExchangeLimit(args.max_per_minute),
            allowed_origins=args.allowed_origin,
            max_request_bytes=args.max_request_bytes,
        )
        config = uvicorn.Config(
            app,
            host=args.host,
            port=args.port,
            log_config=None,  # logging goes through ours, which shows no library's text
            access_log=False,
            server_header=False,
        )
        await uvicorn.Server(config).serve()
    finally:
        for client in (checks, issuer, keys):
            await client.aclose()


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    configure_logging()
    try:
        asyncio.run(serve(args))
    except CredentialsInRuntimeError as exc:  # names the variables, never a value
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
    except SystemExit as exc:
        if isinstance(exc.code, str):
            print(exc.code, file=sys.stderr)
            return 2
        return int(exc.code or 0)
    except Exception as exc:
        logger.error("the server stopped (%s)", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
