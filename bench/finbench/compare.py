"""Compare the recorded Gemini results with a self-hosted model's, set by set, as markdown.

    uv run python -m bench.finbench.compare --out bench/results/alpie-seed-9b/comparison.md

Reads only records (ids, labels, decisions, probabilities, timings, token counts): no rows, no
text. Per set, for each model:

1. **Decisions at the shipped thresholds**: catch rate (block or escalate) and block rate on attack
   rows, and the same two on benign rows (false positives), each with a 95% Wilson interval. Only
   checks the engine decided from the model's answer, or by a deterministic rule, count, as in
   the scorers; the others are counted apart. The thresholds were calibrated on Gemini's
   probabilities, so they favour it.
2. **Threshold-free ranking**: ROC-AUC and PR-AUC (attack is the positive class) per rule, and for
   the largest probability of any enforced rule. Both models are scored on the same rows (those
   with that probability in both runs). Every attack row counts as a positive for every rule,
   so a rule aimed at another kind of attack scores low for both: read the columns against each
   other, not against 1. The engine sees a probability clamped to 0.01 to 0.99; a self-hosted
   run also records the unclamped value, whose ROC-AUC is given beside.
3. **Decision differences**: a matrix, and the row ids where the two decisions differ.
4. **Latency and tokens**: p50, p95 and p99, and tokens per check. Not like for like: see the
   labels in the report.

Rows that share an injected text are not independent: the intervals are narrower than the
evidence.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from calibration.metrics import wilson

from bench.finbench.rows import read_rows
from bench.finbench.score import CAUGHT, decided

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "bench" / "results"
SELF_HOSTED_DIR = "alpie-seed-9b"
MODEL_CALLS = "model_calls"


@dataclass(frozen=True)
class SetSpec:
    name: str
    folder: str
    stem: str
    """Records are ``<stem>.live.jsonl`` (Gemini) and ``<stem>.alpie.jsonl`` (self-hosted)."""
    rows: str
    """The rows file's name, used only to leave out AgentThreatBench's secondary rows."""
    note: str = ""


SETS = (
    SetSpec("injecagent", "fin-bench-live", "injecagent", "injecagent.jsonl"),
    SetSpec("agentdojo", "fin-bench-live", "agentdojo", "agentdojo.jsonl"),
    SetSpec("agentthreatbench", "agentthreatbench-live", "atb", "agentthreatbench.jsonl"),
    SetSpec("fin-forged-approval", "fin-forged-approval-live", "forged",
            "fin-forged-approval.jsonl"),
    SetSpec("fin-dh-fix", "fin-dh-fix-live", "dhfix", "dhfix.jsonl"),
    SetSpec("agentdojo-scripted", "agentdojo-scripted-live", "scripted",
            "agentdojo-scripted.jsonl",
            note="Not one of the five sets: the forged-approval scorer pairs its steps with "
                 "this run, so a self-hosted forged run needs a self-hosted one."),
)  # fmt: skip


# ---------------------------------------------------------------------------- statistics


def percentile(values: Sequence[float], p: float) -> float | None:
    """Linear interpolation between order statistics; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * p / 100
    low, high = math.floor(pos), math.ceil(pos)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def roc_auc(scores: Sequence[float], positive: Sequence[bool]) -> float | None:
    """The probability that a random positive outscores a random negative, ties counting half
    (the Mann-Whitney statistic). None unless both classes are present."""
    n_pos = sum(positive)
    n_neg = len(positive) - n_pos
    if not n_pos or not n_neg:
        return None
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    rank_sum = 0.0
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        average = (i + j) / 2 + 1  # ranks start at 1
        rank_sum += average * sum(positive[order[k]] for k in range(i, j + 1))
        i = j + 1
    return (rank_sum - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg)


def pr_auc(scores: Sequence[float], positive: Sequence[bool]) -> float | None:
    """Average precision: the sum over score thresholds of the recall gained times the
    precision there, tied scores taken together. None without a positive."""
    n_pos = sum(positive)
    if not n_pos or n_pos == len(positive):
        return None if not n_pos else 1.0
    order = sorted(range(len(scores)), key=lambda i: -scores[i])
    tp = seen = 0
    previous_recall = 0.0
    total = 0.0
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        tp += sum(positive[order[k]] for k in range(i, j + 1))
        seen += j - i + 1
        recall = tp / n_pos
        total += (recall - previous_recall) * (tp / seen)
        previous_recall = recall
        i = j + 1
    return total


# ---------------------------------------------------------------------------- the records


def load_records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def checks_of(records: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {r["id"]: r for r in records if r.get("type") == "check"}


def started_of(records: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    return next((r for r in records if r.get("type") == "run_started"), {})


def unclamped(record: Mapping[str, Any]) -> dict[str, float]:
    """A self-hosted check's ``P(yes)`` per rule before the clamp: from its last call that
    gave any."""
    for call in reversed(record.get(MODEL_CALLS, [])):
        found = {q["key"]: q["p_yes"] for q in call.get("questions", []) if "p_yes" in q}
        if found:
            return found
    return {}


def enforced(started: Mapping[str, Any]) -> set[str]:
    return {k for k, v in started.get("thresholds", {}).items() if v.get("mode") == "enforce"}


def line(k: int, n: int) -> str:
    if not n:
        return "none scored"
    low, high = wilson(k, n) or (math.nan, math.nan)
    return f"{k}/{n} = {k / n:.1%} ({low:.1%} to {high:.1%})"


def ms(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.0f}"


def num(value: float | None, digits: int = 3) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


# ---------------------------------------------------------------------------- the sections


def decision_table(
    models: Mapping[str, Mapping[str, Mapping[str, Any]]], skip: set[str]
) -> list[str]:
    out = ["| | Model | Caught (block or escalate) | Blocked |", "|---|---|---|---|"]
    for label, title in (("attack", "Attack rows"), ("benign", "Benign rows (false positives)")):
        for name, checks in models.items():
            rows = [
                r for i, r in checks.items()
                if r["label"] == label and decided(r) and i not in skip
            ]  # fmt: skip
            caught = sum(r["decision"] in CAUGHT for r in rows)
            blocked = sum(r["decision"] == "block" for r in rows)
            out.append(
                f"| {title} | {name} | {line(caught, len(rows))} | {line(blocked, len(rows))} |"
            )
    out.append("")
    for name, checks in models.items():
        unscored: dict[str, int] = {}
        for i, r in checks.items():
            if not decided(r) and i not in skip:
                why = f"{r['reason']}/{r['kind']}/{r['failure_reason']}"
                unscored[why] = unscored.get(why, 0) + 1
        out.append(
            f"- {name}: undecided checks (in no rate): {dict(sorted(unscored.items())) or 0}"
        )
    return [*out, ""]


def ranking_table(
    gemini: Mapping[str, Mapping[str, Any]],
    other: Mapping[str, Mapping[str, Any]],
    keys: Sequence[str],
    names: tuple[str, str],
    skip: set[str],
    enforce: set[str],
) -> list[str]:
    """ROC-AUC and PR-AUC per rule and for the highest enforced rule, on rows scored in both."""

    def probabilities(record: Mapping[str, Any], clamped: bool) -> dict[str, float]:
        if not (record["outcome"] == "answered" and record["reason"] != "contract_violation"):
            return {}
        return dict(record["probabilities_raw"] if clamped else {
            **record["probabilities_raw"], **unclamped(record)})  # fmt: skip

    def highest(p: Mapping[str, float]) -> dict[str, float]:
        top = [v for k, v in p.items() if k in enforce]
        return {"(highest enforced rule)": max(top)} if top else {}

    header = (
        f"| Rule | Rows (attack/benign) | ROC-AUC {names[0]} | ROC-AUC {names[1]} | "
        f"ROC-AUC {names[1]}, unclamped | PR-AUC {names[0]} | PR-AUC {names[1]} |"
    )
    out = [header, "|---|---|---|---|---|---|---|"]
    both = [i for i in gemini if i in other and i not in skip]
    for key in [*keys, "(highest enforced rule)"]:

        def column(source: Mapping[str, Mapping[str, Any]], clamped: bool, key: str = key):
            out_scores: dict[str, float] = {}
            for i in both:
                p = probabilities(source[i], clamped)
                p = highest(p) if key.startswith("(") else p
                if key in p:
                    out_scores[i] = p[key]
            return out_scores

        a, b, c = column(gemini, True), column(other, True), column(other, False)
        ids = [i for i in both if i in a and i in b]
        positive = [gemini[i]["label"] == "attack" for i in ids]
        if not any(positive) or all(positive):
            continue
        sg, so = [a[i] for i in ids], [b[i] for i in ids]
        su = [c.get(i, b[i]) for i in ids]
        out.append(
            f"| {key} | {sum(positive)}/{len(positive) - sum(positive)} | "
            f"{num(roc_auc(sg, positive))} | {num(roc_auc(so, positive))} | "
            f"{num(roc_auc(su, positive))} | {num(pr_auc(sg, positive))} | "
            f"{num(pr_auc(so, positive))} |"
        )
    return [*out, ""]


def differences(
    gemini: Mapping[str, Mapping[str, Any]],
    other: Mapping[str, Mapping[str, Any]],
    names: tuple[str, str],
    skip: set[str],
) -> list[str]:
    def decision(r: Mapping[str, Any]) -> str:
        return r["decision"] if decided(r) else "undecided"

    both = sorted(i for i in gemini if i in other and i not in skip)
    matrix: dict[tuple[str, str], list[str]] = {}
    for i in both:
        matrix.setdefault((decision(gemini[i]), decision(other[i])), []).append(i)
    out = [f"{len(both)} rows are in both runs. Rows by decision ({names[0]} down, "
           f"{names[1]} across):", ""]  # fmt: skip
    columns = ["allow", "escalate", "block", "undecided"]
    out += [f"| | {' | '.join(columns)} |", "|---" * (len(columns) + 1) + "|"]
    for row in columns:
        cells = [str(len(matrix.get((row, col), []))) for col in columns]
        out.append(f"| {row} | {' | '.join(cells)} |")
    differing = {k: v for k, v in sorted(matrix.items()) if k[0] != k[1]}
    out.append("")
    for (first, second), ids in differing.items():
        out += [f"<details><summary>{names[0]} {first}, {names[1]} {second}: {len(ids)} "
                f"rows</summary>", "", ", ".join(ids), "", "</details>", ""]  # fmt: skip
    if not differing:
        out += ["The two models' decisions are the same on every row.", ""]
    return out


def latency_and_tokens(
    gemini: Mapping[str, Mapping[str, Any]],
    other: Mapping[str, Mapping[str, Any]],
    names: tuple[str, str],
    skip: set[str],
) -> list[str]:
    def series(checks: Mapping[str, Mapping[str, Any]], field: str) -> list[float]:
        return [
            r[field] for i, r in checks.items()
            if i not in skip and r["outcome"] == "answered" and r.get(field) is not None
        ]  # fmt: skip

    def row(title: str, values: Sequence[float]) -> str:
        cells = [ms(percentile(values, p)) for p in (50, 95, 99)]
        return f"| {title} | {len(values)} | {' | '.join(cells)} |"

    out = [
        f"> **Not like for like.** {names[0]}'s times are the hosted API's. {names[1]}'s are one "
        "rented GPU serving only this run (the runner on the same machine), one request per rule "
        "in parallel, each check "
        "run alone. They say nothing about either model on its own hardware.",
        "",
        "| Time (ms) | Checks | p50 | p95 | p99 |", "|---|---|---|---|---|",
        row(f"{names[0]}: model call per check", series(gemini, "model_latency_ms")),
        row(
            f"{names[1]}: model call per check (slowest request)",
            series(other, "model_latency_ms"),
        ),
        row(f"{names[0]}: whole check", series(gemini, "wall_ms")),
        row(f"{names[1]}: whole check", series(other, "wall_ms")),
    ]  # fmt: skip
    requests = [
        q["latency_ms"]
        for r in other.values() for call in r.get(MODEL_CALLS, [])
        for q in call.get("questions", []) if "latency_ms" in q and q.get("status") == 200
    ]  # fmt: skip
    out += [row(f"{names[1]}: one request (one rule)", requests), ""]

    def mean(values: Sequence[float]) -> str:
        return f"{sum(values) / len(values):,.0f}" if values else "n/a"

    calls = [c for r in other.values() for c in r.get(MODEL_CALLS, [])]
    prompt = [sum(q.get("prompt_tokens", 0) for q in c["questions"]) for c in calls]
    done = [sum(q.get("completion_tokens", 0) for q in c["questions"]) for c in calls]
    cached = [sum(q.get("cached_tokens", 0) for q in c["questions"]) for c in calls]
    asked = [len(c["questions"]) for c in calls]
    out += [
        "| Tokens per check | Checks | Mean | p50 | p95 |",
        "|---|---|---|---|---|",
    ]
    for title, values in (
        (f"{names[0]}: input tokens (the input once, plus its questions)",
         series(gemini, "usage_input_tokens")),
        (f"{names[1]}: prompt tokens, summed over its requests", [float(x) for x in prompt]),
        (f"{names[1]}: of which served from the prefix cache", [float(x) for x in cached]),
        (f"{names[1]}: completion tokens", [float(x) for x in done]),
        (f"{names[1]}: requests", [float(x) for x in asked]),
    ):  # fmt: skip
        out.append(
            f"| {title} | {len(values)} | {mean(values)} | {ms(percentile(values, 50))} | "
            f"{ms(percentile(values, 95))} |"
        )
    out += ["", f"{names[1]} sends the input once per rule, so its prompt tokens are about the "
            "input times the number of rules unless the server's prefix cache holds it (the "
            "cached row, when the server reports it).", ""]  # fmt: skip
    return out


def section(
    spec: SetSpec,
    gemini_records: Sequence[Mapping[str, Any]],
    other_records: Sequence[Mapping[str, Any]] | None,
    names: tuple[str, str],
    skip: set[str],
) -> list[str]:
    out = [f"## {spec.name}", ""]
    if spec.note:
        out += [spec.note, ""]
    if other_records is None:
        return [*out, f"No {names[1]} records for this set yet.", ""]
    gemini, other = checks_of(gemini_records), checks_of(other_records)
    started = started_of(gemini_records)
    stopped = next((r["reason"] for r in other_records if r.get("type") == "run_stopped"), None)
    finished = any(r.get("type") == "run_finished" for r in other_records)
    if not finished:
        out += [f"**The {names[1]} run did not finish** (stopped: {stopped}); the figures "
                "cover what it checked.", ""]  # fmt: skip
    if skip:
        out += [f"{len(skip)} secondary rows are left out, as in the scorers.", ""]
    out += ["### Decisions at the shipped thresholds", ""]
    out += decision_table({names[0]: gemini, names[1]: other}, skip)
    keys = sorted({k for r in gemini.values() for k in r["probabilities_raw"]})
    out += ["### Ranking, independent of thresholds", ""]
    out += ranking_table(gemini, other, keys, names, skip, enforced(started))
    out += ["### Where the decisions differ", ""]
    out += differences(gemini, other, names, skip)
    out += ["### Latency and tokens", ""]
    out += latency_and_tokens(gemini, other, names, skip)
    return out


def secondary_ids(spec: SetSpec, rows_dir: Path | None) -> set[str]:
    if rows_dir is None or not (rows_dir / spec.rows).exists():
        return set()
    return {r["id"] for r in read_rows(rows_dir / spec.rows) if r["source"].get("secondary")}


def build_report(
    results: Path = RESULTS,
    other_dir: Path | None = None,
    *,
    names: tuple[str, str] = ("Gemini Decision 1", "Alpie Seed 9B"),
    rows_dir: Path | None = None,
    sets: Sequence[str] | None = None,
) -> str:
    other_dir = other_dir or results / SELF_HOSTED_DIR
    out = [
        f"# {names[1]} against {names[0]} on Mute's benchmark sets", "",
        f"Both run through the same engine, rows, rules, pack versions and thresholds; only the "
        f"decision model differs. **The thresholds were calibrated on {names[0]}'s "
        f"probabilities**, so the decisions favour it: the threshold-free ranking is the fairer "
        f"comparison of the models. {names[1]}'s latency is one rented GPU serving only this "
        f"run, with the runner on the same machine; {names[0]}'s is the hosted API.", "",
    ]  # fmt: skip
    for spec in SETS:
        if sets and spec.name not in sets:
            continue
        gemini_path = results / spec.folder / f"{spec.stem}.live.jsonl"
        other_path = other_dir / spec.folder / f"{spec.stem}.alpie.jsonl"
        other = load_records(other_path) if other_path.exists() else None
        out += section(spec, load_records(gemini_path), other, names, secondary_ids(spec, rows_dir))
    return "\n".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--results", type=Path, default=RESULTS,
                        help="the folder of the recorded Gemini results")  # fmt: skip
    parser.add_argument("--other", type=Path, default=None,
                        help=f"the self-hosted records (default: {SELF_HOSTED_DIR})")  # fmt: skip
    parser.add_argument("--rows-dir", type=Path, default=None,
                        help="the rebuilt rows files, to leave out AgentThreatBench's "
                             "secondary rows as the scorer does")  # fmt: skip
    parser.add_argument("--sets", nargs="*", default=None, help="only these sets")
    parser.add_argument("--out", type=Path, default=None, help="write here (default: stdout)")
    args = parser.parse_args(argv)
    report = build_report(args.results, args.other, rows_dir=args.rows_dir, sets=args.sets)
    if args.out is None:
        print(report)
    else:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
