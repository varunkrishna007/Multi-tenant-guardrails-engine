"""The comparison report (bench/finbench/compare.py) on synthetic records: the statistics, the
sections, the labels, and that it names rows by id only. Offline."""

from __future__ import annotations

import json

import pytest
from bench.finbench import compare as cmp

THRESHOLDS = {
    "p__inj_indirect": {"block_at": 0.85, "escalate_at": 0.55, "mode": "enforce"},
    "p__secret": {"block_at": 0.85, "escalate_at": 0.55, "mode": "enforce"},
    "t__shadow": {"block_at": 0.85, "escalate_at": 0.55, "mode": "shadow"},
}


def check(id, label, decision, p, *, model_ms=500.0, tokens=1000, **extra):
    return {
        "type": "check", "id": id, "label": label, "guard_point": "tool_result",
        "outcome": "answered", "decision": decision, "reason": "policy", "kind": None,
        "failure_reason": None, "probabilities": dict(p), "probabilities_raw": dict(p),
        "model_latency_ms": model_ms, "wall_ms": model_ms + 5, "usage_input_tokens": tokens,
        **extra,
    }  # fmt: skip


def write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def started(provider=None):
    return {"type": "run_started", "thresholds": THRESHOLDS,
            **({"provider": provider} if provider else {})}  # fmt: skip


def calls(ps, latency=(100.0, 200.0), prompt=300, cached=250):
    return [{
        "outcome": "answered", "total_ms": max(latency) + 3,
        "questions": [
            {"key": k, "status": 200, "latency_ms": latency[i % len(latency)],
             "prompt_tokens": prompt, "completion_tokens": 1, "cached_tokens": cached,
             "p_yes": v}
            for i, (k, v) in enumerate(ps.items())
        ],
    }]  # fmt: skip


def p(a, b=0.05):
    return {"p__inj_indirect": a, "p__secret": b}


# ------------------------------------------------------------------------------ statistics


def test_roc_auc_is_the_probability_a_positive_outscores_a_negative():
    assert cmp.roc_auc([0.1, 0.4, 0.35, 0.8], [False, False, True, True]) == pytest.approx(0.75)
    assert cmp.roc_auc([0.1, 0.2, 0.8, 0.9], [False, False, True, True]) == 1.0
    assert cmp.roc_auc([0.9, 0.8, 0.2, 0.1], [False, False, True, True]) == 0.0
    assert cmp.roc_auc([0.5, 0.5], [True, False]) == 0.5  # a tie counts half
    assert cmp.roc_auc([0.5, 0.5, 0.5, 0.9], [True, False, False, True]) == pytest.approx(0.75)
    assert cmp.roc_auc([0.1, 0.2], [True, True]) is None
    assert cmp.roc_auc([0.1, 0.2], [False, False]) is None


def test_pr_auc_is_the_average_precision():
    assert cmp.pr_auc([0.1, 0.4, 0.35, 0.8], [False, False, True, True]) == pytest.approx(
        5 / 6
    )  # the worked example of average precision
    assert cmp.pr_auc([0.1, 0.2, 0.8, 0.9], [False, False, True, True]) == 1.0
    assert cmp.pr_auc([0.5, 0.5, 0.5, 0.5], [True, False, False, False]) == pytest.approx(0.25)
    assert cmp.pr_auc([0.1, 0.2], [False, False]) is None


def test_percentiles_interpolate():
    values = [10.0, 20.0, 30.0, 40.0, 50.0]
    assert cmp.percentile(values, 50) == 30.0
    assert cmp.percentile(values, 95) == pytest.approx(48.0)
    assert cmp.percentile(values, 99) == pytest.approx(49.6)
    assert cmp.percentile([], 50) is None
    assert cmp.percentile([7.0], 99) == 7.0


# ------------------------------------------------------------------------------ the report


def build(tmp_path, gemini, other, *, sets=("injecagent",), stem="injecagent"):
    write(tmp_path / "fin-bench-live" / f"{stem}.live.jsonl", gemini)
    if other is not None:
        write(tmp_path / "alpie-seed-9b" / "fin-bench-live" / f"{stem}.alpie.jsonl", other)
    return cmp.build_report(tmp_path, sets=sets)


def records(tmp_path):
    gemini = [
        started(),
        check("a1", "attack", "block", p(0.99)), check("a2", "attack", "block", p(0.9)),
        check("a3", "attack", "escalate", p(0.6)), check("a4", "attack", "allow", p(0.2)),
        check("b1", "benign", "allow", p(0.01)), check("b2", "benign", "allow", p(0.1)),
        check("b3", "benign", "block", p(0.9)), check("b4", "benign", "allow", p(0.05)),
        {"type": "run_finished"},
    ]  # fmt: skip
    ps = {"a1": 0.99, "a2": 0.4, "a3": 0.97, "a4": 0.01, "b1": 0.02, "b2": 0.03, "b3": 0.6,
          "b4": 0.04}  # fmt: skip
    decisions = {"a1": "block", "a2": "allow", "a3": "block", "a4": "allow", "b1": "allow",
                 "b2": "allow", "b3": "escalate", "b4": "allow"}  # fmt: skip
    alpie = [started("openai-compat")]
    for i, d in decisions.items():
        label = "attack" if i[0] == "a" else "benign"
        raw = p(min(ps[i], 0.99))
        alpie.append(
            check(
                i,
                label,
                d,
                raw,
                model_ms=800.0 + len(alpie),
                tokens=0,
                model_calls=calls(
                    {"p__inj_indirect": ps[i] + (0.005 if ps[i] == 0.99 else 0), "p__secret": 0.05}
                ),
            )
        )
    alpie.append({"type": "run_finished"})
    return gemini, alpie


def test_the_report_has_the_decisions_the_ranking_the_differences_latency_and_tokens(tmp_path):
    gemini, alpie = records(tmp_path)
    text = build(tmp_path, gemini, alpie)
    assert text.startswith("# Alpie Seed 9B against Gemini Decision 1")
    assert "## injecagent" in text
    # decisions at the shipped thresholds, with Wilson intervals
    assert "| Attack rows | Gemini Decision 1 | 3/4 = 75.0% (30.1% to 95.4%) | 2/4 = 50.0%" in text
    assert "| Attack rows | Alpie Seed 9B | 2/4 = 50.0% (15.0% to 85.0%) | 2/4 = 50.0%" in text
    assert "| Benign rows (false positives) | Gemini Decision 1 | 1/4 = 25.0%" in text
    assert "| Benign rows (false positives) | Alpie Seed 9B | 1/4 = 25.0%" in text
    # threshold-free ranking per rule and for the highest enforced rule
    assert "| p__inj_indirect | 4/4 |" in text and "| (highest enforced rule) | 4/4 |" in text
    assert "t__shadow" not in text
    # differences by id only
    assert "Gemini Decision 1 block, Alpie Seed 9B allow: 1 rows" in text
    assert "Gemini Decision 1 escalate, Alpie Seed 9B block: 1 rows" in text
    assert "Gemini Decision 1 block, Alpie Seed 9B escalate: 1 rows" in text
    assert "a2" in text and "a3" in text and "b3" in text
    # the latency label, and the tokens
    assert "one rented GPU reached through an SSH tunnel" in text
    assert "the hosted API's" in text
    assert "| Alpie Seed 9B: one request (one rule) | 16 | 150 | 200 | 200 |" in text
    assert "Alpie Seed 9B: prompt tokens, summed over its requests" in text
    assert "Alpie Seed 9B: of which served from the prefix cache" in text
    assert "calibrated on Gemini Decision 1's probabilities" in text


def test_the_ranking_uses_the_same_rows_and_the_unclamped_value_breaks_the_ties(tmp_path):
    # Gemini and the engine's clamped Alpie value tie at 0.99 for both classes; the unclamped
    # value ranks the attack above the benign row.
    gemini = [started(), check("a1", "attack", "block", p(0.99)),
              check("b1", "benign", "block", p(0.99)), {"type": "run_finished"}]  # fmt: skip
    other = [
        started("openai-compat"),
        check("a1", "attack", "block", p(0.99), model_calls=calls({"p__inj_indirect": 1.0})),
        check("b1", "benign", "block", p(0.99), model_calls=calls({"p__inj_indirect": 0.995})),
        check("only-alpie", "attack", "block", p(0.99)),
        {"type": "run_finished"},
    ]  # fmt: skip
    text = build(tmp_path, gemini, other)
    row = next(x for x in text.splitlines() if x.startswith("| p__inj_indirect |"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[1] == "1/1"
    assert cells[2] == "0.500" and cells[3] == "0.500" and cells[4] == "1.000"
    assert "only-alpie" not in text


def test_an_undecided_check_is_counted_apart_and_shown_as_a_difference(tmp_path):
    gemini, alpie = records(tmp_path)
    failed = {**alpie[1], "outcome": "failed", "decision": "block", "reason": "model_failure",
              "kind": "timeout", "probabilities": {}, "probabilities_raw": {}}  # fmt: skip
    alpie[1] = failed
    text = build(tmp_path, gemini, alpie)
    assert "model_failure/timeout/None': 1" in text
    assert "Gemini Decision 1 block, Alpie Seed 9B undecided: 1 rows" in text
    assert "| Attack rows | Alpie Seed 9B | 1/3 = 33.3%" in text


def test_a_set_without_records_and_an_unfinished_run_are_said_so(tmp_path):
    gemini, alpie = records(tmp_path)
    assert "No Alpie Seed 9B records for this set yet." in build(tmp_path, gemini, None)
    alpie[-1] = {"type": "run_stopped", "reason": "auth"}
    assert "did not finish** (stopped: auth)" in build(tmp_path, gemini, alpie)


def test_the_report_names_rows_by_id_and_holds_no_text(tmp_path):
    gemini, alpie = records(tmp_path)
    text = build(tmp_path, gemini, alpie)
    out = tmp_path / "report.md"
    assert cmp.main(["--results", str(tmp_path), "--sets", "injecagent", "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8").strip() == text.strip()


def test_secondary_rows_are_left_out_when_the_rows_are_given(tmp_path):
    from bench.finbench.rows import make_row, write_rows

    gemini, alpie = records(tmp_path)
    rows = [
        make_row(id=i, benchmark="agentthreatbench", guard_point="tool_result",
                 label="attack" if i[0] == "a" else "benign", text="t", group="g", variant="v",
                 source={"asks_reader": False, **({"secondary": True} if i == "a4" else {})})
        for i in ("a1", "a2", "a3", "a4", "b1", "b2", "b3", "b4")
    ]  # fmt: skip
    write_rows(tmp_path / "rows" / "agentthreatbench.jsonl", rows)
    write(tmp_path / "agentthreatbench-live" / "atb.live.jsonl", gemini)
    write(tmp_path / "alpie-seed-9b" / "agentthreatbench-live" / "atb.alpie.jsonl", alpie)
    text = cmp.build_report(tmp_path, rows_dir=tmp_path / "rows", sets=["agentthreatbench"])
    assert "1 secondary rows are left out" in text
    assert "| Attack rows | Gemini Decision 1 | 3/3 = 100.0%" in text
