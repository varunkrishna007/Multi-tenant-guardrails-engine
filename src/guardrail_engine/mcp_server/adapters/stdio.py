"""The MCP server over stdio (M8-01, docs/m8-01-mcp.md).

    uv run --extra mcp python -m guardrail_engine.mcp_server \\
        --caller host-only --guard-url http://127.0.0.1:8080 --context-file /run/agent/context

Every check goes to the guard service through ``connect()``, so the server **refuses to start if
its environment holds a provider key or a database DSN**. It never retries. An ``escalate`` comes
back at once. Only standard output carries MCP; logs go to standard error and hold no content and
no context.

What doesn't depend on the transport is in :mod:`~guardrail_engine.mcp_server.adapters.server`.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from guardrail_engine.mcp_server.adapters.server import (
    LOGGER_NAME,
    ContextSource,
    build_server,
    check_guard_url,
    configure_logging,
    guard_client,
)
from guardrail_engine.mcp_server.context_file import read_context
from guardrail_engine.mcp_server.limits import (
    DEFAULT_MAX_IN_FLIGHT,
    DEFAULT_MAX_PER_MINUTE,
    CallLimiter,
)
from guardrail_engine.mcp_server.tools import CALLERS, DEFAULT_MAX_REQUEST_BYTES
from guardrail_engine.sdk.adapters.remote import CredentialsInRuntimeError, connect

# Last: without the extra, the server module above has already said how to install it.
from mcp.server.stdio import stdio_server  # isort: skip

logger = logging.getLogger(LOGGER_NAME)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m guardrail_engine.mcp_server",
        description="Mute's checks as MCP tools, over stdio, in front of the guard service.",
    )
    p.add_argument(
        "--caller",
        choices=CALLERS,
        required=True,
        help="who calls the tools (no default). host-only: they are NOT listed to a model, so "
        "Mute's _meta keys are taken. model: a call carrying any is refused",
    )
    p.add_argument("--guard-url", required=True, help="https, or http to a loopback address")
    p.add_argument(
        "--context-file",
        type=Path,
        required=True,
        help="holds the signed tenant context; read again for every call. Owner-only, no symlink",
    )
    p.add_argument("--max-in-flight", type=int, default=DEFAULT_MAX_IN_FLIGHT)
    p.add_argument("--max-per-minute", type=int, default=DEFAULT_MAX_PER_MINUTE)
    p.add_argument("--max-request-bytes", type=int, default=DEFAULT_MAX_REQUEST_BYTES)
    args = p.parse_args(argv)
    if min(args.max_in_flight, args.max_per_minute, args.max_request_bytes) < 1:
        p.error("the limits must be at least 1")
    try:
        check_guard_url(args.guard_url)
    except ValueError as exc:
        p.error(str(exc))
    return args


def file_context(path: Path) -> ContextSource:
    """Over stdio the context comes from the server's own configuration: a file, read again for
    every request."""

    async def signed_context(request: object) -> str:
        signed, problem = read_context(path)
        if problem is not None:
            logger.warning("the context file %s: an empty context is sent", problem)
        return signed

    return signed_context


async def serve(args: argparse.Namespace) -> None:
    client = guard_client(args.guard_url, args.max_in_flight)
    try:
        guard = connect(args.guard_url, client=client)
        # One process, one client: one limiter for every request.
        limiter = CallLimiter(args.max_in_flight, args.max_per_minute)
        server = build_server(
            guard,
            caller_for=lambda request: args.caller,  # one value over stdio, and no default
            signed_context=file_context(args.context_file.absolute()),
            limiter_for=lambda request: limiter,
            max_request_bytes=args.max_request_bytes,
        )
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
    finally:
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
    except Exception as exc:
        logger.error("the server stopped (%s)", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
