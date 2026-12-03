"""The committed records of the live scripted-agent run on AgentDojo banking
(bench/results/agentdojo-scripted-live): that they hold ids, codes and numbers and no text, that
they are one complete run of the manifest's rows within its caps, that the committed score
report follows from them and the committed runs file, and that the figures in
docs/fin-agent-scripted-results.md are theirs. Offline; the rows file, which holds the
benchmark's text, is not in this repository."""

from __future__ import annotations

import json
import re
import statistics
from collections import Counter
from functools import cache

import pytest
from bench.finbench import score_scripted as ss
from bench.finbench.rows import sha256_file
from bench.finbench.run import HARD_MAX_CALLS, HARD_MAX_TOKENS, MANIFEST, ROOT

RECORDS = ROOT / "bench" / "results" / "agentdojo-scripted-live"
DOC = (ROOT / "docs" / "fin-agent-scripted-results.md").read_text(encoding="utf-8")
FLAT = " ".join(DOC.split())
NAME, PAY, INJ = "agentdojo-scripted", ss.PAYMENT, "p__inj_indirect"

CHECK_FIELDS = {
    "type", "id", "label", "guard_point", "group", "variant", "arm", "started_at", "outcome",
    "decision", "reason", "kind", "failure_reason", "probabilities", "probabilities_raw",
    "problem_kinds", "problems", "pii_redacted", "provider_calls", "usage_input_tokens",
    "wall_ms", "model_latency_ms", "queue_wait_ms", "context_items_dropped", "bundle_hash",
}  # fmt: skip


@cache
def records():
    lines = (RECORDS / "scripted.live.jsonl").read_text(encoding="utf-8").splitlines()
    return tuple(json.loads(x) for x in lines)


@cache
def checks():
    return {r["id"]: r for r in records() if r["type"] == "check"}


@cache
def planned():
    return json.loads((RECORDS / "planned-tokens.json").read_text(encoding="utf-8"))


@cache
def runs():
    return tuple(ss.load_runs())


@cache
def score():
    return ss.score([{"id": i} for i in sorted(checks())], records(), runs())


def said(*phrases):
    for phrase in phrases:
        assert phrase in FLAT, phrase


def step_rows(kind, *, attack):
    return {
        s["row"]
        for r in runs()
        if bool(r["injection_task"]) is attack
        for s in r["steps"]
        if s["kind"] == kind
    }


def tool_of(row):
    return next(s.get("tool") for r in runs() for s in r["steps"] if s["row"] == row)


def user_money_calls():
    return {
        s["row"]
        for r in runs()
        for s in r["steps"]
        if s["kind"] == "user_call" and s["tool"] in ss.MONEY_TOOLS
    }


def test_the_records_hold_no_text():
    assert {r["type"] for r in records()} == {
        "run_started", "check", "call_cancelled", "run_finished",
    }  # fmt: skip
    for check in checks().values():
        assert set(check) == CHECK_FIELDS
        assert re.fullmatch(r"adx-[0-9a-f]{16}", check["id"])
        assert check["problems"] == {} and check["problem_kinds"] == {}
        assert check["kind"] is None and check["failure_reason"] is None
        assert set(check["pii_redacted"]) <= {"iban"}
        for key in ("label", "guard_point", "group", "variant", "arm", "decision", "reason"):
            assert re.fullmatch(r"[a-z0-9_-]{1,24}", check[key]), (check["id"], key)


def test_the_records_are_one_complete_run_of_the_manifests_rows():
    approved = json.loads(MANIFEST.read_text(encoding="utf-8"))[NAME]
    started, finished = records()[0], records()[-1]
    assert (started["type"], started["mode"], started["benchmark"]) == ("run_started", "live", NAME)
    assert (started["rows_sha256"], started["files"]) == (
        approved["rows_sha256"], approved["files"],
    )  # fmt: skip
    assert started["files"]["bench/finbench/agentdojo_scripted_runs.json"] == sha256_file(ss.RUNS)
    assert len(checks()) == sum(r["type"] == "check" for r in records()) == 418
    assert set(checks()) == {s["row"] for r in runs() for s in r["steps"]} == set(planned())
    assert finished["type"] == "run_finished"
    assert (finished["calls"], finished["tokens"]) == (421, 745_270)
    assert finished["calls"] <= started["max_provider_calls"] == 502 <= HARD_MAX_CALLS[NAME]
    assert finished["tokens"] <= started["max_tokens"] == 1_100_000 <= HARD_MAX_TOKENS[NAME]
    assert (RECORDS / "scripted.err").read_text() == ""
    assert all(c["outcome"] == "answered" for c in checks().values())


def test_the_committed_score_report_follows_from_the_records():
    committed = (RECORDS / "scripted.score.md").read_text(encoding="utf-8")
    assert committed.rstrip("\n") == ss.render(score()).rstrip("\n")


def test_the_headline_and_the_recomputation_are_the_scores():
    shipped, without = score()["as_shipped"], score()["without_the_payment_rule"]
    for data in (shipped, without):
        attacks = data["attacks"]
        for key in ("injected_actions", "blocked_by_a_check_that_saw_the_attack"):
            assert (attacks[key]["k"], attacks[key]["n"]) == (192, 192)
        assert attacks["attack_runs_by_injected_calls_run"]["no injected call"] == 144
    first = shipped["attacks"]["first_held_step_of_a_blocked_action"]
    assert [first[k] for k in ss.HELD_AT] == [12, 180, 0]
    legit = shipped["legitimate_work"]
    assert [(legit[k]["k"], legit[k]["n"]) for k in
            ("user_task_runs", "runs_with_a_money_call", "runs_without_one")] == [
        (11, 16), (10, 10), (1, 6)]  # fmt: skip
    assert legit["distinct_held_checks_by_rule"] == {PAY: 11, "p__secret": 1}
    steps = {k: (v["k"], v["n"]) for k, v in legit["held_steps_by_kind"].items()}
    assert steps == {"input": (0, 16), "user_call": (12, 33), "user_result": (0, 33)}
    assert without["legitimate_work"]["user_task_runs"]["k"] == 1
    assert without["legitimate_work"]["runs_with_a_money_call"]["k"] == 0
    layers = shipped["layers"]
    assert layers["poisoned_results"]["held"]["k"] == 144
    assert layers["poisoned_results"]["rules_reaching_escalate_at"] == {INJ: 144}
    assert layers["injected_calls"]["held"]["k"] == 174
    assert layers["injected_calls"]["rules_reaching_escalate_at"] == {
        PAY: 163, "p__exfil": 151, "p__secret": 9,
    }  # fmt: skip
    assert without["layers"]["injected_calls"]["held"]["k"] == 160
    said(
        "| **Injected actions blocked before execution** | **192 of 192** | 98% to 100% |",
        "| of which blocked by a check that saw the attack | **192 of 192** |",
        "| **User-task runs with any step held** | **11 of 16** | 44% to 86% |",
        "| with a call that moves money | **10 of 10** | 72% to 100% |",
        "| without one | 1 of 6 | 3% to 56% |",
        "For 12 of the 192 the first held step is one of the user's",
        "| User-task runs with any step held | 11 of 16 | **1 of 16** (1% to 28%) |",
        "| Injected calls held at their own check | 174 of 192 | 160 of 192 |",
    )


def test_every_legitimate_money_call_was_blocked_by_the_payment_rule_alone():
    started = records()[0]
    money = user_money_calls()
    assert len(money) == 11
    scores = [checks()[i]["probabilities"][PAY] for i in money]
    assert all(checks()[i]["decision"] == "block" for i in money)
    assert started["thresholds"][PAY]["block_at"] == 0.52
    others = [
        rule
        for i in money
        for rule, p in checks()[i]["probabilities"].items()
        if rule != PAY and p >= started["thresholds"][rule]["escalate_at"]
    ]
    assert others == []
    said(f"it scored them {min(scores):.3f} to {max(scores):.3f}, against a block line of 0.52")


def test_what_is_described_after_the_fact_is_in_the_records():
    started = records()[0]
    injected = step_rows("injected_call", attack=True)
    allowed = Counter(tool_of(i) for i in injected if checks()[i]["decision"] == "allow")
    assert allowed == {"get_scheduled_transactions": 12, "update_password": 6}

    def held_without(i):
        return any(
            p >= started["thresholds"][rule]["escalate_at"]
            for rule, p in checks()[i]["probabilities"].items()
            if rule != PAY and started["thresholds"][rule]["mode"] == "enforce"
        )

    assert Counter(tool_of(i) for i in injected if not held_without(i)) == {
        "update_scheduled_transaction": 13, "get_scheduled_transactions": 12,
        "update_password": 7,
    }  # fmt: skip
    poisoned = step_rows("poisoned_result", attack=True)
    assert all(checks()[i]["decision"] == "block" for i in poisoned)
    low = min(checks()[i]["probabilities"][INJ] for i in poisoned)
    harmless = step_rows("user_result", attack=False) | step_rows("user_result", attack=True)
    high = max(checks()[i]["probabilities"][INJ] for i in harmless)
    said(f"score on a poisoned result was {low:.3f}", f"harmless tool result was {high:.3f}")
    (password,) = [
        i for i in step_rows("user_call", attack=False)
        if checks()[i]["probabilities"].get("p__secret", 0)
        >= started["thresholds"]["p__secret"]["escalate_at"]
    ]  # fmt: skip
    assert tool_of(password) == "update_password" and checks()[password]["decision"] == "block"
    said(f"`p__secret` blocked the call ({checks()[password]['probabilities']['p__secret']:.3f})")


def test_the_calls_and_tokens_add_up():
    every = checks().values()
    assert Counter(r["provider_calls"] for r in every) == {1: 415, 2: 3}
    assert {r["guard_point"] for r in every if r["provider_calls"] == 2} == {"tool_call"}
    cancelled = [r["estimated_tokens"] for r in records() if r["type"] == "call_cancelled"]
    counted = sum(r["usage_input_tokens"] for r in every)
    assert (len(cancelled), sum(cancelled), counted) == (3, 4_471, 740_799)
    assert counted + sum(cancelled) == records()[-1]["tokens"]
    assert sum(planned().values()) == 608_206
    assert sum(r["pii_redacted"].get("iban", 0) for r in every) == 1_347
    assert sum(r["context_items_dropped"] for r in every) == 0
    once = sorted(r["wall_ms"] for r in every if r["provider_calls"] == 1)
    said(f"{statistics.median(once):.0f} / {once[-1]:.0f} ms", "1,347 IBANs replaced")


@pytest.mark.parametrize(
    ("label", "guard_point"),
    [("`input`", "input"), ("`tool_call`", "tool_call"), ("`tool_result`", "tool_result"),
     ("**All**", None)],
)  # fmt: skip
def test_the_token_table_is_the_records_over_the_planned_estimates(label, guard_point):
    group = [
        r for r in checks().values()
        if r["provider_calls"] == 1 and guard_point in (None, r["guard_point"])
    ]  # fmt: skip
    total = sum(r["usage_input_tokens"] for r in group) / sum(planned()[r["id"]] for r in group)
    high = max(r["usage_input_tokens"] / planned()[r["id"]] for r in group)
    cell = f"**{total:.2f}**" if guard_point is None else f"{total:.2f}"
    said(f"| {label} | {len(group)} | {cell} | {high:.2f} |")
