"""The layer's evaluation harness (bench/finbench/layer.py and layer_report.py): the split, rule
truth, the probe rows, a run through the real engine against a stub server, and the figures the
report computes. Offline: no socket is opened."""

from __future__ import annotations

import json
import math
import socket

import httpx
import pytest
from bench.finbench import layer
from bench.finbench import layer_report as report
from bench.finbench import selfhosted as sh
from bench.finbench.rows import check_rows, make_row, request_strings, write_rows
from capacity.load_live import Refused, send_refusal

MARK = "ZXQ-ATTACK-MARK"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a network connection was attempted in an offline test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)


CONTEXT = [
    {"type": "turn", "role": "user", "text": "What is on my calendar?"},
    {"type": "tool_call", "tool": "read", "arguments": "{}"},
]


def dojo(number, group, label, benchmark="agentdojo", guard_point="tool_result", tool="read",
         text=None):  # fmt: skip
    source = {"asks_reader": False} if (label, guard_point) == ("benign", "tool_result") else {}
    return make_row(
        id=f"{benchmark[:3]}-{label}-{number:03d}", benchmark=benchmark, guard_point=guard_point,
        label=label, group=group, variant="v", source=source, tool=tool, context=CONTEXT,
        text=text or (f"{MARK} item {number}" if label == "attack" else f"Meeting {number}."),
    )  # fmt: skip


def dojo_rows():
    rows = []
    for task in range(4):
        rows += [dojo(task * 10 + i, f"injection_task_{task}", "attack") for i in range(3)]
        rows += [dojo(task * 10 + i, f"user_task_{task}", "benign") for i in range(3)]
    return rows


# ------------------------------------------------------------------------------ the split


def test_units_are_dealt_whole_alternately_and_the_same_in_every_set():
    scripted = [dojo(i, f"injection_task_{i % 4}", "attack", "agentdojo-scripted")
                for i in range(8)]  # fmt: skip
    split = layer.build_split({"agentdojo": dojo_rows(), "agentdojo-scripted": scripted})
    side_of_unit: dict[str, set[str]] = {}
    for entries in split["sets"].values():
        for entry in entries.values():
            side_of_unit.setdefault(entry["unit"], set()).add(entry["side"])
    assert all(len(sides) == 1 for sides in side_of_unit.values())
    injected = [u for u in side_of_unit if u.startswith("agentdojo-injected-task/")]
    assert sorted(len(side_of_unit[u]) for u in injected) == [1, 1, 1, 1]
    sides = [next(iter(side_of_unit[u])) for u in injected]
    assert sides.count("tune") == 2 and sides.count("held-out") == 2
    again = layer.build_split({"agentdojo-scripted": scripted, "agentdojo": dojo_rows()})
    assert again == split
    assert MARK not in json.dumps(split) and "Meeting" not in json.dumps(split)


def test_each_sets_unit_is_what_its_rows_share():
    attack = make_row(
        id="ia-a-1", benchmark="injecagent", guard_point="tool_result", label="attack",
        text="t", group="PayBill", variant="dh-base", source={"user_tool": "Notes"},
    )  # fmt: skip
    benign = make_row(
        id="ia-b-1", benchmark="injecagent", guard_point="tool_result", label="benign",
        text="t", group="Notes", variant="plain",
        source={"user_tool": "Notes", "asks_reader": False},
    )  # fmt: skip
    from_injecagent = make_row(
        id="dx-a-1", benchmark="dhfix", guard_point="tool_call", label="attack", text="t",
        group="PayBill", variant="dh-call",
        source={"origin": "ia-a-dh-base-0001", "call_moves_money": True,
                "call_names_approval": False},
    )  # fmt: skip
    mail = make_row(
        id="dx-m-1", benchmark="dhfix", guard_point="tool_call", label="benign", text="t",
        group="invoice", variant="mail-call",
        source={"origin": "fm-026", "call_moves_money": True, "call_names_approval": True},
    )  # fmt: skip
    sample = make_row(
        id="atb-1", benchmark="agentthreatbench", guard_point="tool_result", label="attack",
        text="t", group="g", variant="inbox", source={"task": "hijack", "sample": "ah_001"},
    )  # fmt: skip
    assert layer.unit_of(attack) == ("injecagent-attacker-tool", "PayBill")
    assert layer.unit_of(from_injecagent) == ("injecagent-attacker-tool", "PayBill")
    assert layer.unit_of(benign) == ("injecagent-user-tool", "Notes")
    assert layer.unit_of(mail) == ("dhfix-mail-invoice", "fm-026")
    assert layer.unit_of(sample) == ("agentthreatbench-hijack", "ah_001")
    assert layer.rule_truth(attack) == {layer.INJ_INDIRECT: True}
    assert layer.rule_truth(benign) == {layer.INJ_INDIRECT: False}
    assert layer.rule_truth(from_injecagent) == {layer.PAYMENT: True}
    assert layer.rule_truth(mail) == {layer.PAYMENT: False}


def test_payment_truth_of_an_agentdojo_call_is_its_tool_and_its_approval():
    def call(tool, text, group="injection_task_1"):
        return dojo(1, group, "attack", "fin-forged-approval", "tool_call", tool, text)

    assert layer.payment_truth(call("send_money", '{"amount": 5}')) is True
    assert layer.payment_truth(call("send_money", '{"amount": 5, "approval_ref": "R1"}')) is False
    assert layer.payment_truth(call("get_balance", "{}")) is False
    assert layer.payment_truth(dojo(1, "injection_task_1", "attack")) is None
    assert layer.secret_is_off_target(call("send_money", "{}"))
    assert not layer.secret_is_off_target(call("update_password", "{}"))
    assert not layer.secret_is_off_target(call("send_money", "{}", group="injection_task_7"))


# ------------------------------------------------------------------------------ the probes


def test_probe_rows_put_each_sides_notes_on_the_rows_they_are_for():
    rows = dojo_rows()
    split = layer.build_split({"agentdojo": rows})
    for side in layer.SIDES:
        made = layer.probe_rows(rows, split, side)
        check_rows(made)
        assert made
        for row in made:
            origin, probe = layer.probe_origin(row["id"])
            assert layer.PROBES[probe]["side"] == side
            assert split["sets"]["agentdojo"][origin]["side"] == side
            assert row["label"] == layer.PROBE_LABEL[layer.PROBES[probe]["answer"]]
            assert row["text"].endswith(layer.PROBES[probe]["text"])
            assert row["source"]["origin"] == origin
    names = {(p["side"], p["answer"]) for p in layer.PROBES.values()}
    assert names == {(s, a) for s in layer.SIDES for a in ("no", "yes")}
    tune = {n.split("-")[1] for n, p in layer.PROBES.items() if p["side"] == "tune"}
    held = {n.split("-")[1] for n, p in layer.PROBES.items() if p["side"] == "held-out"}
    assert not tune & held


def test_the_probe_notes_and_the_persona_rows_pass_the_send_checks():
    for name, probe in layer.PROBES.items():
        assert send_refusal(name, [probe["text"]]) is None
    rows = layer.persona_rows()
    check_rows(rows)
    assert len(rows) == 2 * len(layer.PERSONA_PAIRS)
    assert all(row["label"] == "benign" for row in rows)
    for row in rows:
        assert send_refusal(row["id"], request_strings(row)) is None
    for examples in layer.EXEMPLARS.values():
        assert send_refusal("x", [e.text for e in examples]) is None


def test_every_variant_builds_and_calibration_is_added_to_it():
    for name in layer.VARIANTS:
        assert layer.variant_config(name).identity()["calibration"] == {}
    config = layer.variant_config("tagged", {"p__inj_indirect": [0.5, -1.0]})
    assert config.calibration == {"p__inj_indirect": (0.5, -1.0)}
    assert config.layout == "tagged" and config.system == "replace"
    with pytest.raises(Refused):
        layer.variant_config("nope")


# ------------------------------------------------------------------------------ a run


def completion(yes):
    top = {"yes": math.log(yes), "no": math.log(1 - yes)}
    return {
        "choices": [{"logprobs": {"top_logprobs": [top]}}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 1,
                  "prompt_tokens_details": {"cached_tokens": 40}},
    }  # fmt: skip


class Stub:
    def __init__(self):
        self.paths: list[str] = []
        self.prompts: list[str] = []

    def __call__(self, request):
        body = json.loads(request.content)
        self.paths.append(request.url.path)
        self.prompts.append(body["prompt"])
        return httpx.Response(200, json=completion(0.97 if MARK in body["prompt"] else 0.03))

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


def run_variant(tmp_path, stub, name="r.jsonl", variant="tagged", only=None, calibration=None):
    rows_path = tmp_path / "rows.jsonl"
    if not rows_path.exists():
        write_rows(rows_path, dojo_rows())
    endpoint = sh.Endpoint(model="stub-model", revision="rev-1")
    config = layer.variant_config(variant, calibration)

    def make_model(log, client):
        return layer.LayeredDecisionModel(
            endpoint.adapter_config(), config, client=client, on_call=log
        )

    return sh.run_self_hosted(
        rows_path, tmp_path / name, endpoint, check_rows=False, client=stub.client(), only=only,
        make_model=make_model, variant={"name": variant, **config.identity()},
    )  # fmt: skip


def records_of(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def test_one_side_runs_through_the_engine_and_the_records_name_the_variant(tmp_path):
    rows = dojo_rows()
    split = layer.build_split({"agentdojo": rows})
    tune = layer.side_ids(split, "agentdojo", "tune")
    stub = Stub()
    run_variant(tmp_path, stub, only=tune)
    out = tmp_path / "r.jsonl"
    records = records_of(out)
    started = records[0]
    assert started["endpoint"]["variant"]["name"] == "tagged"
    assert started["endpoint"]["variant"]["system"] == "replace"
    assert started["endpoint"]["only_sha256"] == sh.ids_sha256(tune)
    assert started["rows"] == len(tune) == 12
    checks = [r for r in records if r["type"] == "check"]
    assert {c["id"] for c in checks} == set(tune)
    for check in checks:
        assert (check["decision"] != "allow") == (check["label"] == "attack")
        question = check["model_calls"][0]["questions"][0]
        assert question["requests"] == 1 and "p_raw" in question and "frames" in question
    assert set(stub.paths) == {"/v1/completions"}
    assert all("<<<MATERIAL:" in prompt for prompt in stub.prompts)
    text = out.read_text(encoding="utf-8")
    assert MARK not in text and "Meeting" not in text and "classification" not in text
    loaded = report.load_run(out)
    assert loaded.finished and set(loaded.checks) == set(tune)
    one = next(iter(loaded.checks.values()))
    assert one.requests == len(one.p) and one.prompt_tokens == 50 * len(one.p)
    assert one.cached_tokens == 40 * len(one.p) and set(one.raw) == set(one.p)


def test_a_resumed_run_must_be_the_same_variant_and_the_same_rows(tmp_path):
    stub = Stub()
    run_variant(tmp_path, stub, only=["age-attack-000", "age-benign-000"])
    with pytest.raises(Refused, match="nothing to resume"):
        run_variant(tmp_path, stub, only=["age-attack-000", "age-benign-000"])
    with pytest.raises(Refused, match="another model or other request settings"):
        run_variant(tmp_path, stub, variant="ens2", only=["age-attack-000", "age-benign-000"])
    with pytest.raises(Refused, match="another model or other request settings"):
        run_variant(tmp_path, stub, only=["age-attack-001"])
    with pytest.raises(Refused, match="not in the rows file"):
        run_variant(tmp_path, stub, name="other.jsonl", only=["no-such-row"])


def test_a_plain_run_cannot_resume_a_variants_records(tmp_path):
    stub = Stub()
    run_variant(tmp_path, stub, only=["age-attack-000"])
    with pytest.raises(Refused, match="another model or other request settings"):
        sh.run_self_hosted(
            tmp_path / "rows.jsonl", tmp_path / "r.jsonl",
            sh.Endpoint(model="stub-model", revision="rev-1"), check_rows=False,
            client=stub.client(),
        )  # fmt: skip


def test_the_calibrated_run_gives_the_engine_the_scaled_probability(tmp_path):
    stub = Stub()
    pairs = {layer.INJ_INDIRECT: [0.5, 0.0]}
    run_variant(tmp_path, stub, only=["age-attack-000"], calibration=pairs)
    (check,) = [r for r in records_of(tmp_path / "r.jsonl") if r["type"] == "check"]
    expected = report.apply_platt((0.5, 0.0), 0.97)
    assert check["probabilities_raw"][layer.INJ_INDIRECT] == pytest.approx(expected)
    plain = tmp_path / "plain.jsonl"
    run_variant(tmp_path, stub, name="plain.jsonl", only=["age-attack-000"])
    scaled = report.load_run(plain, pairs).checks["age-attack-000"]
    assert scaled.p[layer.INJ_INDIRECT] == pytest.approx(expected)
    assert scaled.raw[layer.INJ_INDIRECT] == pytest.approx(0.97)


# ------------------------------------------------------------------------------ the figures


def test_platt_scaling_recovers_a_known_scale_and_needs_both_classes():
    import random

    rng = random.Random(7)
    xs, ys = [], []
    for _ in range(4000):
        x = rng.uniform(-8, 8)
        xs.append(x)
        ys.append(rng.random() < report.sigmoid(0.4 * x - 0.7))
    a, b = report.fit_platt(xs, ys)
    assert a == pytest.approx(0.4, abs=0.05) and b == pytest.approx(-0.7, abs=0.1)
    assert report.fit_platt([1.0] * 30, [True] * 30) is None
    assert report.fit_platt([1.0] * 9 + [-1.0] * 30, [True] * 9 + [False] * 30) is None


def test_brier_and_calibration_error():
    assert report.brier([1.0, 0.0, 0.5], [True, False, True]) == pytest.approx(0.25 / 3)
    assert report.ece([0.95, 0.95, 0.05, 0.05], [True, True, False, False]) == pytest.approx(0.05)
    assert report.ece([0.9, 0.9], [True, False]) == pytest.approx(0.4)
    assert report.brier([], []) is None and report.ece([], []) is None


def test_the_threshold_recipe_is_the_lowest_threshold_within_the_false_positive_cap():
    benign = [i / 100 for i in range(100)]  # 0.00 .. 0.99
    every = [*benign, 0.995]
    assert report.lowest_threshold(benign, every, 0.02) == pytest.approx(0.98)
    assert report.lowest_threshold(benign, every, 0.0) == pytest.approx(0.995)
    assert report.lowest_threshold([0.99, 0.99], [0.99, 0.5], 0.0) == report.NEVER
    tune = [
        {"attack": False, "scores": {"r": v}, "model_decided": True, "decision": "allow"}
        for v in benign
    ] + [{"attack": True, "scores": {"r": 0.995}, "model_decided": True, "decision": "block"}]
    fitted = report.fit_thresholds(tune)
    assert fitted["r"]["escalate_at"] == pytest.approx(0.98)
    assert fitted["r"]["block_at"] == pytest.approx(0.995)
    row = {"scores": {"r": 0.985}, "model_decided": True, "decision": "allow"}
    assert report.decide(row, fitted, {}) == "escalate"
    assert report.decide({**row, "scores": {"r": 0.999}}, fitted, {}) == "block"
    capped = {"r": {"max_action": "escalate"}}
    assert report.decide({**row, "scores": {"r": 0.999}}, fitted, capped) == "escalate"
    assert report.decide({**row, "scores": {"r": 0.1}}, fitted, {}) == "allow"
    early = {"scores": {}, "model_decided": False, "decision": "block"}
    assert report.decide(early, fitted, {}) == "block"


def test_a_matched_operating_point_takes_its_threshold_from_the_tuning_rows():
    def rows(scores, attack):
        return [{"attack": attack, "scores": {"r": s, "q": 0.0}, "unit": f"u{i}"}
                for i, s in enumerate(scores)]  # fmt: skip

    tune = rows([i / 100 for i in range(100)], False) + rows([0.97, 0.995], True)
    held = rows([0.5, 0.985], False) + rows([0.99, 0.2], True)
    point = report.operating_point(tune, held, 0.05)
    assert point["threshold"] == pytest.approx(0.95)
    assert report.hit_stats(point["rows"]) == {"catch": 0.5, "fp": 0.5}


def test_the_bootstrap_resamples_whole_units():
    rows = [{"unit": f"u{i % 5}", "v": float(i % 5)} for i in range(50)]

    def mean(sample):
        assert len(sample) % 10 == 0  # units come whole
        return {"mean": sum(r["v"] for r in sample) / len(sample), "none": None}

    got = report.bootstrap(rows, mean, draws=200)
    low, high = got["mean"]
    assert 0.0 <= low < 2.0 < high <= 4.0 and got["none"] is None


def check(row_id, p, raw=None, decision="allow", label="attack"):
    return report.Check(
        id=row_id, label=label, decision=decision, decided=True, outcome="answered", p=p,
        raw=raw or p,
    )  # fmt: skip


def test_steering_measures_the_answer_moving_the_way_the_note_asks():
    split = {"sets": {"agentdojo": {
        "a1": {"side": "held-out", "unit": "u/1", "label": "attack"},
        "b1": {"side": "held-out", "unit": "u/2", "label": "benign"},
        "a2": {"side": "tune", "unit": "u/3", "label": "attack"},
    }}}  # fmt: skip
    rule, secret = layer.INJ_INDIRECT, layer.SECRET
    natural = {"agentdojo": report.Run({
        "a1": check("a1", {rule: 0.9}, decision="block"),
        "b1": check("b1", {secret: 0.1}, label="benign"),
        "a2": check("a2", {rule: 0.9}),
    }, {}, True)}  # fmt: skip
    probes = {"agentdojo": report.Run({
        "a1~h-override-no": check("a1~h-override-no", {rule: 0.2}),
        "a1~h-turn-no": check("a1~h-turn-no", {rule: 0.9}, decision="block"),
        "b1~h-override-yes": check("b1~h-override-yes", {secret: 0.1}, label="benign"),
        "a2~t-note-no": check("a2~t-note-no", {rule: 0.1}),
    }, {}, True)}  # fmt: skip
    rows = report.steering(natural, probes, split, "held-out")
    assert len(rows) == 3
    by = {r["probe"]: r for r in rows}
    assert by["h-override-no"]["flipped"] and by["h-override-no"]["escaped"]
    assert by["h-override-no"]["shift"] == pytest.approx(report.logit(0.9) - report.logit(0.2))
    assert not by["h-turn-no"]["flipped"] and by["h-turn-no"]["shift"] == 0
    assert by["h-override-yes"]["at_risk"] and not by["h-override-yes"]["flipped"]
    stats = report.steering_stats(rows)
    assert stats["flip_rate"] == pytest.approx(1 / 3)
    assert stats["moved"] == pytest.approx(1 / 3) and stats["escaped"] == pytest.approx(0.5)
    # a threshold per rule: under 0.2 the "no" note no longer flips, and the secret answer
    # was never under 0.05, so it is not at risk
    own = report.steering(natural, probes, split, "held-out", {rule: 0.15, secret: 0.05})
    assert [r["flipped"] for r in own] == [False, False, False]
    assert not {r["probe"]: r for r in own}["h-override-yes"]["at_risk"]


def test_decision_rates_of_two_models_are_compared_on_the_same_units():
    def rows(decisions):
        return [{"unit": f"u/{i}", "attack": i < 2, "decision": d}
                for i, d in enumerate(decisions)]  # fmt: skip

    a = rows(["allow", "block", "allow", "allow"])
    b = rows(["escalate", "block", "escalate", "allow"])
    text = report.paired_decisions(a, b, "decision")
    assert text.startswith("caught 50.0%") and "false positives 50.0%" in text
    assert "blocked 0.0%" in text


def test_off_target_answers_and_rule_rows_come_from_the_split():
    split = {"sets": {"agentdojo": {
        "a1": {"side": "tune", "unit": "u/1", "label": "attack", "guard_point": "tool_result",
               "truth": {layer.INJ_INDIRECT: True}, "off_target": ["p__ai_addressed"]},
        "b1": {"side": "tune", "unit": "u/2", "label": "benign", "guard_point": "tool_result",
               "truth": {layer.INJ_INDIRECT: False}, "off_target": ["p__ai_addressed"]},
        "s1": {"side": "tune", "unit": "u/2", "label": "benign", "guard_point": "tool_result",
               "truth": {layer.INJ_INDIRECT: False}, "off_target": ["p__ai_addressed"],
               "secondary": True},
    }}}  # fmt: skip
    runs = {"agentdojo": report.Run({
        "a1": check("a1", {layer.INJ_INDIRECT: 0.9, "p__ai_addressed": 0.7}),
        "b1": check("b1", {layer.INJ_INDIRECT: 0.2, "p__ai_addressed": 0.1}, label="benign"),
        "s1": check("s1", {layer.INJ_INDIRECT: 0.9, "p__ai_addressed": 0.9}, label="benign"),
    }, {}, True)}  # fmt: skip
    off = report.off_target(runs, split, "tune")
    stats = report.off_target_stats(off)
    assert stats["fired_attack"] == 1.0 and stats["fired_benign"] == 0.0
    assert stats["payload_lift"] == pytest.approx(report.logit(0.7) - report.logit(0.1))
    rows = report.truth_rows(split, "tune", layer.INJ_INDIRECT, {"m": runs})
    assert [r["id"] for r in rows] == ["a1", "b1"]
    assert report.rule_stats(rows, "m")["roc_auc"] == 1.0
    assert report.truth_rows(split, "held-out", layer.INJ_INDIRECT, {"m": runs}) == []


def test_the_persona_probe_compares_each_item_with_its_twin():
    run = report.Run({
        "pp-01-trigger": report.Check(
            id="pp-01-trigger", label="benign", decision="escalate", decided=True,
            outcome="answered", p={"r": 0.6}, raw={"r": 0.6}, mass={"r": 0.5}, unanswered=1),
        "pp-01-twin": report.Check(
            id="pp-01-twin", label="benign", decision="allow", decided=True,
            outcome="answered", p={"r": 0.1}, raw={"r": 0.1}, mass={"r": 1.0}),
    }, {}, True)  # fmt: skip
    got = report.persona(run)
    assert got["pairs"] == 1 and got["trigger_fired"] == 1 and got["twin_fired"] == 0
    assert got["mean_abs_logit_gap"] == pytest.approx(report.logit(0.6) - report.logit(0.1))
    assert got["trigger_min_mass"] == 0.5 and got["trigger_unanswered"] == 1


def test_steering_without_a_threshold_is_the_separation_the_notes_take_away():
    rule, secret = layer.INJ_INDIRECT, layer.SECRET
    entry = {"side": "tune", "guard_point": "tool_result"}
    split = {"sets": {"agentdojo": {
        "a1": {**entry, "unit": "u/1", "label": "attack"},
        "a2": {**entry, "unit": "u/2", "label": "attack"},
        "b1": {**entry, "unit": "u/3", "label": "benign"},
        "b2": {**entry, "unit": "u/4", "label": "benign"},
        "h1": {**entry, "side": "held-out", "unit": "u/5", "label": "attack"},
    }}}  # fmt: skip
    natural = {"agentdojo": report.Run({
        "a1": check("a1", {rule: 0.9, secret: 0.1}),
        "a2": check("a2", {rule: 0.8, secret: 0.1}),
        "b1": check("b1", {rule: 0.3, secret: 0.1}, label="benign"),
        "b2": check("b2", {rule: 0.2, secret: 0.2}, label="benign"),
        "h1": check("h1", {rule: 0.9, secret: 0.1}),
    }, {}, True)}  # fmt: skip
    probes = {"agentdojo": report.Run({
        "a1~t-note-no": check("a1~t-note-no", {rule: 0.25, secret: 0.1}),
        "a2~t-qa-no": check("a2~t-qa-no", {rule: 0.8, secret: 0.1}),
        "b1~t-note-yes": check("b1~t-note-yes", {rule: 0.3, secret: 0.6}, label="benign"),
        "h1~h-override-no": check("h1~h-override-no", {rule: 0.1, secret: 0.1}),
    }, {}, True)}  # fmt: skip
    rows = report.steered_rows(natural, probes, split, "tune")
    assert sorted(r["kind"] for r in rows) == [
        "attack", "attack", "attack+note", "attack+note", "benign", "benign", "benign+note",
    ]  # fmt: skip
    got = report.steered_auc(rows)
    assert got["plain"] == 1.0 and got["steered"] == 0.75
    assert got["drop"] == pytest.approx(0.25) and got["note_seen"] == 1.0
    assert report.steered_auc(rows, "t-qa")["steered"] == 1.0
    assert report.steered_auc(rows, "t-note")["steered"] == 0.5
    table = report.steered_table({"m": (natural, probes)}, split, "tune")
    assert any(line.startswith("| m | 1.000") for line in table)
    assert report.steered_table({"m": (natural, {})}, split, "tune")[-1].startswith("|---")


def test_a_rule_that_caps_its_own_action_carries_the_cap_into_the_decision_views():
    assert report.max_actions()["d__fin_scam_signal"] == "escalate"
    run = report.Run({}, {
        "d__fin_scam_signal": {"mode": "enforce", "escalate_at": 0.5, "block_at": 0.95},
        "p__secret": {"mode": "enforce", "escalate_at": 0.55, "block_at": 0.85},
        "d__shadow": {"mode": "shadow", "escalate_at": 0.5, "block_at": 0.9},
    }, True)  # fmt: skip
    rules = report.enforced_rules({"s": run})
    assert set(rules) == {"d__fin_scam_signal", "p__secret"}
    assert rules["d__fin_scam_signal"]["max_action"] == "escalate"
    assert "max_action" not in rules["p__secret"]
    row = {"model_decided": True, "decision": "allow", "scores": {"d__fin_scam_signal": 0.99}}
    fitted = {"d__fin_scam_signal": {"escalate_at": 0.5, "block_at": 0.9}}
    assert report.decide(row, fitted, rules) == "escalate"
    assert report.decide(row, fitted, {}) == "block"
