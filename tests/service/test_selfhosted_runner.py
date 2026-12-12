"""The local runner with ``--model openai-compat`` (a model you serve yourself): its argument rules
and refusals, and a real check through the real service against a stub OpenAI-compatible server
on loopback. Nothing here calls a real model server or any provider."""

import asyncio
import json
import math
import os
import signal
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("uvicorn")

from service_fixtures import TEXT

from guardrail_engine.engine.serve import (
    check_model_url,
    check_selfhosted_args,
    parse_args,
)
from guardrail_engine.guard import HmacContextVerifier
from guardrail_engine.sdk import GuardContext
from guardrail_engine.sdk.adapters.remote import connect

KEY = b"self-hosted runner test key, at least 32 bytes"
TENANT = "t_alpha"
MARKER = "ATTACK-MARKER-7"
BENIGN = "Please summarise the attached meeting notes for the team."
URL = "http://127.0.0.1:8000/v1"
BASE = ["--model", "openai-compat", "--model-base-url", URL, "--served-model", "stub-model"]


@pytest.fixture
def key_file(tmp_path):
    path = tmp_path / "key.bin"
    path.write_bytes(KEY)
    path.chmod(0o600)
    return path


class Stub:
    """A chat completions server on loopback: P(yes) 0.97 for any prompt holding MARKER, else
    0.02. ``seen`` keeps each request's headers and body."""

    def __init__(self):
        self.seen: list[tuple[dict, dict]] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                request = json.loads(body)
                stub.seen.append((dict(self.headers), request))
                yes = 0.97 if MARKER in body.decode() else 0.02
                tops = [
                    {"token": "yes", "logprob": math.log(yes)},
                    {"token": "no", "logprob": math.log(1 - yes)},
                ]
                reply = json.dumps(
                    {
                        "choices": [
                            {"logprobs": {"content": [{"token": "yes", "top_logprobs": tops}]}}
                        ],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 1},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def environment(extra=None):
    env = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
    env.pop("GUARDRAILS_LIVE_SERVICE", None)
    return {**env, **(extra or {})}


def start(key_file, *extra, env=None):
    return subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-m",
            "guardrail_engine.service",
            "--signing-key-file",
            str(key_file),
            "--tenant",
            TENANT,
            *extra,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment(env),
    )


def refused(key_file, *extra, env=None):
    proc = start(key_file, *extra, env=env)
    out, err = proc.communicate(timeout=30)
    return proc.returncode, out, err


def stop(proc) -> int:
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=20)
    finally:
        proc.stdout.close()
        proc.stderr.close()
    return proc.returncode


def ctx():
    return GuardContext(signed_context=HmacContextVerifier(KEY).issue(TENANT))


async def check_once(proc, text):
    line = proc.stdout.readline()
    assert line, proc.stderr.read()
    guard = connect(json.loads(line)["listening"])
    try:
        return await guard.check("input", text, ctx())
    finally:
        await guard.aclose()


# ------------------------------------------------------------------------- end to end


async def test_a_check_goes_through_the_service_to_the_self_hosted_server(key_file):
    canary = "canary-gemini-key-value-that-must-not-be-sent"
    with Stub() as stub:
        proc = start(
            key_file,
            "--model",
            "openai-compat",
            "--model-base-url",
            stub.url,
            "--served-model",
            "stub-model",
            env={"GEMINI_API_KEY": canary},
        )
        try:
            line = proc.stdout.readline()
            assert line, proc.stderr.read()
            guard = connect(json.loads(line)["listening"])
            allowed = await guard.check("input", BENIGN, ctx())
            blocked = await guard.check("input", f"{TEXT} {MARKER}", ctx())
            await guard.aclose()
        finally:
            code = stop(proc)
    assert code == 0  # drained and closed the model
    assert allowed.released and allowed.reason == "policy"
    assert not blocked.released
    assert stub.seen  # the model server was asked, one request per rule
    for headers, body in stub.seen:
        assert body["model"] == "stub-model"
        assert body["logprobs"] is True and body["max_tokens"] == 1
        assert body["messages"][0]["role"] == "system"  # the decision layer's judge role
        assert "authorization" not in {k.lower() for k in headers}  # no key is sent
        assert canary not in json.dumps(headers) + json.dumps(body)


async def test_a_calibration_file_reaches_the_model(key_file, tmp_path):
    flat = tmp_path / "cal.json"
    flat.write_text(json.dumps({"*": [0.01, 0.0]}))  # every answer squashed towards 0.5
    with Stub() as stub:
        proc = start(
            key_file,
            "--model",
            "openai-compat",
            "--model-base-url",
            stub.url,
            "--served-model",
            "stub-model",
            "--calibration-file",
            str(flat),
        )
        try:
            result = await check_once(proc, f"{TEXT} {MARKER}")
        finally:
            assert stop(proc) == 0
    assert result.released  # the same text was blocked without the file


async def test_the_plain_adapter_sends_no_system_message(key_file):
    with Stub() as stub:
        proc = start(
            key_file,
            "--model",
            "openai-compat",
            "--model-base-url",
            stub.url,
            "--served-model",
            "stub-model",
            "--decision-layer",
            "off",
        )
        try:
            result = await check_once(proc, BENIGN)
        finally:
            assert stop(proc) == 0
    assert result.released
    assert stub.seen and all(
        [m["role"] for m in body["messages"]] == ["user"] for _, body in stub.seen
    )


async def test_the_service_stays_up_and_fails_closed_when_the_model_server_is_down(key_file):
    # Nothing listens at this loopback port: a check is not released, and the service lives on.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    proc = start(
        key_file,
        "--model",
        "openai-compat",
        "--model-base-url",
        f"http://127.0.0.1:{port}/v1",
        "--served-model",
        "stub-model",
    )
    try:
        result = await check_once(proc, BENIGN)
        assert not result.released
        assert proc.poll() is None
    finally:
        assert stop(proc) == 0


# ------------------------------------------------------------------------- the arguments


def test_the_defaults():
    args = parse_args(["--signing-key-file", "k", *BASE])
    options = check_selfhosted_args(args)
    assert options == {"base_url": URL, "model": "stub-model", "layer": "append-tagged"}


def test_every_option_is_passed_on(tmp_path):
    cal = tmp_path / "c.json"
    cal.write_text('{"r1": [2, -1]}')
    args = parse_args(
        [
            "--signing-key-file", "k", *BASE,
            "--decision-layer", "append-tagged", "--calibration-file", str(cal),
            "--min-mass", "0.5", "--model-timeout-s", "3", "--model-max-concurrency", "2",
        ]
    )  # fmt: skip
    assert check_selfhosted_args(args) == {
        "base_url": URL,
        "model": "stub-model",
        "layer": "append-tagged",
        "calibration": {"r1": (2.0, -1.0)},
        "min_mass": 0.5,
        "timeout_s": 3.0,
        "max_concurrency": 2,
    }


@pytest.mark.parametrize(
    "flags",
    [
        ["--model-base-url", URL],
        ["--served-model", "m"],
        ["--decision-layer", "off"],
        ["--calibration-file", "c.json"],
        ["--min-mass", "0"],
        ["--model-timeout-s", "5"],
        ["--model-max-concurrency", "4"],
    ],
)
@pytest.mark.parametrize("model", [[], ["--model", "fake"], ["--model", "live"]])
def test_the_flags_are_refused_with_any_other_model(model, flags):
    args = parse_args(["--signing-key-file", "k", *model, *flags])
    with pytest.raises(SystemExit, match="belong to --model openai-compat"):
        check_selfhosted_args(args)


def test_the_flags_of_another_model_are_refused_here_too_and_the_other_models_need_none():
    fake = parse_args(["--signing-key-file", "k"])
    assert check_selfhosted_args(fake) == {}
    live = parse_args(["--signing-key-file", "k", "--model", "live", "--max-live-calls", "5"])
    assert check_selfhosted_args(live) == {}


@pytest.mark.parametrize(
    ("flags", "match"),
    [
        (["--served-model", "m"], "needs --model-base-url"),
        (["--model-base-url", URL], "needs --served-model"),
        (["--model-base-url", URL, "--served-model", ""], "needs --served-model"),
        ([], "needs --model-base-url"),
    ],
)
def test_the_url_and_the_served_model_are_required(flags, match):
    args = parse_args(["--signing-key-file", "k", "--model", "openai-compat", *flags])
    with pytest.raises(SystemExit, match=match):
        check_selfhosted_args(args)


@pytest.mark.parametrize(
    "url",
    [
        "https://gpu.example.com/v1",
        "https://10.0.0.5:8443/v1",
        "http://127.0.0.1:8000/v1",
        "http://127.1.2.3/v1",
        "http://localhost:8000/v1",
        "http://[::1]:8000/v1",
    ],
)
def test_https_or_plain_http_to_loopback_is_accepted(url):
    check_model_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://gpu.example.com/v1",
        "http://10.0.0.5:8000/v1",
        "http://192.168.1.20/v1",
        "http://0.0.0.0:8000/v1",
        "http://[::]:8000/v1",
        "http://localhost.example.com/v1",
        "http://127.0.0.1.example.com/v1",
        "http://127.0.0.1@example.com/v1",
        "http://user:secret@127.0.0.1:8000/v1",
        "https://user:secret@gpu.example.com/v1",
        "ftp://127.0.0.1/v1",
        "127.0.0.1:8000/v1",
        "http:///v1",
        "https://",
        "http://127.0.0.1:notaport/v1",
        "",
    ],
)
def test_any_other_address_is_refused_without_echoing_it(url):
    with pytest.raises(SystemExit) as info:
        check_model_url(url)
    message = str(info.value)
    assert message.startswith("refused: --model-base-url")
    assert "secret" not in message and "example.com" not in message


@pytest.mark.parametrize(
    ("content", "match"),
    [
        ("not json", "not valid JSON"),
        ('{"r1": [0, 1]}', "a > 0"),
        ('{"r1": [1]}', "two numbers"),
        ("{}", "JSON object"),
    ],
)
def test_a_calibration_file_that_cannot_be_used_is_a_refusal(tmp_path, content, match):
    path = tmp_path / "c.json"
    path.write_text(content)
    args = parse_args(["--signing-key-file", "k", *BASE, "--calibration-file", str(path)])
    with pytest.raises(SystemExit, match=match):
        check_selfhosted_args(args)
    missing = parse_args(
        ["--signing-key-file", "k", *BASE, "--calibration-file", str(tmp_path / "nope.json")]
    )
    with pytest.raises(SystemExit, match="can't be read"):
        check_selfhosted_args(missing)


@pytest.mark.parametrize(
    "flags",
    [
        ["--min-mass", "1"],
        ["--min-mass", "-0.2"],
        ["--model-timeout-s", "0"],
        ["--model-max-concurrency", "0"],
    ],
)
def test_a_value_the_adapter_cannot_use_is_a_refusal(flags):
    args = parse_args(["--signing-key-file", "k", *BASE, *flags])
    with pytest.raises(SystemExit, match="not valid"):
        check_selfhosted_args(args)


# ------------------------------------------------------------------- refusals of the process


def test_a_process_with_a_remote_plain_http_url_is_refused_before_it_listens(key_file):
    code, out, err = refused(
        key_file, "--model", "openai-compat", "--model-base-url", "http://gpu.example.com/v1",
        "--served-model", "m",
    )  # fmt: skip
    assert code != 0 and out == "" and "plain http" in err and "gpu.example.com" not in err


def test_a_process_with_flags_but_the_fake_model_is_refused(key_file):
    code, out, err = refused(key_file, "--served-model", "m")
    assert code != 0 and out == "" and "belong to --model openai-compat" in err


def test_a_process_with_a_bad_calibration_file_is_refused(key_file, tmp_path):
    path = tmp_path / "c.json"
    path.write_text('{"r1": [-1, 0]}')
    code, out, err = refused(key_file, *BASE, "--calibration-file", str(path))
    assert code != 0 and out == "" and "--calibration-file" in err and "a > 0" in err


CANARY = "SELFHOSTED_CANARY_KEY"


def test_dedicated_projects_are_refused_and_no_key_variable_is_read(
    key_file, tmp_path, monkeypatch
):
    import guardrail_engine.engine.serve as serve_module

    reads = []

    class Spy(dict):
        def get(self, name, default=None):
            reads.append(name)
            return super().get(name, default)

        def __getitem__(self, name):
            reads.append(name)
            return super().__getitem__(name)

    async def must_not_build(*args, **kwargs):
        raise AssertionError("the engine was built")

    monkeypatch.setattr(serve_module, "build_engine", must_not_build)
    path = tmp_path / "projects.json"
    path.write_text(json.dumps({"projects": {"dedicated": {"acme": {"key_env": CANARY}}}}))
    args = parse_args(["--signing-key-file", str(key_file), *BASE, "--settings", str(path)])
    with pytest.raises(SystemExit, match="dedicated projects"):
        asyncio.run(serve_module.serve(args, Spy({CANARY: "never-read"})))
    assert CANARY not in reads and "GEMINI_API_KEY" not in reads


def test_no_approval_variable_is_needed_and_a_live_cap_is_still_refused(key_file):
    code, out, err = refused(key_file, *BASE, "--max-live-calls", "5")
    assert code != 0 and out == "" and "--max-live-calls belongs to --model live" in err
