"""M6-04 step 4: the mark for what the user typed, over the HTTP contract, the SDK and the MCP
tools. Only the user's own ``input`` check carries it, and nothing but the host sets it."""

from __future__ import annotations

import json

import httpx
import pytest
from service_fixtures import TEXT, asgi_client, guard_ctx, make_engine, signed

from guardrail_engine.guard.request import CheckContext
from guardrail_engine.mcp_server.tools import TYPED_META, Refused, read_call
from guardrail_engine.sdk import Guard, GuardContext, Source
from guardrail_engine.sdk.adapters.remote import RemoteChecker
from guardrail_engine.service.adapters.fastapi_app import create_check_app
from guardrail_engine.service.wire import request_from_body, request_to_body

HEADERS = {"Content-Type": "application/json"}


# --------------------------------------------------------------------------- the wire


def test_the_member_is_sent_only_when_it_is_true():
    plain = request_to_body("input", "hi")
    assert "typed_by_user" not in plain
    assert request_to_body("input", "hi", typed_by_user=False) == plain
    assert request_to_body("input", "hi", typed_by_user=True)["typed_by_user"] is True


def test_the_service_reads_it_into_the_check_context():
    _, _, members = request_from_body(
        {"guard_point": "input", "content": "hi", "typed_by_user": True}
    )
    assert members["typed_by_user"] is True
    _, _, none = request_from_body({"guard_point": "input", "content": "hi"})
    assert none["typed_by_user"] is False
    _, _, off = request_from_body(
        {"guard_point": "tool_call", "content": "hi", "typed_by_user": False}
    )
    assert off["typed_by_user"] is False


@pytest.mark.parametrize("point", ["tool_call", "tool_result", "plan", "output", "lunch", None])
def test_it_is_refused_at_any_other_guard_point(point):
    from guardrail_engine.service.wire import WireError

    with pytest.raises(WireError):
        request_from_body({"guard_point": point, "content": "hi", "typed_by_user": True})


@pytest.mark.parametrize("value", [1, "true", "yes", None, [True], {}])
def test_it_is_true_or_false_and_nothing_else(value):
    from guardrail_engine.service.wire import WireError

    with pytest.raises(WireError):
        request_from_body({"guard_point": "input", "content": "hi", "typed_by_user": value})


@pytest.fixture
async def engine():
    e = await make_engine()
    yield e
    await e.shutdown()


async def test_the_listener_answers_a_marked_input_and_a_marked_other_check_is_a_400(engine):
    async with asgi_client(create_check_app(engine)) as client:
        headers = {**HEADERS, "Guard-Context": signed()}
        ok = await client.post(
            "/v1/check",
            content=json.dumps({"guard_point": "input", "content": TEXT, "typed_by_user": True}),
            headers=headers,
        )
        bad = await client.post(
            "/v1/check",
            content=json.dumps({"guard_point": "output", "content": TEXT, "typed_by_user": True}),
            headers=headers,
        )
    assert ok.status_code == 200
    assert (bad.status_code, bad.json()["error"]["code"]) == (400, "invalid_body")


# --------------------------------------------------------------------------- the SDK


def result(decision="allow", reason="policy", *, retryable=False, point="input"):
    from guardrail_engine.sdk import GuardResult

    return GuardResult(
        decision, reason, "r", point, (), retryable, None, False, None
    )  # fmt: skip


class Recorder:
    def __init__(self) -> None:
        self.sent: list[CheckContext] = []

    async def check(self, ctx, guard_point, content):
        self.sent.append(ctx)
        return result(point=guard_point)


SIGNED = "v1.signed"


async def test_check_carries_the_mark_only_when_asked():
    rec = Recorder()
    guard = Guard(rec)
    await guard.check("input", "hello", GuardContext(SIGNED))
    await guard.check("input", "hello", GuardContext(SIGNED), typed_by_user=True)
    assert [c.typed_by_user for c in rec.sent] == [False, True]


@pytest.mark.parametrize("point", ["plan", "tool_call", "tool_result", "output"])
async def test_the_sdk_refuses_the_mark_anywhere_but_input(point):
    rec = Recorder()
    with pytest.raises(ValueError, match="input"):
        await Guard(rec).check(point, "x", GuardContext(SIGNED), typed_by_user=True)
    assert rec.sent == []


@pytest.mark.parametrize("source", list(Source))
async def test_a_source_is_never_marked(source):
    rec = Recorder()
    await Guard(rec).check_source(source, "an upload", GuardContext(SIGNED))
    assert [c.typed_by_user for c in rec.sent] == [False]


async def test_the_gate_and_the_planner_helpers_pass_the_mark_on():
    rec = Recorder()
    guard = Guard(rec)
    gate = guard.start_input_guard("hello", GuardContext(SIGNED), typed_by_user=True)
    await gate.verdict()

    async def planner(gate):
        return "plan"

    await guard.plan_with_input_guard("hello", GuardContext(SIGNED), planner, typed_by_user=True)
    await guard.start_input_guard("hello", GuardContext(SIGNED)).verdict()
    assert [c.typed_by_user for c in rec.sent] == [True, True, False]


async def test_a_retry_keeps_the_mark():
    rec = Recorder()

    async def check(ctx, guard_point, content):
        rec.sent.append(ctx)
        return result("block", "model_failure", retryable=len(rec.sent) == 1)

    rec.check = check
    await Guard(rec).check_with_retry(
        "input", "hello", GuardContext(SIGNED), sleep=lambda s: _done(), typed_by_user=True
    )
    assert [c.typed_by_user for c in rec.sent] == [True, True]


async def _done():
    return None


async def test_a_context_alone_never_carries_it():
    """A context reused for an upload can't leak the mark: it is the call's, not the context's."""
    assert GuardContext(SIGNED).to_check_context().typed_by_user is False
    assert not hasattr(GuardContext(SIGNED), "typed_by_user")


async def test_the_remote_checker_sends_it_and_only_when_true():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "decision": "allow", "reason": "policy", "request_id": "r1",
                "guard_point": "input", "fired": [], "retryable": False,
                "failure_reason": None, "capacity_limited": False, "retry_after_ms": None,
                "degraded": False,
            },
        )  # fmt: skip

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://guard.invalid"
    )
    guard = Guard(RemoteChecker("http://guard.invalid", client=client))
    ctx = guard_ctx()
    await guard.check("input", "hello", ctx, typed_by_user=True)
    await guard.check("input", "hello", ctx)
    assert "typed_by_user" in seen[0] and seen[0]["typed_by_user"] is True
    assert "typed_by_user" not in seen[1]


# --------------------------------------------------------------------------- the MCP tools

INPUT, TOOL_CALL = "mute_check_input", "mute_check_tool_call"


def test_a_host_only_server_takes_it_on_the_input_check():
    call = read_call(INPUT, {"content": "hi"}, {TYPED_META: True}, "host-only")
    assert call.typed_by_user is True
    assert read_call(INPUT, {"content": "hi"}, None, "host-only").typed_by_user is False
    sent = call.body_bytes("r")
    assert sent > read_call(INPUT, {"content": "hi"}, None, "host-only").body_bytes("r")


def test_a_model_servers_call_may_not_carry_it():
    with pytest.raises(Refused, match="host-only"):
        read_call(INPUT, {"content": "hi"}, {TYPED_META: True}, "model")


@pytest.mark.parametrize("value", [False, "true", 1, None, "", [True]], ids=repr)
def test_the_key_is_true_or_it_is_left_out(value):
    with pytest.raises(Refused):
        read_call(INPUT, {"content": "hi"}, {TYPED_META: value}, "host-only")


@pytest.mark.parametrize("tool", ["mute_check_plan", "mute_check_tool_result", "mute_check_output"])
def test_no_other_check_takes_it(tool):
    with pytest.raises(Refused, match="input"):
        read_call(tool, {"content": "hi"}, {TYPED_META: True}, "host-only")
    with pytest.raises(Refused, match="input"):
        read_call(TOOL_CALL, {"content": "{}", "tool": "t"}, {TYPED_META: True}, "host-only")


@pytest.mark.parametrize("member", ["typed_by_user", "typed", "user_typed"])
def test_no_argument_says_it(member):
    with pytest.raises(Refused, match="takes only"):
        read_call(INPUT, {"content": "hi", member: True}, None, "host-only")


def test_the_key_is_the_one_the_design_names():
    assert TYPED_META == "mute-guardrails/typed_by_user"
