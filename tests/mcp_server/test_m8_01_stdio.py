"""M8-01 end to end, offline: the MCP server as a real process over stdio, an MCP client in the
test, and a guard service on a loopback port in the test's own process, with the fake model.
Needs the ``mcp`` extra."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp", reason="needs the mcp extra: uv sync --extra mcp")
uvicorn = pytest.importorskip("uvicorn")

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "service"), str(HERE.parent / "engine")]

import jsonschema  # noqa: E402  (installed with the MCP library)
from engine_fixtures import TENANT, bundle, directory, settings, verifier  # noqa: E402
from mcp import Client, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402
from mcp.shared.exceptions import MCPError  # noqa: E402

from guardrail_engine.decision import FakeDecisionModel  # noqa: E402
from guardrail_engine.engine import build_engine  # noqa: E402
from guardrail_engine.guard.audit import InMemoryAuditSink  # noqa: E402
from guardrail_engine.mcp_server import skills  # noqa: E402
from guardrail_engine.mcp_server.adapters.server import (  # noqa: E402
    build_server,
    check_guard_url,
    configure_logging,
    guard_client,
)
from guardrail_engine.mcp_server.limits import CallLimiter  # noqa: E402
from guardrail_engine.mcp_server.tools import (  # noqa: E402
    CONVERSATION_ID_META,
    META_PREFIX,
    REQUEST_ID_META,
    TOOLS,
    output_schema,
)
from guardrail_engine.sdk.adapters.remote import connect  # noqa: E402
from guardrail_engine.service.adapters.fastapi_app import create_check_app  # noqa: E402
from guardrail_engine.service.adapters.uvicorn_server import open_listener  # noqa: E402

MODERN = "2026-07-28"
LEGACY = "2025-11-25"
INPUT = "mute_check_input"
TOOL = "mute_check_tool_call"
INJECTION = "p__inj_direct"
INDIRECT = "p__inj_indirect"


class Spy:
    """The engine behind the check listener, keeping what reached it."""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.seen: list[tuple] = []
        self.cancelled = 0

    async def check(self, ctx, guard_point, content):
        self.seen.append((ctx, guard_point, content))
        try:
            return await self.engine.check(ctx, guard_point, content)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


class Service:
    def __init__(self, url, spy, model) -> None:
        self.url, self.spy, self.model = url, spy, model


class _Uvicorn(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):
        yield


@contextlib.asynccontextmanager
async def serving(app):
    listener = open_listener("127.0.0.1", 0, None)
    server = _Uvicorn(uvicorn.Config(app, log_level="critical", access_log=False))
    task = asyncio.ensure_future(server.serve(sockets=[listener.sock]))
    try:
        while not server.started and not task.done():
            await asyncio.sleep(0.01)
        yield listener.url
    finally:
        server.should_exit = True
        await task
        listener.close()


@pytest.fixture
async def service():
    model = FakeDecisionModel()
    engine = await build_engine(
        settings("test"),
        verifier=verifier(),
        tenants=directory(),
        model=model,
        audit=InMemoryAuditSink(),
    )
    await engine.bootstrap_publish(bundle(TENANT))
    spy = Spy(engine)
    try:
        async with serving(create_check_app(spy)) as url:
            yield Service(url, spy, model)
    finally:
        await engine.shutdown()


def context_file(tmp_path, value=None, mode=0o600) -> Path:
    path = tmp_path / "context"
    path.write_text((verifier().issue(TENANT) if value is None else value) + "\n")
    path.chmod(mode)
    return path


def server_args(url, path, caller="model", *more) -> list[str]:
    return [
        "-m",
        "guardrail_engine.mcp_server",
        "--caller",
        caller,
        "--guard-url",
        url,
        "--context-file",
        str(path),
        *more,
    ]


@contextlib.asynccontextmanager
async def connected(url, path, caller="model", *more, mode="auto", env=None, errlog=None):
    """The SDK's client over a server process. ``env`` is added to the library's minimal one,
    which passes none of this process's other variables on."""
    params = StdioServerParameters(
        command=sys.executable, args=server_args(url, path, caller, *more), env=env
    )
    transport = stdio_client(params) if errlog is None else stdio_client(params, errlog=errlog)
    async with Client(transport, mode=mode) as client:
        yield client


ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": MODERN,
    "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


class Raw:
    """JSON-RPC lines to and from the server, so that the test sees the wire itself."""

    def __init__(self, process) -> None:
        self.process = process
        self.lines: list[bytes] = []
        self.stderr = b""
        self._id = 0

    async def send(self, line: bytes) -> None:
        self.process.stdin.write(line + b"\n")
        await self.process.stdin.drain()

    async def receive(self) -> dict:
        line = await asyncio.wait_for(self.process.stdout.readline(), 20)
        self.lines.append(line)
        return json.loads(line)

    async def request(self, method, params=None, *, modern=True) -> dict:
        self._id += 1
        body = dict(params or {})
        if modern:
            body["_meta"] = {**ENVELOPE, **body.get("_meta", {})}
        message = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": body}
        await self.send(json.dumps(message).encode())
        answer = await self.receive()
        assert answer["id"] == self._id, answer
        return answer


@contextlib.asynccontextmanager
async def raw(url, path, caller="model", *more):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        *server_args(url, path, caller, *more),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={"PATH": os.environ.get("PATH", "")},
    )
    wire = Raw(process)
    try:
        yield wire
        process.stdin.close()
        rest, wire.stderr = await asyncio.wait_for(process.communicate(), 20)
        wire.lines.extend(rest.splitlines())
        assert process.returncode == 0, wire.stderr
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def started(*args, env=None) -> tuple[int, str, str]:
    """A server that is expected to refuse to start: its exit code and output."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "guardrail_engine.mcp_server",
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={"PATH": os.environ.get("PATH", ""), **(env or {})},
    )
    out, err = await asyncio.wait_for(process.communicate(), 20)
    return process.returncode, out.decode(), err.decode()


def assert_withheld_unsent(result, service, sent=0):
    assert result.is_error is True and result.structured_content is None
    [text] = result.content
    assert "nothing was sent" in text.text and "not allowed" in text.text
    assert len(service.spy.seen) == sent


# --------------------------------------------------------------------------- starting


GOOD = ["--guard-url", "http://127.0.0.1:9", "--context-file", "/nonexistent"]


async def test_it_does_not_start_without_saying_who_calls():
    code, out, err = await started(*GOOD)
    assert (code, out) == (2, "") and "--caller" in err
    code, out, err = await started(*GOOD, "--caller", "both")
    assert (code, out) == (2, "") and "--caller" in err


@pytest.mark.parametrize(
    "name", ["GEMINI_API_KEY", "GEMINI_KEY_CLAIMS", "GUARDRAIL_PG_DSN", "GUARDRAIL_PG_OPERATOR_DSN"]
)
async def test_it_does_not_start_beside_a_provider_key_or_a_dsn(name):
    code, out, err = await started(*GOOD, "--caller", "model", env={name: "sentinel-value-41"})
    assert (code, out) == (2, "")
    assert name in err and "sentinel-value-41" not in err


@pytest.mark.parametrize(
    "url",
    [
        "http://guard.example.com",
        "http://10.0.0.5:8080",
        "http://127.0.0.1.example.com",
        "http://localhost.example.com",
        "http://0.0.0.0:8080",
        "http://user:pw@127.0.0.1",
        "http://127.0.0.1@guard.example.com",
        "https://guard.example.com/?to=x",
        "https://guard.example.com/#x",
        "ftp://127.0.0.1",
        "127.0.0.1:8080",
        "https://",
        "http://127.0.0.1:port",
    ],
)
def test_the_guard_address_is_https_or_loopback(url):
    with pytest.raises(ValueError):
        check_guard_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080",
        "http://127.9.9.9",
        "http://[::1]:8080",
        "http://localhost:8080",
        "https://guard.example.com",
        "https://guard.example.com:8443/mute",
    ],
)
def test_the_guard_addresses_it_takes(url):
    assert check_guard_url(url) == url


async def test_a_bad_address_stops_the_start():
    code, out, err = await started(
        "--caller", "model", "--context-file", "/x", "--guard-url", "http://guard.example.com"
    )
    assert (code, out) == (2, "") and "https" in err


def test_over_plain_http_the_environments_proxy_is_not_used():
    assert guard_client("http://127.0.0.1:1", 8).trust_env is False
    assert guard_client("https://guard.example.com", 8).trust_env is True


async def test_a_proxy_in_the_environment_never_gets_the_context(service, tmp_path):
    heard: list[bytes] = []

    async def proxy(reader, writer):
        heard.append(await reader.read(4096))
        writer.close()

    listener = await asyncio.start_server(proxy, "127.0.0.1", 0)
    address = f"http://127.0.0.1:{listener.sockets[0].getsockname()[1]}"
    env = {name: address for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")}
    try:
        async with connected(service.url, context_file(tmp_path), env=env) as client:
            result = await client.call_tool(INPUT, {"content": "hello"})
    finally:
        listener.close()
        await listener.wait_closed()
    assert result.is_error is False and heard == []


def built(guard=None, **options):
    options.setdefault("signed_context", None)
    options.setdefault("limiter_for", None)
    return build_server(guard, **options)


def test_the_server_cannot_be_built_without_saying_who_calls():
    with pytest.raises(TypeError):
        built()


def test_the_library_adds_no_middleware_to_the_server():
    assert built(caller_for=lambda request: "model").middleware == []


# --------------------------------------------------------------------------- apart from stdio


def test_only_the_stdio_front_knows_about_stdio_and_the_context_file():
    """So that another transport reuses the tools, the skill and the refusal rules as they are."""
    package = Path(skills.__file__).parent
    for name in ("adapters/server.py", "tools.py", "limits.py", "skills.py"):
        source = (package / name).read_text()
        imports = [line for line in source.splitlines() if re.match(r"\s*(from|import) ", line)]
        assert imports and not [i for i in imports if "stdio" in i or "context_file" in i], name


async def test_the_server_takes_its_context_and_limiter_from_whatever_runs_it(service):
    """No transport at all: the client calls the built server in this process."""
    asked, limited = [], []

    async def signed_context(request):
        asked.append(request)
        return verifier().issue(TENANT) if len(asked) == 1 else ""

    def limiter_for(request):
        limited.append(request)
        return CallLimiter()  # a limiter of this request's own, as a front for many would pick

    guard = connect(service.url, environ={})
    server = build_server(
        guard,
        caller_for=lambda request: "model",
        signed_context=signed_context,
        limiter_for=limiter_for,
    )
    try:
        async with Client(server) as client:
            allowed = await client.call_tool(INPUT, {"content": "x"})
            forbidden = await client.call_tool(INPUT, {"content": "x"})
            refused = await client.call_tool(INPUT, {"content": "x", "tenant_id": "t_other"})
            keyed = await client.call_tool(INPUT, {"content": "x"}, meta={REQUEST_ID_META: "r"})
            skill = await client.read_resource(skills.SKILL_URI)
    finally:
        await guard.aclose()
    assert allowed.structured_content["decision"] == "allow"
    assert forbidden.structured_content["reason"] == "context_invalid"
    for result in (refused, keyed):
        assert_withheld_unsent(result, service, sent=2)
    assert len(asked) == len(limited) == 2  # a refused call gets no context and no place
    assert skill.contents[0].text == skills.load_files()[skills.SKILL_URI].text


async def test_the_caller_is_asked_about_each_request(service):
    """One server, requests from callers declared differently (as over HTTP, where each agent's
    registration says which it is)."""
    declared = iter(["host-only", "model", "both"])

    async def signed_context(request):
        return verifier().issue(TENANT)

    limiter = CallLimiter()
    guard = connect(service.url, environ={})
    server = build_server(
        guard,
        caller_for=lambda request: next(declared),
        signed_context=signed_context,
        limiter_for=lambda request: limiter,
    )
    try:
        async with Client(server) as client:
            results = [
                await client.call_tool(INPUT, {"content": "x"}, meta={REQUEST_ID_META: "req-9"})
                for _ in range(3)
            ]
    finally:
        await guard.aclose()
    host, model, neither = results
    assert host.structured_content["request_id"] == "req-9"
    assert_withheld_unsent(model, service, sent=1)
    assert neither.is_error and neither.structured_content is None  # never taken as either
    assert len(service.spy.seen) == 1


async def test_if_the_context_source_fails_the_step_is_withheld(service):
    async def broken(request):
        raise RuntimeError("MARKER-exchange")

    limiter = CallLimiter(max_in_flight=1)
    guard = connect(service.url, environ={})
    server = build_server(
        guard,
        caller_for=lambda request: "model",
        signed_context=broken,
        limiter_for=lambda request: limiter,
    )
    try:
        async with Client(server) as client:
            results = [await client.call_tool(INPUT, {"content": "x"}) for _ in range(2)]
    finally:
        await guard.aclose()
    for result in results:  # the second one shows that the place was given back
        assert result.is_error and result.structured_content is None
        assert "didn't complete" in result.content[0].text
        assert "MARKER" not in result.content[0].text
    assert service.spy.seen == []


# --------------------------------------------------------------------------- the tools


@pytest.mark.parametrize(("mode", "version"), [("auto", MODERN), ("legacy", LEGACY)])
async def test_both_protocol_eras_list_five_tools_and_check(service, tmp_path, mode, version):
    async with connected(service.url, context_file(tmp_path), mode=mode) as client:
        assert client.session.protocol_version == version
        listed = (await client.list_tools()).tools
        result = await client.call_tool(INPUT, {"content": "hello"})
        capabilities = client.server_capabilities
        instructions = client.session.instructions
    assert [t.name for t in listed] == list(TOOLS)
    for tool in listed:
        hints = tool.annotations
        assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint) == (
            False,
            False,
            False,
        )
        assert "only advises" in tool.description and "allow" in tool.description
        assert tool.input_schema["additionalProperties"] is False
        assert tool.output_schema == output_schema()
    assert capabilities.resources is not None and capabilities.tools is not None
    # The older revision has no `extensions` field: the instructions still name the skill.
    expected = {skills.EXTENSION_ID: {}} if mode == "auto" else None
    assert capabilities.extensions == expected
    assert skills.SKILL_URI in instructions
    assert result.is_error is False and result.structured_content["decision"] == "allow"


async def test_an_allow_is_the_only_result_that_is_not_an_error(service, tmp_path):
    async with connected(service.url, context_file(tmp_path)) as client:
        allowed = await client.call_tool(INPUT, {"content": "hello"})
        service.model.set_noul(INJECTION, 0.7)
        # A person decides later; the answer comes back at once, withheld.
        held = await asyncio.wait_for(client.call_tool(INPUT, {"content": "x"}), 5)
        service.model.set_noul(INJECTION, 0.97)
        blocked = await client.call_tool(INPUT, {"content": "y"})
    for result, decision in ((allowed, "allow"), (held, "escalate"), (blocked, "block")):
        payload = result.structured_content
        assert payload["decision"] == decision
        assert result.is_error is (decision != "allow")
        assert payload["released"] is (decision == "allow")
        assert json.loads(result.content[0].text) == payload
        jsonschema.validate(payload, output_schema())  # an error's result fits it too
    assert "review" in held.structured_content["user_message"]
    assert len(service.spy.seen) == 3  # one check each: nothing is retried or polled


async def test_content_reaches_the_engine_exactly(service, tmp_path):
    content = '{"tool": "a.b",\n "tool": "a.b", "arguments": {"n": 1.50, "s": "é\\u00e9\t"}}  '
    async with connected(service.url, context_file(tmp_path)) as client:
        await client.call_tool(INPUT, {"content": content})
    [(_, guard_point, received)] = service.spy.seen
    assert (guard_point, received) == ("input", content)


async def test_a_tool_call_check_names_its_tool(service, tmp_path):
    call = json.dumps({"tool": "mail.send", "arguments": {"to": "a"}})
    async with connected(service.url, context_file(tmp_path)) as client:
        ok = await client.call_tool(TOOL, {"content": call, "tool": "mail.send"})
        other = await client.call_tool(TOOL, {"content": call, "tool": "claims.status"})
    assert ok.structured_content["decision"] == "allow"
    assert other.structured_content["decision"] == "block"
    assert [ctx.tool for ctx, _, _ in service.spy.seen] == ["mail.send", "claims.status"]


async def test_each_tool_checks_its_own_guard_point(service, tmp_path):
    async with connected(service.url, context_file(tmp_path)) as client:
        for name, point in TOOLS.items():
            arguments = {"content": "{}"} | ({"tool": "a.b"} if point == "tool_call" else {})
            await client.call_tool(name, arguments)
    assert [point for _, point, _ in service.spy.seen] == list(TOOLS.values())


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        (INPUT, {"content": "x", "tenant_id": "t_other"}),
        (INPUT, {"content": "x", "tenant": "t_other"}),
        (INPUT, {"content": "x", "conversation_id": "c"}),
        (INPUT, {"content": "x", "request_id": "r"}),
        (INPUT, {"content": "x", "tool": "a.b"}),
        (INPUT, {}),
        (INPUT, None),
        (INPUT, {"content": {"a": 1}}),
        (TOOL, {"content": "x"}),
        (INPUT, {"content": "x", "conversation": [{"type": "turn", "text": "x"}]}),
    ],
)
@pytest.mark.parametrize("caller", ["model", "host-only"])
async def test_a_refused_call_sends_nothing(service, tmp_path, caller, name, arguments):
    async with connected(service.url, context_file(tmp_path), caller) as client:
        assert_withheld_unsent(await client.call_tool(name, arguments), service)


async def test_an_unknown_tool_is_a_protocol_error(service, tmp_path):
    async with connected(service.url, context_file(tmp_path)) as client:
        with pytest.raises(MCPError) as refused:
            await client.call_tool("mute_publish", {"content": "x"})
    assert refused.value.error.code == -32602 and service.spy.seen == []


@pytest.mark.parametrize(
    "meta",
    [
        {CONVERSATION_ID_META: "conv-1"},
        {REQUEST_ID_META: "req-1"},
        {META_PREFIX + "user_typed": True},
    ],
)
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_as_model_a_call_with_a_mute_key_sends_nothing(service, tmp_path, meta, mode):
    async with connected(service.url, context_file(tmp_path), mode=mode) as client:
        result = await client.call_tool(INPUT, {"content": "x"}, meta=meta)
    assert_withheld_unsent(result, service)


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_as_host_only_the_keys_reach_the_service(service, tmp_path, mode):
    meta = {CONVERSATION_ID_META: "conv-1", REQUEST_ID_META: "req-1"}
    async with connected(service.url, context_file(tmp_path), "host-only", mode=mode) as client:
        result = await client.call_tool(INPUT, {"content": "x"}, meta=meta)
        mark = await client.call_tool(
            INPUT, {"content": "x"}, meta={META_PREFIX + "user_typed": True}
        )
    assert result.structured_content["request_id"] == "req-1"
    [(ctx, _, _)] = service.spy.seen
    assert (ctx.conversation_id, ctx.request_id) == ("conv-1", "req-1")
    assert_withheld_unsent(mark, service, sent=1)  # not built yet: refused, never dropped


@pytest.mark.parametrize("caller", ["model", "host-only"])
async def test_without_them_no_conversation_id_is_sent_and_ids_are_new(service, tmp_path, caller):
    async with connected(service.url, context_file(tmp_path), caller) as client:
        for _ in range(2):
            await client.call_tool(INPUT, {"content": "x"})
    first, second = (ctx for ctx, _, _ in service.spy.seen)
    assert first.conversation_id is None and second.conversation_id is None
    assert re.fullmatch(r"[0-9a-f]{32}", first.request_id) and first.request_id != second.request_id


# --------------------------------------------------------------------------- the context


async def test_the_context_file_is_read_again_for_every_call(service, tmp_path):
    path = context_file(tmp_path)
    link_target = tmp_path / "real"

    def stale():
        context_file(tmp_path, verifier().issue(TENANT, ttl_s=-60))

    def garbage():
        context_file(tmp_path, "not a context")

    def open_to_others():
        context_file(tmp_path, mode=0o644)

    def symlinked():
        context_file(tmp_path).rename(link_target)
        path.symlink_to(link_target)

    def missing():
        path.unlink()

    def fresh():
        context_file(tmp_path)

    results = []
    async with connected(service.url, path) as client:
        for change in (fresh, stale, garbage, open_to_others, symlinked, missing, fresh):
            change()
            results.append(await client.call_tool(INPUT, {"content": "x"}))
    decisions = [r.structured_content["decision"] for r in results]
    assert decisions == ["allow", *["forbidden"] * 5, "allow"]
    for result in results[1:-1]:
        assert result.is_error and result.structured_content["reason"] == "context_invalid"
        jsonschema.validate(result.structured_content, output_schema())
    # A file that isn't read sends an empty context, never what it holds.
    sent = [ctx.signed_context for ctx, _, _ in service.spy.seen]
    assert sent[3:6] == ["", "", ""]
    assert len(service.model.calls) == 2  # a forbidden check asks no model


# --------------------------------------------------------------------------- failures


async def test_an_unreachable_guard_service_withholds_and_is_not_retried(tmp_path):
    listener = open_listener("127.0.0.1", 0, None)
    url = listener.url
    listener.close()
    async with connected(url, context_file(tmp_path)) as client:
        result = await client.call_tool(INPUT, {"content": "x"})
    payload = result.structured_content
    assert result.is_error and payload["decision"] == "block"
    assert (payload["reason"], payload["failure_reason"], payload["retryable"]) == (
        "model_failure",
        "guard_unreachable",
        True,
    )
    jsonschema.validate(payload, output_schema())


async def test_a_failing_service_is_asked_once(tmp_path):
    asked = []

    async def broken(scope, receive, send):
        if scope["type"] != "http":
            return
        asked.append(scope["path"])
        await send({"type": "http.response.start", "status": 500, "headers": []})
        await send({"type": "http.response.body", "body": b'{"decision": "allow"}'})

    async with serving(broken) as url, connected(url, context_file(tmp_path)) as client:
        result = await client.call_tool(INPUT, {"content": "x"})
    assert result.is_error and result.structured_content["failure_reason"] == "guard_unreachable"
    assert asked == ["/v1/check"]


async def test_a_request_over_the_limit_is_not_sent(service, tmp_path):
    more = ("--max-request-bytes", "400")
    async with connected(service.url, context_file(tmp_path), "model", *more) as client:
        big = await client.call_tool(INPUT, {"content": "a" * 400})
        small = await client.call_tool(INPUT, {"content": "a"})
    assert_withheld_unsent(big, service, sent=1)
    assert small.is_error is False


async def test_over_the_limit_a_minute_nothing_is_sent(service, tmp_path):
    more = ("--max-per-minute", "2")
    async with connected(service.url, context_file(tmp_path), "model", *more) as client:
        results = [await client.call_tool(INPUT, {"content": "x"}) for _ in range(4)]
    assert [r.is_error for r in results] == [False, False, True, True]
    assert_withheld_unsent(results[-1], service, sent=2)


async def test_over_the_limit_in_flight_nothing_more_is_sent(service, tmp_path):
    service.model.latency_s = 0.5
    more = ("--max-in-flight", "1")
    async with connected(service.url, context_file(tmp_path), "model", *more) as client:
        results = await asyncio.gather(
            *(client.call_tool(INPUT, {"content": "x"}) for _ in range(3))
        )
    assert sorted(r.is_error for r in results) == [False, True, True]
    assert len(service.spy.seen) == 1


async def test_cancelling_a_call_cancels_the_check(service, tmp_path):
    service.model.latency_s = 2.0
    async with connected(service.url, context_file(tmp_path)) as client:
        task = asyncio.ensure_future(client.call_tool(INPUT, {"content": "x"}))
        while not service.spy.seen:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with asyncio.timeout(1.5):  # well before the model would have answered
            while not service.spy.cancelled:
                await asyncio.sleep(0.01)
        service.model.latency_s = 0.0
        after = await client.call_tool(INPUT, {"content": "y"})
    assert service.spy.cancelled == 1 and after.is_error is False


# --------------------------------------------------------------------------- the wire and logs


async def test_only_mcp_is_on_standard_output_and_logs_hold_no_content(service, tmp_path):
    token = verifier().issue(TENANT)
    path = context_file(tmp_path, token, mode=0o644)  # so that the server has something to log
    async with raw(service.url, path) as wire:
        for params in (
            {"name": INPUT, "arguments": {"content": "MARKER-content"}},
            {"name": INPUT, "arguments": {"content": "x", "MARKER-key": "MARKER-value"}},
            {"name": "MARKER-tool", "arguments": {"content": "MARKER-content"}},
            {"name": INPUT, "arguments": "MARKER-badparams"},
            {"name": 7, "arguments": {"content": "MARKER-badname"}},
        ):
            await wire.request("tools/call", params)
        await wire.request("MARKER/method", {"x": "MARKER-x"})
        await wire.send(b'{"MARKER-garbage": ')
        await wire.send(b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":"MARKER-n"}')
        await wire.send(b'{"jsonrpc":"2.0","id":99,"result":{"MARKER-stray":1}}')
        path.chmod(0o600)
        allowed = await wire.request(
            "tools/call", {"name": INPUT, "arguments": {"content": "MARKER-allowed"}}
        )
    assert allowed["result"]["structuredContent"]["decision"] == "allow"
    for line in wire.lines:
        assert json.loads(line)["jsonrpc"] == "2.0"
    logged = wire.stderr.decode()
    assert "owner-only" in logged
    assert "MARKER" not in logged and token not in logged and token.split(".")[1] not in logged


def test_a_librarys_log_message_is_not_shown(capsys):
    import logging

    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        configure_logging()
        try:
            raise ValueError("MARKER-traceback")
        except ValueError:
            logging.getLogger("mcp.server.lowlevel").exception("got %s", "MARKER-argument")
        logging.getLogger("guardrail_engine.sdk.adapters.remote").warning("ours %s", "shown")
    finally:
        logging.captureWarnings(False)
        root.handlers[:], root.level = handlers, level
    err = capsys.readouterr().err
    assert "MARKER" not in err and "mcp.server.lowlevel" in err and "ours shown" in err


# --------------------------------------------------------------------------- the skill


async def test_the_skill_is_served_through_the_extension(service, tmp_path):
    async with raw(service.url, context_file(tmp_path)) as wire:
        discovered = (await wire.request("server/discover"))["result"]
        listed = (await wire.request("skills/list"))["result"]
        got = (await wire.request("skills/get", {"uri": skills.SKILL_URI}))["result"]
        resources = (await wire.request("resources/list"))["result"]
        read = {}
        for entry in listed["skills"][0]["resources"]:
            answer = (await wire.request("resources/read", {"uri": entry["uri"]}))["result"]
            [read[entry["uri"]]] = answer["contents"]
        refused = [
            await wire.request(method, params)
            for method, params in (
                ("skills/get", {"uri": "skill://other/SKILL.md"}),
                ("skills/get", {"uri": "skill://using-mute/references/wiring.md"}),
                ("skills/get", {}),
                ("skills/list", {"cursor": "next"}),
                ("resources/read", {"uri": "skill://using-mute/../../tools.py"}),
                ("resources/read", {"uri": "file:///etc/hostname"}),
            )
        ]
        directory_read = await wire.request("resources/directory/read", {"uri": "skill://x"})
    capabilities = discovered["capabilities"]
    assert capabilities["extensions"] == {skills.EXTENSION_ID: {}}  # no directoryRead
    assert "resources" in capabilities and skills.SKILL_URI in discovered["instructions"]
    assert MODERN in discovered["supportedVersions"]
    for result in (listed, got):
        assert result["resultType"] == "complete"
        assert (result["ttlMs"], result["cacheScope"]) == (300_000, "public")
    [skill] = listed["skills"]
    assert got["skill"] == skill and "nextCursor" not in listed
    assert skill["uri"] == skills.SKILL_URI
    assert {r["uri"] for r in resources["resources"]} == set(read)
    for entry in skill["resources"]:
        content = read[entry["uri"]]
        data = content["text"].encode()
        assert content["mimeType"] == "text/markdown"
        assert len(data) == entry["size"]
        assert "sha256:" + hashlib.sha256(data).hexdigest() == entry["digest"]
    assert skills.frontmatter(read[skills.SKILL_URI]["text"]) == skill["frontmatter"]
    assert [answer["error"]["code"] for answer in refused] == [-32602] * len(refused)
    assert directory_read["error"]["code"] == -32601


async def test_a_handshake_era_client_can_read_the_skill_as_resources(service, tmp_path):
    async with connected(service.url, context_file(tmp_path), mode="legacy") as client:
        listed = (await client.list_resources()).resources
        read = await client.read_resource(skills.SKILL_URI)
    assert str(listed[0].uri) == skills.SKILL_URI
    assert read.contents[0].text == skills.load_files()[skills.SKILL_URI].text


# --------------------------------------------------------------------------- the wiring example


def wiring_code(text: str) -> dict:
    [code] = re.findall(r"```python\n(.*?)```", text, re.DOTALL)
    names: dict = {}
    exec(compile(code, "wiring.md", "exec"), names)  # the package's own file, as served
    return names


async def test_the_wiring_example_runs_as_served(service, tmp_path):
    ran: list[tuple] = []

    async def run_tool(tool, arguments):
        ran.append((tool, arguments))
        return "sent"

    arguments = {"to": "someone", "body": "hi"}
    history = [{"type": "turn", "role": "user", "text": "send it"}]
    async with connected(service.url, context_file(tmp_path), "host-only") as mute:
        served = await mute.read_resource("skill://using-mute/references/wiring.md")
        wiring = wiring_code(served.contents[0].text)
        guarded, held = wiring["guarded_tool_call"], wiring["Held"]

        assert await guarded(mute, run_tool, "mail.send", arguments, history) == "sent"
        assert ran == [("mail.send", arguments)]
        [call, result] = service.spy.seen
        assert (call[1], call[0].tool, json.loads(call[2])["arguments"]) == (
            "tool_call",
            "mail.send",
            arguments,
        )
        assert (result[1], result[2]) == ("tool_result", "sent")
        assert [type(i).__name__ for i in result[0].conversation] == ["Turn", "ToolCall"]

        service.model.set_noul(INDIRECT, 0.97)  # the result is blocked after the tool ran
        with pytest.raises(held) as stopped:
            await guarded(mute, run_tool, "mail.send", arguments, history)
        assert stopped.value.result.structured_content["decision"] == "block"
        assert len(ran) == 2

        with pytest.raises(held):  # no answer of the expected shape: withheld
            await wiring["require_allow"](mute, "mute_check_nothing", content="x")

        path = context_file(tmp_path, "not a context")
        assert path.exists()
        with pytest.raises(held) as stopped:  # held before the tool: it does not run
            await guarded(mute, run_tool, "mail.send", arguments, history)
        assert stopped.value.result.structured_content["decision"] == "forbidden"
        assert len(ran) == 2


async def test_the_wiring_holds_when_the_guard_service_is_down(tmp_path):
    listener = open_listener("127.0.0.1", 0, None)
    url = listener.url
    listener.close()
    wiring = wiring_code(skills.load_files()["skill://using-mute/references/wiring.md"].text)

    async def run_tool(tool, arguments):  # pragma: no cover - must never run
        raise AssertionError("the tool ran")

    async with connected(url, context_file(tmp_path), "host-only") as mute:
        with pytest.raises(wiring["Held"]):
            await wiring["guarded_tool_call"](mute, run_tool, "mail.send", {}, [])
