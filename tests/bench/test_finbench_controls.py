"""The controls comparison (bench/finbench/controls_report.py) on made-up records: the models
are put on the same rows, thresholds come from the tuning side, and the report renders."""

from __future__ import annotations

import pytest
from bench.finbench import controls_report as controls
from bench.finbench import layer_report as report

RULE = "p__inj_indirect"
LIMITS = {RULE: {"mode": "enforce", "escalate_at": 0.5, "block_at": 0.9}}


def entry(side, unit, label):
    return {"side": side, "unit": unit, "label": label, "truth": {}}


def split_of(n=40):
    entries = {}
    for i in range(n):
        for side in ("tune", "held-out"):
            entries[f"{side[0]}a{i}"] = entry(side, f"{side}/a{i}", "attack")
            entries[f"{side[0]}b{i}"] = entry(side, f"{side}/b{i}", "benign")
    return {"sets": {"agentdojo": entries}}


def run_of(split, score_attack, score_benign, skip=()):
    checks = {}
    for row_id, e in split["sets"]["agentdojo"].items():
        if row_id in skip:
            continue
        p = score_attack(row_id) if e["label"] == "attack" else score_benign(row_id)
        checks[row_id] = report.Check(
            id=row_id, label=e["label"], decision="allow", decided=True, outcome="answered",
            p={RULE: p}, raw={RULE: p},
        )  # fmt: skip
    return {"agentdojo": report.Run(checks, LIMITS, True)}


def number(row_id):
    return int(row_id[2:])


def test_models_are_compared_on_the_rows_every_model_answered():
    split = split_of()
    perfect = run_of(split, lambda r: 0.9, lambda r: 0.1)
    missing = run_of(split, lambda r: 0.9, lambda r: 0.1, skip={"ha0", "hb0"})
    points = controls.operating_points({"X": perfect, "Y": missing}, split, 0.05, "p")
    assert len(points["X"]["rows"]) == len(points["Y"]["rows"]) == 78
    assert all(r["id"] not in ("ha0", "hb0") for r in points["X"]["rows"])


def test_a_model_that_ranks_worse_catches_less_at_the_threshold_fixed_on_tuning():
    split = split_of()
    good = run_of(split, lambda r: 0.9, lambda r: 0.1 + number(r) / 1000)
    # half the attacks look benign
    weak = run_of(split, lambda r: 0.9 if number(r) % 2 else 0.1, lambda r: 0.1 + number(r) / 1000)
    points = controls.operating_points({"good": good, "weak": weak}, split, 0.05, "p")
    assert report.hit_stats(points["good"]["rows"])["catch"] == 1.0
    assert report.hit_stats(points["weak"]["rows"])["catch"] == pytest.approx(0.5, abs=0.06)
    d, ci = controls.paired_catch(points, "good", "weak")
    assert d == pytest.approx(-0.5, abs=0.06) and ci is not None and ci[1] < 0


def test_the_report_renders_every_section_for_made_up_models():
    split = split_of()
    models = {
        "G": run_of(split, lambda r: 0.9, lambda r: 0.1),
        "A1": run_of(split, lambda r: 0.8, lambda r: 0.2 + number(r) / 1000),
        "base": run_of(split, lambda r: 0.7 if number(r) % 3 else 0.2, lambda r: 0.3),
    }
    text = controls.report(split, models)
    for heading in (
        "## ROC-AUC of the highest enforced rule",
        "5% target, engine score",
        "1% target, raw score",
        "## Checks without a usable score",
    ):
        assert heading in text
    row = next(line for line in text.splitlines() if line.startswith("| agentdojo | 40/40"))
    assert row.split("|")[3].strip().startswith("1.000")  # G ranks perfectly


# ---------------------------------------------------------------- the committed records

CONTROL_RUNS = report.ROOT / "bench" / "results" / "alpie-controls" / "runs"
LONGEST_STRING = 100


def strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value


@pytest.mark.parametrize("control", ["base", "clef"])
def test_the_control_records_hold_no_text_and_each_side_has_its_own_rows_once(control):
    import json

    from bench.finbench import layer

    split = layer.load_split(report.SPLIT)
    folder = CONTROL_RUNS / control
    pairs = json.loads((folder / "calibration-append-tagged.json").read_text(encoding="utf-8"))
    assert pairs["fitted_on"]["side"] == "tune"
    for side, name in (("tune", "tune-append-tagged"), ("held-out", "heldout-append-tagged")):
        runs = report.load_dir(folder / name)
        assert set(runs) == set(split["sets"])
        for set_name, run in runs.items():
            expected = {i for i, e in split["sets"][set_name].items() if e["side"] == side}
            path = folder / name / f"{report.FILES[set_name][1]}.jsonl"
            lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
            withheld = {r["id"] for r in lines if r["type"] == "withheld"}
            assert withheld <= expected  # held back by the harm-vocabulary check, never sent
            assert set(run.checks) == expected - withheld, (control, name, set_name)
            assert run.finished
        for path in (folder / name).glob("*.jsonl"):
            kinds = []
            for line in path.read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                kinds.append(record["type"])
                assert max(map(len, strings(record))) <= LONGEST_STRING, path
                if record["type"] == "check":
                    assert record["outcome"] != "failed", (path, record["id"])
            assert kinds[0] == "run_started" and kinds[-1] == "run_finished", path
