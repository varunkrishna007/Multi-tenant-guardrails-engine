"""The live capacity ramp again, offline, with latency and token counts like the live run's.

    uv run python -m capacity.live_like                    # the ramp's refusals, three seeds

The offline harness (``capacity.load_test``) draws latency from R6.3's expected-latency model and
reports the engine's own token estimate. The live capacity run of 26 November 2026
(``docs/m3-09-live-results.md``) was faster than the model, and Google counted fewer tokens than
the estimate. This replays that run's ramp (the same offered rates, mix and arrivals) with:

* **latency drawn from the live records** (``capacity/results/m3-09-live/capacity.jsonl``): the
  wall times of the allowed checks that made exactly one call, grouped by the tokens Google
  counted. A three-chunk result draws once per chunk.
* **tokens like Google's**, from :func:`live_like_tokens`.

No provider is called. It is a reproduction for admission and the rate limiter, not a forecast:
one run's latencies, from one region and one time window, drawn independently of each other.
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import json
import logging
import random
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from capacity.load_live import capacity_config
from capacity.load_test import (
    LatencyModel,
    ModelledLatencyModel,
    RecordingModel,
    RunData,
    drive,
    run_virtual,
)
from guardrail_engine.decision.types import Usage
from guardrail_engine.tokens import estimate_question_tokens, estimate_tokens

ROOT = Path(__file__).resolve().parents[1]
RECORDS = ROOT / "capacity" / "results" / "m3-09-live" / "capacity.jsonl"

LIVE_RATES = (7.38693, 14.7739, 22.1608, 29.5477)
"""The turns a minute the live run's four steps offered."""
STEP_MINUTES = 8.0
ARRIVAL_SEED = 309
"""The live run's seed: with it and the live rates the same turns arrive (80, 141, 204, 262)."""

TOKENS_PER_TEXT_TOKEN = 0.467
"""Google's tokens for each estimated token of the synthetic text, from the live direct runs: the
critical-path cell (13,308 estimated text tokens, 50 questions, 11,272 counted) less 50
questions at the 101 tokens each that the 200-question cell adds."""
TOKENS_PER_CALL = 450
"""A calibration constant, per call, so that the replay's tokens a minute match the live run's."""
SIZE_EDGES = (1_000, 2_000, 4_000)
"""The latency groups, by counted tokens: under 1,000, to 2,000, to 4,000, and above."""


def live_like_tokens(text: str, questions: Mapping[str, Any]) -> int:
    """About what Google counted for a call of the capacity run."""
    estimate = TOKENS_PER_TEXT_TOKEN * estimate_tokens(text) + estimate_question_tokens(questions)
    return max(1, round(estimate + TOKENS_PER_CALL))


def latency_pools(records: Path = RECORDS) -> list[list[float]]:
    """The live run's wall times in seconds, grouped by :data:`SIZE_EDGES`."""
    pools: list[list[float]] = [[] for _ in range(len(SIZE_EDGES) + 1)]
    for line in records.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if (r["type"], r.get("decision"), r.get("chunks"), r.get("provider_calls")) == (
            "check",
            "allow",
            1,
            1,
        ):
            pools[bisect.bisect_right(SIZE_EDGES, r["usage_input_tokens"])].append(
                r["wall_ms"] / 1000
            )
    return pools


class LiveLikeModel(ModelledLatencyModel):
    """The engine's fake, answering after a latency drawn from the live records, and reporting
    :func:`live_like_tokens` as its usage."""

    model_id = "fake-live-like"

    def __init__(self, pools: Sequence[Sequence[float]], rng: random.Random) -> None:
        super().__init__(LatencyModel(), rng)
        self.pools = pools

    async def decide(self, input: str, questions: Mapping[str, Any]) -> Any:
        tokens = live_like_tokens(input, questions)
        await asyncio.sleep(self.rng.choice(self.pools[bisect.bisect_right(SIZE_EDGES, tokens)]))
        result = await self.fake.decide(input, questions)
        self.fake.calls.clear()
        return result.model_copy(update={"usage": Usage(total_input_tokens=tokens)})


def ramp(
    latency_seed: int = ARRIVAL_SEED,
    rates: Sequence[float] = LIVE_RATES,
    minutes: float = STEP_MINUTES,
) -> list[RunData]:
    """One :class:`RunData` per step of the live ramp, each on a fresh engine, on a virtual
    clock. ``latency_seed`` picks the latency draws; the arrivals are always the live run's."""
    pools = latency_pools()
    steps = []
    for rate in rates:
        model = LiveLikeModel(pools, random.Random(latency_seed))
        config = capacity_config(minutes, rate, ARRIVAL_SEED)
        steps.append(run_virtual(drive(config, {"shared": RecordingModel(model, "shared")})))
    return steps


def tally(data: RunData) -> dict[str, Any]:
    """What one step's checks came to: the engine's own blocks by reason, the chunked checks, and
    the checks blocked after some of their calls had been sent."""
    blocked = [c for c in data.checks if c.capacity_limited]
    chunked = [c for c in data.checks if c.chunks > 1]
    part_sent = [c for c in blocked if (c.provider_calls or 0) > 0 and c.chunks > 1]
    walls = sorted(c.wall_s for c in data.checks)
    return {
        "turns": len(data.turns),
        "checks": len(data.checks),
        "calls": len(data.calls),
        "tokens": sum(c.tokens for c in data.calls),
        "admission_wait": sum(c.failure_reason == "admission_wait" for c in blocked),
        "token_rate": sum(c.failure_reason == "token_rate" for c in blocked),
        "blocked": len(blocked),
        "chunked": len(chunked),
        "chunked_blocked": sum(c.capacity_limited for c in chunked),
        "part_sent_blocked": len(part_sent),
        "wasted_calls": sum(c.provider_calls or 0 for c in part_sent),
        "wall_p99_ms": walls[int(0.99 * (len(walls) - 1))] * 1000 if walls else 0.0,
        "wall_max_ms": walls[-1] * 1000 if walls else 0.0,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", type=int, nargs="+", default=[ARRIVAL_SEED, 1, 2])
    args = parser.parse_args(argv)
    logging.disable(logging.WARNING)
    for seed in args.seeds:
        for rate, data in zip(LIVE_RATES, ramp(seed), strict=True):
            print(json.dumps({"latency_seed": seed, "turns_per_minute": rate, **tally(data)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
