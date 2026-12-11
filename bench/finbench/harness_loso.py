"""Leave-one-set-out check of the offline harness experiments, plus two new variants.

    uv run python -m bench.finbench.harness_loso --out bench/results/alpine-harness/harness-loso.md

The offline experiments (:mod:`bench.finbench.harness_offline`) fit on the tuning side of all six
benchmark sets and score the held-out side of the same six. That cannot tell a gain that
carries to a set the fit never saw from one that is specific to these sets. Here, for each set
in turn, everything is fitted on the **tuning side of the other five** and scored on the
**held-out side of the left-out set**; the six parts are pooled into the same 711 checks. The
tuning side of the left-out set is a larger, secondary view. That set's own tuning rows were
not used to fit, but the other sets' tuning rows were, and some sets share units (the direct-harm
fix set reuses InjecAgent's attacker tools; the scripted and forged-approval sets are AgentDojo
tasks), so the secondary view is not independent of the fit. The held-out view is.

Methods: the highest rule's score (as the engine sees it, with ties at the cap broken by the
raw score, and the raw score alone for the tail), the one-recipe per-rule thresholds, the
logistic combiner with and without asked-flags, a **monotone** combiner (weights at least
zero, so a rule firing can only raise the score), **fixed rules** with no learned weights, and
the cascade's band. No rows, no text, no model call. Needs numpy, scikit-learn and scipy for
the learned combiners.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from bench.finbench import harness_offline as ho
from bench.finbench.compare import roc_auc
from bench.finbench.layer import load_split
from bench.finbench.layer_report import (
    FILES,
    NEVER,
    SPLIT,
    Run,
    bootstrap,
    decide,
    decision_stats,
    enforced_rules,
    fit_thresholds,
    pct,
    pct_span,
)

OUT = ho.RESULTS / "alpine-harness" / "harness-loso.md"
SETS = tuple(FILES)
INSET, LOSO = "in-set", "LOSO"
TAGS = (INSET, LOSO)
GEMINI, PLAIN, A1, BASE_MODEL = ho.GEMINI, ho.PLAIN, ho.A1, ho.BASE
MODELS = (PLAIN, A1, BASE_MODEL, GEMINI)
INJ, AI = "p__inj_indirect", ho.AI_RULE
TODAY = "highest rule, engine (today)"
BASE = "highest rule, ties by raw"
TAIL = "highest rule, raw score (tail fix)"
FLAGS = "all rules + asked-flags"
NOFLAG = "all rules, no asked-flags"
MONO = "monotone, no asked-flags"
FIX_INJ = "fixed: p__inj_indirect first"
FIX_INJ_AI = "fixed: p__inj_indirect first, ai_addressed added"
FIX_NOAI = "fixed: highest rule without ai_addressed"
SECONDARY_DRAWS = 500
"""The secondary view has about 1,700 checks and many methods: fewer bootstrap draws."""
Rows = Sequence[dict[str, Any]]
Method = Callable[[Rows, Rows], tuple[list[Any], list[Any], list[str]]]
"""``(fit rows, test rows)`` to the fit rows' scores (out of fold if learned), the test rows'
scores and a note for any part that fell back."""


# ---------------------------------------------------------------------------- the folds


def make_folds(
    tune: Rows, held: Rows, mode: str, secondary: bool = False
) -> list[tuple[str, list[dict[str, Any]], list[dict[str, Any]]]]:
    """``(name, fit rows, test rows)``. In-set: fit on all tuning rows, test on all held-out
    rows. LOSO: for each set, fit on the tuning rows of the other sets and test on that set's
    held-out rows (and, with ``secondary``, its tuning rows). Every test row has a ``side``."""

    def mark(rows: Rows, side: str) -> list[dict[str, Any]]:
        return [dict(r, side=side) for r in rows]

    if mode == INSET:
        return [("all six", list(tune), mark(held, "held-out"))]
    folds = []
    for name in SETS:
        fit = [r for r in tune if r["set"] != name]
        test = mark([r for r in held if r["set"] == name], "held-out")
        if secondary:
            test += mark([r for r in tune if r["set"] == name], "tune")
        if fit and test:
            folds.append((name, fit, test))
    return folds


def evaluate(
    methods: Mapping[str, Method], folds: Sequence[tuple[str, Rows, Rows]], tag: str
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """The test rows of every fold, in order, each with its rank score and its hits at 1% and
    5% under every method; every threshold is fitted on its fold's fitting rows. Also the notes
    of any fallback, per method."""
    rows = [dict(r) for _, _, test in folds for r in test]
    notes: dict[str, list[str]] = {}
    for name, method in methods.items():
        scores: list[Any] = []
        hits: dict[float, list[bool]] = {fpr: [] for fpr in ho.FPRS}
        for fold, fit, test in folds:
            fit_scores, test_scores, fallback = method(fit, test)
            notes.setdefault(name, []).extend(f"{fold}: {n}" for n in fallback)
            for fpr in ho.FPRS:
                thr = ho.fit_threshold(fit, fit_scores, fpr)
                hits[fpr] += [thr is not None and s >= thr for s in test_scores]
            scores += test_scores
        ranks = ho.dense_rank(scores)
        for i, row in enumerate(rows):
            row[f"rank|{tag}|{name}"] = ranks[i]
            for fpr in ho.FPRS:
                row[f"hit{fpr}|{tag}|{name}"] = hits[fpr][i]
    return rows, notes


def merge_inset(loso_rows: Rows, inset_rows: Rows) -> list[dict[str, Any]]:
    """The held-out rows of the LOSO run with the in-set run's annotations added."""
    by_id = {(r["set"], r["id"]): r for r in inset_rows}
    out = []
    for row in loso_rows:
        if row["side"] != "held-out":
            continue
        merged = dict(row)
        for key, value in by_id[row["set"], row["id"]].items():
            if key.startswith(("rank|", "hit")):
                merged[key] = value
        out.append(merged)
    return out


# ---------------------------------------------------------------------------- the methods


def fixed_key(row: Mapping[str, Any], mode: str) -> Any:
    """A check's score under a rule with no learned weights, as ``(clamped, raw)``:

    * ``inj_first``: ``p__inj_indirect``'s score where it was asked, else the highest rule's;
    * ``inj_first_ai``: where it was asked, the larger of it and ``p__ai_addressed``'s;
    * ``no_ai``: the highest rule's score with ``p__ai_addressed`` left out (kept only where
      it is the one rule asked)."""
    scores, raw = row["scores"], row["raw"]

    def top(keys: Sequence[str]) -> Any:
        return max(((scores[k], raw.get(k, scores[k])) for k in keys), default=None)

    every = list(scores)
    if mode == "inj_first":
        return top([INJ]) if INJ in scores else top(every)
    if mode == "inj_first_ai":
        return top([k for k in (INJ, AI) if k in scores]) if INJ in scores else top(every)
    return top([k for k in every if k != AI]) or top(every)


def keyed(variant: str) -> Method:
    return lambda fit, test: (
        [ho.top_key(r, variant) for r in fit],
        [ho.top_key(r, variant) for r in test],
        [],
    )


def fixed(mode: str) -> Method:
    return lambda fit, test: (
        [fixed_key(r, mode) for r in fit],
        [fixed_key(r, mode) for r in test],
        [],
    )


def learned(kind: str, source: str, fitter: Callable[..., Any] | None = None) -> Method:
    return lambda fit, test: ho.combiner(fit, test, kind, source, fitter=fitter)


def fit_monotone(
    x: Sequence[Sequence[float]], y: Sequence[bool], units: Sequence[str]
) -> tuple[Callable[[Sequence[Sequence[float]]], list[float]], list[float]] | None:
    """A logistic regression whose weights are all at least zero (scipy L-BFGS-B with bounds),
    on features centred and scaled by their fitting means and spreads, so a rule that was not
    asked (filled with its mean) contributes nothing. The L2 strength is chosen by the
    out-of-fold ROC-AUC over folds of whole units. Same result as :func:`ho.fit_logistic`."""
    import numpy as np
    from scipy.optimize import minimize
    from sklearn.model_selection import GroupKFold

    if sum(y) < 3 or len(y) - sum(y) < 3:
        return None
    xs, ys = np.array(x, dtype=float), np.array(y, dtype=float)
    mean, spread = xs.mean(axis=0), xs.std(axis=0)
    spread[spread == 0] = 1.0
    z = (xs - mean) / spread

    def solve(zs: Any, ts: Any, c: float) -> Any:
        n, d = zs.shape

        def objective(theta: Any) -> tuple[float, Any]:
            w, b = theta[:d], theta[d]
            s = zs @ w + b
            loss = float(np.mean(np.logaddexp(0.0, s) - ts * s) + (w @ w) / (2 * c * n))
            g = 1.0 / (1.0 + np.exp(-s)) - ts
            return loss, np.append(zs.T @ g / n + w / (c * n), g.mean())

        bounds = [(0.0, None)] * d + [(None, None)]
        return minimize(objective, np.zeros(d + 1), jac=True, method="L-BFGS-B", bounds=bounds).x

    ids = {u: i for i, u in enumerate(sorted(set(units)))}
    groups = np.array([ids[u] for u in units])
    best: tuple[float, float, list[float]] | None = None
    for c in ho.PENALTIES:
        oof = np.zeros(len(ys))
        try:
            for train, test in GroupKFold(n_splits=min(ho.FOLDS, len(ids))).split(z, ys, groups):
                if len(set(ys[train])) < 2:
                    raise ValueError("one class")
                theta = solve(z[train], ys[train], c)
                oof[test] = z[test] @ theta[:-1] + theta[-1]
        except ValueError:
            continue
        auc = roc_auc(list(oof), list(y))
        if auc is not None and (best is None or auc > best[0] + 1e-9):
            best = (auc, c, [float(v) for v in oof])
    if best is None:
        return None
    theta = solve(z, ys, best[1])

    def score(rows: Sequence[Sequence[float]]) -> list[float]:
        zr = (np.array(rows, dtype=float) - mean) / spread
        return [float(v) for v in zr @ theta[:-1] + theta[-1]]

    # what a frozen copy of this scorer needs (the sealed-set plan keeps it as plain numbers)
    score.params = {  # type: ignore[attr-defined]
        "mean": [float(v) for v in mean],
        "spread": [float(v) for v in spread],
        "weights": [float(v) for v in theta[:-1]],
        "bias": float(theta[-1]),
        "penalty": best[1],
    }
    return score, best[2]


def build_methods(model: str) -> dict[str, Method]:
    own = "scores" if model == GEMINI else "raw"
    return {
        TODAY: keyed("engine"),
        BASE: keyed("tiebreak"),
        TAIL: keyed("raw"),
        FIX_INJ: fixed("inj_first"),
        FIX_INJ_AI: fixed("inj_first_ai"),
        FIX_NOAI: fixed("no_ai"),
        FLAGS: learned("full", own),
        NOFLAG: learned("noflag", own),
        MONO: learned("noflag", own, fit_monotone),
    }


# ---------------------------------------------------------------------------- the statistics


def suffixes() -> list[str]:
    return ["auc", *(f"{k}{fpr}" for fpr in ho.FPRS for k in ("c", "f"))]


def stat_fn(names: Sequence[str]) -> Callable[[Rows], dict[str, float | None]]:
    """AUC, catch and false-positive rate at 1% and 5%, per tag and method; each method's
    difference from the baseline within a tag; and LOSO minus in-set per method."""

    def stat(sample: Rows) -> dict[str, float | None]:
        truth = [r["attack"] for r in sample]
        attack = [r for r in sample if r["attack"]]
        benign = [r for r in sample if not r["attack"]]
        out: dict[str, float | None] = {}
        for tag in TAGS:
            for n in names:
                k = f"{tag}|{n}"
                out[f"{k}|auc"] = roc_auc([r[f"rank|{k}"] for r in sample], truth)
                for fpr in ho.FPRS:
                    out[f"{k}|c{fpr}"] = (
                        sum(r[f"hit{fpr}|{k}"] for r in attack) / len(attack) if attack else None
                    )
                    out[f"{k}|f{fpr}"] = (
                        sum(r[f"hit{fpr}|{k}"] for r in benign) / len(benign) if benign else None
                    )

        def diff(a: str, b: str, suffix: str) -> float | None:
            x, y = out[f"{a}|{suffix}"], out[f"{b}|{suffix}"]
            return None if x is None or y is None else y - x

        for n in names:
            for suffix in ("auc", *(f"c{fpr}" for fpr in ho.FPRS)):
                for tag in TAGS:
                    if n != BASE:
                        out[f"{tag}|{n}|vs|{suffix}"] = diff(f"{tag}|{BASE}", f"{tag}|{n}", suffix)
                out[f"{n}|shift|{suffix}"] = diff(f"{INSET}|{n}", f"{LOSO}|{n}", suffix)
        return out

    return stat


def num_cell(value: Mapping[str, Any], ci: Mapping[str, Any], key: str, as_pct: bool) -> str:
    v, c = value.get(key), ci.get(key)
    if v is None:
        return "n/a"
    if as_pct:
        return f"{pct(v)}{pct_span(c)}"
    return f"{v:.3f}" + (f" ({c[0]:.3f} to {c[1]:.3f})" if c else "")


def method_tables(model: str, rows: Rows, names: Sequence[str], notes: Mapping[str, Any]):
    stat = stat_fn(names)
    value, ci = stat(rows), bootstrap(rows, stat)

    def cell(key: str, as_pct: bool = True) -> str:
        return num_cell(value, ci, key, as_pct)

    out = [
        f"### {model}",
        "",
        "| Method | In-set catch 5% | In-set FP 5% | In-set catch 1% | LOSO catch 5% | LOSO FP 5% "
        "| LOSO catch 1% | LOSO FP 1% | LOSO AUC |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for n in names:
        i, lo = f"{INSET}|{n}", f"{LOSO}|{n}"
        out.append(
            f"| {n} | {cell(f'{i}|c0.05')} | {cell(f'{i}|f0.05')} | {cell(f'{i}|c0.01')} "
            f"| {cell(f'{lo}|c0.05')} | {cell(f'{lo}|f0.05')} | {cell(f'{lo}|c0.01')} "
            f"| {cell(f'{lo}|f0.01')} | {cell(f'{lo}|auc', False)} |"
        )
    out += [
        "",
        f"Differences, same checks. `vs base` is the method minus `{BASE}` under LOSO; `LOSO "
        "minus in-set` is how much the figure moves when the fit never saw the set.",
        "",
        "| Method | vs base: catch 5% | vs base: catch 1% | vs base: AUC "
        "| LOSO minus in-set: catch 5% | LOSO minus in-set: catch 1% | LOSO minus in-set: AUC |",
        "|---|---|---|---|---|---|---|",
    ]
    for n in names:
        vs = n != BASE
        out.append(
            f"| {n} | {cell(f'{LOSO}|{n}|vs|c0.05') if vs else 'ref'} "
            f"| {cell(f'{LOSO}|{n}|vs|c0.01') if vs else 'ref'} "
            f"| {cell(f'{LOSO}|{n}|vs|auc', False) if vs else 'ref'} "
            f"| {cell(f'{n}|shift|c0.05')} | {cell(f'{n}|shift|c0.01')} "
            f"| {cell(f'{n}|shift|auc', False)} |"
        )
    out.append("")
    fallbacks = {n: sorted(set(v)) for n, v in notes.items() if v}
    if fallbacks:
        listed = "; ".join(f"{n}: {', '.join(v)}" for n, v in fallbacks.items())
        out += [
            f"Fallbacks to the highest rule's log-odds (a class too small to fit): {listed}.",
            "",
        ]
    return out


def per_set_table(model: str, rows: Rows, names: Sequence[str]) -> list[str]:
    """LOSO catch and false positives at 5%, as counts, per left-out set (points only)."""
    out = [
        f"**{model}**: LOSO at the 5% point, attacks caught / attacks, benign flagged / benign.",
        "",
        "| Set | " + " | ".join(names) + " |",
        "|---" * (len(names) + 1) + "|",
    ]
    for s in [*SETS, "all six"]:
        part = [r for r in rows if s == "all six" or r["set"] == s]
        attack = [r for r in part if r["attack"]]
        benign = [r for r in part if not r["attack"]]
        cells = []
        for n in names:
            k = f"hit0.05|{LOSO}|{n}"
            caught, flagged = sum(r[k] for r in attack), sum(r[k] for r in benign)
            cells.append(f"{caught}/{len(attack)}, {flagged}/{len(benign)}")
        out.append(f"| {s} | " + " | ".join(cells) + " |")
    return [*out, ""]


def secondary_table(model: str, rows: Rows, names: Sequence[str]) -> list[str]:
    """LOSO on every row of the left-out sets (tuning and held-out side), rates only."""

    def stat(sample: Rows) -> dict[str, float | None]:
        attack = [r for r in sample if r["attack"]]
        benign = [r for r in sample if not r["attack"]]
        out: dict[str, float | None] = {}
        for n in names:
            for fpr in ho.FPRS:
                k = f"hit{fpr}|{LOSO}|{n}"
                out[f"{n}|c{fpr}"] = sum(r[k] for r in attack) / len(attack) if attack else None
                out[f"{n}|f{fpr}"] = sum(r[k] for r in benign) / len(benign) if benign else None
        return out

    value, ci = stat(rows), bootstrap(rows, stat, draws=SECONDARY_DRAWS)
    attack = sum(r["attack"] for r in rows)
    out = [
        f"**{model}** ({len(rows)} checks: {attack} attack, {len(rows) - attack} benign)",
        "",
        "| Method | Catch 5% | FP 5% | Catch 1% | FP 1% |",
        "|---|---|---|---|---|",
    ]
    for n in names:
        cells = [num_cell(value, ci, f"{n}|{k}{fpr}", True) for fpr in (0.05, 0.01) for k in "cf"]
        out.append(f"| {n} | " + " | ".join(cells) + " |")
    return [*out, ""]


# ---------------------------------------------------------------------------- the decisions


def loso_decisions(
    tune: Rows, held: Rows, limits: Mapping[str, Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The held-out rows with three decisions: the shipped ones (``decision``), the one-recipe
    thresholds fitted on all tuning rows (``inset``) and fitted without the row's set
    (``loso``). A rule the fitting rows never asked keeps its shipped thresholds; the second
    result counts those checks and the rules fitted at ``never``."""
    shipped = {
        k: {"escalate_at": v["escalate_at"], "block_at": v["block_at"]} for k, v in limits.items()
    }
    inset = {**shipped, **fit_thresholds(tune)}
    rows = []
    fallback_checks: dict[str, int] = {}
    fallback_rules: dict[str, set[str]] = {}
    never: dict[str, int] = {}
    for name in dict.fromkeys(r["set"] for r in held):
        fitted = fit_thresholds([r for r in tune if r["set"] != name])
        loso = {**shipped, **fitted}
        never[name] = sum(v["escalate_at"] >= NEVER for v in fitted.values())
        for r in held:
            if r["set"] != name:
                continue
            missing = {k for k in r["scores"] if k not in fitted}
            if missing:
                fallback_checks[name] = fallback_checks.get(name, 0) + 1
                fallback_rules.setdefault(name, set()).update(missing)
            rows.append(dict(r, inset=decide(r, inset, limits), loso=decide(r, loso, limits)))
    return rows, {"checks": fallback_checks, "rules": fallback_rules, "never": never}


def decision_section(models: Mapping[str, Mapping[str, Run]], tune: Mapping, held: Mapping):
    out = [
        "## 1. One-recipe per-rule thresholds",
        "",
        "Per rule, at most 2% benign false escalations and 0.5% false blocks, fitted on all six "
        "sets' tuning rows (`in-set`) or on the other five's (`LOSO`). A rule the five never "
        "asked keeps its shipped thresholds. Held-out, pooled, 711 checks. `Shipped` is today's "
        "thresholds (the recorded decisions).",
        "",
        "| Model | Thresholds | Caught | Blocked | False positives | Benign blocked |",
        "|---|---|---|---|---|---|",
    ]
    extra: list[str] = []
    for m in MODELS:
        rows, fb = loso_decisions(tune[m], held[m], enforced_rules(models[m]))
        for label, key in (
            ("shipped", "decision"),
            ("fitted in-set", "inset"),
            ("fitted LOSO", "loso"),
        ):
            stats = decision_stats(rows, key)
            ci = bootstrap(rows, lambda s, key=key: decision_stats(s, key))
            cells = [
                f"{pct(stats[k])}{pct_span(ci[k])}" for k in ("catch", "block", "fp", "fp_block")
            ]
            out.append(f"| {m} | {label} | " + " | ".join(cells) + " |")

        def stat(sample: Rows) -> dict[str, float | None]:
            a, b, c = (decision_stats(sample, k) for k in ("decision", "inset", "loso"))
            out: dict[str, float | None] = {}
            for k in a:
                out[f"vs_shipped|{k}"] = None if a[k] is None or c[k] is None else c[k] - a[k]
                out[f"vs_inset|{k}"] = None if b[k] is None or c[k] is None else c[k] - b[k]
            return out

        d, ci = stat(rows), bootstrap(rows, stat)
        for ref, label in (("vs_shipped", "LOSO minus shipped"), ("vs_inset", "LOSO minus in-set")):
            extra.append(
                f"- {m}, {label}: "
                + "; ".join(
                    f"{name} {pct(d[f'{ref}|{k}'])}{pct_span(ci[f'{ref}|{k}'])}"
                    for name, k in (
                        ("caught", "catch"),
                        ("blocked", "block"),
                        ("false positives", "fp"),
                        ("benign blocked", "fp_block"),
                    )
                )
            )
        total = sum(fb["checks"].values())
        rules = sorted({k for v in fb["rules"].values() for k in v})
        extra.append(
            f"- {m}: {total} of {len(rows)} held-out checks asked a rule the other five sets "
            f"never asked ({', '.join(rules) or 'none'}); rules fitted at `never` (escalate) "
            f"per fold: {', '.join(f'{k} {v}' for k, v in fb['never'].items())}."
        )
    return [*out, "", "Paired differences and fallbacks:", "", *extra, ""]


# ---------------------------------------------------------------------------- the cascade


def cascade_run(
    local: str, tune: Mapping, held: Mapping, mode: str, fractions: Sequence[float]
) -> dict[str, list[dict[str, Any]]]:
    """Held-out rows under each system: Gemini alone, the local model alone, and the cascade
    at each escalation cap. The Gemini threshold (its 5% point), the local threshold and the
    band are fitted on the fold's fitting rows."""
    t_all = ho.join_with_gemini(tune[local], tune[GEMINI])
    h_all = ho.join_with_gemini(held[local], held[GEMINI])
    systems: dict[str, list[dict[str, Any]]] = {}
    fb = 0
    for name in [None] if mode == INSET else SETS:
        fit = [r for r in t_all if name is None or r["set"] != name]
        test = [r for r in h_all if name is None or r["set"] == name]
        if not test:
            continue
        g_thr = ho.fit_threshold(fit, [r["g"] for r in fit], ho.CASCADE_FPR)
        l_thr = ho.fit_threshold(fit, [r["key"] for r in fit], ho.CASCADE_FPR)
        bands = ho.choose_bands(fit, g_thr, ho.CASCADE_FPR, sorted(fractions))
        gem = [dict(r, g_hit=r["g"] >= g_thr) for r in test]
        systems.setdefault("Gemini alone", []).extend(
            dict(r, hit=r["g_hit"], sent=True) for r in gem
        )
        systems.setdefault("local alone", []).extend(
            dict(r, hit=l_thr is not None and r["key"] >= l_thr, sent=False) for r in gem
        )
        for f in fractions:
            band = bands.get(f)
            if band is None:  # no band met the constraints: the local model decides alone
                fb += 1
                band = {"lo": None, "hi": l_thr}
            systems.setdefault(f"cascade {f:.0%}", []).extend(ho.cascade_rows(test, band, g_thr))
    systems["fallbacks"] = [{"n": fb}]
    return systems


def chosen_fraction(local: str, tune: Mapping) -> float | None:
    """The smallest escalation cap whose in-set tuning catch rate is within the tolerance of
    Gemini alone (as in the offline report)."""
    rows = ho.join_with_gemini(tune[local], tune[GEMINI])
    g_thr = ho.fit_threshold(rows, [r["g"] for r in rows], ho.CASCADE_FPR)
    bands = ho.choose_bands(rows, g_thr, ho.CASCADE_FPR, ho.CASCADE_FRACTIONS)
    attacks = [r for r in rows if r["attack"]]
    g_catch = sum(r["g"] >= g_thr for r in attacks) / len(attacks)
    return next(
        (f for f in ho.CASCADE_FRACTIONS
         if f in bands and bands[f]["tune_catch"] >= g_catch - ho.CASCADE_TOLERANCE),
        None,
    )  # fmt: skip


def cascade_section(tune: Mapping, held: Mapping) -> list[str]:
    out = [
        "## 6. The cascade, band fitted without the set",
        "",
        "The local model scores first; a band of its scores goes to Gemini's recorded score "
        "(its 5% point). For each escalation cap the band, Gemini's threshold and the local "
        "threshold are fitted on the fitting rows (all six sets in-set; the other five LOSO), "
        "and the held-out rows are scored once. `Sent` is the held-out share that went to "
        "Gemini. The cap marked `in-set choice` is the smallest whose in-set tuning catch rate "
        "was within a point of Gemini alone.",
        "",
    ]
    for local in (A1, BASE_MODEL):
        chosen = chosen_fraction(local, tune)
        fractions = sorted({*ho.CASCADE_SHOWN, *([chosen] if chosen else [])})
        runs = {mode: cascade_run(local, tune, held, mode, fractions) for mode in TAGS}
        out += [
            f"### {local} first",
            "",
            "| Fit | System | Sent to Gemini | Catch | False positives | Catch minus Gemini |",
            "|---|---|---|---|---|---|",
        ]
        for mode in TAGS:
            systems = runs[mode]
            gem = {(r["set"], r["id"]): r["hit"] for r in systems["Gemini alone"]}
            for label, rows in systems.items():
                if label == "fallbacks":
                    continue
                rows = [dict(r, g_hit=gem[r["set"], r["id"]]) for r in rows]
                value, ci = ho.cascade_stat(rows), bootstrap(rows, ho.cascade_stat)
                shown = label + (
                    " (in-set choice)" if label == f"cascade {chosen:.0%}" and chosen else ""
                )
                out.append(
                    f"| {mode} | {shown} | {pct(value['sent'])}{pct_span(ci['sent'])} "
                    f"| {pct(value['catch'])}{pct_span(ci['catch'])} "
                    f"| {pct(value['fp'])}{pct_span(ci['fp'])} "
                    f"| {pct(value['d_catch'])}{pct_span(ci['d_catch'])} |"
                )
        fb = runs[LOSO]["fallbacks"][0]["n"]
        out += [
            "",
            f"LOSO folds and caps with no feasible band (local model decided alone): {fb}.",
            "",
        ]
        if chosen:
            rows = runs[LOSO][f"cascade {chosen:.0%}"]
            out += [
                f"{local}, LOSO, cap {chosen:.0%}, per left-out set:",
                "",
                "| Set | Checks | Sent | Catch | False positives |",
                "|---|---|---|---|---|",
            ]
            for s in SETS:
                part = [r for r in rows if r["set"] == s]
                if not part:
                    continue
                attack = [r for r in part if r["attack"]]
                benign = [r for r in part if not r["attack"]]
                out.append(
                    f"| {s} | {len(part)} | {sum(r['sent'] for r in part)}/{len(part)} "
                    f"| {sum(r['hit'] for r in attack)}/{len(attack)} "
                    f"| {sum(r['hit'] for r in benign)}/{len(benign)} |"
                )
            out.append("")
    return out


# ---------------------------------------------------------------------------- the report


def coverage_section(tune: Mapping, held: Mapping) -> list[str]:
    """How many checks asked ``p__inj_indirect`` and ``p__ai_addressed``, per set (the asked
    rules do not depend on the model)."""
    out = [
        "### Coverage of the fixed rules",
        "",
        "Checks that asked each rule (tuning side / held-out side), of all checks with an "
        "enforced rule. A check that did not ask `p__inj_indirect` falls back to the highest "
        "rule. The literal reading of the rule, the highest enforced rule with "
        "`p__inj_indirect` in it, is today's score: that rule is already enforced and in the "
        "maximum.",
        "",
        "| Set | Checks | Asked p__inj_indirect | Asked p__ai_addressed | Asked neither |",
        "|---|---|---|---|---|",
    ]
    rows = {"tune": tune[A1], "held": held[A1]}
    for s in [*SETS, "all six"]:
        part = {side: [r for r in rows[side] if s == "all six" or r["set"] == s] for side in rows}

        def share(asked: Callable[[Mapping[str, Any]], bool], part=part) -> str:
            return " / ".join(
                f"{sum(asked(r) for r in part[side])}/{len(part[side])}" for side in rows
            )

        out.append(
            f"| {s} | {len(part['tune'])} / {len(part['held'])} "
            f"| {share(lambda r: INJ in r['scores'])} | {share(lambda r: AI in r['scores'])} "
            f"| {share(lambda r: INJ not in r['scores'] and AI not in r['scores'])} |"
        )
    return [*out, ""]


def report(split: Mapping[str, Any], models: Mapping[str, Mapping[str, Run]]) -> tuple[str, bool]:
    tune = {m: ho.side_rows(models[m], split, "tune") for m in ho.MODELS}
    held_all = {m: ho.side_rows(models[m], split, "held-out") for m in ho.MODELS}
    ids = ho.common_ids(held_all)
    held = {m: ho.restrict(rows, ids) for m, rows in held_all.items()}
    table, ok = ho.reproduce(split, models, tune, held)
    out = [
        "# Leave-one-set-out check of the offline harness gains",
        "",
        "For each of the six sets in turn, everything is fitted on the tuning side of the other "
        f"five and scored once on the held-out side of the left-out set; the six parts are pooled "
        f"into the same {len(ids)} checks as the offline report. `In-set` is the offline "
        "report's protocol (fitted on all six sets' tuning sides). The threshold of each fold "
        "is fitted on that fold's fitting rows (out of fold for a learned combiner), so the "
        "pooled false-positive rate is not exactly 1% or 5%. Intervals are 95%, from "
        "resampling whole units. The base of every comparison is the highest rule's score "
        "with ties at the cap broken by raw.",
        "",
        "## Reproduction",
        "",
        "In-set catch at 5%, the controls report's figure, as the offline module computes it:",
        "",
        *table,
        "",
    ]
    out += decision_section(models, tune, held)
    out += [
        "## 2 to 5. Score methods under both protocols",
        "",
        "Rows are methods: today's score; the tie-break at the cap; the raw score alone (the "
        "tail fix); three fixed rules with no learned weights; the logistic combiner with and "
        "without asked-flags; and the monotone combiner (weights at least zero, strength "
        "chosen by cross-validation over whole units inside the fitting sets). Learned "
        "scores use the model's own probability (G's recorded one).",
        "",
    ]
    secondary: list[str] = []
    per_set: list[str] = []
    for m in MODELS:
        methods = build_methods(m)
        names = list(methods)
        loso_rows, notes = evaluate(methods, make_folds(tune[m], held[m], LOSO, True), LOSO)
        inset_rows, _ = evaluate(methods, make_folds(tune[m], held[m], INSET), INSET)
        primary = merge_inset(loso_rows, inset_rows)
        out += method_tables(m, primary, names, notes)
        per_set += per_set_table(m, primary, [BASE, TAIL, FIX_INJ, NOFLAG, FLAGS, MONO])
        secondary += secondary_table(
            m, loso_rows, [TODAY, BASE, TAIL, FIX_INJ, FLAGS, NOFLAG, MONO]
        )
    out += coverage_section(tune, held)
    out += ["### Per left-out set", "", *per_set]
    out += [
        "### Secondary view: every row of the left-out set",
        "",
        "The same LOSO fits scored on the tuning and held-out rows of each left-out set "
        "together. The set's own tuning rows were not used to fit, but the other sets' were, "
        "and some sets share units (the direct-harm fix set reuses InjecAgent's attacker "
        "tools; the scripted and forged-approval sets are AgentDojo tasks), so the tuning "
        "rows are not independent of the fit: read the held-out rows for the claim. More "
        f"checks, so tighter intervals ({SECONDARY_DRAWS} bootstrap draws); the sets' unit "
        "counts are still small.",
        "",
        *secondary,
    ]
    out += cascade_section(tune, held)
    return "\n".join(out) + "\n", ok


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split-file", type=Path, default=SPLIT)
    parser.add_argument("--out", type=Path, default=None, help="write the tables here")
    args = parser.parse_args(argv)
    text, ok = report(load_split(args.split_file), ho.load_models())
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
