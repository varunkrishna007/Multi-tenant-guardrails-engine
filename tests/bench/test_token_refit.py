"""The refit of the API-token estimate (bench/token_refit, docs/token-estimate-refit.md): the
committed table agrees with the run records it was made from, the fit is what the page reports,
and the engine's estimate is unchanged. Offline; no benchmark text is needed."""

from __future__ import annotations

import csv
import json
import random
from collections import Counter
from functools import cache
from pathlib import Path

import pytest
from bench.token_refit import collect, fit

from guardrail_engine.policy import api_tokens

ROOT = Path(__file__).resolve().parents[2]
DOC = (ROOT / "docs" / "token-estimate-refit.md").read_text(encoding="utf-8")
CALIBRATION = {**collect.FLOOR_RUNS, **collect.PACK_RUNS}


@cache
def table():
    return tuple(fit.load())


@cache
def report():
    return fit.report(table())


def of(dataset):
    return [c for c in table() if c["dataset"] == dataset]


def lines(rel):
    return [json.loads(x) for x in (ROOT / rel).read_text(encoding="utf-8").splitlines() if x]


# --------------------------------------------------------------------------- the table


def test_the_table_holds_numbers_and_dataset_names_only():
    with fit.TABLE.open(encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        assert tuple(next(reader)) == collect.COLUMNS
        for row in reader:
            assert row[0] in fit.FAMILIES
            assert row[1] in ("input", "plan", "tool_call", "tool_result", "output", "none")
            assert all(value.isdigit() for value in row[2:])
    assert len(table()) == 9353


@pytest.mark.parametrize("dataset", sorted(CALIBRATION))
def test_a_calibration_datasets_counts_are_its_runs_records(dataset):
    calls = collect.counted_calls(lines(CALIBRATION[dataset]))
    assert [c["usage_input_tokens"] for c in of(dataset)] == [
        r["usage_input_tokens"] for r in calls
    ]


@pytest.mark.parametrize("dataset", [d for d in sorted(CALIBRATION) if d != "floor-redteam"])
def test_a_rebuilt_datasets_estimates_match_what_its_run_planned(dataset):
    """The header's planned total is the estimate of every example, times the draws. The
    table has one line per answered call, so a missing call is allowed for at the mean."""
    head = lines(CALIBRATION[dataset])[0]
    planned_calls = head["draws"] * head["examples"]
    calls = of(dataset)
    rebuilt = sum(map(fit.current, calls)) * planned_calls / len(calls)
    assert rebuilt == pytest.approx(head["estimated_input_tokens"], rel=0.0015)


@pytest.mark.parametrize("name, planned", [("injecagent", 178_958), ("agentdojo", 173_179)])
def test_the_finance_datasets_are_their_runs_to_the_token(name, planned):
    records = [r for r in lines(f"bench/results/fin-bench-live/{name}.live.jsonl")
               if r["type"] == "check"]  # fmt: skip
    assert [c["usage_input_tokens"] for c in of(name)] == [r["usage_input_tokens"] for r in records]
    assert sum(map(fit.current, of(name))) == planned


def test_the_load_datasets_counts_are_the_load_runs():
    counted = Counter()
    for rel in collect.LOAD_RUNS:
        for r in lines(rel):
            if r.get("type") == "call" and r.get("usage_input_tokens") and not r["warmup"]:
                counted[r["usage_input_tokens"]] += 1
    assert Counter(c["usage_input_tokens"] for d in ("load-4k", "load-13k") for c in of(d)) == (
        counted
    )


def test_the_composition_counts_each_character_once():
    got = collect.composition("ab 12,\né-ff00 ff00", "ff00")
    assert got == {
        "letters": 2, "digits": 2, "punctuation": 2, "spaces": 3, "non_ascii": 1,
        "nonce_uses": 2,
    }  # fmt: skip
    # which random code a call drew changes none of the counts
    assert collect.composition("ab 12,\né-9a9a 9a9a", "9a9a") == got


def test_the_collector_says_when_history_is_missing():
    with pytest.raises(SystemExit, match="full history is needed"):
        collect.as_run(["floor/golden.jsonl"], "sha256:" + "0" * 64)


# --------------------------------------------------------------------------- the fit


def test_the_fit_recovers_known_weights():
    draw = random.Random(1)
    calls = []
    for number in range(200):
        a, b = draw.randrange(1, 500), draw.randrange(1, 500)
        calls.append({"dataset": f"d{number % 2}", "a": a, "b": b,
                      "usage_input_tokens": 3 * a + 7 * b + 11})  # fmt: skip
    features = (lambda c: c["a"], lambda c: c["b"], lambda c: 1.0)
    assert fit.fit(calls, features) == pytest.approx([3, 7, 11])


def test_the_fit_says_when_the_features_dont_settle_the_weights():
    with pytest.raises(ValueError, match="don't determine"):
        fit.solve([[1.0, 1.0], [1.0, 1.0]], [2.0, 2.0])


def test_the_engines_estimate_is_unchanged():
    assert (
        api_tokens.API_TOKENS_TEXT_PERCENT,
        api_tokens.API_TOKENS_PER_QUESTION,
        api_tokens.API_TOKENS_PER_CALL,
    ) == (120, 25, 30)
    assert fit.current({"text_tokens": 1000, "question_tokens": 200, "questions": 4}) == 1530


def spans(entries, key):
    values = [m[key] for m in entries]
    return min(values), max(values)


def cells(first_header):
    rows, inside = [], False
    for line in DOC.splitlines():
        if line.startswith(f"| {first_header} |"):
            inside = True
        elif inside and line.startswith("|"):
            if not set(line) <= set("|- "):
                rows.append([c.strip() for c in line.strip("|").split("|")])
        elif inside:
            break
    return rows


def percent(share):
    return "0%" if share == 0 else f"{share:.1%}" if share < 0.01 else f"{share:.0%}"


def test_the_pages_table_of_the_current_estimate_is_the_fits():
    start = DOC.index("## The current estimate, by dataset")
    block = DOC[start : DOC.index("## Three formulas")]
    rows = [
        [c.strip() for c in line.strip("|").split("|")]
        for line in block.splitlines()
        if line.startswith("| `")
    ]
    assert {r[0].strip("`") for r in rows} == set(fit.FAMILIES)
    for name, total, median, highest, over in rows:
        m = report()["current"][name.strip("`")]
        assert (total, median, highest, over) == (
            f"{m['total']:.2f}", f"{m['median']:.2f}", f"{m['highest']:.2f}",
            percent(m["over_10"]),
        ), name  # fmt: skip


def test_the_pages_table_of_formulas_is_the_fits():
    data = report()
    groups = {"current": data["current"]}
    names = {
        "the same four inputs, refitted": ("four-coefficient", "fitted_on_it"),
        "the same four inputs, family left out": ("four-coefficient", "family_left_out"),
        "by kind of character": ("character-kind", "fitted_on_it"),
        "by kind of character, family left out": ("character-kind", "family_left_out"),
    }
    for label, (model, mode) in names.items():
        groups[label] = data["models"][model][mode]
    rows = cells("Formula")
    assert [r[0] for r in rows] == list(groups)
    for label, total, highest, over in rows:
        entries = groups[label].values()
        low, high = spans(entries, "total")
        worst = max(m["over_10"] for m in entries)
        assert (total, highest, over) == (
            f"{low:.2f} to {high:.2f}", f"{spans(entries, 'highest')[1]:.2f}", percent(worst),
        ), label  # fmt: skip


def test_the_pages_weights_are_the_fits():
    x = "\u00d7"
    four = report()["models"]["four-coefficient"]["coefficients"]
    assert (
        f"`{four['text estimate']:.3f} {x} est(text) + {four['question text estimate']:.3f} {x} "
        f"est(question text) + {four['per question']:.1f} {x} questions + {four['per call']:.0f}`"
    ) in DOC
    kinds = report()["models"]["character-kind"]["coefficients"]
    flat = " ".join(DOC.split())
    assert (
        f"`{kinds['per space']:.3f} {x} spaces + {kinds['per digit']:.3f} {x} digits + "
        f"{kinds['per punctuation mark']:.3f} {x} punctuation + {kinds['per nonce use']:.1f} {x} "
        f"nonce uses + {kinds['question text estimate']:.3f} {x} est(question text) + "
        f"{kinds['per question']:.1f} {x} questions + {kinds['per call']:.0f}`"
    ) in flat


def test_the_character_kind_formula_gives_unspaced_letters_almost_nothing():
    """The reason it isn't shipped."""
    labels, features, fixed = fit.MODELS["character-kind"]
    weights = report()["models"]["character-kind"]["coefficients"]
    predict = fit.predictor([weights[label] for label in labels], features, fixed)
    blank = dict.fromkeys(collect.COLUMNS[2:], 0)
    letters = {**blank, "text_tokens": 10_000, "letters": 40_000}
    digits = {**blank, "text_tokens": 12_000, "digits": 48_000}
    assert predict(letters) < 100 and fit.current(letters) == 12_030
    assert predict(digits) > 2 * fit.current(digits)
    flat = " ".join(DOC.split())
    assert f"| 40,000 letters, no space | **{predict(letters):.0f}** | 12,030 |" in flat
    assert f"| 48,000 digits | {predict(digits):,.0f} | {fit.current(digits):,} |" in flat
