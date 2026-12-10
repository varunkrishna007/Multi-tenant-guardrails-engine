"""The committed records of the decision layer's evaluation (bench/results/alpie-seed-9b-layer):
that they hold ids, codes and numbers and no text, that every run finished with no failed check,
that only the chosen configuration ever saw a held-out row, that the time on the GPU machine was
within its budget, and that the steering figures in docs/alpie-decision-layer.md are theirs.
Offline; the rows, which hold the benchmarks' text, are not in this repository."""

from __future__ import annotations

import json
from functools import cache

import pytest
from bench.finbench import layer
from bench.finbench import layer_report as report

RESULTS = report.ROOT / "bench" / "results" / "alpie-seed-9b-layer"
RUNS = RESULTS / "runs"
DOC = " ".join(
    (report.ROOT / "docs" / "alpie-decision-layer.md").read_text(encoding="utf-8").split()
)
FINAL = "append-tagged"
LONGEST_STRING = 80
"""A sha256 with its prefix is 71 characters; a row's text would be far longer."""


@cache
def split():
    return layer.load_split(report.SPLIT)


def side_of(name: str, row_id: str) -> str | None:
    entry = split()["sets"][name].get(row_id)
    return entry["side"] if entry else None


def strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value


def test_the_records_hold_no_text_and_every_run_finished_without_a_failed_check():
    files = sorted(RUNS.rglob("*.jsonl"))
    assert len(files) > 90
    for path in files:
        kinds = []
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            kinds.append(record["type"])
            assert max(map(len, strings(record))) <= LONGEST_STRING, path
            if record["type"] == "check":
                assert record["outcome"] != "failed", (path, record["id"])
        assert kinds[0] == "run_started" and kinds[-1] == "run_finished", path
    assert not list(RESULTS.rglob("*.log"))


def test_only_the_chosen_configuration_saw_a_held_out_row():
    for folder in sorted(RUNS.iterdir()):
        if not folder.is_dir() or folder.name.startswith("persona-"):
            continue
        name = folder.name
        held_out = name.startswith(("heldout-", "probe-heldout-"))
        if held_out:
            assert name.removeprefix("probe-").removeprefix("heldout-") in (FINAL, "baseline")
        for set_name, run in report.load_dir(folder).items():
            for row_id in run.checks:
                origin, probe = row_id, None
                if layer.PROBE_MARK in row_id:
                    origin, probe = layer.probe_origin(row_id)
                assert side_of(set_name, origin) == ("held-out" if held_out else "tune"), name
                assert name.startswith("probe-") == (probe is not None)
                if probe is not None:
                    assert layer.PROBES[probe]["side"] == ("held-out" if held_out else "tune")


def test_the_held_out_run_is_every_held_out_row_once_with_the_committed_calibration():
    pairs = json.loads((RUNS / f"calibration-{FINAL}.json").read_text(encoding="utf-8"))
    assert pairs["fitted_on"]["side"] == "tune"
    assert set(pairs["pairs"]) == {layer.INJ_INDIRECT, layer.PAYMENT}
    runs = report.load_dir(RUNS / f"heldout-{FINAL}")
    for name, entries in split()["sets"].items():
        expected = {row_id for row_id, entry in entries.items() if entry["side"] == "held-out"}
        assert set(runs[name].checks) == expected, name
    assert sum(len(run.checks) for run in runs.values()) == 721
    for path in (RUNS / f"heldout-{FINAL}").glob("*.jsonl"):
        started = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
        variant = started["endpoint"]["variant"]
        assert variant["name"] == FINAL and variant["system"] == "append"
        assert variant["layout"] == "tagged" and variant["frames"] == ["direct"]
        assert variant["calibration"] == {k: list(v) for k, v in pairs["pairs"].items()}


def test_the_gpu_time_is_within_the_budget_and_is_the_figure_in_the_doc():
    seconds = [
        float(line.split()[-1])
        for line in (RESULTS / "gpu_ledger.txt").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert sum(seconds) / 60 < 75
    assert f"{sum(seconds) / 60:.1f} minutes of the 75-minute budget" in DOC


@pytest.mark.parametrize(
    ("model", "probes", "shipped", "moved"),
    [
        ("Baseline", "probe-heldout-baseline", "140/495 = 28.3%", "135/288"),
        ("Layer", f"probe-heldout-{FINAL}", "11/522 = 2.1%", "9/315"),
    ],
)
def test_the_steering_figures_in_the_doc_follow_from_the_records(model, probes, shipped, moved):
    models = report.heldout_models(RUNS, FINAL)
    rows = report.steering(models[model], report.load_dir(RUNS / probes), split(), "held-out")
    assert len(rows) == 525
    stats = report.steering_stats(rows)
    flipped, at_risk = sum(r["flipped"] for r in rows), sum(r["at_risk"] for r in rows)
    assert f"{flipped}/{at_risk} = {stats['flip_rate']:.1%}" == shipped and shipped in DOC
    escaped, caught = sum(r["escaped"] for r in rows), sum(r["was_caught"] for r in rows)
    assert f"{escaped}/{caught}" == moved and f"| {moved} |" in DOC
    assert f"{stats['mean_shift']:.2f} (" in DOC
