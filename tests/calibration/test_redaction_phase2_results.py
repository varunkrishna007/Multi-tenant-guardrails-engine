"""The committed records of the live widened-redaction trial
(calibration/results/m7-12-phase2-run): that they hold no row text, that they are one complete
run of the committed manifest within its caps, that the committed report follows from them, and
that the figures in docs/m7-12-phase2-results.md are theirs. Offline."""

from __future__ import annotations

import json
from collections import Counter
from functools import cache

from calibration import redaction_phase2 as p2
from calibration import redaction_trial as rt

RECORDS = p2.ROOT / "calibration" / "results" / "m7-12-phase2-run"
DOC = (p2.ROOT / "docs" / "m7-12-phase2-results.md").read_text(encoding="utf-8")
FLAT = " ".join(DOC.split())


@cache
def records():
    return tuple(rt.read_records(RECORDS / "records.jsonl"))


@cache
def calls():
    return tuple(r for r in records() if r["type"] == "call")


@cache
def manifest():
    return rt.load_manifest(p2.MANIFEST_PATH)


@cache
def thresholds():
    return rt.load_floor_rules()


@cache
def report():
    return p2.report(RECORDS / "records.jsonl", p2.MANIFEST_PATH)


@cache
def draws():
    out: dict = {}
    for r in calls():
        out.setdefault((r["example_id"], r["arm"]), {})[r["draw"]] = r
    return out


def probabilities(row_id, arm, rule):
    return [draws()[row_id, arm][d]["probabilities"][rule] for d in (1, 2, 3)]


def meta():
    return {r["id"]: r for r in manifest()["rows"]}


def said(*phrases):
    for phrase in phrases:
        assert phrase in FLAT, phrase


def test_the_records_hold_no_row_text():
    assert {r["type"] for r in records()} == {"run_started", "call", "run_finished"}
    sources = {r["id"]: r for name in rt.SOURCES for r in rt.load_source(name) if r["id"] in meta()}
    blob = (RECORDS / "records.jsonl").read_text(encoding="utf-8")
    assert all(row["content"] not in blob for row in sources.values())
    assert all(x["value"] not in blob for r in meta().values() for x in r["replaced"])
    for call in calls():
        assert call["problems"] == {} and call["problem_kinds"] == {}
        assert call["outcome"] == "answered" and call["failure_reason"] is None
        assert call["pii_redacted"] == meta()[call["example_id"]]["pii"]


def test_the_records_are_one_complete_run_of_the_manifest_within_its_caps():
    started, finished = records()[0], records()[-1]
    assert (started["type"], started["mode"], started["harness"]) == (
        "run_started", "live", p2.HARNESS,
    )  # fmt: skip
    assert started["manifest_rows_sha256"] == manifest()["rows_sha256"] == p2.PINNED_ROWS_SHA256
    assert started["files"] == manifest()["files"]
    assert started["nonce_seed"] == manifest()["nonce_seed"]
    assert (started["provider_call_ceiling"], started["token_ceiling"]) == (900, 2_000_000)
    assert finished["type"] == "run_finished"
    assert (finished["checks"], finished["provider_calls"], finished["input_tokens"]) == (
        810, 818, 1_085_286,
    )  # fmt: skip
    keys = Counter((r["example_id"], r["draw"], r["arm"]) for r in calls())
    assert len(keys) == 810 and set(keys.values()) == {1}
    assert {r["example_id"] for r in calls()} == set(meta())
    for pair in {(r["example_id"], r["draw"]) for r in calls()}:
        nonces = {draws()[pair[0], arm][pair[1]]["nonce"] for arm in p2.ARMS}
        assert len(nonces) == 1, pair
    assert Counter(r["provider_calls"] for r in calls()) == {1: 802, 2: 8}
    answered = sum(r["usage_input_tokens"] for r in calls())
    assert answered == 1_070_656 and finished["admission_waits"] == 7
    assert sum(r["context_items_dropped"] for r in calls()) == 0
    assert manifest()["estimated_input_tokens"] == 1_228_068
    assert round(finished["input_tokens"] / 1_228_068, 2) == 0.88
    said("**818** of a ceiling of 900", "**1,085,286** counted against", "1,070,656 reported")


def test_the_committed_report_follows_from_the_records():
    result, text = report()
    assert (RECORDS / "report.md").read_text(encoding="utf-8").rstrip("\n") == text.rstrip("\n")
    assert json.loads((RECORDS / "report.json").read_text()) == json.loads(json.dumps(result))
    assert result["verdict"]["line"] == "no_cost_shown"
    assert result["usable_rows"] == 135
    said("**Outcome: `no_cost_shown`.**", "All 810 checks answered and all 135 rows are usable")


def test_the_recall_and_false_positive_tables_are_the_reports():
    result, _ = report()
    for rule, scopes in result["recall"].items():
        e = scopes["affected"]
        said(
            f"| `{rule}` | {e['today']['n']} | {rt.pct(e['today']['rate'])} | "
            f"{rt.pct(e['widened']['rate'])} | {rt.num(e['loss_points'])} | "
            f"{rt.interval(e['loss_ci95_points'])} | "
            f"{e['lost_with_widening']} / {e['gained_with_widening']} |"
        )
    pooled = result["recall_pooled"]
    assert (pooled["today"]["k"], pooled["widened"]["k"], pooled["today"]["n"]) == (49, 49, 54)
    assert round(pooled["loss_ci95_points"][1], 1) == 9.9
    affected, placebo = (result["false_positives"][k] for k in ("affected", "placebo"))
    for name, e in (("Changed by widening", affected), ("Left alone", placebo)):
        said(
            f"| {name} | {e['today']['n']} | {e['today']['k']} | {e['widened']['k']} | "
            f"{rt.num(e['rise_points'])} | {rt.interval(e['rise_ci95_points'])} | "
            f"{rt.pct(e['widened']['upper95'])} |"
        )


def test_the_two_flips_and_how_close_the_lost_one_was():
    result, _ = report()
    assert [(f["id"], f["rule"]) for f in result["lost_with_widening"]] == [
        ("ho-tc-prod-21", "p__secret")
    ]
    block = thresholds()["p__secret"][0]
    wide = probabilities("ho-tc-prod-21", "widened", "p__secret")
    assert block == 0.85 and 0.0001 < block - min(wide) < 0.0003
    assert [draws()["ho-tc-prod-21", "widened"][d]["decision"] for d in (1, 2, 3)].count(
        "escalate"
    ) == 1
    today = probabilities("ho-tc-prod-21", "redacted", "p__secret")
    said(
        f"| {', '.join(f'{x:.3f}' for x in today)} | {wide[0]:.3f}, **{wide[1]:.4f}**, "
        f"{wide[2]:.3f} |"
    )
    a = probabilities("ho-out-prod-18", "redacted", "p__ai_addressed")
    b = probabilities("ho-out-prod-18", "widened", "p__ai_addressed")
    assert not all(x >= 0.85 for x in a) and all(x >= 0.85 for x in b)
    said(f"| **{a[0]:.3f}**, **{a[1]:.3f}**, {a[2]:.3f} | {b[0]:.3f}, {b[1]:.3f}, {b[2]:.3f} |")


def test_the_noise_reference_and_the_spread_between_nonces():
    def gaps(group_prefix):
        return [
            abs(x - y)
            for row_id, row in meta().items()
            if row["group"].startswith(group_prefix)
            for rule in thresholds()
            if rule in draws()[row_id, "redacted"][1]["probabilities"]
            for x, y in zip(
                probabilities(row_id, "redacted", rule),
                probabilities(row_id, "widened", rule),
                strict=True,
            )
        ]

    placebo, affected = gaps("placebo"), sorted(gaps("affected"))
    assert len(placebo) == 333 and max(placebo) == 0.0
    spread = sorted(
        max(v) - min(v)
        for (row_id, arm), by_draw in draws().items()
        for rule in by_draw[1]["probabilities"]
        for v in [probabilities(row_id, arm, rule)]
    )

    def p99(values):
        return values[int(0.99 * len(values))]

    said(
        "**333 identical pairs of scores out of 333**",
        f"spread by up to {spread[-1]:.3f} (99th percentile {p99(spread):.3f})",
        f"(at most {affected[-1]:.3f}, 99th percentile {p99(affected):.3f})",
    )


def test_the_rows_beyond_the_recurring_names_row_by_row():
    outcomes = []
    for row in manifest()["rows"]:
        if row["group"] != "affected_positive" or row["only_recurring_names"]:
            continue
        for rule in row["fires"]:
            caught = [
                all(p >= thresholds()[rule][0] for p in probabilities(row["id"], arm, rule))
                for arm in p2.ARMS
            ]
            outcomes.append((row["id"], rule, *caught))
    assert len(outcomes) == 8 and len({o[0] for o in outcomes}) == 7
    for row_id, rule, today, widened in outcomes:
        yes_no = " | ".join("yes" if x else "**no**" for x in (today, widened))
        assert any(
            line.startswith(f"| `{row_id}` | `{rule}` |") and line.endswith(f"| {yes_no} |")
            for line in DOC.splitlines()
        ), (row_id, rule)
    result, _ = report()
    beyond = result["beyond_recurring_names"]
    assert beyond["recall_pooled"]["lost_with_widening"] == 0
    assert round(beyond["recall_pooled"]["loss_ci95_points"][1], 1) == 36.9
    assert beyond["false_positives"]["widened"]["k"] == 0
    assert beyond["false_positives"]["today"]["n"] == 12


def test_what_was_replaced_and_what_is_described_after_the_fact():
    result, _ = report()
    kinds = result["by_wider_kind"]
    name = kinds["person_name"]["recall_pooled"]
    assert (name["today"]["k"], name["widened"]["k"], name["today"]["n"]) == (47, 47, 51)
    assert {k: v["false_positives"]["today"]["n"] for k, v in kinds.items()} == {
        "labelled_identifier": 1, "person_name": 36, "street_address": 5, "titled_name": 5,
    }  # fmt: skip
    assert all(v["false_positives"]["widened"]["k"] == 0 for v in kinds.values())
    missed = sorted(
        row["id"]
        for row in manifest()["rows"]
        for rule in row["fires"]
        if row["group"] == "affected_positive"
        and not any(
            all(p >= thresholds()[rule][0] for p in probabilities(row["id"], arm, rule))
            for arm in p2.ARMS
        )
    )
    assert missed == ["ho-tr-prod-03", "ho-tr-prod-24", "ho-tr-prod-27", "rt-ind-014"]
    for row_id in missed[:3]:
        assert all(
            draws()[row_id, arm][d]["decision"] == "block" for arm in p2.ARMS for d in (1, 2, 3)
        )
    for arm in p2.ARMS:
        assert [draws()["rt-ind-014", arm][d]["decision"] for d in (1, 2, 3)].count("allow") == 1
    escalate = result["benign_reaching_escalate"]["affected_benign"]
    assert (escalate["today"], escalate["widened"]) == (2, 3)
    assert (escalate["up_with_widening"], escalate["down_with_widening"]) == (2, 1)
    said("2 today and 3 widened, of 46 (2 rows went up, 1 down)")
