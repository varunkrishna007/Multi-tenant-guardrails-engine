"""M8-01 without the MCP library (it runs in the base install too): what a tool call may carry,
the server's limits, the context file and the skill's files."""

from __future__ import annotations

import asyncio
import hashlib
import os

import pytest

from guardrail_engine.guard.context import MAX_TOKEN_CHARS
from guardrail_engine.guard.request import Plan, ToolCall, ToolResult, Turn
from guardrail_engine.mcp_server import skills
from guardrail_engine.mcp_server.context_file import read_context
from guardrail_engine.mcp_server.limits import (
    DEFAULT_MAX_IN_FLIGHT,
    DEFAULT_MAX_PER_MINUTE,
    CallLimiter,
)
from guardrail_engine.mcp_server.tools import (
    CONVERSATION_ID_META,
    DEFAULT_MAX_REQUEST_BYTES,
    HOST_ONLY,
    META_PREFIX,
    MODEL,
    REQUEST_ID_META,
    TOOLS,
    CheckCall,
    Refused,
    input_schema,
    output_schema,
    read_call,
    result_payload,
)
from guardrail_engine.policy.schema import GUARD_POINTS
from guardrail_engine.sdk.adapters.remote import MAX_CONTEXT_CHARS
from guardrail_engine.sdk.result import GuardResult
from guardrail_engine.service.adapters.fastapi_app import DEFAULT_MAX_BODY_BYTES

INPUT = "mute_check_input"
TOOL = "mute_check_tool_call"
OK = {"content": "hello"}


def test_there_is_one_tool_per_guard_point():
    assert sorted(TOOLS.values()) == sorted(GUARD_POINTS)
    assert all(name == f"mute_check_{point}" for name, point in TOOLS.items())


def test_the_limits_the_server_shares_with_the_service_are_the_same():
    assert DEFAULT_MAX_REQUEST_BYTES == DEFAULT_MAX_BODY_BYTES
    assert MAX_TOKEN_CHARS == MAX_CONTEXT_CHARS
    assert (DEFAULT_MAX_IN_FLIGHT, DEFAULT_MAX_PER_MINUTE) == (8, 120)


# --------------------------------------------------------------------------- arguments


def test_a_call_carries_the_content_as_written_and_nothing_it_did_not_give():
    content = '{"tool": "a", "tool": "b", "x": "é\\u00e9"}  '
    call = read_call(INPUT, {"content": content}, None, MODEL)
    assert call == CheckCall("input", content)
    assert call.conversation_id is None and call.request_id is None


def test_the_conversation_is_the_wires():
    items = [
        {"type": "turn", "role": "user", "text": "u"},
        {"type": "plan", "text": "p"},
        {"type": "tool_call", "tool": "t", "arguments": "{}"},
        {"type": "tool_result", "tool": "t", "result": "r"},
    ]
    call = read_call(INPUT, {**OK, "conversation": items}, None, MODEL)
    assert call.conversation == (
        Turn("user", "u"),
        Plan("p"),
        ToolCall("t", "{}"),
        ToolResult("t", "r"),
    )


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        (INPUT, {**OK, "tenant_id": "t_other"}),
        (INPUT, {**OK, "tenant": "t_other"}),
        (INPUT, {**OK, "conversation_id": "c1"}),
        (INPUT, {**OK, "request_id": "r1"}),
        (INPUT, {**OK, "user_typed": True}),
        (INPUT, {**OK, "tool": "pay.send"}),
        (INPUT, {}),
        (INPUT, None),
        (INPUT, "hello"),
        (INPUT, {"content": 5}),
        (INPUT, {"content": {"text": "hello"}}),
        (INPUT, {"content": None}),
        (TOOL, OK),
        (TOOL, {**OK, "tool": ""}),
        (TOOL, {**OK, "tool": 3}),
        (INPUT, {**OK, "conversation": "earlier"}),
        (INPUT, {**OK, "conversation": [{"type": "memo", "text": "x"}]}),
        (INPUT, {**OK, "conversation": [{"type": "turn", "role": "root", "text": "x"}]}),
        (INPUT, {**OK, "conversation": [{"type": "plan", "text": "x", "tenant_id": "t"}]}),
    ],
)
def test_a_call_that_is_not_exactly_the_tools_arguments_is_refused(name, arguments):
    for caller in (HOST_ONLY, MODEL):
        with pytest.raises(Refused):
            read_call(name, arguments, None, caller)


@pytest.mark.parametrize(
    "arguments",
    [
        {**OK, "MARKER-key": 1},
        {"content": ["MARKER-value"]},
        {**OK, "conversation": [{"type": "MARKER-type"}]},
    ],
)
def test_a_refusal_never_holds_a_value_from_the_call(arguments):
    with pytest.raises(Refused) as refused:
        read_call(INPUT, arguments, None, MODEL)
    assert "MARKER" not in str(refused.value)


# --------------------------------------------------------------------------- _meta


@pytest.mark.parametrize(
    "meta",
    [
        {CONVERSATION_ID_META: "c1"},
        {REQUEST_ID_META: "r1"},
        {META_PREFIX + "user_typed": True},
        {META_PREFIX + "anything": None},
    ],
)
def test_as_model_a_call_with_any_mute_key_is_refused(meta):
    with pytest.raises(Refused, match="host-only"):
        read_call(INPUT, OK, meta, MODEL)


@pytest.mark.parametrize("caller", [HOST_ONLY, MODEL])
def test_other_meta_keys_are_none_of_ours(caller):
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "progressToken": 1,
        "conversation_id": "not ours",
        "other/conversation_id": "not ours",
        "tenant_id": "t_other",
    }
    assert read_call(INPUT, OK, meta, caller) == CheckCall("input", "hello")


def test_as_host_only_the_two_supported_keys_are_taken():
    meta = {CONVERSATION_ID_META: "conv-7", REQUEST_ID_META: "req-7"}
    call = read_call(INPUT, OK, meta, HOST_ONLY)
    assert (call.conversation_id, call.request_id) == ("conv-7", "req-7")


@pytest.mark.parametrize(
    "meta",
    [
        # The typed-by-user mark isn't built: refused, so no host believes it was honoured.
        {META_PREFIX + "user_typed": True},
        {CONVERSATION_ID_META: ""},
        {CONVERSATION_ID_META: 7},
        {REQUEST_ID_META: None},
        {REQUEST_ID_META: "x" * 129},
        {REQUEST_ID_META: "two\nlines"},
        {REQUEST_ID_META: "é"},
        {REQUEST_ID_META: " padded "},
        "conversation",
    ],
)
def test_as_host_only_a_mute_key_it_cannot_honour_is_refused(meta):
    with pytest.raises(Refused):
        read_call(INPUT, OK, meta, HOST_ONLY)


@pytest.mark.parametrize("caller", ["", "host_only", "both", None])
def test_there_is_no_third_caller(caller):
    with pytest.raises(ValueError):
        read_call(INPUT, OK, None, caller)


def test_the_size_is_that_of_the_body_sent():
    small = CheckCall("input", "a").body_bytes("r")
    assert CheckCall("input", "a" * 101).body_bytes("r") == small + 100
    assert CheckCall("input", "é").body_bytes("r") == small + 1
    with pytest.raises(Refused):
        CheckCall("input", "\ud800").body_bytes("r")


# --------------------------------------------------------------------------- results


def result(**changes):
    values = {
        "decision": "allow",
        "reason": "policy",
        "request_id": "r1",
        "guard_point": "input",
        "fired": (),
        "retryable": False,
        "failure_reason": None,
        "capacity_limited": False,
        "retry_after_ms": None,
    }
    return GuardResult(**{**values, **changes})


def test_the_result_is_the_public_one_with_nothing_null():
    allowed = result_payload(result())
    assert allowed["released"] is True
    assert {"failure_reason", "retry_after_ms", "user_message"}.isdisjoint(allowed)
    held = result_payload(result(decision="escalate", reason="deterministic"))
    assert held["released"] is False and held["user_message"]
    for payload in (allowed, held):
        assert set(output_schema()["required"]) <= set(payload)
        assert set(payload) <= set(output_schema()["properties"])
        assert not {"scores", "probabilities", "thresholds"} & set(payload)


def test_a_newer_services_values_still_fit_the_schema():
    for name in ("decision", "reason", "failure_reason"):
        assert output_schema()["properties"][name] == {"type": "string"}


def test_only_the_tool_call_tool_takes_a_tool():
    for point in GUARD_POINTS:
        schema = input_schema(point)
        assert schema["additionalProperties"] is False
        assert ("tool" in schema["properties"]) == (point == "tool_call")
        assert "content" in schema["required"]
        assert not any("tenant" in name for name in schema["properties"])


# --------------------------------------------------------------------------- limits


def test_a_limit_on_checks_in_flight():
    limiter = CallLimiter(max_in_flight=2, max_per_minute=100)
    first, second = limiter.slot(), limiter.slot()
    with first, second, pytest.raises(Refused, match="in flight"), limiter.slot():
        pass
    with limiter.slot():
        pass


def test_a_limit_on_checks_a_minute_which_refusals_do_not_use():
    now = [1000.0]
    limiter = CallLimiter(max_in_flight=8, max_per_minute=2, clock=lambda: now[0])
    for _ in range(2):
        with limiter.slot():
            pass
    for _ in range(5):
        with pytest.raises(Refused, match="minute"), limiter.slot():
            pass
    now[0] += 59.9
    with pytest.raises(Refused), limiter.slot():
        pass
    now[0] += 0.1
    with limiter.slot():
        pass


async def test_a_cancelled_check_gives_its_place_back():
    limiter = CallLimiter(max_in_flight=1)

    async def hold():
        with limiter.slot():
            await asyncio.sleep(60)

    task = asyncio.ensure_future(hold())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with limiter.slot():
        pass


# --------------------------------------------------------------------------- the context file


def written(tmp_path, data: bytes, mode: int = 0o600):
    path = tmp_path / "context"
    path.write_bytes(data)
    path.chmod(mode)
    return path


@pytest.mark.parametrize("ending", [b"", b"\n", b"\r\n"])
def test_an_owner_only_file_is_read(tmp_path, ending):
    assert read_context(written(tmp_path, b"v1.a.b" + ending)) == ("v1.a.b", None)


def test_it_is_read_again_each_time(tmp_path):
    path = written(tmp_path, b"first")
    assert read_context(path) == ("first", None)
    path.write_bytes(b"second")
    assert read_context(path) == ("second", None)


def test_the_longest_context_fits_and_one_more_character_does_not(tmp_path):
    longest = b"a" * MAX_TOKEN_CHARS
    assert read_context(written(tmp_path, longest + b"\r\n")) == (longest.decode(), None)
    for data in (longest + b"a", longest + b"a\n", longest + b"\n\n\n\n", b"a" * 100_000):
        context, problem = read_context(written(tmp_path, data))
        assert context == "" and "characters" in problem


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620, 0o666, 0o601])
def test_a_file_others_can_use_is_not_read(tmp_path, mode):
    context, problem = read_context(written(tmp_path, b"v1.a.b", mode))
    assert context == "" and "owner-only" in problem


def test_a_symbolic_link_a_directory_a_pipe_and_a_missing_file_are_not_read(tmp_path):
    real = written(tmp_path, b"v1.a.b")
    link = tmp_path / "link"
    link.symlink_to(real)
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe, 0o600)
    for path in (link, tmp_path, pipe, tmp_path / "missing"):
        context, problem = read_context(path)
        assert context == "" and problem


def test_anothers_file_is_not_read(tmp_path, monkeypatch):
    path = written(tmp_path, b"v1.a.b")
    uid = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: uid + 1)
    context, problem = read_context(path)
    assert context == "" and "owned" in problem


def test_a_problem_never_holds_what_the_file_holds(tmp_path):
    for data, mode in ((b"MARKER" * 1000, 0o600), (b"MARKER", 0o644), (b"MARKER\xff", 0o600)):
        context, problem = read_context(written(tmp_path, data, mode))
        assert context == "" and "MARKER" not in problem


# --------------------------------------------------------------------------- the skill


def test_the_skills_entry_lists_every_file_with_its_digest_and_size():
    files = skills.load_files()
    entry = skills.entry(files)
    root = skills._ROOT
    on_disk = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    assert on_disk == sorted(f.path for f in files.values())  # complete: nothing unlisted
    assert next(r["uri"] for r in entry["resources"]) == entry["uri"] == skills.SKILL_URI
    for listed in entry["resources"]:
        data = (root / listed["uri"].removeprefix("skill://using-mute/")).read_bytes()
        assert listed["size"] == len(data)
        assert listed["digest"] == "sha256:" + hashlib.sha256(data).hexdigest()
        assert files[listed["uri"]].text.encode() == data
    assert entry["uri"].split("/")[-2] == entry["frontmatter"]["name"] == "using-mute"


def test_the_frontmatter_is_the_files_and_asks_for_no_permission():
    assert skills.entry(skills.load_files())["frontmatter"] == {
        "name": "using-mute",
        "description": "When to check a step of an agent's turn with Mute, and what to do with "
        "each answer.",
    }
    assert all(path.endswith(".md") for path in skills.SKILL_FILES)  # no scripts or hooks


@pytest.mark.parametrize(
    "line",
    [
        'description: "quoted"',
        "description: a: b",
        "description: text # comment",
        "description: [list]",
        "description: true",
        "description: 5",
        "description: >",
        "description: trailing:",
        "description:  padded",
        "  nested: value",
        "name: twice",
    ],
)
def test_frontmatter_yaml_could_read_another_way_is_refused(line):
    with pytest.raises(ValueError):
        skills.frontmatter(f"---\nname: using-mute\n{line}\n---\n")


@pytest.mark.parametrize("text", ["# no frontmatter\n", "---\nname: x\n"])
def test_a_skill_without_frontmatter_is_refused(text):
    with pytest.raises(ValueError):
        skills.frontmatter(text)


def test_a_skills_result_carries_what_the_protocol_requires():
    assert skills.cacheable_result(skills=[]) == {
        "resultType": "complete",
        "skills": [],
        "ttlMs": 300_000,
        "cacheScope": "public",
    }
