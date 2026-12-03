"""The live capacity ramp replayed offline with latency and token counts like the live run's
(capacity/live_like.py): below the rate limiter's ceiling, admission control blocks next to
nothing, and the limiter's own blocks stay bounded. The live run of 26 November 2026 blocked 216
of 4,607 checks ``admission_wait`` and 41 ``token_rate`` on this ramp, before the admission
change (docs/m3-09-admission.md). Nothing is sent to a provider and no key is read."""

from __future__ import annotations

import socket

import pytest
from capacity.live_like import LIVE_RATES, STEP_MINUTES, latency_pools, ramp, tally

from capacity import load_live
from guardrail_engine.gateway import gateway as gateway_module
from guardrail_engine.gateway.token_rate import TESTED_FLAT_OCCUPANCY

LIVE_TOKENS_PER_MINUTE = (150_444, 281_364, 394_107, 468_761)
"""The live run's mean tokens a minute, step by step, in Google's count."""
CEILING_TOKENS_PER_MINUTE = TESTED_FLAT_OCCUPANCY * 1_000_000


@pytest.fixture(autouse=True)
def no_provider_call(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a provider call was attempted in an offline test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    from guardrail_engine.decision.adapters.gemini import GeminiDecisionModel

    monkeypatch.setattr(GeminiDecisionModel, "__init__", refuse)


@pytest.fixture(scope="module")
def steps():
    return [tally(data) for data in ramp()]


def total(steps, key):
    return sum(step[key] for step in steps)


def test_the_latency_comes_from_the_live_records():
    pools = latency_pools()
    assert all(len(pool) >= 400 for pool in pools)
    assert all(0.1 < seconds < 3.0 for pool in pools for seconds in pool)


def test_the_replay_offers_what_the_live_run_offered(steps):
    assert [s["turns"] for s in steps] == [80, 141, 204, 262]
    assert total(steps, "checks") == 4_607
    assert total(steps, "chunked") == 170
    for step, live in zip(steps, LIVE_TOKENS_PER_MINUTE, strict=True):
        per_minute = step["tokens"] / STEP_MINUTES
        assert per_minute == pytest.approx(live, rel=0.10)
        assert per_minute < CEILING_TOKENS_PER_MINUTE  # every step is below the ceiling


def test_admission_control_blocks_next_to_nothing_below_the_ceiling(steps):
    for rate, step in zip(LIVE_RATES, steps, strict=True):
        assert step["admission_wait"] <= 0.005 * step["checks"], rate
    assert total(steps, "admission_wait") <= 0.003 * total(steps, "checks")  # live: 4.7%


def test_the_token_rate_limiters_blocks_stay_bounded(steps):
    # Not zero: the project's bucket holds 5 s of tokens and a three-chunk result takes most
    # of it, so bursts meet it well below the per-minute ceiling.
    assert total(steps, "token_rate") <= 0.015 * total(steps, "checks")
    assert steps[-1]["token_rate"] <= 0.03 * steps[-1]["checks"]


def test_few_checks_are_blocked_after_calls_were_sent(steps):
    assert total(steps, "part_sent_blocked") <= 15  # live: 63
    assert total(steps, "chunked_blocked") <= 0.25 * total(steps, "chunked")  # live: 70 of 170
    assert max(step["wall_max_ms"] for step in steps) <= 3_000  # no check outlives its budget


def test_the_shorter_allowances_would_bring_the_admission_blocks_back(monkeypatch):
    """What the 400 ms queue allowance does: with the earlier 100 ms on ``plan``, ``tool_call``
    and ``output`` (300 on ``input``), the same ramp blocks far more ``admission_wait``."""
    monkeypatch.setattr(
        gateway_module,
        "DEFAULT_QUEUE_WAITS_S",
        (("input", 0.3), ("plan", 0.1), ("tool_call", 0.1), ("tool_result", 0.4), ("output", 0.1)),
    )
    earlier = [tally(data) for data in ramp()]
    assert total(earlier, "admission_wait") > 0.005 * total(earlier, "checks")


def test_the_default_dry_run_ramp_stays_within_the_plans_worst_case(tmp_path, capsys):
    """The confirming live run's ceilings are the plan's worst case: the same ramp, run dry,
    stays under both."""
    out = tmp_path / "cap.jsonl"
    planned = load_live.plan("capacity")["capacity"]
    argv = ["run", "--kind", "capacity", "--out", str(out),
            "--max-provider-calls", str(int(planned["worst_case_calls"]) + 1),
            "--max-tokens", str(int(planned["worst_case_tokens"]) + 1)]  # fmt: skip
    assert load_live.main(argv) == 0  # a ceiling would have stopped it
    assert "Binding PF-4 limit" in capsys.readouterr().out
