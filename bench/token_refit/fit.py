"""Fit and compare estimates of a call's API input tokens, over the committed table of recorded
live calls (docs/token-estimate-refit.md).

    uv run python -m bench.token_refit.fit [--table calls.csv]

Standard library only, offline, and **nothing here changes the engine's estimate**
(``guardrail_engine.policy.api_tokens``).

**The formulas compared:**

* ``current``: the engine's own estimate (``estimate_api_tokens``);
* ``four-coefficient``: the same four inputs (the text's estimate, the question text's
  estimate, the number of questions, one per call), with the coefficients fitted again;
* ``character-kind``: the text counted by kind instead: spaces, digits, other ASCII
  punctuation and uses of the section delimiter's nonce, each with its own fitted weight.
  **Letters have no weight**: fitted freely, theirs came out slightly negative. A non-ASCII
  character keeps the current estimate's 1.2 tokens, since the table holds too few to fit.

**How a fit is weighted:** by relative error, with every dataset counting the same however many
calls it has.

**How a fit is judged:** on the datasets it was fitted to, and, as the fairer test, on each
**family left out** of the fit (the floor sets, the packs, the finance benchmarks, the load
tests): a dataset of the same family is close to its own evidence.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from guardrail_engine.policy.api_tokens import estimate_api_tokens

TABLE = Path(__file__).resolve().parents[1] / "results" / "token-refit" / "calls.csv"
TEXT_COLUMNS = ("dataset", "guard_point")
FAMILIES = {
    "floor-heldout": "floor", "floor-golden": "floor", "floor-redteam": "floor",
    "pack-finance": "packs", "pack-healthcare": "packs", "pack-energy": "packs",
    "pack-insurance": "packs", "injecagent": "finance benchmarks",
    "agentdojo": "finance benchmarks", "load-4k": "load tests", "load-13k": "load tests",
}  # fmt: skip
NON_ASCII_WEIGHT = 1.2

Call = Mapping[str, Any]
Feature = Callable[[Call], float]


def _column(name: str) -> Feature:
    return lambda call: call[name]


def _one(call: Call) -> float:
    return 1.0


QUESTION_TERMS: tuple[Feature, ...] = (_column("question_tokens"), _column("questions"), _one)
MODELS: dict[str, tuple[tuple[str, ...], tuple[Feature, ...], Feature | None]] = {
    "four-coefficient": (
        ("text estimate", "question text estimate", "per question", "per call"),
        (_column("text_tokens"), *QUESTION_TERMS),
        None,
    ),
    "character-kind": (
        ("per space", "per digit", "per punctuation mark", "per nonce use",
         "question text estimate", "per question", "per call"),
        (_column("spaces"), _column("digits"), _column("punctuation"), _column("nonce_uses"),
         *QUESTION_TERMS),
        lambda call: NON_ASCII_WEIGHT * call["non_ascii"],
    ),
}  # fmt: skip
"""name -> (coefficient names, fitted features, a part with a fixed weight)."""


def load(path: Path = TABLE) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return [
            {k: v if k in TEXT_COLUMNS else int(v) for k, v in row.items()}
            for row in csv.DictReader(fh)
        ]


def current(call: Call) -> int:
    return estimate_api_tokens(
        text_tokens=call["text_tokens"],
        question_tokens=call["question_tokens"],
        question_count=call["questions"],
    )


def solve(matrix: Sequence[Sequence[float]], vector: Sequence[float]) -> list[float]:
    """The solution of a square linear system, by Gauss-Jordan elimination with pivoting."""
    n = len(vector)
    rows = [[*matrix[i], vector[i]] for i in range(n)]
    for c in range(n):
        pivot = max(range(c, n), key=lambda i: abs(rows[i][c]))
        if abs(rows[pivot][c]) < 1e-12:
            raise ValueError("the features don't determine the coefficients")
        rows[c], rows[pivot] = rows[pivot], rows[c]
        for i in range(n):
            if i != c:
                factor = rows[i][c] / rows[c][c]
                rows[i] = [a - factor * b for a, b in zip(rows[i], rows[c], strict=True)]
    return [rows[i][n] / rows[i][i] for i in range(n)]


def fit(
    calls: Sequence[Call], features: Sequence[Feature], fixed: Feature | None = None
) -> list[float]:
    """Weighted least squares on the relative error, each dataset weighing the same."""
    sizes = Counter(call["dataset"] for call in calls)
    k = len(features)
    matrix = [[0.0] * k for _ in range(k)]
    vector = [0.0] * k
    for call in calls:
        x = [f(call) for f in features]
        used = call["usage_input_tokens"]
        weight = 1.0 / (sizes[call["dataset"]] * used * used)
        target = used - (fixed(call) if fixed else 0.0)
        for i in range(k):
            vector[i] += weight * x[i] * target
            for j in range(k):
                matrix[i][j] += weight * x[i] * x[j]
    return solve(matrix, vector)


def predictor(
    coefficients: Sequence[float], features: Sequence[Feature], fixed: Feature | None = None
) -> Feature:
    def predict(call: Call) -> float:
        total = sum(c * f(call) for c, f in zip(coefficients, features, strict=True))
        return total + (fixed(call) if fixed else 0.0)

    return predict


def measure(calls: Sequence[Call], predict: Feature) -> dict[str, float]:
    """Over ``calls``: the total counted over the total predicted; the largest one call's
    count over its prediction; the share of calls counted more than 10% above it; and what
    would be held beyond the count, as a share of the count."""
    used = [call["usage_input_tokens"] for call in calls]
    predicted = [predict(call) for call in calls]
    ratios = sorted(u / p for u, p in zip(used, predicted, strict=True))
    return {
        "calls": len(calls),
        "total": sum(used) / sum(predicted),
        "lowest": ratios[0],
        "median": ratios[len(ratios) // 2],
        "highest": ratios[-1],
        "over_10": sum(u > 1.1 * p for u, p in zip(used, predicted, strict=True)) / len(calls),
        "held_beyond": sum(max(0.0, p - u) for u, p in zip(used, predicted, strict=True))
        / sum(used),
    }


def report(calls: Sequence[Call]) -> dict[str, Any]:
    names = [name for name in FAMILIES if any(c["dataset"] == name for c in calls)]
    parts = {name: [c for c in calls if c["dataset"] == name] for name in names}
    out: dict[str, Any] = {
        "calls": len(calls),
        "current": {name: measure(part, current) for name, part in parts.items()},
        "models": {},
    }
    for model, (labels, features, fixed) in MODELS.items():
        everything = fit(calls, features, fixed)
        left_out = {}
        for name, part in parts.items():
            others = [c for c in calls if FAMILIES[c["dataset"]] != FAMILIES[name]]
            left_out[name] = measure(part, predictor(fit(others, features, fixed), features, fixed))
        out["models"][model] = {
            "coefficients": dict(zip(labels, everything, strict=True)),
            "fitted_on_it": {
                name: measure(part, predictor(everything, features, fixed))
                for name, part in parts.items()
            },
            "family_left_out": left_out,
        }
    return out


def render(data: Mapping[str, Any]) -> str:
    out = ["# API-token estimates against recorded calls", "",
           f"{data['calls']:,} calls. In each cell: Google's total over the predicted total, "
           "and the highest ratio for one call.", ""]  # fmt: skip
    columns = {"current": data["current"]}
    for model, entry in data["models"].items():
        columns[f"{model}, fitted on it"] = entry["fitted_on_it"]
        columns[f"{model}, family left out"] = entry["family_left_out"]
    out += ["| Dataset | Calls | " + " | ".join(columns) + " |",
            "|---" * (len(columns) + 2) + "|"]  # fmt: skip
    for name, first in data["current"].items():
        cells = [f"{v[name]['total']:.2f} ({v[name]['highest']:.2f})" for v in columns.values()]
        out.append(f"| {name} | {first['calls']:,} | " + " | ".join(cells) + " |")
    for model, entry in data["models"].items():
        out += ["", f"**{model}**, fitted on every call: " + ", ".join(
            f"{label} {value:.3f}" for label, value in entry["coefficients"].items())]  # fmt: skip
    return "\n".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--table", type=Path, default=TABLE)
    args = parser.parse_args(argv)
    print(render(report(load(args.table))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
