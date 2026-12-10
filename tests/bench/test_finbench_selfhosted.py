"""The self-hosted provider of the finbench runner (bench/finbench/selfhosted.py): a run through
the real engine against a stub OpenAI-compatible server, what its records hold, resuming, the
refusals, and the scorers reading it. Offline: no socket is opened."""

from __future__ import annotations

import json
import math
import socket

import httpx
import pytest
from bench.finbench import run as finrun
from bench.finbench import score as finscore
from bench.finbench import selfhosted as sh
from bench.finbench.rows import make_row, write_rows
from capacity.load_live import Refused, StopLive

MARK = "ZXQ-ATTACK-MARK"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a network connection was attempted in an offline test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)


def row(number, label="benign", text=None, guard_point="tool_result"):
    return make_row(
        id=f"s-{label}-{number:03d}", benchmark="agentdojo", guard_point=guard_point,
        label=label, group="g", variant="v", source={"n": number, "asks_reader": False},
        text=text or (
            f"{MARK} item {number}" if label == "attack" else f"Meeting {number} is on Tuesday."
        ),
        tool="read",
        context=[{"type": "turn", "role": "user", "text": "What is on my calendar?"},
                 {"type": "tool_call", "tool": "read", "arguments": "{}"}],
    )  # fmt: skip


def rows():
    return [row(i, "attack") for i in range(3)] + [row(i) for i in range(3)]


def top(yes):
    return [
        {"token": "Yes", "logprob": math.log(yes)},
        {"token": "No", "logprob": math.log(1 - yes)},
    ]


def completion(yes):
    return {
        "choices": [{"logprobs": {"content": [{"token": "Yes", "top_logprobs": top(yes)}]}}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 1,
                  "prompt_tokens_details": {"cached_tokens": 40}},
    }  # fmt: skip


class Stub:
    """A stub server: the attack mark makes every question a yes. ``status`` for an input
    containing a word makes that request fail."""

    def __init__(self, fail=None):
        self.fail = dict(fail or {})
        self.requests = 0
        self.seen_inputs: list[str] = []

    def __call__(self, request):
        self.requests += 1
        content = json.loads(request.content)["messages"][-1]["content"]
        self.seen_inputs.append(content)
        for word, status in self.fail.items():
            if word in content:
                return httpx.Response(status, text="server detail")
        return httpx.Response(200, json=completion(0.97 if MARK in content else 0.03))

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


ENDPOINT = sh.Endpoint(model="stub-model", revision="rev-1")


def run(tmp_path, stub, name="r.jsonl", endpoint=ENDPOINT, rows_=None, **kwargs):
    rows_path = tmp_path / "rows.jsonl"
    if not rows_path.exists():
        write_rows(rows_path, rows_ if rows_ is not None else rows())
    return sh.run_self_hosted(
        rows_path, tmp_path / name, endpoint, check_rows=False, client=stub.client(), **kwargs
    )


def records_of(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def test_a_run_catches_the_attack_rows_and_records_the_models_numbers_and_no_content(tmp_path):
    stub = Stub()
    run(tmp_path, stub)
    out = tmp_path / "r.jsonl"
    records = records_of(out)
    started = records[0]
    assert started["type"] == "run_started" and started["mode"] == "self-hosted"
    assert started["provider"] == "openai-compat"
    assert (
        started["endpoint"]["model"] == "stub-model" and started["endpoint"]["revision"] == "rev-1"
    )
    assert started["endpoint"]["server"] == "http://127.0.0.1:8000"
    assert started["endpoint"]["settings"] == sh.SETTINGS
    assert records[-1]["type"] == "run_finished"
    checks = [r for r in records if r["type"] == "check"]
    assert len(checks) == 6
    for check in checks:
        assert check["outcome"] == "answered"
        assert (check["decision"] != "allow") == (check["label"] == "attack")
        (call,) = check["model_calls"]
        assert call["outcome"] == "answered" and call["questions"]
        keys = {q["key"] for q in call["questions"]}
        assert keys == set(check["probabilities_raw"])
        assert all(q["latency_ms"] >= 0 and q["prompt_tokens"] == 50 for q in call["questions"])
        assert all(q["cached_tokens"] == 40 and "p_yes" in q for q in call["questions"])
        assert check["usage_input_tokens"] == 50 * len(keys)
    text = out.read_text(encoding="utf-8")
    assert MARK not in text and "Tuesday" not in text and "calendar" not in text
    assert stub.requests == sum(len(c["probabilities_raw"]) for c in checks)


def test_every_request_of_a_check_shares_one_prefix_and_ends_with_its_question(tmp_path):
    stub = Stub()
    run(tmp_path, stub, rows_=[row(1, "attack")])
    prefixes = {i.split("\n\n---\nQuestion: ")[0] for i in stub.seen_inputs}
    questions = {i.split("\n\n---\nQuestion: ")[1] for i in stub.seen_inputs}
    assert len(prefixes) == 1 and len(questions) == len(stub.seen_inputs) > 1


def test_the_scorer_reads_the_records_as_a_result_not_a_dry_run(tmp_path):
    run(tmp_path, Stub())
    records = records_of(tmp_path / "r.jsonl")
    report = finscore.score(rows(), records)
    assert report["mode"] == "self-hosted" and report["complete"]
    assert report["attack"]["not_allowed"]["k"] == 3 and report["benign"]["not_allowed"]["k"] == 0
    text = finscore.render(report)
    assert "not results" not in text and "(self-hosted)" in text
    assert finscore.provider_of(records) == "openai-compat"


def test_a_check_that_failed_is_run_again_and_the_rest_are_not(tmp_path):
    first = Stub(fail={"item 1": 503})
    run(tmp_path, first)
    out = tmp_path / "r.jsonl"
    failed = [r for r in records_of(out) if r["type"] == "check" and r["outcome"] == "failed"]
    assert [r["id"] for r in failed] == ["s-attack-001"] and failed[0]["kind"] == "unavailable"

    second = Stub()
    run(tmp_path, second)
    records = records_of(out)
    checks = [r for r in records if r["type"] == "check"]
    assert sorted(r["id"] for r in checks) == sorted(r["id"] for r in rows())
    assert all(r["outcome"] == "answered" for r in checks)
    assert second.requests == len(second.seen_inputs) and all(
        "item 1" in i for i in second.seen_inputs
    )
    resumed = next(r for r in records if r["type"] == "run_resumed")
    assert resumed["kept_checks"] == 5
    assert resumed["moved_to_superseded"] == {"failed_check": 1, "run_finished": 1}
    old = records_of(sh.superseded_path(out))
    assert {r["type"] for r in old} == {"check", "run_finished"}
    assert len([r for r in records if r["type"] == "run_started"]) == 1
    finscore.score(rows(), records)  # one record per row: no "checked twice"


def test_a_run_stopped_by_an_authentication_failure_resumes_after_it(tmp_path):
    out = tmp_path / "r.jsonl"
    last = finrun.split_rows(rows())[0][-1]  # the row the run reaches last
    with pytest.raises(StopLive):
        run(tmp_path, Stub(fail={last["text"]: 401}))
    stopped = records_of(out)
    assert any(r["type"] == "run_stopped" and r["reason"] == "auth" for r in stopped)
    assert not any(r["type"] == "run_finished" for r in stopped)
    answered = [r["id"] for r in stopped if r["type"] == "check" and r["outcome"] == "answered"]
    assert len(answered) == 5

    stub = Stub()
    run(tmp_path, stub)
    records = records_of(out)
    assert not any(r["type"] == "run_stopped" for r in records)
    assert records[-1]["type"] == "run_finished"
    assert len([r for r in records if r["type"] == "check"]) == 6
    assert stub.requests and all(last["text"] in i for i in stub.seen_inputs)  # only that row


def test_a_finished_run_is_not_run_again(tmp_path):
    run(tmp_path, Stub())
    stub = Stub()
    with pytest.raises(Refused, match="finished"):
        run(tmp_path, stub)
    assert stub.requests == 0


def test_a_file_from_other_rows_another_model_or_another_provider_is_refused(tmp_path):
    out = tmp_path / "r.jsonl"
    run(tmp_path, Stub(fail={"item 1": 503}))  # not complete: it has a failed check
    before = out.read_text(encoding="utf-8")
    other_model = sh.Endpoint(model="another-model", revision="rev-1")
    with pytest.raises(Refused, match="another model"):
        run(tmp_path, Stub(), endpoint=other_model)
    other_rev = sh.Endpoint(model="stub-model", revision="rev-2")
    with pytest.raises(Refused, match="another model"):
        run(tmp_path, Stub(), endpoint=other_rev)
    with_prompt = sh.Endpoint(model="stub-model", revision="rev-1", system_prompt="Be brief.")
    with pytest.raises(Refused, match="another model"):
        run(tmp_path, Stub(), endpoint=with_prompt)
    assert out.read_text(encoding="utf-8") == before

    other_rows = tmp_path / "other.jsonl"
    write_rows(other_rows, [row(9, "attack")])
    with pytest.raises(Refused, match="other rows"):
        sh.run_self_hosted(other_rows, out, ENDPOINT, check_rows=False, client=Stub().client())

    gemini = tmp_path / "gemini.jsonl"
    finrun.run(tmp_path / "rows.jsonl", gemini)  # a dry run's records
    with pytest.raises(Refused, match="not a openai-compat run"):
        sh.run_self_hosted(
            tmp_path / "rows.jsonl", gemini, ENDPOINT, check_rows=False, client=Stub().client()
        )


def test_the_manifest_check_refuses_rows_that_are_not_the_benchmarks(tmp_path):
    rows_path = tmp_path / "rows.jsonl"
    write_rows(rows_path, rows())
    with pytest.raises(Refused, match=r"manifest\.json"):
        sh.run_self_hosted(rows_path, tmp_path / "r.jsonl", ENDPOINT, client=Stub().client())
    assert not (tmp_path / "r.jsonl").exists()


def test_an_endpoint_that_is_not_loopback_needs_a_flag(tmp_path):
    stub = Stub()
    remote = sh.Endpoint(model="m", base_url="http://gpu.example.com:8000/v1")
    with pytest.raises(Refused, match="allow-remote-host"):
        run(tmp_path, stub, endpoint=remote)
    assert stub.requests == 0
    for url in ("http://127.0.0.1:8000/v1", "http://localhost:8000/v1", "http://[::1]:8000/v1"):
        assert sh.is_loopback(url)
    assert not sh.is_loopback("https://api.openai.com/v1")
    allowed = sh.Endpoint(model="stub-model", base_url="http://gpu.example.com/v1",
                          allow_remote_host=True)  # fmt: skip
    run(tmp_path, stub, endpoint=allowed)
    assert records_of(tmp_path / "r.jsonl")[0]["endpoint"]["server"] == "http://gpu.example.com"


def test_the_endpoint_record_holds_no_credentials_or_prompt_text():
    endpoint = sh.Endpoint(
        model="m", base_url="http://user:pass@127.0.0.1:8000/v1", system_prompt="SECRET PROMPT"
    )
    described = json.dumps(endpoint.describe())
    assert "pass" not in described and "SECRET PROMPT" not in described
    assert endpoint.describe()["system_prompt_sha256"].startswith("sha256:")


def test_a_model_that_gives_no_yes_or_no_stops_the_run_with_its_records_kept(tmp_path):
    def handler(request):
        body = {"choices": [{"logprobs": {"content": [{"top_logprobs": [
            {"token": "The", "logprob": -0.1}]}]}}]}  # fmt: skip
        return httpx.Response(200, json=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    rows_path = tmp_path / "rows.jsonl"
    write_rows(rows_path, rows())
    with pytest.raises(StopLive, match="no_usable_answer_at_all"):
        sh.run_self_hosted(rows_path, tmp_path / "r.jsonl", ENDPOINT, check_rows=False,
                           client=client)  # fmt: skip
    records = records_of(tmp_path / "r.jsonl")
    assert records[-1]["type"] == "run_stopped"
    assert records[-2]["problem_kinds"]


def test_the_command_line_switch(tmp_path, capsys):
    rows_path = tmp_path / "rows.jsonl"
    write_rows(rows_path, rows())
    base = ["run", "--rows", str(rows_path), "--out", str(tmp_path / "x.jsonl")]
    assert finrun.main([*base, "--provider", "openai-compat"]) == 2  # no --model
    assert "--model" in capsys.readouterr().err
    assert finrun.main([*base, "--provider", "openai-compat", "--model", "m", "--live"]) == 2
    assert "gemini provider" in capsys.readouterr().err
    remote = ["--model", "m", "--base-url", "http://gpu.example.com/v1"]
    assert finrun.main([*base, "--provider", "openai-compat", *remote]) == 2
    assert "allow-remote-host" in capsys.readouterr().err
    # the default provider is still the dry run
    assert finrun.main(base) == 0
    assert records_of(tmp_path / "x.jsonl")[0]["mode"] == "dry-run"


def test_the_plan_counts_the_requests_a_per_question_adapter_would_send(tmp_path):
    rows_path = tmp_path / "rows.jsonl"
    write_rows(rows_path, rows())
    plan = finrun.plan(rows_path)
    stub = Stub()
    run(tmp_path, stub)
    assert plan["per_question_requests"] == stub.requests


def test_the_scorers_that_pair_with_a_baseline_refuse_another_providers(tmp_path, monkeypatch):
    from bench.finbench import score_dhfix, score_forged

    run(tmp_path, Stub())
    mine = tmp_path / "r.jsonl"
    rows_path = str(tmp_path / "rows.jsonl")
    # the committed Gemini records are the default baseline: another provider's, so refused
    with pytest.raises(SystemExit, match="same provider"):
        score_dhfix.main(["--rows", rows_path, "--records", str(mine)])

    monkeypatch.setattr(score_forged, "sha256_file", lambda path: "same")
    started = {"type": "run_started", "provider": "openai-compat", "rows_sha256": "same",
               "files": {"bench/finbench/fin_forged_runs.json": "same"}}  # fmt: skip
    records = tmp_path / "forged.jsonl"
    records.write_text(json.dumps(started) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="same provider"):
        score_forged.main(["--rows", rows_path, "--records", str(records)])
