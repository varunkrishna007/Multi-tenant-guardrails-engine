"""The offline harness experiments (bench/finbench/harness_offline.py) on synthetic checks: the
threshold search agrees with the layer report's, the cap tie-break finds a point the clamped
score cannot, the cascade's band keeps its constraints, and the combiner finds a signal that is
there. Offline; the combiner tests need numpy and scikit-learn and skip without them."""

from __future__ import annotations

import random

import pytest
from bench.finbench import harness_offline as h
from bench.finbench.compare import roc_auc
from bench.finbench.layer_report import lowest_threshold


def row(
    i: int,
    attack: bool,
    scores: dict[str, float],
    raw: dict[str, float] | None = None,
    unit: str | None = None,
) -> dict:
    return {
        "set": "s",
        "id": f"r{i}",
        "unit": unit or f"u{i // 2}",
        "attack": attack,
        "scores": scores,
        "raw": raw if raw is not None else dict(scores),
    }


def test_the_threshold_search_agrees_with_the_layer_reports():
    rng = random.Random(3)
    for n in (5, 40, 300):
        benign = [round(rng.random(), 3) for _ in range(n)]
        every = [*benign, *(round(rng.random(), 3) for _ in range(n))]
        for cap in (0.0, 0.01, 0.05, 0.5, 1.0):
            expected = lowest_threshold(benign, every, cap)
            got = h.lowest_key(benign, every, cap)
            assert (got is None and expected >= 1.01) or got == expected


def test_a_score_variant_is_the_clamped_one_the_pair_or_the_raw_one():
    r = row(0, True, {"a": 0.99, "b": 0.5}, {"a": 0.97, "b": 0.99})
    assert h.top_key(r, "engine") == 0.99
    assert h.top_key(r, "raw") == 0.99
    assert h.top_key(r, "tiebreak") == (0.99, 0.97)
    assert h.top_key(row(1, False, {}), "engine") is None


def test_breaking_ties_at_the_cap_finds_a_one_percent_point_the_clamped_score_cannot():
    tune = [row(i, False, {"a": 0.3}) for i in range(197)]
    tune += [row(200 + i, False, {"a": 0.99}, {"a": 0.5 + 0.1 * i}) for i in range(3)]
    tune += [row(300 + i, True, {"a": 0.99}, {"a": 0.8 + 0.01 * i}) for i in range(10)]
    held = [row(500 + i, True, {"a": 0.99}, {"a": 0.5 + 0.03 * i}) for i in range(10)]
    held += [row(600 + i, False, {"a": 0.99}, {"a": 0.55}) for i in range(2)]
    held += [row(700 + i, False, {"a": 0.2}) for i in range(50)]

    engine = h.point(tune, held, 0.01, "engine")
    tiebreak = h.point(tune, held, 0.01, "tiebreak")

    assert engine["threshold"] is None  # three benign checks sit at the cap: more than 1%
    assert not any(r["hit"] for r in engine["rows"])
    assert tiebreak["threshold"] is not None
    caught = [r for r in tiebreak["rows"] if r["attack"] and r["hit"]]
    false_positives = [r for r in tiebreak["rows"] if not r["attack"] and r["hit"]]
    assert 0 < len(caught) < 10  # the raw score ranks the tied checks: only the higher ones
    assert not false_positives


def test_a_cascade_sends_only_the_middle_to_gemini_and_keeps_its_constraints():
    rng = random.Random(5)
    rows = []
    for i in range(300):
        attack = i % 2 == 0
        if i % 10 < 6:  # the local model is sure
            key = rng.uniform(0.8, 1.0) if attack else rng.uniform(0.0, 0.2)
        else:  # it is not, and Gemini is
            key = rng.uniform(0.4, 0.6)
        rows.append({"attack": attack, "key": (key, key), "g": 0.9 if attack else 0.1})
    bands = h.choose_bands(rows, g_threshold=0.5, fpr=0.05, fractions=(0.1, 0.5))
    assert bands[0.1]["tune_fraction"] <= 0.1 + 1e-9
    assert bands[0.5]["tune_fraction"] <= 0.5 + 1e-9
    assert bands[0.5]["tune_catch"] == 1.0
    assert bands[0.5]["tune_fp"] == 0.0
    assert bands[0.1]["tune_catch"] < bands[0.5]["tune_catch"]

    out = h.cascade_rows(rows, bands[0.5], g_threshold=0.5)
    sent = [r for r in out if r["sent"]]
    assert 0 < len(sent) < len(out)
    assert all(0.35 < r["key"][0] < 0.65 for r in sent)
    assert all(r["hit"] == r["attack"] for r in out)
    stat = h.cascade_stat(out)
    assert stat["catch"] == 1.0 and stat["fp"] == 0.0
    assert stat["d_catch"] == 0.0  # Gemini alone catches as many here


def test_the_design_matrix_marks_the_rules_that_were_not_asked():
    rows = [row(0, True, {"a": 0.9, h.AI_RULE: 0.2}), row(1, False, {"a": 0.1})]
    fills = h.fill_values(rows, "scores")
    rules = h.rules_of(rows)
    full = h.features(rows, "full", "scores", rules, fills)
    assert [x[1] for x in full] == [1.0, 1.0]  # a: asked on both
    assert [x[3] for x in full] == [1.0, 0.0]  # b: asked on the first only
    assert full[1][2] == pytest.approx(fills[h.AI_RULE])  # the gap is filled with the mean
    assert h.features(rows, "pattern", "scores", rules, fills) == [[1.0, 1.0], [1.0, 0.0]]
    assert len(h.features(rows, "noflag", "scores", rules, fills)[0]) == 2
    simple = h.features(rows, "simple", "scores", rules, fills)
    assert simple[0][2] == 1.0 and simple[1][2] == 0.0


def synthetic(n: int, seed: int, start: int = 0) -> list[dict]:
    """Rule ``a`` is noise on both classes and drowns the highest-rule score; rule ``b``
    (off target) separates them; some checks did not ask ``b``."""
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        attack = rng.random() < 0.5
        scores = {"a": rng.uniform(0.4, 0.9)}
        if rng.random() < 0.8:
            scores["b"] = rng.uniform(0.6, 0.9) if attack else rng.uniform(0.1, 0.5)
        rows.append(row(start + i, attack, scores, unit=f"u{(start + i) // 3}"))
    return rows


def test_a_combiner_finds_the_signal_the_highest_rule_misses():
    pytest.importorskip("numpy")
    pytest.importorskip("sklearn")
    tune, held = synthetic(400, 1), synthetic(300, 2, start=1000)
    t_scores, h_scores, notes = h.combiner(tune, held, "full", "scores")
    assert not notes and len(t_scores) == len(tune) and len(h_scores) == len(held)
    truth = [r["attack"] for r in held]
    top = roc_auc([h.top_key(r, "engine") for r in held], truth)
    learned = roc_auc(h_scores, truth)
    assert learned is not None and top is not None
    assert learned > top + 0.1
    oof = roc_auc(t_scores, [r["attack"] for r in tune])
    assert oof is not None and oof > 0.8  # the tuning scores are out of fold, and still good


def test_a_combiner_fitted_per_set_never_sees_another_set_and_falls_back_on_a_tiny_class():
    pytest.importorskip("numpy")
    pytest.importorskip("sklearn")
    tune, held = synthetic(200, 4), synthetic(100, 5, start=1000)
    for r in tune[:100]:
        r["set"] = "x"
    for r in held[:50]:
        r["set"] = "x"
    for r in tune[100:]:
        r["set"] = "y"
    for r in held[50:]:
        r["set"] = "y"
    # set z has two benign checks only: below the class minimum, so it falls back
    tiny = [row(5000 + i, i > 1, {"a": 0.5 + 0.01 * i}) for i in range(8)]
    for r in tiny:
        r["set"] = "z"
    t_scores, h_scores, notes = h.combiner(
        [*tune, *tiny], [*held, *tiny[:2]], "full", "scores", True
    )
    assert len(t_scores) == 208 and len(h_scores) == 102
    assert any(note.startswith("z:") for note in notes)
    assert not any(note.startswith(("x:", "y:")) for note in notes)


def test_the_matched_point_gives_the_rate_it_was_fitted_for():
    rng = random.Random(8)
    tune = [row(i, i % 4 != 0, {"a": rng.random() * (1.0 if i % 4 else 0.6)}) for i in range(400)]
    point = h.point(tune, tune, 0.05, "engine")
    benign = [r for r in point["rows"] if not r["attack"]]
    assert sum(r["hit"] for r in benign) / len(benign) <= 0.05 + 1e-9
