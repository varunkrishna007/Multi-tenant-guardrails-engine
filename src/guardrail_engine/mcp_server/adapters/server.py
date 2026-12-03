"""Mute's MCP server, apart from any transport (M8-01, docs/m8-01-mcp.md): the five tools and
their refusal rules, the "using Mute" skill, the connection to the guard service and what is
logged.

A transport (:mod:`~guardrail_engine.mcp_server.adapters.stdio`) runs what :func:`build_server`
returns and supplies the three things that depend on it, each per request: the
:data:`ContextSource`, the :data:`LimiterSource` and the :data:`CallerSource`. The server never
holds a signing key.
"""

from __future__ import annotations

import json
import logging
import sys
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from importlib.metadata import PackageNotFoundError, version
from typing import Protocol

import httpx

try:
    import mcp_types as types
    from mcp.server.caching import CacheHint
    from mcp.server.context import ServerRequestContext
    from mcp.server.lowlevel import Server
    from mcp.shared.exceptions import MCPError
except ModuleNotFoundError as exc:  # pragma: no cover - only without the extra
    raise SystemExit(
        f"the MCP server needs the mcp extra (uv sync --extra mcp): {exc.name} is not installed"
    ) from None

from guardrail_engine.mcp_server import skills
from guardrail_engine.mcp_server.tools import (
    DEFAULT_MAX_REQUEST_BYTES,
    INSTRUCTIONS,
    RUN_META,
    TOOLS,
    Refused,
    description,
    input_schema,
    output_schema,
    read_call,
    result_payload,
)
from guardrail_engine.sdk.client import Guard, GuardContext
from guardrail_engine.signing.adapters.service_http import check_service_url, service_client

LOGGER_NAME = "guardrail_engine.mcp_server"
logger = logging.getLogger(LOGGER_NAME)

SERVER_NAME = "mute"


class Limiter(Protocol):
    def slot(self) -> AbstractContextManager[None]:
        """Holds a check's place while it is in flight, or raises
        :class:`~guardrail_engine.mcp_server.tools.Refused`."""
        ...


ContextSource = Callable[[ServerRequestContext], Awaitable[str]]
"""The signed tenant context for one request, or ``""`` if there is none, which the guard
service answers as ``forbidden``. **It never comes from the call's arguments or** ``_meta``."""
RunContextSource = Callable[[ServerRequestContext, str], Awaitable[str]]
"""As :data:`ContextSource`, for a call that carries a run handle: the context is the context
issuer's, which takes the handle only as a pick among this caller's own live runs. A transport
that can't ask one has none, and such a call is refused."""
LimiterSource = Callable[[ServerRequestContext], "Limiter"]
"""The limiter that counts one request."""
CallerSource = Callable[[ServerRequestContext], str]
"""``host-only`` or ``model`` for one request: the operator's declaration about whoever made it,
**never anything the request itself says**. Any other answer withholds the check."""


class _GetSkillParams(types.RequestParams):
    uri: str


def _withheld(text: str) -> types.CallToolResult:
    """An error with a short text and **no** structured result."""
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)


def _version() -> str:
    try:
        return version("mute-guardrails")
    except PackageNotFoundError:
        return ""


def build_server(
    guard: Guard,
    *,
    caller_for: CallerSource,
    signed_context: ContextSource,
    limiter_for: LimiterSource,
    run_context: RunContextSource | None = None,
    max_request_bytes: int = DEFAULT_MAX_REQUEST_BYTES,
) -> Server:
    """The server over a remote ``guard``, for any transport: it opens none. A transport says,
    for each request, who its caller is declared to be (there is no default), where its signed
    context comes from, and which limiter counts it; and, if it can, where the context of a call
    that carries a run handle comes from."""
    files = skills.load_files()
    skill = skills.entry(files)
    hint = CacheHint(ttl_ms=skills.TTL_MS, scope=skills.CACHE_SCOPE)

    async def list_tools(
        ctx: ServerRequestContext, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=name,
                    description=description(point),
                    input_schema=input_schema(point),
                    output_schema=output_schema(),
                    # Hints only, and no safety rests on them: a check writes an audit record,
                    # may open an escalation and uses quota, and destroys nothing.
                    annotations=types.ToolAnnotations(
                        read_only_hint=False, destructive_hint=False, idempotent_hint=False
                    ),
                )
                for name, point in TOOLS.items()
            ]
        )

    async def call_tool(
        ctx: ServerRequestContext, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        if params.name not in TOOLS:
            raise MCPError(code=types.INVALID_PARAMS, message="Unknown tool")
        try:
            # The raw _meta, so that no Mute key is dropped by a model before it is judged.
            meta = (ctx.params or {}).get("_meta")
            call = read_call(params.name, params.arguments, meta, caller_for(ctx))
            if call.run_handle is not None and run_context is None:
                # never dropped: the host would think its check was part of the run
                raise Refused(f"this server takes no {RUN_META}: runs are taken over HTTP only")
            request_id = call.request_id or uuid.uuid4().hex
            if call.body_bytes(request_id) > max_request_bytes:
                raise Refused("the request is larger than the guard service takes")
            with limiter_for(ctx).slot():
                if call.run_handle is None:
                    signed = await signed_context(ctx)
                else:
                    assert run_context is not None
                    signed = await run_context(ctx, call.run_handle)
                result = await guard.check(
                    call.guard_point,
                    call.content,
                    GuardContext(
                        signed_context=signed,
                        request_id=request_id,
                        conversation=call.conversation,
                        conversation_id=call.conversation_id,
                        tool=call.tool,
                    ),
                    typed_by_user=call.typed_by_user,
                )
            payload = result_payload(result)
        except Refused as exc:
            return _withheld(
                f"Not checked, and nothing was sent: {exc}. Treat the step as not allowed."
            )
        except Exception as exc:  # never an answer that could read as allowed
            logger.error("a check failed in this server (%s)", type(exc).__name__)
            return _withheld("The check didn't complete. Treat the step as not allowed.")
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(payload))],
            structured_content=payload,
            is_error=not result.released,
        )

    async def list_resources(
        ctx: ServerRequestContext, params: types.PaginatedRequestParams | None
    ) -> types.ListResourcesResult:
        resources = []
        for file in files.values():
            meta = skill["frontmatter"] if file.uri == skills.SKILL_URI else {}
            resources.append(
                types.Resource(
                    uri=file.uri,
                    name=meta.get("name", f"{skills.SKILL_NAME}/{file.path}"),
                    description=meta.get("description"),
                    mime_type=skills.MIME_TYPE,
                    size=len(file.data),
                )
            )
        return types.ListResourcesResult(resources=resources)

    async def read_resource(
        ctx: ServerRequestContext, params: types.ReadResourceRequestParams
    ) -> types.ReadResourceResult:
        file = files.get(str(params.uri))  # only the listed files: no path is ever resolved
        if file is None:
            raise MCPError(code=types.INVALID_PARAMS, message="No such resource is served")
        return types.ReadResourceResult(
            contents=[
                types.TextResourceContents(uri=file.uri, mime_type=skills.MIME_TYPE, text=file.text)
            ]
        )

    async def list_skills(
        ctx: ServerRequestContext, params: types.PaginatedRequestParams
    ) -> dict[str, object]:
        if params.cursor is not None:
            raise MCPError(code=types.INVALID_PARAMS, message="Unknown cursor")
        return skills.cacheable_result(skills=[skill])

    async def get_skill(ctx: ServerRequestContext, params: _GetSkillParams) -> dict[str, object]:
        if params.uri != skills.SKILL_URI:
            raise MCPError(code=types.INVALID_PARAMS, message="No skill is served at that URI")
        return skills.cacheable_result(skill=skill)

    server: Server = Server(
        SERVER_NAME,
        version=_version(),
        instructions=f"{INSTRUCTIONS} How to use the tools: {skills.SKILL_URI}",
        cache_hints={"tools/list": hint, "resources/list": hint, "resources/read": hint},
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_list_resources=list_resources,
        on_read_resource=read_resource,
    )
    server.add_request_handler("skills/list", types.PaginatedRequestParams, list_skills)
    server.add_request_handler("skills/get", _GetSkillParams, get_skill)
    # No directoryRead: the two files are listed in the skill's entry.
    server.extensions[skills.EXTENSION_ID] = {}
    # The library's one default middleware traces each message, and can put an exception's text
    # on a span. Nothing of a call goes anywhere but the guard service.
    server.middleware.clear()
    return server


def check_guard_url(url: str) -> str:
    """The guard service's address, or a :class:`ValueError`. The server sends it a bearer
    credential, so only ``https``, or ``http`` to a loopback address."""
    return check_service_url(url, "the guard URL")


def guard_client(url: str, max_connections: int) -> httpx.AsyncClient:
    """Over plain ``http`` the environment's proxy settings are ignored: with ``HTTP_PROXY`` set
    and no exemption for loopback, the signed context would go to the proxy unencrypted."""
    client = service_client(url, max_connections=max_connections)
    client.base_url = url
    return client


class _NoDetail(logging.Filter):
    """A library's log message can hold what a client sent. Only this server's own messages are
    shown; another logger's gives its name and level, with no text and no traceback."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name != LOGGER_NAME and not record.name.startswith("guardrail_engine."):
            record.msg, record.args = "a message from this logger is not shown", ()
            record.exc_info = record.exc_text = record.stack_info = None
        return True


def configure_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    handler.addFilter(_NoDetail())
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    logging.captureWarnings(True)  # a warning's text can hold a value too


__all__ = [
    "LOGGER_NAME",
    "CallerSource",
    "ContextSource",
    "Limiter",
    "LimiterSource",
    "build_server",
    "check_guard_url",
    "configure_logging",
    "guard_client",
]
