"""The live burst test: does the provider take the spikes a longer burst window would allow?
(docs/burst-test-scope.md)

    uv run python -m capacity.burst_live plan                         # no calls
    uv run python -m capacity.burst_live run --out X.jsonl            # a dry run
    uv run python -m capacity.burst_live run --out X.jsonl --live \\
        --max-provider-calls 886 --max-tokens 3000000
    uv run python -m capacity.burst_live report --records X.jsonl

**What a spike is.** The token-rate limiter's bucket holds ``burst_capacity_s`` seconds of its
rate, and a key has at most :data:`IN_FLIGHT` calls in flight. A spike here is as many calls as
the engine's own limiter lets a key send **flat out** when demand never stops, starting from a
full bucket (:func:`flat_out_calls`). That is more than the bucket alone holds: it goes on
refilling while the calls go out, and a call that returns gives back what it reserved beyond its
count. The calls are released together, sent :data:`IN_FLIGHT` at a time and go **straight to
the adapter** (as the load test's direct cells do), so the engine's limiter doesn't shape what
is being tested.

**The schedule.** Each of :data:`ROUNDS` rounds takes three arms in a fixed turn: one call on
its own (``solo``), then a spike for each of :data:`WINDOWS` followed :data:`PROBE_DELAY_S`
seconds after its last call by one more call (``probe``), with :data:`GAP_S` seconds idle after
each arm. So the arms share the same time window, as the flat test asks.

**The flat test** (the one the in-flight limit was set by), for each spike arm against the
interleaved solo calls: the upper end of a 95% interval, resampling whole bursts, for the
difference of the median call times is at most :data:`FLAT_DIFF_LIMIT_MS`; the 95th percentile
call time is within the call's attempt deadline; and every call answers, none taking over twice
that deadline. :func:`verdict` says what a run shows, by rules fixed before it.

**The default is a dry run**: the same schedule on a virtual clock, with latency drawn from the
load test's recorded calls of this shape. A **live** run needs all of: ``--live``,
:data:`LIVE_KEY` holding :data:`LIVE_TOKEN`, both ceilings (at least the plan, at most
:data:`HARD_MAX_CALLS` and :data:`HARD_MAX_TOKENS`), the content that
``burst_manifest.json`` pins, no marker from an earlier attempt, an unused records file, and
``GEMINI_API_KEY`` in the environment (read from the environment only, never printed or
written).

**What is sent:** the load test's made-up plain words and templated questions about scheduling
and paperwork, through its send-time checks. No row of any corpus, nothing harm-labelled.

**Stop rules** (the first ends the run, nothing is resent): a provider refusal; **a rate limit
(429), which is itself the finding**; an authentication failure; an unclassified failure; more
than 20% failures in the last 50 calls; a send-time refusal; a call or token ceiling. A call
that gets no answer in :data:`CALL_TIMEOUT_S` seconds is recorded as unanswered.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import hashlib
import heapq
import json
import math
import os
import random
import statistics
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bench.latency import FLAT_DIFF_LIMIT_MS, _cluster_diff, percentile

from capacity.load_live import (
    Cell,
    Ledger,
    Refused,
    StopLive,
    cell_input,
    cells_for,
    content_problems,
    cost_usd,
    make_live_model,
    send_refusal,
)
from capacity.load_test import run_virtual
from guardrail_engine.decision import FakeDecisionModel
from guardrail_engine.decision.port import Answered, Failed, FailureKind, SafetyBlocked
from guardrail_engine.decision.types import Usage
from guardrail_engine.gateway import GatewayConfig
from guardrail_engine.gateway.token_rate import (
    InProcessTokenRateStore,
    Reservation,
    TokenRateConfig,
    TokenRateLimiter,
)

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path(__file__).with_name("burst_manifest.json")
LATENCY_RECORDS = ROOT / "capacity" / "results" / "m3-09-live" / "latency.jsonl"

WINDOWS = (5.0, 10.0)
"""The windows tested: today's (the control) and the one the offline replay favours. 15 s did
no better than 10 s there, and 30 s did worse."""
ROUNDS = 14
"""As many as fit under the token cap with 8% to spare."""
IN_FLIGHT = 4
"""Calls in flight on a key (the engine's default, and the level tested flat)."""
GAP_S = 30.0
PROBE_DELAY_S = 2.0
WARMUPS = IN_FLIGHT
"""Calls made first and left out, to open the connections."""
CALL_TIMEOUT_S = 10.0
RECORDED_TOKENS_PER_CALL = 3_100
"""What Google counted for each of the load test's 500 measured calls of this shape
(``floor_4k_x12``: 3,098 to 3,103)."""

LIVE_KEY = "GUARDRAILS_LIVE_BURST"
LIVE_TOKEN = "burst-test-signoff"
HARD_MAX_CALLS = 1_000
HARD_MAX_TOKENS = 3_000_000
"""The approved cap is on tokens; the call cap leaves little over the plan."""
STATE_DIR = Path.home() / ".local" / "state" / "guardrails-burst"
SOLO = "solo"


def arm(window_s: float) -> str:
    return f"burst-{window_s:g}s"


def probe_arm(window_s: float) -> str:
    return f"probe-{window_s:g}s"


def cell() -> Cell:
    """The load test's floor-sized cell: 4,000 estimated tokens of text and 12 questions."""
    (found,) = cells_for("latency")
    return found


def flat_out_calls(
    window_s: float, *, reserved: int | None = None, latency_s: float | None = None
) -> int:
    """The calls the limiter of ``window_s`` admits, from a full bucket and with demand that
    never stops, before one first has to wait for tokens.

    The engine's own :class:`TokenRateLimiter` over its in-process store is driven on a
    simulated clock, :data:`IN_FLIGHT` calls at a time. Each reserves ``reserved`` tokens (the
    limiter's own estimate for this shape, as shipped, if None), takes ``latency_s`` (the
    recorded median) and settles to :data:`RECORDED_TOKENS_PER_CALL` when it returns."""
    config = TokenRateConfig(burst_capacity_s=window_s)
    limiter = TokenRateLimiter(
        config, InProcessTokenRateStore(), wall_clock=lambda: datetime(2026, 1, 1, tzinfo=UTC)
    )
    shape = cell()
    if reserved is None:
        reserved = limiter.estimate_for_input(cell_input(shape, 0), shape.question_set())
    if latency_s is None:
        latency_s = statistics.median(recorded_latencies())
    flying: list[tuple[float, int, Reservation]] = []
    now, admitted = 0.0, 0
    while admitted <= HARD_MAX_CALLS:
        while len(flying) < IN_FLIGHT:
            answer = limiter.reserve(reserved, now=now)
            if not isinstance(answer, Reservation):
                return admitted
            limiter.count_sent()
            admitted += 1
            heapq.heappush(flying, (now + latency_s, admitted, answer))
        now, _, done = heapq.heappop(flying)
        limiter.reconcile(done, RECORDED_TOKENS_PER_CALL, now=now)
    raise ValueError(f"a {window_s:g} s window never makes this shape wait")


@functools.cache
def spike_calls(window_s: float) -> int:
    """A spike of the arm: :func:`flat_out_calls` as the engine is shipped."""
    return flat_out_calls(window_s)


def deadline_ms() -> float:
    """The engine's attempt deadline for a call of this shape."""
    shape = cell()
    parts = GatewayConfig().budget_parts(
        "output", input_tokens=shape.text_tokens, question_count=shape.questions
    )
    return parts.attempt_deadline_s * 1000


@dataclass(frozen=True)
class Group:
    """Calls released together."""

    round: int
    arm: str
    calls: int
    first: int
    """The number of its first call, which sets its calls' texts (the generator has 343, so no
    spike holds one twice)."""
    pause_s: float
    """Idle after the group's last call ends."""


def schedule(rounds: int | None = None, windows: Sequence[float] = WINDOWS) -> list[Group]:
    rounds = ROUNDS if rounds is None else rounds
    groups = [Group(-1, "warmup", WARMUPS, 0, GAP_S)]
    number = WARMUPS

    def add(round_: int, name: str, calls: int, pause_s: float) -> None:
        nonlocal number
        groups.append(Group(round_, name, calls, number, pause_s))
        number += calls

    for round_ in range(rounds):
        add(round_, SOLO, 1, GAP_S)
        for window in windows:
            add(round_, arm(window), spike_calls(window), PROBE_DELAY_S)
            add(round_, probe_arm(window), 1, GAP_S)
    return groups


def content_sha256(groups: Sequence[Group] | None = None) -> str:
    """The hash of everything a run sends and in what order: the schedule, every call's text,
    and the questions."""
    groups = schedule() if groups is None else groups
    shape = cell()
    questions = {
        key: q.model_dump(mode="json", exclude_none=True) for key, q in shape.question_set().items()
    }
    digest = hashlib.sha256()
    digest.update(json.dumps(questions, sort_keys=True).encode())
    for group in groups:
        digest.update(json.dumps([group.round, group.arm, group.calls, group.pause_s]).encode())
        for number in range(group.first, group.first + group.calls):
            digest.update(cell_input(shape, number).encode())
    return "sha256:" + digest.hexdigest()


def plan() -> dict[str, Any]:
    groups = schedule()
    calls = sum(g.calls for g in groups)
    tokens = calls * RECORDED_TOKENS_PER_CALL
    per_arm: dict[str, int] = {}
    for group in groups:
        per_arm[group.arm] = per_arm.get(group.arm, 0) + group.calls
    recorded = statistics.median(recorded_latencies())
    idle = sum(g.pause_s for g in groups[:-1])
    sending = sum(math.ceil(g.calls / IN_FLIGHT) for g in groups) * recorded
    return {
        "calls": calls,
        "calls_by_arm": per_arm,
        "rounds": ROUNDS,
        "spike_calls": {arm(w): spike_calls(w) for w in WINDOWS},
        "tokens_per_call_recorded": RECORDED_TOKENS_PER_CALL,
        "tokens": tokens,
        "tokens_the_engine_would_estimate": calls * cell().api_tokens(),
        "largest_spike_tokens": max(spike_calls(w) for w in WINDOWS) * RECORDED_TOKENS_PER_CALL,
        "cost_usd": round(cost_usd(tokens), 4),
        "minutes": round((idle + sending) / 60, 1),
        "attempt_deadline_ms": deadline_ms(),
        "content_sha256": content_sha256(groups),
        "hard_max_provider_calls": HARD_MAX_CALLS,
        "hard_max_tokens": HARD_MAX_TOKENS,
    }


# --------------------------------------------------------------------------- the dry model


def recorded_latencies(path: Path = LATENCY_RECORDS) -> list[float]:
    """The wall times in seconds of the load test's answered, measured calls of this shape."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        measured = record.get("type") == "call" and not record["warmup"]
        if measured and record["outcome"] == "answered":
            out.append(record["wall_ms"] / 1000)
    return out


class DryModel:
    """The engine's fake, answering after a recorded latency and reporting the recorded token
    count: a rehearsal of the schedule. **Its timings say nothing about the provider.**"""

    model_id = "fake-burst-dry"

    def __init__(self, latencies: Sequence[float], seed: int = 1) -> None:
        self.latencies = list(latencies)
        self.rng = random.Random(seed)
        self.fake = FakeDecisionModel()

    async def decide(self, input: str, questions: Mapping[str, Any]) -> Any:
        await asyncio.sleep(self.rng.choice(self.latencies))
        result = await self.fake.decide(input, questions)
        self.fake.calls.clear()
        usage = Usage(total_input_tokens=RECORDED_TOKENS_PER_CALL)
        return result.model_copy(update={"usage": usage})


# --------------------------------------------------------------------------- the run


async def send_group(model: Any, group: Group, ledger: Ledger, slots: asyncio.Semaphore) -> None:
    """Release the group's calls together; each waits for a slot, is checked, and is sent."""
    loop = asyncio.get_running_loop()
    shape = cell()
    questions = shape.question_set()
    estimate = shape.api_tokens()
    released = loop.time()

    async def one(position: int) -> None:
        number = group.first + position
        text = cell_input(shape, number)
        async with slots:
            ledger.check_running()
            if (why := send_refusal(f"burst-{number}", [text])) is not None:
                ledger.stop("send_refusal", cause=why)
            sent = loop.time()
            try:
                result = await asyncio.wait_for(
                    ledger.send(model, text, questions, estimate), CALL_TIMEOUT_S
                )
            except TimeoutError:
                result = None
            ended = loop.time()
            record: dict[str, Any] = {
                "type": "call", "arm": group.arm, "round": group.round, "position": position,
                "sent_ms": round((sent - released) * 1000, 2),
                "end_ms": round((ended - released) * 1000, 2),
                "wall_ms": round((ended - sent) * 1000, 2), "at": _now(),
            }  # fmt: skip
            if result is None:
                record["outcome"] = "timeout"
            elif isinstance(result, Answered):
                usage = result.usage.total_input_tokens if result.usage else 0
                record |= {"outcome": "answered", "usage_input_tokens": usage}
            elif isinstance(result, SafetyBlocked):
                record["outcome"] = "provider_refusal"
            else:
                kind = result.kind.value if isinstance(result, Failed) else "other"
                record |= {"outcome": "failed", "kind": kind}
            ledger.write(record)
            if record["outcome"] == "provider_refusal":
                ledger.stop("provider_refusal")
            if record.get("kind") in ("auth", "other", FailureKind.RATE_LIMITED.value):
                ledger.stop(record["kind"], arm=group.arm, round=group.round)
            ledger.failed(record["outcome"] != "answered")

    tasks = [asyncio.ensure_future(one(position)) for position in range(group.calls)]
    try:
        results = await asyncio.gather(*tasks, return_exceptions=True)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    for result in results:
        if isinstance(result, BaseException):
            raise result
    ledger.check_running()


async def execute(model: Any, ledger: Ledger, groups: Sequence[Group]) -> None:
    slots = asyncio.Semaphore(IN_FLIGHT)
    try:
        for index, group in enumerate(groups):
            await send_group(model, group, ledger, slots)
            if index + 1 < len(groups):
                await asyncio.sleep(group.pause_s)
    finally:
        closer = getattr(model, "aclose", None)
        if callable(closer):
            await closer()


def marker_path(state_dir: Path) -> Path:
    return state_dir / "burst.attempted"


def refuse_to_start(
    *,
    out: Path,
    max_calls: int | None,
    max_tokens: int | None,
    environ: Mapping[str, str],
    state_dir: Path,
    manifest_path: Path,
    planned: Mapping[str, Any],
) -> None:
    """Every live gate. Raises :class:`Refused`; no message holds a token or a key."""
    if environ.get(LIVE_KEY) != LIVE_TOKEN:
        raise Refused(
            "a live burst test needs the user's written approval of docs/burst-test-scope.md, "
            f"recorded in the environment as {LIVE_KEY}; the value is not printed here"
        )
    if max_calls is None or max_tokens is None:
        raise Refused("a live run needs --max-provider-calls and --max-tokens")
    if not (
        planned["calls"] <= max_calls <= HARD_MAX_CALLS
        and planned["tokens"] <= max_tokens <= HARD_MAX_TOKENS
    ):
        raise Refused(
            f"the ceilings must cover the plan ({planned['calls']:,} calls, "
            f"{planned['tokens']:,} tokens) and stay within {HARD_MAX_CALLS:,} calls and "
            f"{HARD_MAX_TOKENS:,} tokens"
        )
    pinned = json.loads(manifest_path.read_text(encoding="utf-8"))
    if pinned.get("content_sha256") != planned["content_sha256"]:
        raise Refused("what would be sent is not what burst_manifest.json pins, which the scope "
                      "describes")  # fmt: skip
    if marker_path(state_dir).exists():
        raise Refused(
            f"a live burst test was already attempted ({marker_path(state_dir)}): nothing is "
            "resent, and another run needs the user's decision"
        )
    if out.exists():
        raise Refused(f"{out} exists: records are never appended to or overwritten")
    if not environ.get("GEMINI_API_KEY"):
        raise Refused("GEMINI_API_KEY is not set in the environment")
    for problem in content_problems("latency"):
        raise Refused(problem)


def take_marker(state_dir: Path, content: str) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    try:
        with marker_path(state_dir).open("x", encoding="utf-8") as fh:
            fh.write(json.dumps({"content_sha256": content, "at": _now()}) + "\n")
    except FileExistsError:
        raise Refused("a live burst test was already attempted") from None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def run(
    out: Path,
    *,
    live: bool = False,
    max_calls: int | None = None,
    max_tokens: int | None = None,
    environ: Mapping[str, str] | None = None,
    state_dir: Path = STATE_DIR,
    manifest_path: Path = MANIFEST,
) -> Ledger:
    """A dry or live run. Raises :class:`Refused` before anything is sent, or
    :class:`StopLive` when a stop rule ends it (the records are already written)."""
    environ = os.environ if environ is None else environ
    if out.exists():
        raise Refused(f"{out} exists: records are never appended to or overwritten")
    planned = plan()
    if live:
        refuse_to_start(
            out=out, max_calls=max_calls, max_tokens=max_tokens, environ=environ,
            state_dir=state_dir, manifest_path=manifest_path, planned=planned,
        )  # fmt: skip
    out.parent.mkdir(parents=True, exist_ok=True)
    model = make_live_model(IN_FLIGHT) if live else DryModel(recorded_latencies())
    if live:
        take_marker(state_dir, planned["content_sha256"])
    ledger = Ledger(out, max_calls, max_tokens)
    ledger.write(
        {
            "type": "run_started",
            "mode": "live" if live else "dry-run",
            "windows": list(WINDOWS),
            "buckets": {
                f"{w:g}": {
                    "capacity_tokens": round(TokenRateConfig(burst_capacity_s=w).capacity),
                    "spike_calls": spike_calls(w),
                }
                for w in WINDOWS
            },
            "rounds": ROUNDS,
            "in_flight": IN_FLIGHT,
            "gap_s": GAP_S,
            "probe_delay_s": PROBE_DELAY_S,
            "call_timeout_s": CALL_TIMEOUT_S,
            "attempt_deadline_ms": planned["attempt_deadline_ms"],
            "content_sha256": planned["content_sha256"],
            "planned_calls": planned["calls"],
            "planned_tokens": planned["tokens"],
            "max_provider_calls": max_calls,
            "max_tokens": max_tokens,
            "at": _now(),
        }
    )
    runner = asyncio.run if live else run_virtual
    runner(execute(model, ledger, schedule()))
    ledger.write(
        {"type": "run_finished", "calls": ledger.calls_used, "tokens": ledger.tokens_used,
         "at": _now()}
    )  # fmt: skip
    return ledger


# --------------------------------------------------------------------------- the report


def _bursts(calls: Sequence[Mapping[str, Any]], name: str) -> list[list[Mapping[str, Any]]]:
    by_round: dict[int, list[Mapping[str, Any]]] = {}
    for call in calls:
        if call["arm"] == name:
            by_round.setdefault(call["round"], []).append(call)
    return [by_round[key] for key in sorted(by_round)]


def _walls(bursts: Sequence[Sequence[Mapping[str, Any]]]) -> list[list[float]]:
    answered = [[c["wall_ms"] for c in b if c["outcome"] == "answered"] for b in bursts]
    return [walls for walls in answered if walls]


def flat(
    spike: Sequence[Sequence[Mapping[str, Any]]],
    solo: Sequence[Sequence[Mapping[str, Any]]],
    deadline: float,
) -> dict[str, Any]:
    """The flat test of one spike arm against the interleaved solo calls."""
    walls = sorted(w for burst in _walls(spike) for w in burst)
    unanswered = sum(c["outcome"] != "answered" for burst in spike for c in burst)
    if not walls or not _walls(solo):
        return {"measurable": False, "unanswered": unanswered, "flat": False}
    diff, low, high = _cluster_diff(_walls(spike), _walls(solo))
    p95 = percentile(walls, 95)
    clauses = {
        "typical_calls": high <= FLAT_DIFF_LIMIT_MS,
        "slow_calls": p95 <= deadline,
        "every_call": unanswered == 0 and walls[-1] <= 2 * deadline,
    }
    return {
        "measurable": True, "bursts": len(spike), "calls": sum(map(len, spike)),
        "p50_minus_solo_ms": diff, "interval_ms": [low, high], "p95_ms": p95,
        "slowest_ms": walls[-1], "unanswered": unanswered, "clauses": clauses,
        "flat": all(clauses.values()),
    }  # fmt: skip


def spike_shape(spike: Sequence[Sequence[Mapping[str, Any]]]) -> dict[str, float | None]:
    """How the spikes went out: the time from release to the last call's end, the tokens of a
    spike, and the tokens a second over that time."""
    durations, tokens, rates = [], [], []
    for burst in spike:
        seconds = max(c["end_ms"] for c in burst) / 1000
        counted = sum(c.get("usage_input_tokens", 0) for c in burst)
        durations.append(seconds)
        tokens.append(counted)
        rates.append(counted / seconds if seconds else 0.0)
    if not durations:
        return {"median_s": None, "longest_s": None, "median_tokens": None,
                "median_tokens_per_s": None}  # fmt: skip
    return {
        "median_s": statistics.median(durations),
        "longest_s": max(durations),
        "median_tokens": statistics.median(tokens),
        "median_tokens_per_s": statistics.median(rates),
    }


def verdict(report: Mapping[str, Any]) -> str:
    """What a run shows, by rules fixed before it. ``report`` is :func:`analyse`'s."""
    control, longer = (arm(w) for w in WINDOWS)
    if report["stopped"] == FailureKind.RATE_LIMITED.value:
        where = report["stopped_in"]
        if where in (longer, probe_arm(WINDOWS[1])):
            return (f"not flat: the provider returned 429 in the {where} arm, so the "
                    f"{WINDOWS[1]:g} s window must not be adopted")  # fmt: skip
        return (f"inconclusive: the provider returned 429 in the {where} arm, which today's "
                "settings also reach")  # fmt: skip
    if not report["complete"]:
        return f"inconclusive: the run did not finish (stopped: {report['stopped']})"
    if not report["arms"][control]["flat"]:
        return (f"inconclusive: the {WINDOWS[0]:g} s control did not pass the flat test in "
                "this time window")  # fmt: skip
    if report["arms"][longer]["flat"]:
        return f"the {WINDOWS[1]:g} s window passed the flat test, as did the control"
    return f"not flat: the {WINDOWS[1]:g} s window failed the flat test where the control passed"


def analyse(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    started = next((r for r in records if r.get("type") == "run_started"), None)
    if started is None:
        raise SystemExit("the records have no run_started line")
    calls = [r for r in records if r.get("type") == "call" and r["arm"] != "warmup"]
    stop = next((r for r in records if r.get("type") == "run_stopped"), None)
    deadline = started["attempt_deadline_ms"]
    solo = _bursts(calls, SOLO)
    report: dict[str, Any] = {
        "mode": started["mode"],
        "complete": any(r.get("type") == "run_finished" for r in records),
        "stopped": stop["reason"] if stop else None,
        "stopped_in": stop.get("arm") if stop else None,
        "attempt_deadline_ms": deadline,
        "rate_limited_calls": sum(c.get("kind") == "rate_limited" for c in calls),
        "tokens": sum(c.get("usage_input_tokens", 0) for c in calls),
        "solo": {
            "calls": sum(map(len, solo)),
            "p50_ms": _median(solo),
            "p95_ms": _p95(solo),
        },
        "arms": {},
        "probes": {},
    }
    for window in WINDOWS:
        spike = _bursts(calls, arm(window))
        report["arms"][arm(window)] = {**flat(spike, solo, deadline), **spike_shape(spike)}
        probes = _bursts(calls, probe_arm(window))
        report["probes"][probe_arm(window)] = {
            "calls": sum(map(len, probes)), "p50_ms": _median(probes), "p95_ms": _p95(probes),
            "unanswered": sum(c["outcome"] != "answered" for b in probes for c in b),
        }  # fmt: skip
    first, second = (_walls(_bursts(calls, arm(w))) for w in WINDOWS)
    if first and second:
        diff, low, high = _cluster_diff(second, first)
        report["longer_minus_control"] = {"p50_ms": diff, "interval_ms": [low, high]}
    report["verdict"] = verdict(report)
    return report


def _median(bursts: Sequence[Sequence[Mapping[str, Any]]]) -> float | None:
    walls = [w for burst in _walls(bursts) for w in burst]
    return statistics.median(walls) if walls else None


def _p95(bursts: Sequence[Sequence[Mapping[str, Any]]]) -> float | None:
    walls = sorted(w for burst in _walls(bursts) for w in burst)
    return percentile(walls, 95) if walls else None


def _ms(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.0f}"


def render(report: Mapping[str, Any]) -> str:
    out = [f"# Burst test ({report['mode']})", ""]
    if report["mode"] != "live":
        out += ["**A dry run on the engine's fake model with recorded latencies: nothing here "
                "is about the provider.**", ""]  # fmt: skip
    out += [f"**Verdict:** {report['verdict']}.", "",
            f"- 429 answers: {report['rate_limited_calls']}. Input tokens in measured calls: "
            f"{report['tokens']:,}.",
            f"- Solo calls: {report['solo']['calls']}, p50 {_ms(report['solo']['p50_ms'])} ms, "
            f"p95 {_ms(report['solo']['p95_ms'])} ms. Attempt deadline "
            f"{report['attempt_deadline_ms']:,.0f} ms.", "",
            "| Arm | Bursts | Calls | p50 minus solo, ms (95% interval) | p95 ms | Slowest ms "
            "| Unanswered | Flat | Spike: median s | Tokens a second |",
            "|---" * 10 + "|"]  # fmt: skip
    for name, data in report["arms"].items():
        if not data["measurable"]:
            out.append(f"| {name} | | | not measurable | | | {data['unanswered']} | no | | |")
            continue
        low, high = data["interval_ms"]
        failed = [k for k, ok in data["clauses"].items() if not ok]
        passed = "yes" if data["flat"] else "no: " + ", ".join(failed).replace("_", " ")
        out.append(
            f"| {name} | {data['bursts']} | {data['calls']} | {data['p50_minus_solo_ms']:+,.0f} "
            f"({low:+,.0f} to {high:+,.0f}) | {data['p95_ms']:,.0f} | {data['slowest_ms']:,.0f} "
            f"| {data['unanswered']} | {passed} | {data['median_s']:.1f} "
            f"| {data['median_tokens_per_s']:,.0f} |"
        )
    out += ["", "| After each spike | Calls | p50 ms | p95 ms | Unanswered |", "|---" * 5 + "|"]
    for name, data in report["probes"].items():
        out.append(f"| {name} | {data['calls']} | {_ms(data['p50_ms'])} | {_ms(data['p95_ms'])} "
                   f"| {data['unanswered']} |")  # fmt: skip
    if "longer_minus_control" in report:
        diff = report["longer_minus_control"]
        low, high = diff["interval_ms"]
        out += ["", f"p50 of the {WINDOWS[1]:g} s spikes minus the {WINDOWS[0]:g} s spikes: "
                f"{diff['p50_ms']:+,.0f} ms ({low:+,.0f} to {high:+,.0f})."]  # fmt: skip
    return "\n".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan", help="calls, tokens and time of the run (sends nothing)")
    r = sub.add_parser("run", help="a dry run by default; --live needs every gate")
    r.add_argument("--out", required=True, type=Path)
    r.add_argument("--max-provider-calls", type=int, default=None)
    r.add_argument("--max-tokens", type=int, default=None)
    r.add_argument("--live", action="store_true",
                   help=f"send to the provider (also needs {LIVE_KEY} in the environment, with the "
                        "user's written approval)")  # fmt: skip
    rep = sub.add_parser("report", help="the flat test and the verdict from a run's records")
    rep.add_argument("--records", required=True, type=Path)
    rep.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            print(json.dumps(plan(), indent=1))
            return 0
        if args.command == "report":
            lines = args.records.read_text(encoding="utf-8").splitlines()
            report = analyse([json.loads(x) for x in lines if x])
            print(json.dumps(report, indent=1) if args.json else render(report))
            return 0
        ledger = run(args.out, live=args.live, max_calls=args.max_provider_calls,
                     max_tokens=args.max_tokens)  # fmt: skip
    except Refused as e:
        print(str(e), file=sys.stderr)
        return 2
    except StopLive as e:
        print(str(e), file=sys.stderr)
        return 3
    print(f"{ledger.calls_used} provider calls, {ledger.tokens_used:,} input tokens")
    return 0


if __name__ == "__main__":
    sys.exit(main())
