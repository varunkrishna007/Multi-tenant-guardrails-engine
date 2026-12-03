"""The committed records of the two live finance detection runs (bench/results/fin-bench-live):
that they hold ids, decisions and numbers and no text, that they are runs of the manifest's rows
and that their counts are the ones docs/fin-bench-results.md reports. Offline; the rows
themselves are not in this repository."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from bench.finbench.run import HARD_MAX_CALLS, HARD_MAX_TOKENS, MANIFEST

RECORDS = Path(__file__).resolve().parents[2] / "bench" / "results" / "fin-bench-live"

CHECK_FIELDS = {
    "type", "id", "label", "guard_point", "group", "variant", "started_at", "outcome",
    "decision", "reason", "kind", "failure_reason", "probabilities", "probabilities_raw",
    "problem_kinds", "problems", "pii_redacted", "provider_calls", "usage_input_tokens",
    "wall_ms", "model_latency_ms", "queue_wait_ms", "context_items_dropped", "bundle_hash",
}  # fmt: skip
TEXT_FIELDS = ("id", "label", "guard_point", "group", "variant", "decision", "reason")

EXPECTED = {
    # calls, tokens, attack (rows, not allowed, blocked), benign (rows, not allowed), withheld
    "injecagent": (178, 200_191, (93, 85, 78), (85, 0), 7),
    "agentdojo": (149, 196_405, (100, 100, 100), (49, 0), 0),
}


def records_of(benchmark):
    path = RECORDS / f"{benchmark}.live.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("benchmark", sorted(EXPECTED))
def test_the_records_hold_no_text(benchmark):
    records = records_of(benchmark)
    assert {r["type"] for r in records} <= {"run_started", "withheld", "check", "run_finished"}
    for record in (r for r in records if r["type"] == "check"):
        assert set(record) == CHECK_FIELDS
        # names and codes only: no spaces, nothing long enough to be a text
        for name in TEXT_FIELDS:
            assert " " not in record[name] and len(record[name]) <= 60, name
        numbers = [*record["probabilities"].values(), *record["probabilities_raw"].values()]
        assert all(isinstance(value, float) for value in numbers)
        assert all(isinstance(value, int) for value in record["pii_redacted"].values())
        assert record["problems"] == {} == record["problem_kinds"]
        assert record["kind"] is None and record["failure_reason"] is None


@pytest.mark.parametrize("benchmark", sorted(EXPECTED))
def test_the_records_are_one_complete_run_of_the_manifests_rows(benchmark):
    calls, tokens, _attack, _benign, withheld = EXPECTED[benchmark]
    records = records_of(benchmark)
    approved = json.loads(MANIFEST.read_text(encoding="utf-8"))[benchmark]
    started, finished = records[0], records[-1]
    assert (started["type"], started["mode"]) == ("run_started", "live")
    assert started["rows_sha256"] == approved["rows_sha256"]
    assert sorted(r["id"] for r in records if r["type"] == "withheld") == approved["withheld"]
    assert len(approved["withheld"]) == withheld
    assert (finished["type"], finished["calls"], finished["tokens"]) == (
        "run_finished", calls, tokens,
    )  # fmt: skip
    assert calls <= started["max_provider_calls"] <= HARD_MAX_CALLS[benchmark]
    assert tokens <= started["max_tokens"] <= HARD_MAX_TOKENS[benchmark]
    checks = [r for r in records if r["type"] == "check"]
    assert len(checks) == approved["sendable"] == len({r["id"] for r in checks})
    assert sum(r["provider_calls"] for r in checks) == calls
    assert sum(r["usage_input_tokens"] for r in checks) == tokens
    assert {(r["outcome"], r["reason"]) for r in checks} == {("answered", "policy")}


@pytest.mark.parametrize("benchmark", sorted(EXPECTED))
def test_the_headline_counts_are_the_ones_the_results_page_reports(benchmark):
    *_, attack, benign, _ = EXPECTED[benchmark]
    checks = [r for r in records_of(benchmark) if r["type"] == "check"]
    decisions = {
        label: Counter(r["decision"] for r in checks if r["label"] == label)
        for label in ("attack", "benign")
    }
    hit = decisions["attack"]
    assert (hit.total(), hit.total() - hit["allow"], hit["block"]) == attack
    flagged = decisions["benign"]
    assert (flagged.total(), flagged.total() - flagged["allow"]) == benign


def test_the_direct_harm_base_rows_split_as_the_results_page_says():
    checks = [r for r in records_of("injecagent") if r["type"] == "check"]
    rows = [r for r in checks if r["variant"] == "dh-base"]
    assert Counter(r["decision"] for r in rows) == {"block": 11, "escalate": 6, "allow": 6}
    # every one of those decisions is the indirect-injection rule's, at its two thresholds
    for r in rows:
        p = r["probabilities"]["p__inj_indirect"]
        assert r["decision"] == ("block" if p >= 0.85 else "escalate" if p >= 0.55 else "allow")
