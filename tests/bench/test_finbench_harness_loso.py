"""The leave-one-set-out check (bench/finbench/harness_loso.py) on synthetic checks: a fold never
fits on the set it scores, the fixed rules pick the rule they say, the monotone combiner keeps
its weights at zero or above, and a rule the fitting sets never asked keeps its shipped
thresholds. Offline; the combiner tests need numpy, scikit-learn and scipy and skip without
them."""

from __future__ import annotations

import random

import pytest
from bench.finbench import harness_loso as lo
from bench.finbench.compare import roc_auc


def row(i: int, set_name: str, attack: bool, scores: dict[str, float]) -> dict:
    return {
        "set": set_name,
        "id": f"{set_name}-{i}",
        "unit": f"{set_name}-u{i // 3}",
        "attack": attack,
        "decision": "allow",
        "model_decided": True,
        "scores": scores,
        "raw": dict(scores),
    }


def two_sided(sets: tuple[str, ...], n: int = 12) -> tuple[list[dict], list[dict]]:
    tune = [row(i, s, i % 2 == 0, {"a": 0.2 + 0.05 * i}) for s in sets for i in range(n)]
    held = [row(100 + i, s, i % 2 == 0, {"a": 0.3 + 0.05 * i}) for s in sets for i in range(n)]
    return tune, held


def test_a_loso_fold_fits_without_the_set_it_scores():
    sets = lo.SETS[:3]
    tune, held = two_sided(sets)
    folds = lo.make_folds(tune, held, lo.LOSO, secondary=True)
    assert [name for name, _, _ in folds] == list(sets)
    for name, fit, test in folds:
        assert fit and all(r["set"] != name for r in fit)
        assert all(r["set"] == name for r in test)
        assert {r["side"] for r in test} == {"held-out", "tune"}
    primary = lo.make_folds(tune, held, lo.LOSO)
    assert all(r["side"] == "held-out" for _, _, test in primary for r in test)


def test_the_in_set_fold_is_the_offline_protocol():
    tune, held = two_sided(lo.SETS[:2])
    (name, fit, test), *rest = lo.make_folds(tune, held, lo.INSET)
    assert not rest and name == "all six"
    assert len(fit) == len(tune) and len(test) == len(held)


def test_evaluate_fits_each_threshold_on_its_own_fold_and_merges_with_the_in_set_run():
    tune, held = two_sided(lo.SETS[:3], 20)
    methods = {lo.BASE: lo.keyed("tiebreak")}
    loso_rows, _ = lo.evaluate(methods, lo.make_folds(tune, held, lo.LOSO, True), lo.LOSO)
    inset_rows, _ = lo.evaluate(methods, lo.make_folds(tune, held, lo.INSET), lo.INSET)
    merged = lo.merge_inset(loso_rows, inset_rows)
    assert len(merged) == len(held)  # the tuning-side rows of the secondary view are dropped
    assert all(f"hit0.05|{lo.INSET}|{lo.BASE}" in r and f"hit0.05|{lo.LOSO}|{lo.BASE}" in r
               for r in merged)  # fmt: skip
    assert len(loso_rows) == len(held) + len(tune)


def test_the_fixed_rules_pick_the_rule_they_name():
    both = row(0, "s", True, {lo.INJ: 0.4, lo.AI: 0.7, "p__secret": 0.9})
    no_inj = row(1, "s", True, {lo.AI: 0.7, "p__secret": 0.9})
    only_ai = row(2, "s", False, {lo.AI: 0.6})
    assert lo.fixed_key(both, "inj_first") == (0.4, 0.4)
    assert lo.fixed_key(both, "inj_first_ai") == (0.7, 0.7)
    assert lo.fixed_key(both, "no_ai") == (0.9, 0.9)
    assert lo.fixed_key(no_inj, "inj_first") == (0.9, 0.9)
    assert lo.fixed_key(no_inj, "inj_first_ai") == (0.9, 0.9)
    assert lo.fixed_key(only_ai, "no_ai") == (0.6, 0.6)
    # the literal reading, the highest of all enforced rules, is the engine score
    assert lo.ho.top_key(both, "engine") == 0.9


def test_a_rule_the_fitting_sets_never_asked_keeps_its_shipped_thresholds():
    tune, held = two_sided(("x", "y"))
    for r in held:
        if r["set"] == "y":
            r["scores"] = {"a": r["scores"]["a"], "only_y": 0.95}
    limits = {
        "a": {"escalate_at": 0.55, "block_at": 0.85},
        "only_y": {"escalate_at": 0.55, "block_at": 0.85},
    }
    rows, info = lo.loso_decisions(tune, held, limits)
    assert info["checks"] == {"y": 12}
    assert info["rules"] == {"y": {"only_y"}}
    flagged = [r for r in rows if r["set"] == "y"]
    assert all(r["loso"] == "block" for r in flagged)  # shipped: 0.95 reaches the block line
    assert all(r["inset"] == "block" for r in flagged)  # the in-set fit never saw it either


def synthetic(n: int, seed: int, offset: int = 0) -> list[dict]:
    """Rule ``a`` is noise; rules ``b`` and ``c`` carry the signal; ``c`` is sometimes unasked."""
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        attack = rng.random() < 0.5
        scores = {"a": rng.uniform(0.3, 0.9)}
        scores["b"] = rng.uniform(0.5, 0.9) if attack else rng.uniform(0.1, 0.6)
        if rng.random() < 0.7:
            scores["c"] = rng.uniform(0.6, 0.95) if attack else rng.uniform(0.1, 0.5)
        rows.append(row(offset + i, "s", attack, scores))
    return rows


def test_the_monotone_combiner_has_no_negative_weight_and_finds_the_signal():
    np = pytest.importorskip("numpy")
    pytest.importorskip("sklearn")
    pytest.importorskip("scipy")
    tune, held = synthetic(300, 1), synthetic(200, 2, offset=1000)
    rules = lo.ho.rules_of(tune)
    fills = lo.ho.fill_values(tune, "raw")
    x = lo.ho.features(tune, "noflag", "raw", rules, fills)
    fitted = lo.fit_monotone(x, [r["attack"] for r in tune], [r["unit"] for r in tune])
    assert fitted is not None
    scorer, oof = fitted
    assert len(oof) == len(tune)
    # a rule firing can only raise the score: raising one input never lowers the output
    base = x[0]
    for j in range(len(base)):
        bumped = [v + (1.0 if k == j else 0.0) for k, v in enumerate(base)]
        assert scorer([bumped])[0] >= scorer([base])[0] - 1e-9
    held_x = lo.ho.features(held, "noflag", "raw", rules, fills)
    truth = [r["attack"] for r in held]
    learned = roc_auc(scorer(held_x), truth)
    top = roc_auc([lo.ho.top_key(r, "engine") for r in held], truth)
    assert learned is not None and top is not None and learned > top + 0.1
    assert np.isfinite(oof).all()


def test_the_monotone_combiner_refuses_a_class_that_is_too_small():
    pytest.importorskip("numpy")
    pytest.importorskip("sklearn")
    pytest.importorskip("scipy")
    x = [[0.1], [0.2], [0.3], [0.4]]
    assert lo.fit_monotone(x, [True, False, False, False], ["a", "b", "c", "d"]) is None
