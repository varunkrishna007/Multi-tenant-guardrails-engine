"""The committed records of the live burst test (capacity/results/burst-live): that they hold
codes and numbers and no text, that they are one complete run of the pinned schedule within its
caps, that the committed report follows from them, and that the figures in
docs/burst-test-results.md are theirs or the committed replay's. Offline."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from functools import cache

from capacity import burst_live as burst
from capacity import burst_replay

RECORDS = burst.ROOT / "capacity" / "results" / "burst-live"
DOC = (burst.ROOT / "docs" / "burst-test-results.md").read_text(encoding="utf-8")
FLAT = " ".join(DOC.split())


@cache
def records():
    lines = (RECORDS / "burst.live.jsonl").read_text(encoding="utf-8").splitlines()
    return tuple(json.loads(x) for x in lines)


@cache
def calls():
    return tuple(r for r in records() if r["type"] == "call")


@cache
def report():
    return burst.analyse(records())


def said(*phrases):
    for phrase in phrases:
        assert phrase in FLAT, phrase


def test_the_records_hold_no_text():
    assert {r["type"] for r in records()} == {"run_started", "call", "run_finished"}
    fields = {
        "type", "arm", "round", "position", "sent_ms", "end_ms", "wall_ms", "at", "outcome",
        "usage_input_tokens",
    }  # fmt: skip
    for call in calls():
        assert set(call) == fields
        assert call["outcome"] == "answered"
        assert call["arm"] in {"warmup", "solo", *map(burst.arm, burst.WINDOWS),
                               *map(burst.probe_arm, burst.WINDOWS)}  # fmt: skip


def test_the_records_are_one_complete_run_of_the_pinned_schedule():
    started, finished = records()[0], records()[-1]
    pinned = json.loads(burst.MANIFEST.read_text(encoding="utf-8"))
    assert (started["type"], started["mode"]) == ("run_started", "live")
    assert started["content_sha256"] == pinned["content_sha256"]
    assert (started["max_provider_calls"], started["max_tokens"]) == (886, 3_000_000)
    assert finished["type"] == "run_finished"
    assert (finished["calls"], finished["tokens"]) == (886, 2_746_752)
    assert len(calls()) == 886 <= burst.HARD_MAX_CALLS
    counted = [c["usage_input_tokens"] for c in calls()]
    assert sum(counted) == finished["tokens"] <= burst.HARD_MAX_TOKENS
    assert (min(counted), max(counted)) == (3098, 3103)
    assert Counter(c["arm"] for c in calls()) == {
        "warmup": 4, "solo": 14, "burst-5s": 266, "burst-10s": 574, "probe-5s": 14,
        "probe-10s": 14,
    }  # fmt: skip
    seconds = datetime.fromisoformat(finished["at"]) - datetime.fromisoformat(started["at"])
    assert round(seconds.total_seconds() / 60) == 24
    assert (RECORDS / "burst.err").read_text() == ""


def test_the_committed_report_and_verdict_follow_from_the_records():
    assert (RECORDS / "burst.report.md").read_text(encoding="utf-8").rstrip("\n") == burst.render(
        report()
    ).rstrip("\n")
    assert report()["verdict"] == "the 10 s window passed the flat test, as did the control"
    assert report()["rate_limited_calls"] == 0
    said("the 10 s window passed the flat test, and so did the 5 s control", "No call got a 429")


def test_the_arm_tables_are_the_reports():
    for name, spike in (("burst-5s", 19), ("burst-10s", 41)):
        a = report()["arms"][name]
        low, high = a["interval_ms"]
        assert a["flat"]
        said(
            f"| `{name}` ({spike} calls each) | {a['bursts']} | {a['calls']} | "
            f"{a['p50_minus_solo_ms']:+.0f} ({low:+.0f} to {high:+.0f}) | {a['p95_ms']:.0f} | "
            f"{a['slowest_ms']:,.0f} | {a['unanswered']} | yes |"
        )
    five, ten = (report()["arms"][a] for a in ("burst-5s", "burst-10s"))
    said(
        f"| Time from release to the last call's end | {five['median_s']:.1f} s | "
        f"{ten['median_s']:.1f} s |",
        f"| Input tokens a second over that time | {five['median_tokens_per_s']:,.0f} | "
        f"{ten['median_tokens_per_s']:,.0f} |",
    )
    solo = report()["solo"]
    said(f"had a median of {solo['p50_ms']:.0f} ms and a p95 of {solo['p95_ms']:.0f} ms")
    for name, probe in report()["probes"].items():
        said(
            f"| `{name}` | {probe['calls']} | {probe['p50_ms']:.0f} | {probe['p95_ms']:.0f} | "
            f"{probe['unanswered']} |"
        )
    diff = report()["longer_minus_control"]
    low, high = diff["interval_ms"]
    said(f"{diff['p50_ms']:+.0f} ms ({low:+.0f} to {high:+.0f})")


def test_what_is_said_after_the_fact_and_about_the_quota_is_in_the_records():
    deadline = report()["attempt_deadline_ms"]
    over = Counter(c["arm"] for c in calls() if c["wall_ms"] > deadline)
    assert over == {"burst-5s": 2}
    said("Two of the 266 calls in the 5 s spikes took longer than the 1,080 ms deadline")
    ends = sorted(
        (datetime.fromisoformat(c["at"]).timestamp(), c["usage_input_tokens"]) for c in calls()
    )
    most = max(sum(k for t, k in ends if last - 60 <= t <= last) for last, _ in ends)
    assert most == 192_220 < 1_000_000 / 5
    said(f"was {most:,}, under a fifth of the 1,000,000 a minute quota")


def test_the_setting_table_is_the_committed_replay():
    replay = json.loads(burst_replay.RESULTS.read_text(encoding="utf-8"))
    runs = {r["burst_capacity_s"]: r for r in replay["runs"] if r["reservation"] == "estimate"}
    five, ten = runs[5.0], runs[10.0]
    assert round(five["checks"]) == round(ten["checks"]) == 4607

    def share(run):
        return f"{run['token_rate']:.1f} ({run['token_rate'] / run['checks']:.2%})"

    said(
        f"| Checks blocked `token_rate` | {share(five)} | {share(ten)} |",
        f"| Checks blocked by any capacity limit | {five['blocked_share']:.2%} | "
        f"{ten['blocked_share']:.2%} |",
        f"| The same at the top step | {five['top_step_blocked_share']:.2%} | "
        f"{ten['top_step_blocked_share']:.2%} |",
        f"| Three-call tool results blocked | {five['chunked_blocked']:.1f} | "
        f"{ten['chunked_blocked']:.1f} |",
    )
    a, b = replay["arithmetic"]["5"], replay["arithmetic"]["10"]
    lower = 1 - b["sustained_tokens_per_minute"] / a["sustained_tokens_per_minute"]
    assert round(100 * lower) == 7
    said(
        f"| **{a['sustained_tokens_per_minute']:,}** | "
        f"**{b['sustained_tokens_per_minute']:,} (7% lower)** |",
        f"| Bucket, tokens | {a['capacity_tokens']:,} | {b['capacity_tokens']:,} |",
        "| Longest flat-out stretch for this call shape | "
        f"{burst.spike_calls(5.0)} calls | {burst.spike_calls(10.0)} calls |",
        "**This run changes no setting, and this page doesn't decide it.**",
    )


def test_the_tokens_are_set_beside_the_estimate():
    counted = records()[-1]["tokens"]
    estimate = len(calls()) * burst.cell().api_tokens()
    assert estimate == 5_289_420 and round(counted / estimate, 2) == 0.52
    said(f"**{counted:,}** of the 3,000,000 cap", f"| {estimate:,}: the count was 0.52 times it")
