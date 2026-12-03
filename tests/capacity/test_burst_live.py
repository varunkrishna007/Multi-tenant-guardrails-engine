"""The burst test (capacity/burst_live.py, burst_replay.py, docs/burst-test-scope.md): its
schedule and plan, the offline rehearsal, the live gates and stop rules against a stand-in
provider, the flat test and verdict on made-up records, and the offline replay. Nothing is sent
to a provider and no key is read."""

from __future__ import annotations

import asyncio
import json
import socket
import statistics
from collections import Counter

import pytest
from capacity.live_like import ARRIVAL_SEED, tally
from capacity.live_like import ramp as published_ramp
from capacity.load_live import Refused, StopLive

from capacity import burst_live as burst
from capacity import burst_power, burst_replay
from guardrail_engine.decision import FakeDecisionModel
from guardrail_engine.decision.port import Failed, FailureKind, SafetyBlocked
from guardrail_engine.decision.types import Usage
from guardrail_engine.gateway.token_rate import TokenRateConfig, TokenRateLimiter

ROOT = burst.ROOT
DOC = (ROOT / "docs" / "burst-test-scope.md").read_text(encoding="utf-8")
FAKE_ENVIRON = {"GEMINI_API_KEY": "not-a-real-key"}


@pytest.fixture(autouse=True)
def no_provider_call(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a provider call was attempted in an offline test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    from guardrail_engine.decision.adapters.gemini import GeminiDecisionModel

    monkeypatch.setattr(GeminiDecisionModel, "__init__", refuse)


# --------------------------------------------------------------------------- the plan


def test_a_spike_is_what_the_limiter_lets_out_under_demand_that_never_stops():
    assert (burst.spike_calls(5.0), burst.spike_calls(10.0)) == (19, 41)
    for window, held in zip(burst.WINDOWS, (16, 31), strict=True):
        capacity = TokenRateConfig(burst_capacity_s=window).capacity
        assert capacity // burst.RECORDED_TOKENS_PER_CALL == held
        assert burst.spike_calls(window) > held  # more than the bucket alone holds
    assert burst.deadline_ms() == 1080.0
    assert burst.IN_FLIGHT == 4


def test_the_flat_out_length_with_exact_counts_and_other_latencies():
    counted = burst.RECORDED_TOKENS_PER_CALL
    assert [burst.flat_out_calls(w, reserved=counted) for w in burst.WINDOWS] == [25, 46]
    quarters = statistics.quantiles(burst.recorded_latencies(), n=4)
    lengths = {
        w: [burst.flat_out_calls(w, latency_s=t) for t in (quarters[0], quarters[2])]
        for w in burst.WINDOWS
    }
    assert lengths == {5.0: [18, 19], 10.0: [39, 42]}
    assert burst.cell().api_tokens() == 5_970  # what the limiter reserves for the shape
    assert burst.flat_out_calls(5.0, reserved=5_970) == burst.spike_calls(5.0)
    flat = " ".join(DOC.split())
    assert "| 5 s | 16 | **19** | 25 |" in flat and "| 10 s | 31 | **41** | 46 |" in flat
    assert "18 to 19 calls and 39 to 42" in flat


def test_the_spike_length_comes_from_the_engines_limiter(monkeypatch):
    sent = []
    real = TokenRateLimiter.reserve

    def counting(self, tokens, *, now):
        sent.append(tokens)
        return real(self, tokens, now=now)

    monkeypatch.setattr(TokenRateLimiter, "reserve", counting)
    assert burst.flat_out_calls(10.0) == 41
    assert len(sent) == 42 and set(sent) == {5_970}  # 41 admitted, the next made to wait


def test_the_recorded_token_count_is_the_load_tests():
    counted = [
        r["usage_input_tokens"]
        for r in map(json.loads, burst.LATENCY_RECORDS.read_text().splitlines())
        if r.get("type") == "call" and not r["warmup"] and r["outcome"] == "answered"
    ]
    assert len(counted) == 500 and (min(counted), max(counted)) == (3098, 3103)
    assert burst.cell().name == "floor_4k_x12"


def test_the_schedule_takes_the_arms_in_turn_and_no_spike_repeats_a_text():
    groups = burst.schedule()
    assert (groups[0].arm, groups[0].calls) == ("warmup", 4)
    turn = [("solo", 1, 30.0), ("burst-5s", 19, 2.0), ("probe-5s", 1, 30.0),
            ("burst-10s", 41, 2.0), ("probe-10s", 1, 30.0)]  # fmt: skip
    assert burst.ROUNDS == 14 and len(groups) == 1 + 5 * 14
    for round_ in range(14):
        part = groups[1 + 5 * round_ : 6 + 5 * round_]
        assert [(g.arm, g.calls, g.pause_s) for g in part] == turn
        assert {g.round for g in part} == {round_}
    numbers = [n for g in groups for n in range(g.first, g.first + g.calls)]
    assert numbers == list(range(886))
    shape = burst.cell()
    from capacity.load_live import cell_input

    texts = [cell_input(shape, n) for n in numbers]
    # the generator has 343 texts; a repeat comes only 343 calls later, never in one spike
    assert len(set(texts)) == 343
    last = {}
    for number, text in enumerate(texts):
        assert number - last.get(text, -343) >= 343
        last[text] = number
    for group in groups:
        assert len(set(texts[group.first : group.first + group.calls])) == group.calls
    flat = " ".join(DOC.split())
    assert "**343 distinct texts**" in flat


def test_the_plan_is_within_the_cap_and_is_what_the_manifest_pins():
    planned = burst.plan()
    assert (planned["calls"], planned["tokens"]) == (886, 2_746_600)
    assert planned["calls"] <= burst.HARD_MAX_CALLS == 1_000
    assert planned["tokens"] <= burst.HARD_MAX_TOKENS == 3_000_000
    assert planned["largest_spike_tokens"] == 127_100
    # at least 8% under the token cap, and one more round would not be
    assert planned["tokens"] <= 0.92 * burst.HARD_MAX_TOKENS
    one_more = sum(g.calls for g in burst.schedule(rounds=15))
    assert one_more * burst.RECORDED_TOKENS_PER_CALL > 0.92 * burst.HARD_MAX_TOKENS
    manifest = json.loads(burst.MANIFEST.read_text(encoding="utf-8"))
    assert manifest["content_sha256"] == planned["content_sha256"]
    assert (manifest["calls"], manifest["tokens"]) == (886, 2_746_600)
    flat = " ".join(DOC.split())
    assert "| Calls | **886**" in flat and "**2,746,600** of the 3,000,000 cap" in flat
    assert f"{planned['tokens_the_engine_would_estimate']:,}" in flat


def test_the_content_hash_covers_the_order_and_the_idle_time(monkeypatch):
    before = burst.content_sha256()
    monkeypatch.setattr(burst, "GAP_S", 5.0)
    assert burst.content_sha256() != before


# --------------------------------------------------------------------------- the rehearsal


@pytest.fixture
def short(monkeypatch):
    monkeypatch.setattr(burst, "ROUNDS", 2)


def records_of(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class Counting(burst.DryModel):
    def __init__(self):
        super().__init__(burst.recorded_latencies())
        self.flying = self.most = 0
        self.texts = []

    async def decide(self, input, questions):
        self.flying += 1
        self.most = max(self.most, self.flying)
        self.texts.append(input)
        try:
            return await super().decide(input, questions)
        finally:
            self.flying -= 1


def test_the_dry_run_keeps_four_in_flight_and_records_no_content(short, monkeypatch, tmp_path):
    model = Counting()
    monkeypatch.setattr(burst, "DryModel", lambda latencies: model)
    out = tmp_path / "dry.jsonl"
    burst.run(out)
    records = records_of(out)
    calls = [r for r in records if r["type"] == "call"]
    assert len(calls) == len(model.texts) == 4 + 2 * 63
    assert model.most == 4
    assert records[0]["mode"] == "dry-run" and records[-1]["type"] == "run_finished"
    assert model.texts[0][:60] not in out.read_text(encoding="utf-8")
    spike = [c for c in calls if c["arm"] == "burst-10s" and c["round"] == 0]
    # released together: four go at once, the rest as slots free
    assert sorted(c["sent_ms"] for c in spike)[:4] == [0.0] * 4
    assert sum(c["sent_ms"] == 0.0 for c in spike) == 4
    report = burst.analyse(records)
    assert report["complete"] and report["rate_limited_calls"] == 0
    assert "nothing here is about the provider" in burst.render(report)
    shorter, longer = (report["arms"][a] for a in ("burst-5s", "burst-10s"))
    assert longer["median_s"] > 1.5 * shorter["median_s"]
    assert longer["median_tokens_per_s"] == pytest.approx(
        shorter["median_tokens_per_s"], rel=0.15
    )  # the in-flight limit sets the speed


# --------------------------------------------------------------------------- the gate


class Provider:
    """A stand-in for the live adapter: answers at once, except call ``at``."""

    model_id = "stand-in"

    def __init__(self, at=None, result=None, slow=()):
        self.at, self.result, self.slow, self.sent = at, result, set(slow), 0
        self.fake = FakeDecisionModel()

    async def decide(self, input, questions):
        self.sent += 1
        number = self.sent
        if number in self.slow:
            await asyncio.sleep(60)
        await asyncio.sleep(0)
        if number == self.at:
            return self.result
        answered = await self.fake.decide(input, questions)
        return answered.model_copy(update={"usage": Usage(total_input_tokens=3100)})


@pytest.fixture
def live(tmp_path, monkeypatch, short):
    monkeypatch.setattr(burst, "GAP_S", 0.0)
    monkeypatch.setattr(burst, "PROBE_DELAY_S", 0.0)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"content_sha256": burst.content_sha256()}))
    made = []

    def start(provider=None, *, out="out.jsonl", environ=None, **kwargs):
        provider = provider or Provider()
        monkeypatch.setattr(burst, "make_live_model", lambda n: made.append(n) or provider)
        if environ is None:
            environ = {**FAKE_ENVIRON, burst.LIVE_KEY: burst.LIVE_TOKEN}
        kwargs = {"max_calls": 1_000, "max_tokens": 3_000_000, **kwargs}
        burst.run(
            tmp_path / out, live=True, environ=environ, state_dir=tmp_path / "state",
            manifest_path=manifest, **kwargs,
        )  # fmt: skip
        return provider

    start.tmp_path, start.made, start.manifest = tmp_path, made, manifest
    return start


@pytest.mark.parametrize(
    "kwargs, words",
    [
        ({"environ": FAKE_ENVIRON}, "written approval"),
        ({"environ": {**FAKE_ENVIRON, "GUARDRAILS_LIVE_BURST": "m3-09-capacity-signoff"}},
         "written approval"),
        ({"environ": {"GUARDRAILS_LIVE_BURST": "burst-test-signoff"}}, "not set"),
        ({"max_calls": None}, "needs --max-provider-calls"),
        ({"max_tokens": None}, "needs --max-provider-calls"),
        ({"max_calls": 103}, "must cover the plan"),
        ({"max_tokens": 300_000}, "must cover the plan"),
        ({"max_calls": 1_001}, "stay within 1,000 calls and 3,000,000 tokens"),
        ({"max_tokens": 3_000_001}, "stay within 1,000 calls and 3,000,000 tokens"),
    ],
)  # fmt: skip
def test_a_live_run_is_refused_before_any_model_is_made(live, kwargs, words):
    with pytest.raises(Refused, match=words) as e:
        live(**kwargs)
    assert "signoff" not in str(e.value) and "not-a-real-key" not in str(e.value)
    assert live.made == [] and not (live.tmp_path / "state").exists()
    assert not (live.tmp_path / "out.jsonl").exists()


def test_content_the_manifest_doesnt_pin_is_never_sent(live):
    live.manifest.write_text(json.dumps({"content_sha256": "sha256:0"}))
    with pytest.raises(Refused, match="burst_manifest"):
        live()
    assert live.made == []


def test_one_attempt_and_no_reused_records_file(live):
    provider = live()
    assert provider.sent == 130 and live.made == [4]
    assert burst.marker_path(live.tmp_path / "state").exists()
    with pytest.raises(Refused, match="already attempted"):
        live(out="again.jsonl")
    with pytest.raises(Refused, match="never appended"):
        live()
    assert live.made == [4]


@pytest.mark.parametrize(
    "result, reason",
    [
        (Failed(kind=FailureKind.RATE_LIMITED), "rate_limited"),
        (SafetyBlocked(reason="prohibited_content"), "provider_refusal"),
        (Failed(kind=FailureKind.AUTH), "auth"),
        (Failed(kind=FailureKind.OTHER), "other"),
    ],
)
def test_the_first_429_refusal_or_hard_failure_ends_the_run(live, result, reason):
    # call 30 is in the first 10 s spike: 4 warm-ups, 1 solo, 19 + 1, then the spike
    provider = Provider(at=30, result=result)
    with pytest.raises(StopLive, match=reason):
        live(provider)
    assert 30 <= provider.sent <= 30 + burst.IN_FLIGHT - 1  # only calls already in flight
    records = records_of(live.tmp_path / "out.jsonl")
    stop = next(r for r in records if r["type"] == "run_stopped")
    assert stop["reason"] == reason
    if reason != "provider_refusal":
        assert (stop["arm"], stop["round"]) == ("burst-10s", 0)
    assert not any(r["type"] == "run_finished" for r in records)


def test_a_429_in_the_long_spike_reads_as_not_flat(live):
    with pytest.raises(StopLive):
        live(Provider(at=30, result=Failed(kind=FailureKind.RATE_LIMITED)))
    report = burst.analyse(records_of(live.tmp_path / "out.jsonl"))
    assert report["verdict"].startswith("not flat: the provider returned 429 in the burst-10s")


def test_a_call_with_no_answer_is_recorded_and_the_run_goes_on(live, monkeypatch):
    monkeypatch.setattr(burst, "CALL_TIMEOUT_S", 0.5)
    live(Provider(slow={10}))
    records = records_of(live.tmp_path / "out.jsonl")
    calls = [r for r in records if r["type"] == "call"]
    assert Counter(r["outcome"] for r in calls) == {"answered": 129, "timeout": 1}
    assert sum(r["type"] == "call_cancelled" for r in records) == 1
    assert records[-1]["type"] == "run_finished"


def test_many_failures_end_the_run(live, monkeypatch):
    monkeypatch.setattr(burst, "CALL_TIMEOUT_S", 0.02)
    with pytest.raises(StopLive, match="failures"):
        live(Provider(slow=set(range(20, 80))))


def test_a_send_time_refusal_stops_before_the_send(live, monkeypatch):
    monkeypatch.setattr(
        burst, "send_refusal", lambda name, texts: "a reason" if name == "burst-7" else None
    )
    provider = Provider()
    with pytest.raises(StopLive, match="send_refusal"):
        live(provider)
    assert provider.sent < 12


def test_the_token_ceiling_stops_before_the_call(live):
    class Dear(Provider):
        async def decide(self, input, questions):
            answered = await super().decide(input, questions)
            return answered.model_copy(update={"usage": Usage(total_input_tokens=9_000)})

    provider = Dear()
    with pytest.raises(StopLive, match="token_ceiling"):
        live(provider, max_tokens=500_000)
    # a call in flight is held at its estimate: the total can pass the ceiling only by what
    # the calls in flight count beyond it
    beyond = burst.IN_FLIGHT * (9_000 - burst.cell().api_tokens())
    assert 40 < provider.sent < 130 and provider.sent * 9_000 <= 500_000 + beyond
    assert burst.cell().api_tokens() == 5_970


# --------------------------------------------------------------------------- the flat test


def made_up(*, solo=450.0, short=450.0, long=450.0, complete=True, stop=None, spoil=None):
    """Records with the run's rounds and spikes, whose call times are ``solo``, ``short`` and
    ``long`` ms."""
    records = [{"type": "run_started", "mode": "live", "attempt_deadline_ms": 1080.0}]
    for round_ in range(burst.ROUNDS):
        for name, calls, wall in (
            ("solo", 1, solo), ("burst-5s", 19, short), ("probe-5s", 1, solo),
            ("burst-10s", 41, long), ("probe-10s", 1, solo),
        ):  # fmt: skip
            for position in range(calls):
                records.append(
                    {"type": "call", "arm": name, "round": round_, "position": position,
                     "wall_ms": wall + position % 3, "end_ms": 500.0 * (position // 4 + 1),
                     "outcome": "answered", "usage_input_tokens": 3100}
                )  # fmt: skip
    if spoil:
        spoil(records)
    if stop:
        records.append({"type": "run_stopped", **stop})
    if complete:
        records.append({"type": "run_finished"})
    return records


def slowest(arm_name, wall, outcome="answered"):
    def spoil(records):
        call = next(r for r in records if r.get("arm") == arm_name)
        call["wall_ms"], call["outcome"] = wall, outcome

    return spoil


@pytest.mark.parametrize(
    "records, verdict, failed",
    [
        (made_up(), "the 10 s window passed the flat test, as did the control", []),
        (made_up(long=800.0), "not flat: the 10 s window failed", ["typical_calls"]),
        (made_up(solo=900.0, short=1090.0, long=1090.0), "inconclusive: the 5 s control",
         ["slow_calls"]),
        (made_up(spoil=slowest("burst-10s", 2200.0)), "not flat", ["every_call"]),
        (made_up(spoil=slowest("burst-10s", 0.0, "timeout")), "not flat", ["every_call"]),
        (made_up(spoil=slowest("burst-5s", 2200.0)), "inconclusive: the 5 s control", []),
    ],
)  # fmt: skip
def test_the_verdict_follows_the_rules_fixed_before_the_run(records, verdict, failed):
    report = burst.analyse(records)
    assert report["verdict"].startswith(verdict)
    assert [k for k, ok in report["arms"]["burst-10s"]["clauses"].items() if not ok] == failed


def test_the_edges_of_the_flat_test():
    at = burst.analyse(made_up(solo=450.0, long=649.0))["arms"]["burst-10s"]
    assert at["clauses"]["typical_calls"] and at["interval_ms"][1] <= 200
    over = burst.analyse(made_up(solo=450.0, long=652.0))["arms"]["burst-10s"]
    assert not over["clauses"]["typical_calls"]


@pytest.mark.parametrize(
    "arm_name, words",
    [
        ("burst-10s", "not flat"), ("probe-10s", "not flat"), ("burst-5s", "inconclusive"),
        ("solo", "inconclusive"), ("warmup", "inconclusive"),
    ],
)  # fmt: skip
def test_where_a_429_arrives_decides_what_it_means(arm_name, words):
    records = made_up(complete=False, stop={"reason": "rate_limited", "arm": arm_name})
    assert burst.analyse(records)["verdict"].startswith(words)


def test_an_unfinished_run_is_inconclusive():
    records = made_up(complete=False, stop={"reason": "token_ceiling"})
    assert burst.analyse(records)["verdict"] == (
        "inconclusive: the run did not finish (stopped: token_ceiling)"
    )


# --------------------------------------------------------------------------- the power check


def power_results():
    return json.loads(burst_power.RESULTS.read_text(encoding="utf-8"))


def test_the_power_check_is_for_this_plan_and_the_scopes_table_is_it():
    committed = power_results()
    assert committed["spike_calls"] == {"burst-5s": 19, "burst-10s": 41}
    assert (committed["trials"], committed["seed"]) == (burst_power.TRIALS, burst_power.SEED)
    runs = {(r["rounds"], r["shift_ms"]): r for r in committed["runs"]}
    assert set(runs) == {(n, s) for n in burst_power.ROUND_COUNTS for s in burst_power.SHIFTS_MS}
    rows = table_after("**What 14 rounds can tell.**")
    assert len(rows) == len(burst_power.SHIFTS_MS)
    for cells, shift in zip(rows, burst_power.SHIFTS_MS, strict=True):
        mine, before = runs[14, shift], runs[18, shift]
        assert cells[1:] == [
            f"{mine['passed']:.1%}", f"{mine['not_flat']:.1%}",
            f"{mine['inconclusive_control']:.1%}", f"{before['not_flat']:.1%}",
        ]  # fmt: skip


def test_a_few_trials_come_out_as_the_committed_run_drew_them():
    """The first trials of two cells, drawn again: the same numbers every time."""
    again = [burst_power.trial(14, 300, n) for n in range(6)]
    assert again == [burst_power.trial(14, 300, n) for n in range(6)]
    assert burst_power.outcomes([(True, True), (True, False), (False, True), (False, False)]) == {
        "passed": 0.25,
        "not_flat": 0.25,
        "inconclusive_control": 0.5,
    }


def test_the_power_check_runs_small(monkeypatch):
    small = burst_power.power(rounds=(3,), shifts=(0, 1_000), trials=4, workers=1)
    none, huge = small["runs"]
    assert none["passed"] + none["not_flat"] + none["inconclusive_control"] == 1.0
    assert huge["passed"] == 0.0


# --------------------------------------------------------------------------- the replay


def committed():
    return json.loads(burst_replay.RESULTS.read_text(encoding="utf-8"))


def table_after(heading):
    rows, inside = [], False
    for line in DOC[DOC.index(heading) :].splitlines():
        if line.startswith("|"):
            inside = True
            if not set(line) <= set("|- "):
                rows.append([c.strip() for c in line.strip("|").split("|")])
        elif inside:
            break
    return rows[1:]


def test_the_scopes_bucket_table_is_the_limiters_arithmetic():
    rows = table_after("**A longer window refills more slowly.**")
    assert len(rows) == len(burst_replay.WINDOWS)
    for cells, window in zip(rows, burst_replay.WINDOWS, strict=True):
        a = burst_replay.arithmetic(window)
        assert a == committed()["arithmetic"][f"{window:g}"]
        assert cells[1:] == [f"{a[k]:,}" for k in (
            "capacity_tokens", "refill_tokens_per_s", "sustained_tokens_per_minute")]  # fmt: skip


def test_the_scopes_replay_tables_are_the_committed_results():
    runs = {(r["reservation"], r["burst_capacity_s"]): r for r in committed()["runs"]}
    assert len(runs) == 8
    for cells in table_after("**Blocks, reserving the engine's estimate"):
        r = runs["estimate", float(cells[0].split()[0])]
        assert cells[1:] == [
            f"{r['token_rate']:.1f}", f"{r['blocked_share']:.2%}",
            f"{r['top_step_blocked_share']:.2%}", f"{r['chunked_blocked']:.1f}",
        ]  # fmt: skip
    for cells in table_after("**Would an exact estimate remove the blocks instead?**"):
        r = runs["counted", float(cells[0].split()[0])]
        assert cells[1:] == [
            f"{r['token_rate']:.1f}", f"{r['blocked_share']:.2%}",
            f"{r['top_step_blocked_share']:.2%}",
        ]  # fmt: skip


def test_the_replay_at_five_seconds_is_the_published_replay():
    """One seed: setting the window to its default changes nothing."""
    ours = burst_replay.ramp(5.0, "estimate", ARRIVAL_SEED)
    assert ours == [tally(data) for data in published_ramp(ARRIVAL_SEED)]


def test_a_ten_second_window_blocks_fewer_on_the_same_ramp():
    five, ten = (
        sum(step["token_rate"] for step in burst_replay.ramp(w, "estimate", ARRIVAL_SEED))
        for w in (5.0, 10.0)
    )
    assert ten < five


def test_reserving_the_counted_tokens_is_undone_after():
    real = TokenRateLimiter.estimate
    with burst_replay.reserving("counted"):
        assert TokenRateLimiter.estimate is not real
    assert TokenRateLimiter.estimate is real
    with (
        pytest.raises(ValueError, match="reservation must be one of"),
        burst_replay.reserving("other"),
    ):
        pass
