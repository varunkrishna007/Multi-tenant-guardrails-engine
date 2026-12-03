"""What a longer burst window of the token-rate limiter would do to the live load test's ramp,
offline (docs/burst-test-scope.md).

    uv run python -m capacity.burst_replay [--out capacity/results/burst-replay.json]

The ramp is ``capacity.live_like``'s: the live capacity run's offered rates, mix and arrivals on
a virtual clock, with latency drawn from its records and token counts close to Google's. Here
it runs once for each ``burst_capacity_s`` in :data:`WINDOWS`, and for each of two things the
limiter could reserve for a call:

* ``estimate``: the engine's estimate, as shipped (on the replay's synthetic text it is about
  twice what the replay counts);
* ``counted``: the replay's own count, as if the estimate were exact. This is an analysis only:
  the limiter can't know a call's count before sending it.

**It shows the limiter's side only.** The replay's provider answers any spike at its recorded
speed and never refuses one. Whether the real one does is what the live burst test is for.
Nothing is sent.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import random
import statistics
import sys
from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from capacity.live_like import (
    ARRIVAL_SEED,
    LIVE_RATES,
    STEP_MINUTES,
    TOKENS_PER_CALL,
    TOKENS_PER_TEXT_TOKEN,
    LiveLikeModel,
    latency_pools,
    tally,
)
from capacity.load_live import capacity_config
from capacity.load_test import RecordingModel, drive, run_virtual
from guardrail_engine.gateway.token_rate import TokenRateConfig, TokenRateLimiter
from guardrail_engine.tokens import estimate_question_tokens

RESULTS = Path(__file__).resolve().parent / "results" / "burst-replay.json"
WINDOWS = (5.0, 10.0, 15.0, 30.0)
RESERVATIONS = ("estimate", "counted")
SEEDS = (ARRIVAL_SEED, 1, 2)
"""The latency seeds the published replay uses."""
COUNTS = (
    "checks", "calls", "token_rate", "admission_wait", "blocked", "chunked", "chunked_blocked",
    "part_sent_blocked", "wasted_calls",
)  # fmt: skip


def arithmetic(window_s: float) -> dict[str, float]:
    """The bucket's size and refill at the default quota: ``no minute carries more than the
    target`` makes a bigger bucket refill more slowly."""
    config = TokenRateConfig(burst_capacity_s=window_s)
    return {
        "capacity_tokens": round(config.capacity),
        "refill_tokens_per_s": round(config.rate_per_s),
        "sustained_tokens_per_minute": round(config.rate_per_s * 60),
    }


@contextlib.contextmanager
def reserving(reservation: str) -> Iterator[None]:
    """Make the limiter reserve ``reservation`` for each call, for the length of the block."""
    if reservation not in RESERVATIONS:
        raise ValueError(f"reservation must be one of {RESERVATIONS}")
    if reservation == "estimate":
        yield
        return
    real = TokenRateLimiter.estimate

    def counted(self: TokenRateLimiter, input_text_tokens: int, questions: Any) -> int:
        tokens = round(
            TOKENS_PER_TEXT_TOKEN * input_text_tokens
            + estimate_question_tokens(questions)
            + TOKENS_PER_CALL
        )
        return max(1, min(tokens, int(self.config.capacity)))

    TokenRateLimiter.estimate = counted  # type: ignore[method-assign]
    try:
        yield
    finally:
        TokenRateLimiter.estimate = real  # type: ignore[method-assign]


def ramp(window_s: float, reservation: str, latency_seed: int) -> list[dict[str, Any]]:
    """One tally per step of the live ramp."""
    pools = latency_pools()
    steps = []
    with reserving(reservation):
        for rate in LIVE_RATES:
            model = LiveLikeModel(pools, random.Random(latency_seed))
            config = replace(
                capacity_config(STEP_MINUTES, rate, ARRIVAL_SEED), burst_capacity_s=window_s
            )
            steps.append(tally(run_virtual(drive(config, {"shared": RecordingModel(model, "s")}))))
    return steps


def summarise(runs: Sequence[Sequence[dict[str, Any]]]) -> dict[str, Any]:
    """Means over seeds of the whole ramp's counts, and of the top step's blocked share."""
    out: dict[str, Any] = {
        name: statistics.mean(sum(step[name] for step in run) for run in runs) for name in COUNTS
    }
    out["blocked_share"] = out["blocked"] / out["checks"]
    out["top_step_blocked_share"] = statistics.mean(
        run[-1]["blocked"] / run[-1]["checks"] for run in runs
    )
    return out


def compare(
    windows: Sequence[float] = WINDOWS,
    reservations: Sequence[str] = RESERVATIONS,
    seeds: Sequence[int] = SEEDS,
) -> dict[str, Any]:
    return {
        "rates_turns_per_minute": list(LIVE_RATES),
        "latency_seeds": list(seeds),
        "arithmetic": {f"{w:g}": arithmetic(w) for w in windows},
        "runs": [
            {
                "burst_capacity_s": window,
                "reservation": reservation,
                **summarise([ramp(window, reservation, seed) for seed in seeds]),
            }
            for reservation in reservations
            for window in windows
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=RESULTS)
    args = parser.parse_args(argv)
    logging.disable(logging.WARNING)
    result = compare()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    for run in result["runs"]:
        print(
            f"{run['reservation']:8} {run['burst_capacity_s']:>4g} s: token_rate "
            f"{run['token_rate']:.1f}, blocked {run['blocked_share']:.2%} "
            f"(top step {run['top_step_blocked_share']:.2%})"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
