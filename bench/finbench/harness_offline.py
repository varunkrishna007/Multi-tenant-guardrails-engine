"""Four offline experiments on the saved scores: can the harness do more for a local judge?

    uv run python -m bench.finbench.harness_offline \\
        --out bench/results/alpine-harness/harness-offline.md

No rows, no text, no model call: only the run records already committed (the same ones
:mod:`bench.finbench.controls_report` reads). The models are G (the recorded Gemini run), plain
Alpie (its baseline adapter, no layer), A1 (Alpie with the layer) and base (Qwen3.5-9B with the
layer). Every fitted thing (a threshold, a combiner, a cascade band) is fitted on the tuning side
only and scored once on the held-out side, on the 711 checks every model answered. Intervals are
95%, from resampling whole units. docs/alpie-harness-offline.md says what the numbers suggest.

1. **Cap fix**: ranking a check by ``(clamped score, raw score)``, so that scores tied at the
   engine's ceiling are told apart.
2. **Per-model thresholds**: the layer report's one recipe, fitted for each model, against the
   shipped thresholds.
3. **Learned combiner**: a logistic regression over the check's rule scores (and which rules
   were asked), against the highest enforced rule's score; with controls for a combiner that
   only learns which benchmark set a check comes from.
4. **Simulated cascade**: the local model answers first; checks whose score falls in an
   uncertain band take Gemini's recorded score.

The combiner needs numpy and scikit-learn (imported where used, as :mod:`bench.finbench.probe`
does).
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from bench.finbench import controls_report as cr
from bench.finbench.compare import roc_auc
from bench.finbench.layer import load_split
from bench.finbench.layer_report import (
    FILES,
    NEVER,
    RESULTS,
    SPLIT,
    Run,
    baseline_path,
    bootstrap,
    decide,
    decision_rows,
    decision_stats,
    enforced_rules,
    fit_thresholds,
    hit_stats,
    load_model,
    logit,
    pct,
    pct_span,
)

CONTROLS = RESULTS / "alpie-controls" / "runs"
OUT = RESULTS / "alpine-harness" / "harness-offline.md"
GEMINI, PLAIN, A1, BASE = "G", "plain", "A1", "base"
MODELS = (GEMINI, PLAIN, A1, BASE)
LOCAL = (PLAIN, A1, BASE)
CASCADE_LOCAL = (A1, BASE)
FPRS = (0.01, 0.05)
CASCADE_FPR = 0.05
CASCADE_SHOWN = (0.05, 0.10, 0.20, 0.30)
CASCADE_FRACTIONS = tuple(sorted({*CASCADE_SHOWN, *(round(0.02 * k, 2) for k in range(1, 26))}))
CASCADE_TOLERANCE = 0.01
"""The cascade's escalation fraction is chosen on the tuning side: the smallest at which its
catch rate is within this of Gemini alone."""
EXPECTED_CATCH_5 = {GEMINI: 0.966, A1: 0.802, BASE: 0.958}
"""The headline figures of bench/results/alpie-controls/controls-base.md that must reproduce."""
AI_RULE = "p__ai_addressed"
PENALTIES = (0.01, 0.03, 0.1, 0.3, 1.0, 3.0, 10.0)
"""The inverse regularisation strengths the combiner tries; one is chosen by cross-validation
over whole units of the tuning side."""
FOLDS = 5
RAW_CLIP = 1e-6
PER_SET = "one fit per set, all rules + asked-flags"
PATTERN = "which rules were asked, nothing else"
NOFLAG = "all rules, no asked-flags"
Key = Any
"""A check's score: a float, or a ``(clamped score, raw score)`` pair."""


# ---------------------------------------------------------------------------- the rows


def load_models(
    alpie_runs: Path = cr.ALPIE_RUNS,
    base_dir: Path = CONTROLS / "base",
    results: Path = RESULTS,
) -> dict[str, dict[str, Run]]:
    """G, plain Alpie, A1 and base, each as one run per set."""
    models = cr.build_models(alpie_runs, {BASE: base_dir}, results=results)
    models[PLAIN] = load_model(lambda name: baseline_path(name, results))
    return {m: models[m] for m in MODELS}


def side_rows(runs: Mapping[str, Run], split: Mapping[str, Any], side: str) -> list[dict[str, Any]]:
    """The decided checks of one side that asked an enforced rule, with each rule's engine
    probability (``scores``) and the model's own, unclamped one (``raw``)."""
    raw = {(r["set"], r["id"]): r["scores"] for r in decision_rows(runs, split, side, "raw")}
    out = []
    for row in decision_rows(runs, split, side, "p"):
        if row["scores"]:
            own = raw.get((row["set"], row["id"]), {})
            out.append({**row, "raw": {k: own.get(k, v) for k, v in row["scores"].items()}})
    return out


def common_ids(rows_by_model: Mapping[str, Sequence[Mapping[str, Any]]]) -> set[tuple[str, str]]:
    return set.intersection(
        *({(r["set"], r["id"]) for r in rows} for rows in rows_by_model.values())
    )


def restrict(rows: Sequence[dict[str, Any]], ids: set[tuple[str, str]]) -> list[dict[str, Any]]:
    return [r for r in rows if (r["set"], r["id"]) in ids]


def top_key(row: Mapping[str, Any], variant: str) -> Key | None:
    """A check's score: its highest enforced rule's, as the engine sees it (``engine``), with
    the model's own probability breaking ties (``tiebreak``), or the model's own alone
    (``raw``)."""
    if not row["scores"]:
        return None
    if variant == "engine":
        return max(row["scores"].values())
    if variant == "raw":
        return max(row["raw"].values())
    return max((p, row["raw"].get(k, p)) for k, p in row["scores"].items())


# ---------------------------------------------------------------------------- operating points


def lowest_key(benign: Sequence[Key], candidates: Sequence[Key], cap: float) -> Key | None:
    """The lowest of ``candidates`` at which at most ``cap`` of the benign scores are at or
    above it; None if there is none (the layer report's ``lowest_threshold``, for any ordered
    scores)."""
    if not candidates:
        return None
    allowed = math.floor(cap * len(benign) + 1e-9)
    if allowed >= len(benign):
        return min(candidates)
    ceiling = sorted(benign, reverse=True)[allowed]
    above = [c for c in candidates if c > ceiling]
    return min(above) if above else None


def fit_threshold(
    rows: Sequence[Mapping[str, Any]], scores: Sequence[Key], fpr: float
) -> Key | None:
    pairs = [(s, r["attack"]) for r, s in zip(rows, scores, strict=True) if s is not None]
    return lowest_key([s for s, a in pairs if not a], [s for s, _ in pairs], fpr)


def point(
    tune: Sequence[Mapping[str, Any]], held: Sequence[Mapping[str, Any]], fpr: float, variant: str
) -> dict[str, Any]:
    """The matched operating point of one score variant: the threshold fitted on the tuning
    rows, and the held-out rows with ``hit``."""
    threshold = fit_threshold(tune, [top_key(r, variant) for r in tune], fpr)
    rows = [dict(r, hit=threshold is not None and top_key(r, variant) >= threshold) for r in held]
    return {"threshold": threshold, "rows": rows}


def fmt_key(key: Key | None) -> str:
    if key is None:
        return "never"
    if isinstance(key, tuple):
        return f"({key[0]:.3f}, {key[1]:.4f})"
    return f"{key:.4f}"


def catch_cells(rows: Sequence[Mapping[str, Any]]) -> tuple[str, str]:
    stats, ci = hit_stats(rows), bootstrap(rows, hit_stats)
    return (
        f"{pct(stats['catch'])}{pct_span(ci['catch'])}",
        f"{pct(stats['fp'])}{pct_span(ci['fp'])}",
    )


def share_at_cap(tune: Sequence[Mapping[str, Any]], cap: float = 0.99) -> float | None:
    attack = [top_key(r, "engine") for r in tune if r["attack"]]
    attack = [k for k in attack if k is not None]
    return sum(k >= cap - 1e-9 for k in attack) / len(attack) if attack else None


# ---------------------------------------------------------------------------- 1: the cap fix


def reproduce(
    split: Mapping[str, Any], models: Mapping[str, Mapping[str, Run]], tune: Mapping, held: Mapping
) -> tuple[list[str], bool]:
    """The controls report's 5% figures, from its own helpers and from this module's, against
    the numbers in its published table."""
    use = {m: models[m] for m in (GEMINI, A1, BASE)}
    theirs = cr.operating_points(use, split, 0.05, "p")
    lines = [
        "| Model | Controls report | This module | Published | Same |",
        "|---|---|---|---|---|",
    ]
    ok = True
    for m in use:
        a = hit_stats(theirs[m]["rows"])["catch"]
        b = hit_stats(point(tune[m], held[m], 0.05, "engine")["rows"])["catch"]
        same = a is not None and b is not None and abs(a - b) < 1e-9
        ok = ok and same and a is not None and round(a, 3) == EXPECTED_CATCH_5[m]
        lines.append(
            f"| {m} | {pct(a)} | {pct(b)} | {EXPECTED_CATCH_5[m]:.1%} | {'yes' if same else 'NO'} |"
        )
    return lines, ok


def cap_section(tune: Mapping, held: Mapping) -> list[str]:
    out = [
        "## 1. Breaking ties at the cap",
        "",
        "The engine clamps probabilities to 0.01 to 0.99, and the layer's calibrated scores reach "
        "that ceiling for most attack checks, so no threshold gives a 1% false-positive rate. "
        "`engine` is the controls report's score (the highest enforced rule's clamped "
        "probability); `engine, ties broken by raw` ranks a check by the pair (clamped score, "
        "the model's own unclamped probability); `raw` is the model's own probability alone "
        "(the controls report's second line, kept for reference). Thresholds are fitted on "
        "the tuning side; the figures are held-out. 1% of the tuning side's benign checks is a "
        "handful of rows, so the 1% lines are noisy.",
        "",
        "| Target | Model | Score | Threshold | Catch | False positives | Tune attacks at cap |",
        "|---|---|---|---|---|---|---|",
    ]
    for fpr in FPRS:
        for m in MODELS:
            variants = [("engine", "engine"), ("tiebreak", "engine, ties broken by raw")]
            if m != GEMINI:
                variants.append(("raw", "raw"))
            for variant, label in variants:
                p = point(tune[m], held[m], fpr, variant)
                catch, fp = catch_cells(p["rows"])
                cap = pct(share_at_cap(tune[m])) if variant == "engine" else ""
                out.append(
                    f"| {fpr:.0%} | {m} | {label} | {fmt_key(p['threshold'])} | {catch} | {fp} "
                    f"| {cap} |"
                )
    out += [
        "",
        "G is unchanged by construction: Gemini's recorded probabilities have no raw "
        "counterpart. Paired differences, tie-break minus engine, same rows:",
        "",
    ]
    for fpr in FPRS:
        for m in LOCAL:
            a = point(tune[m], held[m], fpr, "engine")["rows"]
            b = point(tune[m], held[m], fpr, "tiebreak")["rows"]
            out.append(f"- {fpr:.0%}, {m}: {paired_catch(a, b)}")
    return [*out, ""]


def paired_catch(a: Sequence[Mapping[str, Any]], b: Sequence[Mapping[str, Any]]) -> str:
    """``b`` minus ``a`` in catch rate and in false-positive rate, same rows."""
    ha = {(r["set"], r["id"]): r["hit"] for r in a}
    rows = [dict(r, other=ha[r["set"], r["id"]]) for r in b]

    def stat(sample: Sequence[Mapping[str, Any]]) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for name, want in (("catch", True), ("fp", False)):
            part = [r for r in sample if r["attack"] == want]
            out[name] = sum(r["hit"] - r["other"] for r in part) / len(part) if part else None
        return out

    value, ci = stat(rows), bootstrap(rows, stat)
    return (
        f"catch {pct(value['catch'])}{pct_span(ci['catch'])}; "
        f"false positives {pct(value['fp'])}{pct_span(ci['fp'])}"
    )


# ---------------------------------------------------------------------------- 2: thresholds


def threshold_section(
    models: Mapping[str, Mapping[str, Run]], tune: Mapping, held: Mapping
) -> list[str]:
    out = [
        "## 2. Each model's own thresholds",
        "",
        "The shipped per-rule thresholds were tuned on Gemini. The layer report's one recipe "
        "is fitted here for each model on its own tuning side: per rule, `escalate_at` is the "
        "lowest threshold with at most 2% benign false escalations and `block_at` the lowest "
        "with at most 0.5% false blocks. A check's decision is the strictest action any "
        "enforced rule reaches (a rule capped at escalate never blocks). Held-out figures, "
        "pooled over the six sets, 711 checks.",
        "",
        "| Model | Thresholds | Caught | Blocked | False positives | Benign blocked |",
        "|---|---|---|---|---|---|",
    ]
    fitted_by: dict[str, dict[str, dict[str, float]]] = {}
    paired: list[str] = []
    for m in MODELS:
        limits = enforced_rules(models[m])
        fitted = fit_thresholds(tune[m])
        fitted_by[m] = fitted
        rows = [dict(r, fitted=decide(r, fitted, limits)) for r in held[m]]
        for label, key in (("shipped", "decision"), ("fitted", "fitted")):
            stats = decision_stats(rows, key)
            ci = bootstrap(rows, lambda s, key=key: decision_stats(s, key))
            cells = [
                f"{pct(stats[k])}{pct_span(ci[k])}" for k in ("catch", "block", "fp", "fp_block")
            ]
            out.append(f"| {m} | {label} | " + " | ".join(cells) + " |")

        def stat(sample: Sequence[Mapping[str, Any]]) -> dict[str, float | None]:
            a, b = decision_stats(sample, "decision"), decision_stats(sample, "fitted")
            return {k: None if a[k] is None or b[k] is None else b[k] - a[k] for k in a}

        d, ci = stat(rows), bootstrap(rows, stat)
        paired.append(
            f"- {m}, fitted minus shipped: "
            + "; ".join(
                f"{name} {pct(d[k])}{pct_span(ci[k])}"
                for name, k in (
                    ("caught", "catch"),
                    ("blocked", "block"),
                    ("false positives", "fp"),
                    ("benign blocked", "fp_block"),
                )
            )
        )
    out += ["", "Paired differences, same rows:", "", *paired, ""]
    rules = sorted({rule for f in fitted_by.values() for rule in f})
    out += [
        "Fitted thresholds (escalate, block; `never` means no probability reached the "
        "false-positive cap on the tuning side):",
        "",
        "| Rule | shipped | " + " | ".join(MODELS) + " |",
        "|---" * (len(MODELS) + 2) + "|",
    ]
    shipped = enforced_rules(models[GEMINI])
    for rule in rules:
        cells = []
        for m in MODELS:
            pair = fitted_by[m].get(rule)
            cells.append(
                "n/a"
                if pair is None
                else ", ".join(
                    "never" if pair[k] >= NEVER else f"{pair[k]:.3f}"
                    for k in ("escalate_at", "block_at")
                )
            )
        s = shipped.get(rule)
        ship = f"{s['escalate_at']:.2f}, {s['block_at']:.2f}" if s else "n/a"
        out.append(f"| {rule} | {ship} | " + " | ".join(cells) + " |")
    return [*out, ""]


# ---------------------------------------------------------------------------- 3: the combiner


def log_odds(p: float) -> float:
    return logit(min(max(p, RAW_CLIP), 1 - RAW_CLIP))


def rules_of(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    return sorted({k for r in rows for k in r["scores"]})


def fill_values(rows: Sequence[Mapping[str, Any]], source: str) -> dict[str, float]:
    """Per rule, the mean log-odds over the rows that asked it: what a row that did not ask
    it gets, next to its missing-indicator."""
    sums: dict[str, list[float]] = {}
    for r in rows:
        for k, v in r[source].items():
            sums.setdefault(k, []).append(log_odds(v))
    return {k: sum(v) / len(v) for k, v in sums.items()}


def features(
    rows: Sequence[Mapping[str, Any]],
    kind: str,
    source: str,
    rules: Sequence[str],
    fills: Mapping[str, float],
) -> list[list[float]]:
    """The design matrix. ``full``: per rule its log-odds (the tuning mean where not asked) and
    an asked-indicator. ``pattern``: the indicators alone (a diagnostic: it sees which rules
    were asked and nothing else). ``simple``: the highest rule's log-odds, p__ai_addressed's,
    and its indicator. ``noflag``: ``full`` without the indicators, so a check that did not ask
    a rule looks like an average one."""
    out = []
    for r in rows:
        vals = {k: log_odds(v) for k, v in r[source].items()}
        if kind == "pattern":
            out.append([float(k in vals) for k in rules])
        elif kind == "simple":
            out.append([
                max(vals.values()), vals.get(AI_RULE, fills.get(AI_RULE, 0.0)),
                float(AI_RULE in vals),
            ])  # fmt: skip
        elif kind == "noflag":
            out.append([vals.get(k, fills.get(k, 0.0)) for k in rules])
        else:
            row: list[float] = []
            for k in rules:
                row += [vals.get(k, fills.get(k, 0.0)), float(k in vals)]
            out.append(row)
    return out


def fit_logistic(
    x: Sequence[Sequence[float]], y: Sequence[bool], units: Sequence[str]
) -> tuple[Callable[[Sequence[Sequence[float]]], list[float]], list[float]] | None:
    """An L2 logistic regression on standardised features. The penalty is chosen by the
    out-of-fold ROC-AUC over folds of whole units; returns the scorer fitted on all rows and
    each row's out-of-fold score. None when a class is too small to cross-validate."""
    import warnings

    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import GroupKFold, cross_val_predict
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    if sum(y) < 3 or len(y) - sum(y) < 3:
        return None
    warnings.filterwarnings("ignore", category=FutureWarning, module="sklearn")
    ids = {u: i for i, u in enumerate(sorted(set(units)))}
    groups = np.array([ids[u] for u in units])
    xs, ys = np.array(x, dtype=float), np.array(y, dtype=int)
    splits = GroupKFold(n_splits=min(FOLDS, len(ids)))
    best: tuple[float, float, Any] | None = None
    for c in PENALTIES:
        model = make_pipeline(StandardScaler(), LogisticRegression(C=c, max_iter=2000))
        try:
            oof = cross_val_predict(
                model, xs, ys, groups=groups, cv=splits, method="decision_function"
            )
        except ValueError:
            continue
        auc = roc_auc(list(oof), list(y))
        if auc is not None and (best is None or auc > best[0] + 1e-9):
            best = (auc, c, oof)
    if best is None:
        return None
    final = make_pipeline(StandardScaler(), LogisticRegression(C=best[1], max_iter=2000))
    final.fit(xs, ys)

    def score(rows: Sequence[Sequence[float]]) -> list[float]:
        return [float(v) for v in final.decision_function(np.array(rows, dtype=float))]

    return score, [float(v) for v in best[2]]


def fallback_scores(rows: Sequence[Mapping[str, Any]], source: str) -> list[float]:
    return [max(log_odds(v) for v in r[source].values()) for r in rows]


def combiner(
    tune: Sequence[Mapping[str, Any]],
    held: Sequence[Mapping[str, Any]],
    kind: str,
    source: str,
    per_set: bool = False,
    fitter: Callable[..., Any] | None = None,
) -> tuple[list[float], list[float], list[str]]:
    """A combiner's score for each tuning row (out of fold) and each held-out row, and a note
    for any part that fell back to the highest rule's log-odds (a class too small to fit).
    With ``per_set`` one is fitted per benchmark set, so which set a check is from cannot be
    learned. ``fitter`` replaces the logistic regression (same arguments and result as
    :func:`fit_logistic`)."""
    notes: list[str] = []
    groups = sorted({r["set"] for r in tune}) if per_set else [None]
    tune_out: dict[int, float] = {}
    held_out: dict[int, float] = {}
    for g in groups:
        t_idx = [i for i, r in enumerate(tune) if g is None or r["set"] == g]
        h_idx = [i for i, r in enumerate(held) if g is None or r["set"] == g]
        t_rows = [tune[i] for i in t_idx]
        h_rows = [held[i] for i in h_idx]
        rules = rules_of(t_rows)
        fills = fill_values(t_rows, source)
        fitted = (fitter or fit_logistic)(
            features(t_rows, kind, source, rules, fills),
            [r["attack"] for r in t_rows], [r["unit"] for r in t_rows],
        )  # fmt: skip
        if fitted is None:
            notes.append(f"{g or 'all'}: fell back to the highest rule")
            t_scores = fallback_scores(t_rows, source)
            h_scores = fallback_scores(h_rows, source)
        else:
            scorer, t_scores = fitted
            h_scores = scorer(features(h_rows, kind, source, rules, fills)) if h_rows else []
        tune_out.update(zip(t_idx, t_scores, strict=True))
        held_out.update(zip(h_idx, h_scores, strict=True))
    return [tune_out[i] for i in range(len(tune))], [held_out[i] for i in range(len(held))], notes


def dense_rank(values: Sequence[Key]) -> list[int]:
    order = {v: i for i, v in enumerate(sorted(set(values)))}
    return [order[v] for v in values]


def method_table(
    held: Sequence[Mapping[str, Any]],
    tune: Sequence[Mapping[str, Any]],
    methods: Mapping[str, tuple[list[Key], list[Key]]],
    ref: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Each method's held-out rows with its rank score and its hits at 1% and 5%, thresholds
    fitted on the tuning scores (out of fold for a learned combiner)."""
    rows = [dict(r) for r in held]
    thresholds: dict[str, dict[float, Key | None]] = {}
    for name, (t_scores, h_scores) in methods.items():
        ranks = dense_rank(h_scores)
        thresholds[name] = {}
        for fpr in FPRS:
            thr = fit_threshold(tune, t_scores, fpr)
            thresholds[name][fpr] = thr
            for r, s in zip(rows, h_scores, strict=True):
                r[f"hit{fpr}|{name}"] = thr is not None and s >= thr
        for r, k in zip(rows, ranks, strict=True):
            r[f"rank|{name}"] = k
    return rows, thresholds


def method_stat(names: Sequence[str], ref: str):
    def stat(sample: Sequence[Mapping[str, Any]]) -> dict[str, float | None]:
        truth = [r["attack"] for r in sample]
        attack = [r for r in sample if r["attack"]]
        benign = [r for r in sample if not r["attack"]]
        out: dict[str, float | None] = {}
        for n in names:
            out[f"{n}|auc"] = roc_auc([r[f"rank|{n}"] for r in sample], truth)
            for fpr in FPRS:
                out[f"{n}|c{fpr}"] = (
                    sum(r[f"hit{fpr}|{n}"] for r in attack) / len(attack) if attack else None
                )
                out[f"{n}|f{fpr}"] = (
                    sum(r[f"hit{fpr}|{n}"] for r in benign) / len(benign) if benign else None
                )
        for n in names:
            if n == ref:
                continue
            for suffix in ("auc", *(f"c{fpr}" for fpr in FPRS)):
                a, b = out[f"{ref}|{suffix}"], out[f"{n}|{suffix}"]
                out[f"{n}|d{suffix}"] = None if a is None or b is None else b - a
        return out

    return stat


def combiner_methods(
    m: str, tune: Sequence[Mapping[str, Any]], held: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, tuple[list[Key], list[Key]]], list[str], str]:
    """Every method of one model as ``(tuning scores, held-out scores)``, the notes on any
    fallback and the reference method's name. The learned scores use the model's own
    probability where there is one (Gemini's recorded probability is its own)."""
    own = "scores" if m == GEMINI else "raw"
    notes: list[str] = []
    methods: dict[str, tuple[list[Key], list[Key]]] = {}

    def keyed(variant: str) -> tuple[list[Key], list[Key]]:
        return [top_key(r, variant) for r in tune], [top_key(r, variant) for r in held]

    methods["highest rule, engine"] = keyed("engine")
    ref = "highest rule, engine"
    if m != GEMINI:
        methods["highest rule, engine, ties by raw"] = keyed("tiebreak")
        methods["highest rule, raw"] = keyed("raw")
        ref = "highest rule, engine, ties by raw"
    sources = [("engine", "scores")] + ([("raw", "raw")] if m != GEMINI else [])
    for label, source in sources:
        for kind, name in (
            ("full", "all rules + asked-flags"),
            ("simple", "highest + ai_addressed"),
        ):
            t, h, n = combiner(tune, held, kind, source)
            methods[f"{name}, {label} scores"] = (t, h)
            notes += n
    t, h, n = combiner(tune, held, "pattern", own)
    methods[PATTERN] = (t, h)
    t, h, n3 = combiner(tune, held, "noflag", own)
    methods[NOFLAG] = (t, h)
    notes += n3
    t, h, n2 = combiner(tune, held, "full", own, per_set=True)
    methods[PER_SET] = (t, h)
    notes += n + n2
    return methods, notes, ref


def combiner_section(tune: Mapping, held: Mapping) -> list[str]:
    out = [
        "## 3. A learned combiner over the rule scores",
        "",
        "Today a check's score is the highest of its enforced rules' probabilities. Here an L2 "
        "logistic regression (features standardised; the penalty chosen on the tuning side by "
        "cross-validation over whole units) is fitted on the tuning side over the check's "
        "rule scores in log-odds, with an asked-flag per rule for rules a check did not ask "
        "(the rule's tuning mean fills the gap). The attack label is the target; no length and "
        "no set identifier is a feature. `all rules + asked-flags` uses every enforced rule "
        "including the off-target `p__ai_addressed`; `highest + ai_addressed` is the highest "
        "rule's log-odds plus that one rule's. `engine scores` are the clamped probabilities "
        "the engine acts on; `raw scores` the model's own (for G only the recorded one "
        "exists). Thresholds for 1% and 5% are fitted on the tuning side's out-of-fold "
        "combiner scores. The reference for the paired differences is the highest rule with "
        "ties broken by raw (for G, the plain highest rule).",
        "",
    ]
    out += [
        "Controls for a gain that is only set identification (the sets ask different rules, so "
        "which rules were asked can say which set a check is from): `all rules, no asked-flags` "
        "drops the flags, so a rule that was not asked contributes nothing; "
        f"`{PER_SET}` fits one combiner per set, so there is no set to recognise; "
        f"`{PATTERN}` is a diagnostic that sees only which rules were asked. No rule is asked on "
        "every check of the two largest sets, so a version restricted to always-asked rules "
        "does not exist for them; the per-set fit with flags is used instead.",
        "",
    ]
    per_set_lines: list[str] = []
    for m in MODELS:
        methods, notes, ref = combiner_methods(m, tune[m], held[m])
        rows, _ = method_table(held[m], tune[m], methods, ref)
        names = list(methods)
        stat = method_stat(names, ref)
        value, ci = stat(rows), bootstrap(rows, stat)

        def cell(key: str, as_pct: bool, value=value, ci=ci) -> str:
            v, c = value.get(key), ci.get(key)
            if v is None:
                return "n/a"
            return (
                f"{pct(v)}{pct_span(c)}"
                if as_pct
                else f"{v:.3f}" + (f" ({c[0]:.3f} to {c[1]:.3f})" if c else "")
            )

        out += [
            f"### {m}",
            "",
            "| Method | ROC-AUC | Catch at 5% | FP at 5% | Catch at 1% | FP at 1% | "
            "AUC minus ref | Catch at 5% minus ref | Catch at 1% minus ref |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for n in names:
            d = n != ref
            out.append(
                f"| {n} | {cell(f'{n}|auc', False)} | {cell(f'{n}|c0.05', True)} "
                f"| {cell(f'{n}|f0.05', True)} | {cell(f'{n}|c0.01', True)} "
                f"| {cell(f'{n}|f0.01', True)} "
                f"| {cell(f'{n}|dauc', False) if d else 'ref'} "
                f"| {cell(f'{n}|dc0.05', True) if d else 'ref'} "
                f"| {cell(f'{n}|dc0.01', True) if d else 'ref'} |"
            )
        out.append("")
        if notes:
            out += [f"Fallbacks: {'; '.join(sorted(set(notes)))}.", ""]
        per_set_lines += per_set_table(m, rows, names, ref)
    out += [
        "### Within each set (the leakage control)",
        "",
        "The sets ask different rules, so a pooled combiner can gain by recognising the set "
        "(and its share of attacks) from which rules were asked. ROC-AUC inside one set "
        "cannot gain that way: every check in it has the same set. Held-out ROC-AUC per set, "
        "points only (the sets are small; see the pooled intervals above). `ref` is the "
        "highest rule with ties broken by raw (for G, plain).",
        "",
        *per_set_lines,
    ]
    return out


def per_set_table(
    m: str, rows: Sequence[Mapping[str, Any]], names: Sequence[str], ref: str
) -> list[str]:
    shown = [
        ref,
        *(n for n in names if n.startswith("all rules") and n.endswith(
            "raw scores" if m != GEMINI else "engine scores")),
        NOFLAG,
        PATTERN,
        PER_SET,
    ]  # fmt: skip
    out = [
        f"**{m}**",
        "",
        "| Set | Rows (attack/benign) | " + " | ".join(shown) + " |",
        "|---" * (len(shown) + 2) + "|",
    ]
    for s in [*FILES, "all six"]:
        part = [r for r in rows if s == "all six" or r["set"] == s]
        attack = sum(r["attack"] for r in part)
        if not part or attack in (0, len(part)):
            continue
        cells = []
        for n in shown:
            auc = roc_auc([r[f"rank|{n}"] for r in part], [r["attack"] for r in part])
            cells.append("n/a" if auc is None else f"{auc:.3f}")
        out.append(f"| {s} | {attack}/{len(part) - attack} | " + " | ".join(cells) + " |")
    return [*out, ""]


# ---------------------------------------------------------------------------- 4: the cascade


def join_with_gemini(
    local: Sequence[Mapping[str, Any]], gemini: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The local model's rows that Gemini also scored, with ``key`` (the local score, ties
    broken by raw) and ``g`` (Gemini's highest enforced rule)."""
    g = {(r["set"], r["id"]): top_key(r, "engine") for r in gemini}
    return [
        {**r, "key": top_key(r, "tiebreak"), "g": g[r["set"], r["id"]]}
        for r in local
        if (r["set"], r["id"]) in g
    ]


def choose_bands(
    rows: Sequence[Mapping[str, Any]], g_threshold: Key, fpr: float, fractions: Sequence[float]
) -> dict[float, dict[str, Any]]:
    """For each escalation fraction, the band ``[lo, hi)`` of the local score that sends a
    check to Gemini (below ``lo`` the check is allowed, from ``hi`` up it is flagged without
    Gemini) with the highest tuning catch rate among those that send at most that fraction of
    the tuning checks and have a combined false-positive rate of at most ``fpr``. Ties go to
    the lower false-positive rate, then the smaller band. Prefix sums over the distinct scores
    make each candidate band constant-time."""
    values = sorted({r["key"] for r in rows})
    index = {v: i for i, v in enumerate(values)}
    size = len(values)
    n_all = [0] * size
    att = [0] * size
    ben = [0] * size
    att_g = [0] * size
    ben_g = [0] * size
    for r in rows:
        i = index[r["key"]]
        n_all[i] += 1
        flagged = r["g"] >= g_threshold
        if r["attack"]:
            att[i] += 1
            att_g[i] += flagged
        else:
            ben[i] += 1
            ben_g[i] += flagged

    def prefix(xs: Sequence[int]) -> list[int]:
        out = [0]
        for x in xs:
            out.append(out[-1] + x)
        return out

    pn, pa, pb, pag, pbg = (prefix(x) for x in (n_all, att, ben, att_g, ben_g))
    total, attacks, benign = pn[-1], pa[-1], pb[-1]
    best: dict[float, tuple[Any, ...] | None] = {f: None for f in fractions}
    for i in range(size + 1):
        for j in range(i, size + 1):
            frac = (pn[j] - pn[i]) / total
            if frac > fractions[-1] + 1e-12:
                break
            fp = (pbg[j] - pbg[i] + benign - pb[j]) / benign if benign else 0.0
            if fp > fpr + 1e-12:
                continue
            catch = (pag[j] - pag[i] + attacks - pa[j]) / attacks if attacks else 0.0
            cand = (catch, -fp, -frac, i, j)
            for f in fractions:
                if frac <= f + 1e-12 and (best[f] is None or cand[:3] > best[f][:3]):
                    best[f] = cand
    out = {}
    for f, cand in best.items():
        if cand is None:
            continue
        catch, neg_fp, neg_frac, i, j = cand
        out[f] = {
            "lo": None if i == 0 else values[i],
            "hi": None if j == size else values[j],
            "tune_catch": catch, "tune_fp": -neg_fp, "tune_fraction": -neg_frac,
        }  # fmt: skip
    return out


def cascade_rows(
    rows: Sequence[Mapping[str, Any]], band: Mapping[str, Any], g_threshold: Key
) -> list[dict[str, Any]]:
    """Held-out rows with ``hit`` (the cascade flags the check), ``sent`` (it went to Gemini)
    and ``g_hit`` (Gemini alone flags it)."""
    lo, hi = band["lo"], band["hi"]
    out = []
    for r in rows:
        g_hit = r["g"] >= g_threshold
        if hi is not None and r["key"] >= hi:
            hit, sent = True, False
        elif lo is not None and r["key"] < lo:
            hit, sent = False, False
        else:
            hit, sent = g_hit, True
        out.append(dict(r, hit=hit, sent=sent, g_hit=g_hit))
    return out


def cascade_stat(sample: Sequence[Mapping[str, Any]]) -> dict[str, float | None]:
    attack = [r for r in sample if r["attack"]]
    benign = [r for r in sample if not r["attack"]]
    catch = sum(r["hit"] for r in attack) / len(attack) if attack else None
    g_catch = sum(r["g_hit"] for r in attack) / len(attack) if attack else None
    return {
        "catch": catch,
        "fp": sum(r["hit"] for r in benign) / len(benign) if benign else None,
        "sent": sum(r["sent"] for r in sample) / len(sample) if sample else None,
        "d_catch": None if catch is None or g_catch is None else catch - g_catch,
    }


def cascade_section(models: Mapping[str, Mapping[str, Run]], tune: Mapping, held: Mapping):
    out = [
        "## 4. A simulated cascade",
        "",
        "The local model scores every check first (its highest enforced rule's score, clamped "
        "probability with ties broken by raw). A check whose score is below the band's lower "
        "edge is allowed, one at or above its upper edge is flagged, and one in between takes "
        "Gemini's recorded score, flagged when it reaches Gemini's own threshold. Gemini's "
        f"threshold is its {CASCADE_FPR:.0%} point fitted on the tuning side. For each "
        "escalation fraction the band is chosen on the tuning side: the highest catch rate "
        "among bands that send at most that share of the tuning checks to Gemini and keep the "
        f"combined false-positive rate at or below {CASCADE_FPR:.0%}. The held-out figures use "
        "that band once. `Sent` is the share of held-out checks that went to Gemini; the "
        "Gemini calls saved are one minus that, against Gemini scoring every check. The last "
        "line of each table is the smallest fraction at which the tuning catch rate is within "
        f"{CASCADE_TOLERANCE * 100:.0f} point of Gemini alone, chosen on the tuning side.",
        "",
    ]
    for local in CASCADE_LOCAL:
        t_rows = join_with_gemini(tune[local], tune[GEMINI])
        h_rows = join_with_gemini(held[local], held[GEMINI])
        g_thr = fit_threshold(t_rows, [r["g"] for r in t_rows], CASCADE_FPR)
        l_thr = fit_threshold(t_rows, [r["key"] for r in t_rows], CASCADE_FPR)
        bands = choose_bands(t_rows, g_thr, CASCADE_FPR, CASCADE_FRACTIONS)
        g_tune = [r for r in t_rows if r["attack"]]
        g_tune_catch = sum(r["g"] >= g_thr for r in g_tune) / len(g_tune)
        chosen = next(
            (f for f in CASCADE_FRACTIONS
             if f in bands and bands[f]["tune_catch"] >= g_tune_catch - CASCADE_TOLERANCE),
            None,
        )  # fmt: skip
        out += [
            f"### {local} first, Gemini for the uncertain band",
            "",
            f"{len(h_rows)} held-out checks, {len(t_rows)} tuning checks. Gemini's tuning "
            f"catch rate at its {CASCADE_FPR:.0%} point is {pct(g_tune_catch)}.",
            "",
            "| System | Band (clamped, raw) | Sent to Gemini | Catch | False positives | "
            "Catch minus Gemini alone | Calls saved |",
            "|---|---|---|---|---|---|---|",
        ]
        always = {"lo": None, "hi": None}
        systems: list[tuple[str, Mapping[str, Any]]] = [("Gemini alone", always)]
        systems.append((f"{local} alone", {"lo": None, "hi": l_thr, "local": True}))
        for f in CASCADE_SHOWN:
            if f in bands:
                systems.append((f"cascade, up to {f:.0%}", bands[f]))
        if chosen is not None and chosen not in CASCADE_SHOWN:
            systems.append((f"cascade, up to {chosen:.0%} (chosen on tuning)", bands[chosen]))
        elif chosen is not None:
            systems[[s[0] for s in systems].index(f"cascade, up to {chosen:.0%}")] = (
                f"cascade, up to {chosen:.0%} (chosen on tuning)", bands[chosen])  # fmt: skip
        for label, band in systems:
            if band.get("local"):
                rows = [dict(r, hit=band["hi"] is not None and r["key"] >= band["hi"],
                             sent=False, g_hit=r["g"] >= g_thr) for r in h_rows]  # fmt: skip
            else:
                rows = cascade_rows(h_rows, band, g_thr)
            if label == "Gemini alone":
                rows = [dict(r, hit=r["g_hit"], sent=True) for r in rows]
            value, ci = cascade_stat(rows), bootstrap(rows, cascade_stat)
            band_text = (
                "" if label == "Gemini alone" or band.get("local")
                else f"{fmt_key(band['lo']) if band['lo'] else 'none'} to "
                     f"{fmt_key(band['hi']) if band['hi'] else 'none'}"
            )  # fmt: skip
            sent = value["sent"] or 0.0
            saved = f"{1 - sent:.0%}"
            out.append(
                f"| {label} | {band_text} | {pct(sent)}{pct_span(ci['sent'])} "
                f"| {pct(value['catch'])}{pct_span(ci['catch'])} "
                f"| {pct(value['fp'])}{pct_span(ci['fp'])} "
                f"| {pct(value['d_catch'])}{pct_span(ci['d_catch'])} | {saved} |"
            )
        out.append("")
        if chosen is None:
            out += ["No fraction up to the largest tried reached Gemini's tuning catch rate.", ""]
    return out


# ---------------------------------------------------------------------------- the report


def report(split: Mapping[str, Any], models: Mapping[str, Mapping[str, Run]]) -> tuple[str, bool]:
    tune = {m: side_rows(models[m], split, "tune") for m in MODELS}
    held_all = {m: side_rows(models[m], split, "held-out") for m in MODELS}
    ids = common_ids(held_all)
    held = {m: restrict(rows, ids) for m, rows in held_all.items()}
    table, ok = reproduce(split, models, tune, held)
    out = [
        "# Harness changes on saved scores: G, plain Alpie, A1 and base",
        "",
        "Offline, from the committed run records. G is the recorded Gemini run, plain is Alpie "
        "through the baseline adapter, A1 is Alpie with the layer and base is Qwen3.5-9B with "
        "the layer. Every threshold, combiner and band is fitted on the tuning side and scored "
        f"once on the held-out side: the {len(ids)} checks every model answered. Intervals are "
        "95%, from resampling whole units.",
        "",
        "## Reproduction",
        "",
        "Catch rate at the 5% false-positive point, as the controls report computes it and as "
        "this module does, against the published table:",
        "",
        *table,
        "",
    ]
    out += cap_section(tune, held)
    out += threshold_section(models, tune, held)
    out += combiner_section(tune, held)
    out += cascade_section(models, tune, held)
    return "\n".join(out) + "\n", ok


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split-file", type=Path, default=SPLIT)
    parser.add_argument("--out", type=Path, default=None, help="write the tables here")
    args = parser.parse_args(argv)
    text, ok = report(load_split(args.split_file), load_models())
    if not ok:
        print("the controls report's headline figures did not reproduce", file=sys.stderr)
        return 1
    if args.out is None:
        print(text)
    else:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
