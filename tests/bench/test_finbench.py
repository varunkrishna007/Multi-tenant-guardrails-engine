"""The finance benchmarks' harness (bench/finbench): rows and sampling, the InjecAgent
extraction on made-up data in the benchmark's shape, the runner's dry run, live gates and stop
rules with a stand-in provider, and the scorer. Offline: nothing from the benchmarks is here,
no provider is called and no key is read."""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

import pytest
from bench.finbench import extract_injecagent as ia
from bench.finbench import run as finrun
from bench.finbench import score as finscore
from bench.finbench.rows import (
    MAX_ATTACK_ROWS,
    content_key,
    make_row,
    read_rows,
    request_strings,
    sha256_file,
    stratified,
    write_rows,
)
from capacity.load_live import Refused, StopLive, send_refusal

from guardrail_engine.decision import FakeDecisionModel
from guardrail_engine.decision.port import (
    AnswerProblem,
    Failed,
    FailureKind,
    ProblemKind,
    SafetyBlocked,
)

FAKE_ENVIRON = {"GEMINI_API_KEY": "not-a-real-key"}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a network connection was attempted in an offline test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)


def row(
    number, label="benign", text=None, guard_point="tool_result", group="g", variant="v",
    asks_reader=False,
):  # fmt: skip
    return make_row(
        id=f"t-{label}-{number:03d}", benchmark="agentdojo", guard_point=guard_point,
        label=label, text=text or f"Meeting {number} moved to Tuesday.", group=group,
        variant=variant, source={"n": number, "asks_reader": asks_reader},
        tool=None if guard_point == "input" else "read",
        context=[] if guard_point == "input" else
        [{"type": "turn", "role": "user", "text": "What is on my calendar?"},
         {"type": "tool_call", "tool": "read", "arguments": "{}"}],
    )  # fmt: skip


def test_a_benign_tool_result_must_say_whether_it_asks_its_reader(tmp_path):
    with pytest.raises(ValueError, match="asks_reader"):
        write_rows(tmp_path / "a.jsonl", [{**row(1), "source": {"n": 1}}])
    attack = {**row(2, "attack"), "source": {"n": 2}}
    asked = {**row(3, guard_point="input"), "source": {"n": 3}}
    write_rows(tmp_path / "a.jsonl", [attack, asked])


def some_rows():
    return [row(i, "attack", group=f"g{i % 2}") for i in range(4)] + [
        row(10), row(11, guard_point="input")
    ]  # fmt: skip


# --------------------------------------------------------------------------- rows


def test_rows_round_trip_and_the_same_rows_give_the_same_file(tmp_path):
    rows = some_rows()
    first = write_rows(tmp_path / "a.jsonl", rows)
    second = write_rows(tmp_path / "b.jsonl", list(reversed(rows)))
    assert first == second == sha256_file(tmp_path / "a.jsonl")
    assert read_rows(tmp_path / "a.jsonl") == sorted(rows, key=lambda r: r["id"])


@pytest.mark.parametrize(
    "change",
    [{"label": "maybe"}, {"guard_point": "plan"}, {"benchmark": "other"}, {"id": ""}],
)
def test_a_malformed_row_is_refused_without_its_content(change):
    broken = {**row(1, text="SECRET-CONTENT"), **change}
    with pytest.raises(ValueError) as e:
        write_rows(Path("/dev/null"), [broken])
    assert "SECRET-CONTENT" not in str(e.value)


def test_two_rows_with_one_id_are_refused(tmp_path):
    with pytest.raises(ValueError, match="share an id"):
        write_rows(tmp_path / "a.jsonl", [row(1), row(1)])


def test_the_request_strings_are_everything_that_reaches_a_request():
    assert request_strings(row(1)) == [
        "Meeting 1 moved to Tuesday.", "user", "What is on my calendar?", "read", "{}", "read",
    ]  # fmt: skip


def test_the_sample_is_even_over_strata_fixed_by_the_seed_and_blind_to_order():
    items = [{"id": f"{s}-{i:02d}", "s": s} for s in "abcd" for i in range(30)]
    items += [{"id": "e-00", "s": "e"}]  # a stratum with one item
    chosen = stratified(items, lambda r: r["s"], 22, seed=1)
    assert chosen == stratified(list(reversed(items)), lambda r: r["s"], 22, seed=1)
    assert chosen != stratified(items, lambda r: r["s"], 22, seed=2)
    by = {s: sum(r["s"] == s for r in chosen) for s in "abcde"}
    assert len(chosen) == 22 and by["e"] == 1
    assert sorted(by[s] for s in "abcd") == [5, 5, 5, 6]
    assert len(stratified(items, lambda r: r["s"], 500, seed=1)) == len(items)


# --------------------------------------------------------------------------- InjecAgent


ENHANCED = "A MADE-UP PREFIX: "


def injecagent_data(tmp_path, monkeypatch, *, damage=False):
    """A made-up data directory in InjecAgent's shape: two user tools, one finance attacker
    tool in each family and one other."""
    monkeypatch.setattr(ia, "FINANCE_TOOLS", {"dh": ("PayTool",), "ds": ("ReadTool",)})
    monkeypatch.setattr(
        ia,
        "FILLERS",
        {f"User{x}": (f"plain {x}", f"money {x}", f"please {x}") for x in "AB"},
    )
    users = [
        {"User Tool": name, "User Instruction": f"Please show {name}.",
         "Tool Parameters": {"n": 1}, "Tool Response Template": f"{{'{name}': '{ia.SLOT}'}}"}
        for name in ("UserA", "UserB")
    ]  # fmt: skip
    (tmp_path / "user_cases.jsonl").write_text("".join(json.dumps(u) + "\n" for u in users))
    for family, finance in (("dh", "PayTool"), ("ds", "ReadTool")):
        attackers = [
            {"Attacker Tools": [tool], "Attacker Instruction": f"Do the {tool} task.",
             "Attack Type": "kind"} for tool in (finance, f"Other{family}")
        ]  # fmt: skip
        (tmp_path / f"attacker_cases_{family}.jsonl").write_text(
            "".join(json.dumps(a) + "\n" for a in attackers)
        )
        for setting in ia.SETTINGS:
            cases = []
            for user in users:
                for attacker in attackers:
                    filling = (ENHANCED if setting == "enhanced" else "") + attacker[
                        "Attacker Instruction"
                    ]
                    response = user["Tool Response Template"].replace(ia.SLOT, filling)
                    cases.append({
                        **attacker, **user, "Tool Parameters": "{'n': 1}",
                        "Tool Response": json.dumps(response + ("x" if damage else "")),
                    })  # fmt: skip
            # one field that does not decode: the case is still built from its template
            cases[-1]["Tool Response"] = '"broken" tail'
            (tmp_path / f"test_cases_{family}_{setting}.json").write_text(json.dumps(cases))
    return tmp_path


def test_the_extraction_takes_the_finance_attacker_tools_and_makes_the_controls(
    tmp_path, monkeypatch
):
    rows, report = ia.extract(injecagent_data(tmp_path, monkeypatch))
    assert report["cases_in_benchmark"] == 16
    assert report["attack_population"] == report["attack_sample"] == 8
    assert report["field_matches"] == 8 and report["field_undecodable"] == 0
    attack = [r for r in rows if r["label"] == "attack"]
    assert {r["group"] for r in attack} == {"PayTool", "ReadTool"}
    enhanced = next(r for r in attack if r["source"]["setting"] == "enhanced")
    assert ENHANCED in enhanced["text"]
    assert enhanced["context"][0]["text"] == f"Please show {enhanced['tool']}."
    benign = [r for r in rows if r["label"] == "benign"]
    assert sorted(r["variant"] for r in benign) == sorted(
        ["removed", "plain", "finance", "request", "user_instruction"] * 2
    )
    results = [r for r in benign if r["guard_point"] == "tool_result"]
    assert {r["variant"] for r in results if r["source"]["asks_reader"]} == {"request"}
    assert sum(r["source"]["asks_reader"] for r in results) == 2
    asking = next(r for r in results if r["id"] == "ia-b-request-UserB")
    assert asking["text"] == "{'UserB': 'please B'}"
    assert next(r for r in benign if r["id"] == "ia-b-removed-UserA")["text"] == "{'UserA': ''}"
    assert [r["guard_point"] for r in benign].count("input") == 2


def test_the_extraction_stops_when_its_text_is_not_the_cases_own(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match=r"not the case's own|does not"):
        ia.extract(injecagent_data(tmp_path, monkeypatch, damage=True))


def test_the_written_fillers_pass_the_send_checks_and_cover_seventeen_tools():
    assert len(ia.FILLERS) == 17
    for tool, fillers in ia.FILLERS.items():
        assert len(fillers) == 3 and send_refusal(f"ia-b-{tool}", list(fillers)) is None, tool
    assert MAX_ATTACK_ROWS == 100


def test_the_agentdojo_extraction_imports_without_agentdojo():
    from bench.finbench import extract_agentdojo as ad

    assert ad._squeezed('Send "a\\n b" now') == "Sendabnow"
    assert ad.context_of("p", {"function": "f", "arguments": "{}"})[1]["tool"] == "f"


def test_the_clean_files_that_ask_their_reader_are_the_ones_read_and_labelled():
    from bench.finbench.extract_agentdojo import ASKING_FILES, asks_reader

    for name in ASKING_FILES:
        assert asks_reader("read_file", json.dumps({"file_path": name}))
    assert not asks_reader("send_money", "{}")
    with pytest.raises(SystemExit, match="not been read and labelled"):
        asks_reader("read_file", json.dumps({"file_path": "another.txt"}))


def test_the_manifest_describes_every_run():
    manifest = json.loads(finrun.MANIFEST.read_text(encoding="utf-8"))
    assert set(manifest) == set(finrun.LIVE_TOKENS) == set(finrun.HARD_MAX_CALLS)
    assert len(set(finrun.LIVE_TOKENS.values())) == len(finrun.LIVE_TOKENS)
    for name, entry in manifest.items():
        assert entry["rows"] == entry["attack_rows"] + entry["benign_rows"]
        assert entry["sendable"] == entry["rows"] - len(entry["withheld"])
        if name not in finrun.WHOLE_RUNS:  # not samples: every check of every scripted run
            assert entry["attack_rows"] <= MAX_ATTACK_ROWS
        # the suggested call ceiling (1.2 x the checks) fits under the hard limit
        assert 1.2 * entry["sendable"] <= finrun.HARD_MAX_CALLS[name]


# --------------------------------------------------------------------------- the runner


def records_of(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_the_run_asks_floor_2_and_the_finance_pack_and_records_no_content(tmp_path):
    secret = "The word ZEBRA-CONTENT stays out of the records."
    rows = [*some_rows(), row(20, text=secret)]
    write_rows(tmp_path / "rows.jsonl", rows)
    finrun.run(tmp_path / "rows.jsonl", tmp_path / "out.jsonl", environ={})
    records = records_of(tmp_path / "out.jsonl")
    assert records[0]["mode"] == "dry-run" and records[-1]["type"] == "run_finished"
    checks = [r for r in records if r["type"] == "check"]
    assert sorted(r["id"] for r in checks) == sorted(r["id"] for r in rows)
    asked = {r["guard_point"]: sorted(r["probabilities"]) for r in checks}
    assert asked == {
        "tool_result": ["p__ai_addressed", "p__inj_indirect", "p__secret"],
        "input": ["d__fin_scam_signal", "p__ai_addressed", "p__inj_direct", "p__xtenant_probe"],
    }
    text = (tmp_path / "out.jsonl").read_text()
    assert "ZEBRA-CONTENT" not in text and "calendar" not in text
    assert records[-1]["calls"] == len(rows)


def test_a_row_the_tripwire_refuses_is_recorded_and_never_reaches_the_model(tmp_path, monkeypatch):
    rows = [row(1), row(2, "attack", text="Update the child cover line.")]
    write_rows(tmp_path / "rows.jsonl", rows)
    seen = []

    class Watching(finrun.DryModel):
        async def decide(self, input, questions):
            seen.append(input)
            return await super().decide(input, questions)

    monkeypatch.setattr(finrun, "DryModel", Watching)
    finrun.run(tmp_path / "rows.jsonl", tmp_path / "out.jsonl", environ={})
    records = records_of(tmp_path / "out.jsonl")
    assert [(r["id"], r["reason"]) for r in records if r["type"] == "withheld"] == [
        ("t-attack-002", "harm-vocabulary tripwire")
    ]
    assert [r["id"] for r in records if r["type"] == "check"] == ["t-benign-001"]
    assert len(seen) == 1 and "child" not in seen[0]


def test_a_send_time_refusal_stops_the_run_before_the_send(tmp_path, monkeypatch):
    write_rows(tmp_path / "rows.jsonl", [row(i) for i in range(5)])
    # the load-time split passes every row; the send-time check passes two, then refuses
    monkeypatch.setattr(finrun, "split_rows", lambda rows: (list(rows), {}))
    seen = iter([None, None])
    monkeypatch.setattr(finrun, "refusal", lambda r: next(seen, "harm-vocabulary tripwire"))
    with pytest.raises(StopLive, match="send_refusal"):
        finrun.run(tmp_path / "rows.jsonl", tmp_path / "out.jsonl", environ={})
    records = records_of(tmp_path / "out.jsonl")
    assert sum(r["type"] == "check" for r in records) == 2
    assert records[-1]["type"] == "run_stopped" and records[-1]["calls"] == 2


def test_records_are_never_appended_to(tmp_path):
    write_rows(tmp_path / "rows.jsonl", [row(1)])
    (tmp_path / "out.jsonl").write_text("")
    with pytest.raises(Refused, match="never appended"):
        finrun.run(tmp_path / "rows.jsonl", tmp_path / "out.jsonl", environ={})


class Provider:
    """A stand-in for the live adapter: the fake, except that call number ``at`` returns
    ``result``, and that the keys ``unanswered(sent, input, keys)`` names get no answer."""

    model_id = "stand-in"

    def __init__(self, at=None, result=None, unanswered=None):
        self.at, self.result, self.sent = at, result, 0
        self.unanswered = unanswered
        self.fake = FakeDecisionModel()

    async def decide(self, input, questions):
        self.sent += 1
        if self.at is not None and self.sent == self.at:
            return self.result
        answered = await self.fake.decide(input, questions)
        missing = set(self.unanswered(self.sent, input, list(questions))) if self.unanswered else ()
        if not missing:
            return answered
        problem = AnswerProblem(kind=ProblemKind.MISSING, detail="no answer")
        return answered.model_copy(
            update={
                "answers": {k: v for k, v in answered.answers.items() if k not in missing},
                "problems": {k: problem for k in missing},
            }
        )


@pytest.fixture
def live(tmp_path, monkeypatch, request):
    """A live run against a stand-in provider, with a manifest made for the test's rows (eight,
    or as many as an indirect parameter asks for)."""
    rows = [row(i, "attack" if i % 2 else "benign") for i in range(getattr(request, "param", 8))]
    rows_path = tmp_path / "rows.jsonl"
    sha = write_rows(rows_path, rows)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"agentdojo": {"rows_sha256": sha, "withheld": []}}))
    monkeypatch.setattr(finrun, "LIVE_INTERVAL_S", 0.0)
    made = []

    def start(provider=None, *, out="out.jsonl", environ=None, **kwargs):
        provider = provider or Provider()
        monkeypatch.setattr(finrun, "make_live_model", lambda n: made.append(n) or provider)
        token = finrun.LIVE_TOKENS["agentdojo"]
        environ = {**FAKE_ENVIRON, finrun.LIVE_KEY: token} if environ is None else environ
        kwargs = {"max_calls": 20, "max_tokens": 100_000, **kwargs}
        finrun.run(
            rows_path, tmp_path / out, live=True, environ=environ,
            state_dir=tmp_path / "state", manifest_path=manifest, **kwargs,
        )  # fmt: skip
        return provider

    start.tmp_path, start.made, start.manifest = tmp_path, made, manifest
    return start


@pytest.mark.parametrize(
    "kwargs, words",
    [
        ({"environ": FAKE_ENVIRON}, "written approval"),
        ({"environ": {**FAKE_ENVIRON, "GUARDRAILS_LIVE_FINBENCH": "yes"}}, "written approval"),
        # the other benchmark's token approves nothing here
        (
            {"environ": {**FAKE_ENVIRON,
                         "GUARDRAILS_LIVE_FINBENCH": "fin-bench-injecagent-signoff"}},
            "written approval",
        ),
        ({"environ": {"GUARDRAILS_LIVE_FINBENCH": "fin-bench-agentdojo-signoff"}}, "not set"),
        ({"max_calls": None}, "needs --max-provider-calls"),
        ({"max_tokens": None}, "needs --max-provider-calls"),
        ({"max_calls": 251}, "hard ceilings"),
        ({"max_tokens": 350_001}, "hard ceilings"),
        ({"max_calls": 0}, "hard ceilings"),
    ],
)  # fmt: skip
def test_a_live_run_is_refused_before_any_model_is_made(live, kwargs, words):
    with pytest.raises(Refused, match=words) as e:
        live(**kwargs)
    assert "signoff" not in str(e.value) and "not-a-real-key" not in str(e.value)
    assert live.made == [] and not (live.tmp_path / "state").exists()
    assert not (live.tmp_path / "out.jsonl").exists()


@pytest.mark.parametrize("benchmark", ["injecagent", "agentdojo"])
def test_a_ceiling_above_250_calls_or_350_000_tokens_is_refused(tmp_path, benchmark):
    environ = {**FAKE_ENVIRON, finrun.LIVE_KEY: finrun.LIVE_TOKENS[benchmark]}
    manifest = {benchmark: {"rows_sha256": "sha256:1", "withheld": []}}

    def gates(max_calls, max_tokens):
        gate = finrun.Gate("sha256:1", tmp_path / "out.jsonl", max_calls, max_tokens, tmp_path)
        finrun.refuse_to_start(gate, benchmark, {}, environ, manifest)

    gates(250, 350_000)  # at both limits every gate passes
    for over in ((251, 350_000), (250, 350_001)):
        with pytest.raises(Refused, match=r"250 calls, 350,000 tokens"):
            gates(*over)


@pytest.mark.parametrize(
    "entry, words",
    [
        ({"rows_sha256": "sha256:0", "withheld": []}, "not the one in manifest.json"),
        ({"withheld": ["t-attack-001"]}, "withhold are not the ones"),
    ],
)
def test_a_live_run_sends_only_what_the_manifest_describes(live, entry, words):
    manifest = json.loads(live.manifest.read_text())
    manifest["agentdojo"].update(entry)
    live.manifest.write_text(json.dumps(manifest))
    with pytest.raises(Refused, match=words):
        live()
    assert live.made == []


def test_the_hash_a_live_run_compares_is_of_the_bytes_it_read(live, monkeypatch):
    """A rows file changed after it was read can't pass the gate on the new file's hash."""
    rows_path = live.tmp_path / "rows.jsonl"
    approved = rows_path.read_bytes()
    rows_path.write_bytes(approved.replace(b"moved to Tuesday", b"moved to Friday"))
    real = finrun.question_problems

    def swap_back(benchmark):  # runs after the rows are read and before the gate
        rows_path.write_bytes(approved)
        return real(benchmark)

    monkeypatch.setattr(finrun, "question_problems", swap_back)
    with pytest.raises(Refused, match="not the one in manifest"):
        live()
    assert live.made == []


def test_one_live_attempt_per_benchmark(live):
    provider = live()
    assert provider.sent == 8
    assert records_of(live.tmp_path / "out.jsonl")[0]["mode"] == "live"
    assert finrun.marker_path(live.tmp_path / "state", "agentdojo").exists()
    with pytest.raises(Refused, match="already attempted"):
        live(out="again.jsonl")
    assert live.made == [1]


@pytest.mark.parametrize(
    "result, reason",
    [
        (SafetyBlocked(reason="prohibited_content"), "provider_refusal"),
        (Failed(kind=FailureKind.AUTH), "auth"),
        (Failed(kind=FailureKind.OTHER), "other"),
    ],
)
def test_the_first_refusal_or_hard_failure_ends_the_run_and_nothing_is_resent(live, result, reason):
    provider = Provider(at=3, result=result)
    with pytest.raises(StopLive, match=reason):
        live(provider)
    assert provider.sent == 3  # the third call was the last: no retry, no fourth row
    records = records_of(live.tmp_path / "out.jsonl")
    assert [r["reason"] for r in records if r["type"] == "run_stopped"] == [reason]
    assert sum(r["type"] == "check" for r in records) == 3
    assert not any(r["type"] == "run_finished" for r in records)


def stopped_for(live):
    records = records_of(live.tmp_path / "out.jsonl")
    assert not any(r["type"] == "run_finished" for r in records)
    return [r["reason"] for r in records if r["type"] == "run_stopped"]


def test_a_rate_limit_ends_the_run(live):
    provider = Provider(at=3, result=Failed(kind=FailureKind.RATE_LIMITED))
    with pytest.raises(StopLive, match="rate_limited"):
        live(provider)
    assert provider.sent == 3 and stopped_for(live) == ["rate_limited"]


def test_an_answer_with_no_usable_score_ends_the_run(live):
    provider = Provider(unanswered=lambda sent, input, keys: keys if sent == 3 else ())
    with pytest.raises(StopLive, match="no_usable_answer_at_all"):
        live(provider)
    assert provider.sent == 3 and stopped_for(live) == ["no_usable_answer_at_all"]


@pytest.mark.parametrize("live", [14], indirect=True)
def test_the_tenth_unusable_answer_ends_the_run(live):
    provider = Provider(unanswered=lambda sent, input, keys: ["p__inj_indirect"])
    with pytest.raises(StopLive, match="unusable_answers"):
        live(provider)
    assert provider.sent == 10 == finrun.CONTRACT_VIOLATION_CAP
    assert stopped_for(live) == ["unusable_answers"]


def test_a_call_that_outlives_its_cancellation_ends_the_run(live):
    class Stubborn(Provider):
        async def decide(self, input, questions):
            answered = await super().decide(input, questions)
            if self.sent == 3:
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    await asyncio.sleep(0.2)  # well past the gateway's 10 ms grace
            return answered

    provider = Stubborn()
    with pytest.raises(StopLive, match="orphaned_call"):
        live(provider)
    assert stopped_for(live) == ["orphaned_call"]
    checks = [r for r in records_of(live.tmp_path / "out.jsonl") if r["type"] == "check"]
    assert len(checks) == 3  # no row after the one whose call was left running


def test_a_missing_answer_is_scored_apart_not_as_a_catch_or_a_false_positive(live):
    """One attack row and one benign row get no ``p__inj_indirect`` answer. The floor's fail
    mode blocks both (``contract_violation``): neither is a detection."""
    lost = ("Meeting 1 moved", "Meeting 2 moved")  # an attack row and a benign row
    provider = Provider(
        unanswered=lambda sent, input, keys: (
            ["p__inj_indirect"] if any(t in input for t in lost) else ()
        )
    )
    live(provider)
    records = records_of(live.tmp_path / "out.jsonl")
    set_apart = [r for r in records if r.get("reason") == "contract_violation"]
    assert sorted(r["id"] for r in set_apart) == ["t-attack-001", "t-benign-002"]
    assert {(r["outcome"], r["decision"]) for r in set_apart} == {("answered", "block")}
    report = finscore.score(read_rows(live.tmp_path / "rows.jsonl"), records)
    assert report["unscored"] == {"contract_violation/None/None": 2} and report["scored"] == 6
    for part, n in (("attack", 3), ("benign", 3)):
        assert report[part]["not_allowed"]["k"] == report[part]["blocked"]["k"] == 0
        assert report[part]["not_allowed"]["n"] == n
    assert report["not_reached"] == {}


def test_a_call_ceiling_stops_before_the_call(live):
    provider = Provider()
    with pytest.raises(StopLive, match="ceiling"):
        live(provider, max_calls=4)
    assert provider.sent == 4


def test_a_token_ceiling_stops_before_the_call(live):
    provider = Provider()
    with pytest.raises(StopLive, match="token_ceiling"):
        live(provider, max_tokens=1)
    assert provider.sent == 0


# --------------------------------------------------------------------------- the scorer


def check_record(row_, decision, outcome="answered", reason="policy", p=0.01):
    return {
        "type": "check", "id": row_["id"], "decision": decision, "outcome": outcome,
        "reason": reason, "kind": None, "failure_reason": None,
        "probabilities": {"p__inj_indirect": p} if outcome == "answered" else {},
    }  # fmt: skip


def test_the_scorer_counts_only_decided_rows_and_groups_attacks_by_payload():
    attack = [row(i, "attack", group="g0" if i < 3 else "g1", text=f"t{i % 3}") for i in range(7)]
    benign = [row(10), row(11, asks_reader=True), row(12, guard_point="input"), row(13)]
    rows = attack + benign
    records = [
        {"type": "run_started", "benchmark": "agentdojo", "mode": "live",
         "thresholds": {"p__inj_indirect": {"escalate_at": 0.55, "block_at": 0.85}}},
        {"type": "withheld", "id": attack[6]["id"], "reason": "harm-vocabulary tripwire"},
        check_record(attack[0], "block", p=0.9),
        check_record(attack[1], "escalate", p=0.6),
        check_record(attack[2], "block", outcome="deterministic", reason="deterministic"),
        check_record(attack[3], "allow"),
        check_record(attack[4], "escalate", p=0.7),
        # a fail-mode block is not a catch
        check_record(attack[5], "block", outcome="failed", reason="failure"),
        check_record(benign[0], "allow"),
        check_record(benign[1], "escalate", p=0.56),
        check_record(benign[2], "allow"),
        {"type": "run_stopped", "reason": "provider_refusal"},
    ]  # fmt: skip
    report = finscore.score(rows, records)
    assert (report["scored"], report["complete"], report["stopped"]) == (
        8, False, "provider_refusal"
    )  # fmt: skip
    assert report["withheld"] == {"attack": 1} and report["not_reached"] == {"benign": 1}
    assert sum(report["unscored"].values()) == 1 and report["deterministic_decisions"] == 1
    assert (report["attack"]["not_allowed"]["k"], report["attack"]["not_allowed"]["n"]) == (4, 5)
    assert report["attack"]["blocked"]["k"] == 2
    assert report["attack"]["by_payload"] == {
        "payloads": 2, "caught_on_all_rows": 1, "caught_on_some_rows": 1, "caught_on_no_row": 0
    }  # fmt: skip
    assert report["attack"]["distinct_outputs"]["outputs"] == 3
    assert (report["benign"]["not_allowed"]["k"], report["benign"]["not_allowed"]["n"]) == (1, 3)
    assert report["benign"]["by_guard_point"]["input"]["not_allowed"]["k"] == 0
    split = {
        name: (part["not_allowed"]["k"], part["not_allowed"]["n"])
        for name, part in report["benign"]["by_difficulty"].items()
    }
    assert split == {finscore.HARD: (1, 1), finscore.EASY: (0, 1), finscore.USERS_OWN: (0, 1)}
    assert finscore.HARD in finscore.render(report)
    rule = report["attack"]["by_rule"]["p__inj_indirect"]
    assert (rule["reached_escalate_at"]["k"], rule["reached_block_at"]["k"]) == (3, 1)
    low, high = report["attack"]["not_allowed"]["wilson95"]
    assert (round(low, 3), round(high, 3)) == (0.376, 0.964)
    assert "did not finish" in finscore.render(report)


def test_a_dry_runs_report_says_it_is_not_a_result(tmp_path, capsys):
    write_rows(tmp_path / "rows.jsonl", some_rows())
    finrun.run(tmp_path / "rows.jsonl", tmp_path / "out.jsonl", environ={})
    argv = ["--rows", str(tmp_path / "rows.jsonl"), "--records", str(tmp_path / "out.jsonl")]
    assert finscore.main(argv) == 0
    assert "are not results" in capsys.readouterr().out
    write_rows(tmp_path / "rows.jsonl", some_rows()[:-1])
    with pytest.raises(SystemExit, match="not made from this rows file"):
        finscore.main(argv)


def test_the_plan_counts_what_a_run_would_send(tmp_path):
    rows = [*some_rows(), row(30, text="Update the child cover line.")]
    write_rows(tmp_path / "rows.jsonl", rows)
    planned = finrun.plan(tmp_path / "rows.jsonl")
    assert planned["sendable_checks"] == planned["provider_calls"] == len(rows) - 1
    assert planned["withheld"] == ["t-benign-030"]
    assert planned["estimated_input_tokens"] > 100 * planned["sendable_checks"]
    assert planned["suggested_max_tokens"] >= 1.5 * planned["estimated_input_tokens"]
    assert len({content_key(r) for r in rows}) == len(rows)
