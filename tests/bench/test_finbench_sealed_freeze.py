"""The frozen settings of the sealed-set run (bench/finbench/sealed_freeze.py): the uncertain band,
the monotone combiner as plain numbers, and that the committed file is what the saved scores give.
Offline; the fits need numpy, scikit-learn and scipy and skip without them."""

from __future__ import annotations

import json
import random

import pytest
from bench.finbench import sealed_freeze as sf


def synthetic_rows(n=400, seed=3):
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        attack = i % 3 != 0
        base = rng.betavariate(9, 2) if attack else rng.betavariate(1.5, 7)
        other = rng.betavariate(3, 3)
        scores = {"p__inj_indirect": round(min(base, 0.99), 4), "p__ai_addressed": round(other, 4)}
        rows.append({
            "unit": f"u{i // 4}", "set": "s", "id": f"r{i}", "attack": attack,
            "scores": scores, "raw": {k: min(v + 0.001, 0.999) for k, v in scores.items()},
        })  # fmt: skip
    return rows


def test_a_key_round_trips_through_json_and_none_is_never_reached():
    assert sf.key_json((0.9, 0.8)) == [0.9, 0.8] and sf.key_json(0.5) == 0.5
    assert sf.key_json(None) is None and sf.key_value([0.9, 0.8]) == (0.9, 0.8)
    assert sf.reaches((0.9, 0.8), [0.9, 0.7]) and not sf.reaches((0.9, 0.6), [0.9, 0.7])
    assert not sf.reaches(0.99, None) and not sf.reaches(None, 0.5)


def test_the_band_holds_the_wanted_share_of_the_tuning_checks_around_the_threshold():
    from bench.finbench import harness_offline as ho

    rows = synthetic_rows()
    keys = [ho.top_key(r, "tiebreak") for r in rows]
    threshold = ho.fit_threshold(rows, keys, 0.05)
    band = sf.choose_band(rows, threshold)
    share = sum(sf.in_band(band, k) for k in keys) / len(keys)
    assert share == pytest.approx(band["tune_share"])
    assert sf.BAND_SHARE[0] <= share <= sf.BAND_SHARE[1]
    assert sf.key_value(band["lo"]) <= threshold < sf.key_value(band["hi"])
    assert band["tune_attacks_below"] <= band["allowance_attacks_below"] + 1e-9
    assert sf.choose_band(rows, threshold) == band
    assert not sf.in_band(band, None)


def test_the_monotone_combiner_is_frozen_as_numbers_that_reproduce_its_scores():
    pytest.importorskip("numpy")
    pytest.importorskip("scipy")
    pytest.importorskip("sklearn")
    rows = synthetic_rows()
    spec = sf.fit_combiner(rows)
    assert spec is not None and json.loads(json.dumps(spec)) == spec
    assert all(w >= 0 for w in spec["params"]["weights"])
    assert spec["rules"] == ["p__ai_addressed", "p__inj_indirect"]
    assert spec["oof_auc"] > 0.75 and spec["thresholds"]["5"] is not None
    attack = [sf.monotone_score(spec, r) for r in rows if r["attack"]]
    benign = [sf.monotone_score(spec, r) for r in rows if not r["attack"]]
    assert sum(attack) / len(attack) > sum(benign) / len(benign)
    higher = dict(rows[0], raw={**rows[0]["raw"], "p__inj_indirect": 0.999})
    lower = dict(rows[0], raw={**rows[0]["raw"], "p__inj_indirect": 0.01})
    assert sf.monotone_score(spec, higher) > sf.monotone_score(spec, lower)
    unasked = dict(rows[0], raw={"p__inj_indirect": rows[0]["raw"]["p__inj_indirect"]})
    assert isinstance(sf.monotone_score(spec, unasked), float)  # a rule not asked takes its mean


def test_the_committed_settings_are_what_the_saved_scores_give():
    pytest.importorskip("numpy")
    pytest.importorskip("scipy")
    pytest.importorskip("sklearn")
    from bench.finbench import harness_offline as ho
    from bench.finbench.layer import load_split
    from bench.finbench.layer_report import SPLIT

    frozen = sf.freeze(load_split(SPLIT), ho.load_models())
    assert sf.render(frozen) == sf.FROZEN.read_text(encoding="utf-8")
    a1 = frozen["models"]["A1"]
    assert sf.BAND_SHARE[0] <= a1["band"]["tune_share"] <= sf.BAND_SHARE[1]
    assert set(frozen["models"]) == {"A1", "plain"} and "band" not in frozen["models"]["plain"]
    assert frozen["thinking"]["max_tokens"] == 768
    for model in frozen["models"].values():
        assert set(model["score_thresholds"]) == {"tiebreak_5", "tiebreak_1", "raw_5", "raw_1"}
        assert set(model["combiner"]["thresholds"]) == {"5", "1"}
