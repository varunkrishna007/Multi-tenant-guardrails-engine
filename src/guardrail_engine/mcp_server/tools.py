"""The five tools, and what a call to one may carry (M8-01, docs/m8-01-mcp.md).

Pure: no MCP library, no I/O. A call is read into a :class:`CheckCall` or refused with
:class:`Refused`, **before anything is sent**.

* **The tenant is never an argument.** Any argument but the tool's own is refused, so a
  ``tenant_id`` can't reach the service.
* **Some fields only host code should set.** They travel in the request's ``_meta``, and are
  taken only by a server its operator declared ``host-only``. As ``model``, a call carrying any
  Mute key is refused. The server can't tell who made a call: the declaration is the operator's.
* **What the user typed** (``mute-guardrails/typed_by_user``, M6-04 step 4): ``true`` on an
  ``input`` check says its content is the user's own message and nothing else, so that a payee
  in it counts as named by the user in the run. Host code only, like the other keys, and only
  for the check of the user's own message: never an upload, a memory or retrieved history.
* **A run handle** (``mute-guardrails/run``, M8-04) goes to the context issuer and nowhere else:
  it is no part of the check sent to the guard service.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from guardrail_engine.agent_ids import CALLERS, HOST_ONLY, MODEL
from guardrail_engine.guard.request import ROLES, ContextItem
from guardrail_engine.issuer import wire as issuer_wire
from guardrail_engine.sdk.client import MAX_REQUEST_ID_CHARS
from guardrail_engine.sdk.result import GuardResult
from guardrail_engine.service.wire import WireError, item_from_wire, request_to_body, result_to_wire

META_PREFIX = "mute-guardrails/"
CONVERSATION_ID_META = META_PREFIX + "conversation_id"
REQUEST_ID_META = META_PREFIX + "request_id"
RUN_META = META_PREFIX + "run"
TYPED_META = META_PREFIX + "typed_by_user"
_META_MEMBERS = {
    CONVERSATION_ID_META: "conversation_id",
    REQUEST_ID_META: "request_id",
    RUN_META: "run_handle",
    TYPED_META: "typed_by_user",
}

DEFAULT_MAX_REQUEST_BYTES = 4 * 1024 * 1024
"""The guard service's default body limit (a test keeps the two equal)."""

TOOL_PREFIX = "mute_check_"
TOOL_CALL_POINT = "tool_call"

_CHECKS = {
    "input": "Check a user's message, a memory or an uploaded file before it is acted on.",
    "plan": "Check an agent's plan before it is carried out.",
    "tool_call": "Check one tool call before it runs.",
    "tool_result": "Check a tool's result, or history retrieved from earlier sessions, before "
    "it is relied on.",
    "output": "Check an answer before anyone sees it.",
}
TOOLS = {TOOL_PREFIX + point: point for point in _CHECKS}
"""Tool name to guard point."""

RULE = (
    "Go on only if the call succeeds and decision is allow; anything else, no answer included, "
    "means withhold. If a model calls this tool the check only advises: it protects nothing "
    "unless the host enforces the answer."
)
INSTRUCTIONS = "Mute checks each step of an agent's turn against the organisation's rules. " + RULE


class Refused(Exception):
    """A call that is not sent to the guard service. The message says why and **never holds a
    value from the call**."""


@dataclass(frozen=True, slots=True)
class CheckCall:
    guard_point: str
    content: str
    tool: str | None = None
    conversation: tuple[ContextItem, ...] = ()
    conversation_id: str | None = None
    request_id: str | None = None
    run_handle: str | None = field(default=None, repr=False)
    """For the context issuer only: :meth:`body_bytes` and the request never hold it."""
    typed_by_user: bool = False

    def body_bytes(self, request_id: str) -> int:
        """The size of the request body as the remote client sends it (compact UTF-8 JSON)."""
        body = request_to_body(
            self.guard_point,
            self.content,
            conversation=self.conversation,
            conversation_id=self.conversation_id,
            tool=self.tool,
            request_id=request_id,
            typed_by_user=self.typed_by_user,
        )
        try:
            return len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode())
        except UnicodeEncodeError:
            raise Refused("a text holds a character that can't be sent") from None


def read_call(tool_name: str, arguments: object, meta: object, caller: str) -> CheckCall:
    """The check a ``tools/call`` of ``tool_name`` (one of :data:`TOOLS`) asks for."""
    if caller not in CALLERS:
        raise ValueError("caller must be host-only or model")
    guard_point = TOOLS[tool_name]
    extra = _read_meta(meta, caller)
    if extra.get("typed_by_user") and guard_point != "input":
        raise Refused(f"{TYPED_META} is only for the input check of the user's own message")
    if not isinstance(arguments, Mapping):
        raise Refused("the arguments must be an object with content")
    allowed = {"content", "conversation"}
    if guard_point == TOOL_CALL_POINT:
        allowed.add("tool")
    if set(arguments) - allowed:
        raise Refused(
            "this tool takes only " + ", ".join(sorted(allowed)) + ". The tenant comes only "
            "from the signed context, so no argument may name one"
        )
    content = arguments.get("content")
    if not isinstance(content, str):
        raise Refused("content is required, as one string")
    tool = None
    if guard_point == TOOL_CALL_POINT:
        tool = arguments.get("tool")
        if not isinstance(tool, str) or not tool:
            raise Refused("tool is required: the name of the tool the runtime will run")
    items = arguments.get("conversation", [])
    if not isinstance(items, list):
        raise Refused("conversation must be a list")
    try:
        conversation = tuple(item_from_wire(item, i) for i, item in enumerate(items))
    except WireError as exc:
        raise Refused(str(exc)) from None
    return CheckCall(guard_point, content, tool, conversation, **extra)


def _read_meta(meta: object, caller: str) -> dict[str, Any]:
    if meta is None:
        return {}
    if not isinstance(meta, Mapping):
        raise Refused("_meta must be an object")
    ours = [k for k in meta if isinstance(k, str) and k.startswith(META_PREFIX)]
    if not ours:
        return {}
    if caller != HOST_ONLY:
        raise Refused(
            f"this server was not started as host-only, so it takes no {META_PREFIX} key in _meta"
        )
    if set(ours) - set(_META_MEMBERS):
        raise Refused(
            f"_meta holds a {META_PREFIX} key this server doesn't support; it takes "
            + ", ".join(_META_MEMBERS)
        )
    out: dict[str, Any] = {}
    for key in ours:
        value = meta[key]
        if key == TYPED_META:
            if value is not True:
                raise Refused(f"{key} must be true, or left out")
            out[_META_MEMBERS[key]] = True
            continue
        if not isinstance(value, str) or not value:
            raise Refused(f"{key} must be non-empty text")
        out[_META_MEMBERS[key]] = value
    if "run_handle" in out and not issuer_wire.is_run_handle(out["run_handle"]):
        raise Refused(f"{RUN_META} must be a run handle, as the context issuer gave it")
    request_id = out.get("request_id")
    if request_id is not None and not (
        len(request_id) <= MAX_REQUEST_ID_CHARS
        and request_id.isascii()
        and request_id.isprintable()
        and request_id == request_id.strip()
    ):
        raise Refused(
            f"{REQUEST_ID_META} must be at most {MAX_REQUEST_ID_CHARS} printable ASCII "
            "characters, with no space at either end"
        )
    return out


def result_payload(result: GuardResult) -> dict[str, Any]:
    """The public result, with ``released`` and ``user_message`` worked out from it. A member
    that would be null is **left out**: MCP libraries drop nulls on the way."""
    payload = result_to_wire(result)
    payload["released"] = result.released
    payload["user_message"] = result.user_message
    return {key: value for key, value in payload.items() if value is not None}


def description(guard_point: str) -> str:
    return f"{_CHECKS[guard_point]} {RULE}"


def _item_schema(kind: str, **members: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"type": {"const": kind}, **members},
        "required": ["type", *members],
        "additionalProperties": False,
    }


_TEXT: dict[str, Any] = {"type": "string"}


def input_schema(guard_point: str) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "content": {
            "type": "string",
            "description": "Exactly what will be used, as one string. For a tool call, the JSON "
            'text {"tool": ..., "arguments": {...}} that will be executed.',
        },
        "conversation": {
            "type": "array",
            "description": "Earlier turns, the plan, tool calls and results, oldest first.",
            "items": {
                "oneOf": [
                    _item_schema("turn", role={"enum": list(ROLES)}, text=_TEXT),
                    _item_schema("plan", text=_TEXT),
                    _item_schema("tool_call", tool=_TEXT, arguments=_TEXT),
                    _item_schema("tool_result", tool=_TEXT, result=_TEXT),
                ]
            },
        },
    }
    required = ["content"]
    if guard_point == TOOL_CALL_POINT:
        properties["tool"] = {
            "type": "string",
            "description": "The tool the runtime will run. Content naming another is blocked.",
        }
        required.append("tool")
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def output_schema() -> dict[str, Any]:
    """``decision``, ``reason`` and ``failure_reason`` are text, not fixed lists, so a newer
    service's value still fits, and is read as withheld."""
    flag = {"type": "boolean"}
    return {
        "type": "object",
        "properties": {
            "decision": _TEXT,
            "reason": _TEXT,
            "request_id": _TEXT,
            "guard_point": _TEXT,
            "fired": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"key": _TEXT, "action": _TEXT, "mode": _TEXT},
                    "required": ["key", "action", "mode"],
                },
            },
            "retryable": flag,
            "failure_reason": _TEXT,
            "capacity_limited": flag,
            "retry_after_ms": {"type": "integer"},
            "degraded": flag,
            "released": flag,
            "user_message": _TEXT,
        },
        "required": [
            "decision",
            "reason",
            "request_id",
            "guard_point",
            "fired",
            "retryable",
            "capacity_limited",
            "degraded",
            "released",
        ],
    }


__all__ = [
    "CALLERS",
    "CONVERSATION_ID_META",
    "DEFAULT_MAX_REQUEST_BYTES",
    "HOST_ONLY",
    "INSTRUCTIONS",
    "META_PREFIX",
    "MODEL",
    "REQUEST_ID_META",
    "TOOLS",
    "CheckCall",
    "Refused",
    "description",
    "input_schema",
    "output_schema",
    "read_call",
    "result_payload",
]
