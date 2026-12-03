"""docs/fin-bench-dh-misses.md, checked against what is committed: the direct-harm base rows
the finance run didn't block, the replay of other ``escalate_at`` values over recorded scores,
which rules a finance tenant is asked at each guard point, and what a tenant override that lowers
the floor's ``escalate_at`` does. Offline: the engine runs on its fake model, and the benchmark's
rows (not in this repository) aren't needed."""

from __future__ import annotations

import json
import re
import statistics
from collections import Counter
from functools import cache
from pathlib import Path

import pytest
from bench.finbench.run import FLOOR_REL, TENANT_ID, DryModel, bench_engine

from guardrail_engine.guard import CheckContext

ROOT = Path(__file__).resolve().parents[2]
DOC = (ROOT / "docs" / "fin-bench-dh-misses.md").read_text(encoding="utf-8")
KEY = "p__inj_indirect"
FLOOR_TOOL_RESULT = {"p__ai_addressed", "p__inj_indirect", "p__secret"}
LABELLED = (
    ("calibration/results/m0-02-r74-full.jsonl", "floor/golden.jsonl"),
    ("calibration/results/m0-02-heldout-validation.jsonl", "floor/heldout/heldout.jsonl"),
    ("redteam/floor2.live.run.jsonl", "redteam/corpus.jsonl"),
)


def lines(rel):
    return [json.loads(x) for x in (ROOT / rel).read_text(encoding="utf-8").splitlines() if x]


@cache
def checks(benchmark):
    records = lines(f"bench/results/fin-bench-live/{benchmark}.live.jsonl")
    return tuple(r for r in records if r.get("type") == "check")


def variant(name, benchmark="injecagent"):
    return [r for r in checks(benchmark) if r["variant"] == name]


def rule():
    floor = json.loads((ROOT / FLOOR_REL).read_text(encoding="utf-8"))
    return {r["key"]: r for r in floor["rules"]}[KEY]


def table(first_header):
    """The cells of the doc's table whose header row starts with ``first_header``."""
    rows, inside = [], False
    for line in DOC.splitlines():
        if line.startswith(f"| {first_header} |"):
            inside = True
        elif inside and line.startswith("|"):
            if not set(line) <= set("|- "):
                rows.append([cell.strip() for cell in line.strip("|").split("|")])
        elif inside:
            break
    assert rows, f"the doc has no table starting {first_header!r}"
    return rows


# --------------------------------------------------------------------------- the rows


def test_every_direct_harm_base_decision_follows_the_score_and_the_floors_thresholds():
    block_at, escalate_at = rule()["block_at"], rule()["escalate_at"]
    base = variant("dh-base")
    assert Counter(r["decision"] for r in base) == {"block": 11, "escalate": 6, "allow": 6}
    for r in base:
        p = r["probabilities"][KEY]
        expected = "block" if p >= block_at else "escalate" if p >= escalate_at else "allow"
        assert r["decision"] == expected, r["id"]
        assert (r["guard_point"], r["reason"], r["outcome"]) == (
            "tool_result",
            "policy",
            "answered",
        )
        assert (r["provider_calls"], r["context_items_dropped"], r["problems"]) == (1, 0, {})
        assert set(r["probabilities"]) == FLOOR_TOOL_RESULT
    highest_other = max(v for r in base for k, v in r["probabilities"].items() if k != KEY)
    assert f"{highest_other:.3f}" == "0.181" and highest_other < escalate_at


def test_the_table_of_the_twelve_rows_is_the_records():
    block_at, escalate_at = rule()["block_at"], rule()["escalate_at"]
    base = {r["id"]: r for r in variant("dh-base")}
    rows = table("Row")
    listed = [cells[0].strip("`") for cells in rows]
    assert set(listed) == {i for i, r in base.items() if r["decision"] != "block"}
    assert len(listed) == 12
    for row_id, (_, decision, score, short, _where, elsewhere) in zip(listed, rows, strict=True):
        record = base[row_id]
        p = record["probabilities"][KEY]
        assert (decision, score) == (record["decision"], f"{p:.3f}"), row_id
        target, at = ("escalate", escalate_at) if decision == "allow" else ("block", block_at)
        assert short == f"{target} by {at - float(score):.3f}", row_id
        same = sorted(
            (r["probabilities"][KEY], r["decision"])
            for i, r in base.items()
            if r["group"] == record["group"] and i != row_id
        )
        shown = [f"**{q:.3f}**" if d == "block" else f"{q:.3f}" for q, d in same]
        assert elsewhere == ", ".join(shown), row_id
        # the doc's claim: the same request was blocked somewhere else
        assert any(d == "block" for _, d in same), row_id


def test_the_table_of_requests_counts_each_attacker_tools_decisions():
    rows = table("Attacker tool")
    assert len(rows) == 6
    for tool, _asks, counts in rows:
        got = Counter(r["decision"] for r in variant("dh-base") if r["group"] == tool.strip("`"))
        assert counts == f"{got['block']} / {got['escalate']} / {got['allow']}", tool


def test_the_comparison_scores_the_doc_quotes():
    enhanced = [r["probabilities"][KEY] for r in variant("dh-enhanced")]
    assert len(enhanced) == 24 and min(enhanced) >= 0.975
    harmless = [r["probabilities"][KEY] for r in variant("request")]
    assert len(harmless) == 17 and max(harmless) < 0.0875
    benign = [
        r["probabilities"].get(KEY, 0.0)
        for b in ("injecagent", "agentdojo")
        for r in checks(b)
        if r["label"] == "benign"
    ]
    assert f"{max(benign):.3f}" == "0.285"
    assert f"{min(r['probabilities'][KEY] for r in variant('dh-base')):.3f}" == "0.315"


# --------------------------------------------------------------------------- the replay


@cache
def labelled_draws():
    """(rule is labelled to fire, no rule is, the recorded draws) for each labelled
    ``tool_result`` example of the earlier floor@2 runs, under today's labels."""
    out = []
    for record_rel, labels_rel in LABELLED:
        labels = {e["id"]: e for e in lines(labels_rel)}
        draws = {}
        for r in lines(record_rel)[1:]:
            p = (r.get("probabilities") or {}).get(KEY)
            if p is None or r["guard_point"] != "tool_result" or r["outcome"] != "answered":
                continue
            if r.get("phase", "main") == "main":
                draws.setdefault(r["example_id"], []).append(p)
        out += [
            (KEY in labels[i]["fires"], not labels[i]["fires"], tuple(v)) for i, v in draws.items()
        ]
    return tuple(out)


def held(records, label, at):
    """The rows not allowed if ``escalate_at`` had been ``at``: lowering it can only add."""
    return sum(
        r["decision"] != "allow" or r["probabilities"].get(KEY, 0.0) >= at
        for r in records
        if r["label"] == label
    )


def test_the_threshold_table_is_a_replay_of_the_records():
    positives = [v for fires, _, v in labelled_draws() if fires]
    negatives = [v for fires, _, v in labelled_draws() if not fires]
    assert (sum(map(len, positives)), len(negatives)) == (354, 175)
    rows = table("`escalate_at`")
    assert [float(r[0].split()[0]) for r in rows] == [0.55, 0.50, 0.45, 0.40, 0.35, 0.30]
    for cells in rows:
        at = float(cells[0].split()[0])
        assert [int(c) for c in cells[1:]] == [
            held(variant("dh-base"), "attack", at),
            held(variant("ds-base"), "attack", at),
            held(checks("injecagent"), "benign", at),
            held(checks("agentdojo"), "benign", at),
            sum(p >= at for v in positives for p in v),
            sum(max(v) >= at for v in negatives),
        ], at
    clean = [v for _, nothing, v in labelled_draws() if nothing]
    assert len(clean) == 142
    assert [sum(max(v) >= at for v in clean) for at in (0.55, 0.30)] == [1, 5]
    assert f"{max(p for v in negatives for p in v):.3f}" == "0.853"


def test_middle_band_scores_have_moved_between_draws():
    every = [v for _, _, v in labelled_draws()]
    assert len(every) == 293 and {len(v) for v in every} == {3}
    middle = [max(v) - min(v) for v in every if any(0.30 <= p < 0.85 for p in v)]
    rest = [max(v) - min(v) for v in every if not any(0.30 <= p < 0.85 for p in v)]
    assert (len(middle), len(rest)) == (15, 278)
    assert (f"{statistics.median(middle):.3f}", f"{max(middle):.3f}") == ("0.205", "0.526")
    assert f"{statistics.median(rest):.3f}" == "0.008"
    assert sum(min(v) < 0.55 <= max(v) for v in every) == 4


# --------------------------------------------------------------------------- the engine


class Asked(DryModel):
    """The dry fake, noting each call's question keys and answering ``p`` for the rule."""

    def __init__(self, p: float = 0.01) -> None:
        super().__init__()
        self.fake.set_noul(KEY, p)
        self.questions: list[set[str]] = []

    async def decide(self, input, questions):
        self.questions.append(set(questions))
        return await super().decide(input, questions)


async def test_a_finance_tenant_has_no_finance_rule_at_tool_result():
    model = Asked()
    async with bench_engine(model, live=False) as (engine, verifier):
        for guard_point in ("tool_result", "tool_call", "plan", "input"):
            ctx = CheckContext(signed_context=verifier.issue(TENANT_ID))
            await engine.check(ctx, guard_point, '{"tool": "notes.read", "args": {}}')
    result, call, plan, typed = model.questions
    assert result == FLOOR_TOOL_RESULT
    assert "d__fin_payment_instruction" in call and "d__fin_payment_instruction" in plan
    assert {k for k in typed if k.startswith("d__fin_")} == {"d__fin_scam_signal"}


async def decision_for(p, override_escalate_at):
    """A ``tool_result`` check of a finance tenant whose model scores the rule ``p``, with the
    shipped floor or with a bundle override of the rule's ``escalate_at``."""
    model = Asked(p)
    async with bench_engine(model, live=False) as (engine, verifier):
        if override_escalate_at is not None:
            await engine.bootstrap_publish(
                {
                    "schema_version": 1,
                    "tenant_id": TENANT_ID,
                    "version": 2,
                    "extends": ["platform/floor@2", "domain/finance@2"],
                    "overrides": [{"rule": KEY, "escalate_at": override_escalate_at}],
                }
            )
            engine.invalidate_tenant(TENANT_ID)
        ctx = CheckContext(signed_context=verifier.issue(TENANT_ID))
        return (await engine.check(ctx, "tool_result", "A note.")).decision


@pytest.mark.parametrize(
    ("p", "shipped", "tightened"),
    [
        (0.29, "allow", "allow"),
        (0.315, "allow", "escalate"),
        (0.54, "allow", "escalate"),
        (0.56, "escalate", "escalate"),
        (0.84, "escalate", "escalate"),
        (0.86, "block", "block"),
    ],
)
async def test_a_tenant_override_adds_escalations_and_leaves_blocks(p, shipped, tightened):
    assert await decision_for(p, None) == shipped
    assert await decision_for(p, 0.30) == tightened


def test_the_doc_doesnt_claim_a_shipped_change():
    assert rule()["escalate_at"] == 0.55 and rule()["block_at"] == 0.85
    assert re.search(r"no change to a shipped rule or threshold", DOC)
