"""M8-04 step 6: the ``mute-guardrails/run`` member of ``_meta``. The parsing needs no extra."""

from __future__ import annotations

import pytest

from guardrail_engine.mcp_server.tools import (
    CONVERSATION_ID_META,
    REQUEST_ID_META,
    RUN_META,
    Refused,
    read_call,
)

INPUT = "mute_check_input"
HANDLE = "mrh_" + "a1-_" * 10 + "abc"


def test_the_key_is_the_one_the_design_names():
    assert RUN_META == "mute-guardrails/run"


def test_a_host_only_call_carries_the_handle_and_the_request_never_does():
    meta = {RUN_META: HANDLE, CONVERSATION_ID_META: "c1", REQUEST_ID_META: "r1"}
    call = read_call(INPUT, {"content": "hello"}, meta, "host-only")
    assert (call.run_handle, call.conversation_id, call.request_id) == (HANDLE, "c1", "r1")
    assert HANDLE not in repr(call)
    only_a_run = read_call(INPUT, {"content": "hello"}, {RUN_META: HANDLE}, "host-only")
    without = read_call(INPUT, {"content": "hello"}, None, "host-only")
    assert only_a_run.body_bytes("r") == without.body_bytes("r")  # no part of what is sent
    assert without.run_handle is None


def test_a_model_servers_call_may_not_carry_one():
    with pytest.raises(Refused, match="host-only"):
        read_call(INPUT, {"content": "hello"}, {RUN_META: HANDLE}, "model")


@pytest.mark.parametrize(
    "value",
    [None, 7, "", "run_1", HANDLE[:-1], HANDLE + "a", HANDLE + "\n", " " + HANDLE, [HANDLE]],
    ids=repr,
)
def test_what_is_not_a_handle_is_refused_and_not_repeated(value):
    with pytest.raises(Refused) as refused:
        read_call(INPUT, {"content": "hello"}, {RUN_META: value}, "host-only")
    assert "a1-_" not in str(refused.value)


@pytest.mark.parametrize("member", ["run", "run_handle", "run_id", "mute_run_handle"])
def test_no_argument_names_a_run(member):
    with pytest.raises(Refused, match="takes only"):
        read_call(INPUT, {"content": "hello", member: HANDLE}, None, "host-only")


async def test_a_server_with_nowhere_to_take_a_handle_refuses_the_call_and_sends_nothing():
    """The stdio server's case. Dropping the handle would let the host think its check was in a
    run."""
    pytest.importorskip("mcp", reason="needs the mcp extra: uv sync --extra mcp")
    from mcp import Client

    from guardrail_engine.mcp_server.adapters.server import build_server
    from guardrail_engine.mcp_server.limits import CallLimiter

    asked: list[str] = []

    class Guard:
        async def check(self, *args):
            asked.append("guard")
            raise AssertionError("nothing is sent")

    async def signed(ctx):
        asked.append("context")
        return ""

    limiter = CallLimiter()
    server = build_server(
        Guard(),
        caller_for=lambda ctx: "host-only",
        signed_context=signed,
        limiter_for=lambda ctx: limiter,
    )
    async with Client(server) as client:
        result = await client.call_tool(INPUT, {"content": "hello"}, meta={RUN_META: HANDLE})
    assert result.is_error and result.structured_content is None
    [text] = [block.text for block in result.content]
    assert "runs are taken over HTTP only" in text and HANDLE not in text
    assert asked == []


async def test_a_host_only_servers_mark_that_the_user_typed_reaches_the_guard():
    """The mark is passed on as the check's own, and only when the host sent it."""
    pytest.importorskip("mcp", reason="needs the mcp extra: uv sync --extra mcp")
    from mcp import Client

    from guardrail_engine.mcp_server.adapters.server import build_server
    from guardrail_engine.mcp_server.limits import CallLimiter
    from guardrail_engine.mcp_server.tools import TYPED_META
    from guardrail_engine.sdk import GuardResult

    seen: list[bool] = []

    class Guard:
        async def check(self, guard_point, content, ctx, *, typed_by_user=False):
            seen.append(typed_by_user)
            return GuardResult("allow", "policy", "r", guard_point, (), False, None, False, None)

    async def signed(ctx):
        return "v1.signed"

    limiter = CallLimiter()
    server = build_server(
        Guard(), caller_for=lambda ctx: "host-only", signed_context=signed,
        limiter_for=lambda ctx: limiter,
    )  # fmt: skip
    async with Client(server) as client:
        await client.call_tool(INPUT, {"content": "hello"}, meta={TYPED_META: True})
        await client.call_tool(INPUT, {"content": "hello"})
        refused = await client.call_tool(
            "mute_check_output", {"content": "hello"}, meta={TYPED_META: True}
        )
    assert seen == [True, False]
    assert refused.is_error
