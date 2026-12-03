"""What the burst test's verdict would say at its number of rounds, offline (nothing is sent).

    uv run python -m capacity.burst_power [--out capacity/results/burst-power.json]

Each trial makes one run's worth of call times by drawing, with replacement, from the load
test's recorded calls of this shape, and applies the report's own flat test
(:func:`capacity.burst_live.flat`) to both spike arms against the same solo calls. The
``10 s`` arm's calls are then all slowed by a fixed shift. With no shift this shows how often a
provider that behaves as recorded would fail a clause by chance; with a shift, how often a
slower long spike is caught.

**What it assumes, and a real run need not meet:** call times are independent of each other,
within a spike too; the provider is the same all through the half hour; and a slow long spike
slows every call by the same amount. Calls that wait on each other would make the intervals
wider than shown here.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from capacity import burst_live as burst

RESULTS = Path(__file__).resolve().parent / "results" / "burst-power.json"
ROUND_COUNTS = (burst.ROUNDS, 18)
"""The run's, and the 18 the first plan had: what the cut costs."""
SHIFTS_MS = (0, 150, 200, 250, 300)
TRIALS = 500
SEED = 86_000


def _arm(
    rng: random.Random, times: Sequence[float], rounds: int, calls: int, shift_ms: float = 0.0
) -> list[list[dict[str, Any]]]:
    return [
        [{"wall_ms": rng.choice(times) + shift_ms, "outcome": "answered"} for _ in range(calls)]
        for _ in range(rounds)
    ]


def trial(rounds: int, shift_ms: float, number: int) -> tuple[bool, bool]:
    """(the control passed, the longer arm passed) in one made-up run. The same ``number``
    draws the same times at every shift."""
    rng = random.Random(SEED + 10_000 * rounds + number)
    times = [t * 1000 for t in burst.recorded_latencies()]
    control, longer = (burst.spike_calls(w) for w in burst.WINDOWS)
    solo = _arm(rng, times, rounds, 1)
    short = _arm(rng, times, rounds, control)
    long = _arm(rng, times, rounds, longer, shift_ms)
    deadline = burst.deadline_ms()
    return (
        burst.flat(short, solo, deadline)["flat"],
        burst.flat(long, solo, deadline)["flat"],
    )


def outcomes(results: Sequence[tuple[bool, bool]]) -> dict[str, float]:
    """The share of trials the verdict's last three rows would each be."""
    counts = Counter(
        "inconclusive_control" if not control else "passed" if longer else "not_flat"
        for control, longer in results
    )
    return {k: counts[k] / len(results) for k in ("passed", "not_flat", "inconclusive_control")}


def power(
    rounds: Sequence[int] = ROUND_COUNTS,
    shifts: Sequence[float] = SHIFTS_MS,
    trials: int = TRIALS,
    workers: int | None = None,
) -> dict[str, Any]:
    runs = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for count in rounds:
            for shift in shifts:
                results = list(
                    pool.map(trial, [count] * trials, [shift] * trials, range(trials), chunksize=8)
                )
                runs.append({"rounds": count, "shift_ms": shift, **outcomes(results)})
    return {
        "trials": trials,
        "seed": SEED,
        "spike_calls": {burst.arm(w): burst.spike_calls(w) for w in burst.WINDOWS},
        "runs": runs,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=RESULTS)
    parser.add_argument("--workers", type=int, default=None)
    args = parser.parse_args(argv)
    result = power(workers=args.workers)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    for run in result["runs"]:
        print(
            f"{run['rounds']} rounds, +{run['shift_ms']} ms: passed {run['passed']:.1%}, "
            f"not flat {run['not_flat']:.1%}, inconclusive {run['inconclusive_control']:.1%}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
