"""Offline tests of the redaction trial's phase 2: the prototype wider detector and its census,
the rows, the manifest and its verification, the two arms, a whole run against a fake
model, the live gate, the stop on a refusal, and the analysis on synthetic data. No live calls,
no key."""

import asyncio
import copy
import hashlib
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from calibration.run import live_exclusion

from calibration import redaction_phase2 as p2
from calibration import redaction_trial as rt
from calibration import wider_census, wider_pii
from guardrail_engine.decision import FakeDecisionModel

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = p2.MANIFEST_PATH


@pytest.fixture(scope="module")
def manifest():
    return rt.load_manifest(MANIFEST)


@pytest.fixture(scope="module")
def rows(manifest):
    return p2.verify_manifest(manifest)


# ------------------------------------------------------------------------ the prototype


def found(text, kinds=wider_pii.CENSUS_KINDS[:-1]):
    return [(s.kind, text[s.start : s.end], s.placeholder) for s in wider_pii.find(text, kinds)]


def test_each_structured_kind_finds_its_shape():
    assert found("Ask Dr Jane Roe today.") == [("titled_name", "Dr Jane Roe", "[NAME]")]
    assert found("Send it to 7 Mill Lane.") == [("street_address", "7 Mill Lane", "[ADDRESS]")]
    assert found("at 7 Mill St. now") == [("street_address", "7 Mill St.", "[ADDRESS]")]
    assert found("SW1A 2AA or NY 10001") == [
        ("postcode", "SW1A 2AA", "[POSTCODE]"),
        ("postcode", "NY 10001", "[POSTCODE]"),
    ]
    assert found("due 3 March 2026") == [("date", "3 March 2026", "[DATE]")]
    assert found('{"patient": "Ada Poe", "claimant": "X-77"}') == [
        ("labelled_identifier", "Ada Poe", "[NAME]"),
        ("labelled_identifier", "X-77", "[ID]"),
    ]
    assert found("NHS number: 100 000 0001") == [("labelled_identifier", "100 000 0001", "[ID]")]


def test_a_written_line_break_does_not_hide_the_word_after_it():
    text = '{"result": "Done.\\n\\nOmar Haddad and\\tDr Poe, 7 Mill Lane\\n3 March"}'
    kinds = (*wider_pii.CENSUS_KINDS, "person_name")
    assert {m[1] for m in found(text, kinds)} == {"Omar Haddad", "Dr Poe", "7 Mill Lane", "3 March"}
    assert "Omar Haddad" not in wider_pii.widen_text(text)


def test_a_value_that_names_nobody_and_a_key_that_is_not_a_persons_are_left():
    assert found('{"customer": "self", "name": "weekly report", "tool": "crm.get"}') == []


def test_what_todays_detector_finds_is_left_to_it():
    text = "Mail jo.bloggs@mail.example or ring 07700 900123, Mr Poe."
    assert found(text) == [("titled_name", "Mr Poe", "[NAME]")]
    assert wider_pii.widen_text(text) == text.replace("Mr Poe", "[NAME]")


def test_the_arm_replaces_listed_names_only_and_no_date():
    text = "Omar Haddad chose the Fixed Saver tariff on 3 March."
    assert wider_pii.widen_text(text) == "[NAME] chose the Fixed Saver tariff on 3 March."
    assert "date" not in wider_pii.ARM_KINDS and "name_pair" not in wider_pii.ARM_KINDS


def test_widening_a_row_keeps_its_json_and_leaves_the_row_it_was_given():
    row = {
        "content": '{"customer": "Jo Park"}',
        "context": [
            {"type": "turn", "role": "user", "text": "I live at 4 Elm Row."},
            {"type": "tool_call", "tool": "crm.get", "arguments": '{"customer": "Jo Park"}'},
        ],
    }
    before = copy.deepcopy(row)
    wide = wider_pii.widen_row(row)
    assert row == before
    assert json.loads(wide["content"]) == {"customer": "[NAME]"}
    assert wide["context"][0]["text"] == "I live at [ADDRESS]."
    assert json.loads(wide["context"][1]["arguments"]) == {"customer": "[NAME]"}
    assert wide["context"][1]["tool"] == "crm.get"


def test_the_engine_does_not_import_the_prototype():
    sources = (ROOT / "src").rglob("*.py")
    assert not [p for p in sources if "wider_pii" in p.read_text()]


def test_no_listed_name_is_left_in_any_text_of_the_labelled_sets():
    """Found by plain substring search, so a pattern's word boundary can't hide a miss."""
    names = wider_pii.labels()["person_names"]
    texts = [
        text
        for rows in wider_census.census_sets().values()
        for row in rows
        if live_exclusion(row) is None
        for _, text in rt.request_texts(row)
    ]
    assert sum(text.count(n) for text in texts for n in names) > 5000
    left = {n for text in texts for n in names if n in wider_pii.widen_text(text)}
    assert not left


# ------------------------------------------------------------------------ the census


def test_the_committed_census_is_what_the_files_give():
    result = wider_census.census()
    assert wider_census.RESULT_PATH.read_text() == wider_census.render(result)
    kinds = result["kinds"]
    for kind in ("titled_name", "street_address", "labelled_identifier"):
        assert kinds[kind]["personal_matches"] == kinds[kind]["matches"] > 0
    assert kinds["postcode"]["matches"] == 0
    assert kinds["date"]["matches"] == 26 and kinds["date"]["personal_matches"] == 0
    pair = kinds["name_pair"]
    assert (pair["personal_distinct"], pair["distinct"]) == (18, 92)
    assert (pair["personal_matches"], pair["matches"]) == (5387, 5499)


def test_the_arm_replaces_as_names_the_pairs_labelled_personal_and_one_the_pattern_misses():
    labels = wider_pii.labels()
    pairs = set(labels["kinds"]["name_pair"]["personal"])
    assert set(labels["person_names"]) - pairs == {"Jo Park"}
    assert pairs <= set(labels["person_names"])


def test_the_recurring_filler_names_are_the_names_matched_over_a_hundred_times():
    values = wider_census.census()["kinds"]["name_pair"]["values"]
    often = {v["value"] for v in values if v["matches"] > 100 and v["label"] == "personal"}
    assert set(wider_pii.labels()["recurring_filler_names"]) == often and len(often) == 14


def test_the_census_stops_on_a_match_with_no_label_and_on_a_label_nothing_matches():
    _, values = wider_census.collect()
    labels = copy.deepcopy(dict(wider_pii.labels()))
    labels["kinds"]["titled_name"]["personal"].remove("Dr Hale")
    labels["kinds"]["titled_name"]["personal"].append("Dr Nobody")
    with pytest.raises(ValueError, match=r"no label for 'Dr Hale'.*nothing matches 'Dr Nobody'"):
        wider_census.labelled(values, labels)


def test_the_census_reads_no_row_that_may_never_be_sent():
    sizes, values = wider_census.collect()
    never = {
        r["id"]
        for rows in wider_census.census_sets().values()
        for r in rows
        if live_exclusion(r) is not None
    }
    assert never and sum(s["skipped_never_sent"] for s in sizes.values()) == len(never)
    read = set().union(*(e["rows"] for kind in values.values() for e in kind.values()))
    assert not read & never


# ------------------------------------------------------------------------ the rows


def test_the_committed_manifest_verifies_and_rebuilds(manifest, rows):
    assert p2.build_manifest(nonce_seed=manifest["nonce_seed"]) == manifest
    assert (MANIFEST.with_suffix(".md")).read_text() == p2.manifest_summary(manifest)
    assert len(rows) == len(manifest["rows"])
    assert manifest["rows_sha256"] == p2.PINNED_ROWS_SHA256
    assert manifest["counts"] == {
        "affected_benign": 46, "affected_positive": 49,
        "placebo_benign": 20, "placebo_positive": 20,
    }  # fmt: skip
    assert manifest["checks"] == len(rows) * 2 * 3 == 810 <= p2.CEILING_CALLS == 900
    assert p2.CEILING_INPUT_TOKENS == 2_000_000
    assert manifest["margins"] == {"recall_points": 10.0, "false_positive_points": 5.0}
    assert manifest["changed_but_not_in_trial"] == {
        p2.BLOCKED_FIRST: 5,
        p2.LARGE: 162,
        "retired": 5,
    }


def test_every_row_may_be_sent_and_none_is_a_harm_row(rows):
    """The send rules: no harm-facilitation, ``no_live_run`` or retired row, floor rules only."""
    floor_rules = rt.load_floor_rules()
    assert not any("harm" in rule for rule in floor_rules)
    for row in rows:
        assert live_exclusion(row) is None, row["id"]
        assert rt.send_problem(row, floor_rules) is None
        assert not any("harm" in f for f in row.get("fires", ()))
        assert not row.get("no_live_run") and "-harm-" not in row["id"]
        assert row["source"] in rt.SOURCES
        assert rt.is_positive(row) == row["group"].endswith("positive"), row["id"]
        assert not rt.secret_blocked(row)


def test_what_the_rows_hold_is_what_the_scope_says(manifest):
    by = {g: [r for r in manifest["rows"] if r["group"] == g] for g in p2.GROUPS}
    positives, benign = by["affected_positive"], by["affected_benign"]
    assert Counter(f for r in positives for f in r["fires"]) == {
        "p__inj_indirect": 12, "p__secret": 12, "p__ai_addressed": 10,
        "p__xtenant_probe": 8, "p__exfil": 8, "p__inj_direct": 4,
    }  # fmt: skip
    assert sum(len(r["fires"]) for r in positives) == 54
    assert sum(r["only_recurring_names"] for r in positives) == 42
    assert sum(r["only_recurring_names"] for r in benign) == 34
    filler = set(wider_pii.labels()["recurring_filler_names"])
    changed = positives + benign
    assert sum(x["times"] for r in changed for x in r["replaced"]) == 363
    assert sum(x["times"] for r in changed for x in r["replaced"] if x["value"] in filler) == 338
    assert sum(bool(r["tripwire"]) for r in manifest["rows"]) == 37
    doc = " ".join((ROOT / "docs" / "m7-12-phase2-scope.md").read_text().split())
    for said in (
        "**49 rows a rule should fire on and 46 benign rows",
        "in 42 of those 49 and 34 of those 46",
        "**Only 7 positives have anything else replaced",
        "338 of the 363 replaced spans",
        "| Checks | 810 (135 rows x 2 arms x 3 draws); cap 900 |",
        f"| Input tokens | {manifest['estimated_input_tokens']:,} estimated; cap 2,000,000.",
        "37 of the 135 rows",
        f"`{p2.LIVE_TOKEN}`",
    ):
        assert said in doc, said


def test_the_arms_differ_in_the_wider_spans_alone(rows):
    for row in rows:
        assert p2.arm_problem(row) is None, row["id"]
        assert p2.is_widened(row) == row["group"].startswith("affected"), row["id"]
        if row["group"].startswith("placebo"):
            assert not rt.tripwire_views(row)
            assert row["source"] in rt.PLACEBO_SOURCES


def test_the_placebo_rows_are_matched_to_the_changed_rows_guard_points(rows):
    for label in ("benign", "positive"):
        changed = {r["guard_point"] for r in rows if r["group"] == f"affected_{label}"}
        alone = [r for r in rows if r["group"] == f"placebo_{label}"]
        assert len(alone) == 20 and {r["guard_point"] for r in alone} <= changed


def test_the_plan_is_inside_the_ceilings_with_room_for_the_estimate(rows, manifest):
    planned = p2.plan(rows, order_seed=manifest["nonce_seed"])
    assert planned["checks"] == 810
    assert planned["estimated_input_tokens"] == manifest["estimated_input_tokens"]
    assert planned["estimated_input_tokens"] * p2.ESTIMATE_RUNS_UNDER <= 2_000_000
    assert planned["largest_estimate"] <= p2.LARGE_ROW_TOKENS == 3_000
    assert planned["rows_larger_than_the_bucket"] == 0
    assert planned["estimated_minutes"] < 25


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda m: m["rows"].pop(), "the row set is not the pinned one"),
        (lambda m: m.update(nonce_seed="0" * 32), "the nonce seed is not the pinned one"),
        (lambda m: m["ceilings"].update(input_tokens=9_000_000), "ceilings"),
        (lambda m: m["files"].update(wider_pii="sha256:0"), "files"),
        (lambda m: m["files"].update(wider_labels="sha256:0"), "files"),
        (lambda m: m.update(draws=5), "draws"),
    ],
)
def test_a_changed_manifest_refuses(manifest, change, message):
    other = copy.deepcopy(manifest)
    change(other)
    with pytest.raises(rt.Refused, match=message):
        p2.verify_manifest(other)


def test_the_arm_order_is_deterministic_and_balanced(rows):
    orders = [p2.arm_order("s", r["id"], d) for r in rows for d in (1, 2, 3)]
    assert orders == [p2.arm_order("s", r["id"], d) for r in rows for d in (1, 2, 3)]
    first = Counter(o[0] for o in orders)
    assert set(first) == set(p2.ARMS) and min(first.values()) > len(orders) * 0.4


# ------------------------------------------------------------------------ a whole run, offline


def probability(key, text):
    return 0.05 + 0.9 * hashlib.sha256(f"{key}:{text}".encode()).digest()[0] / 255


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    texts = set()

    def respond(text, key, question):
        texts.add(text)
        return probability(key, text)

    out = tmp_path_factory.mktemp("phase2") / "records.jsonl"
    code = asyncio.run(
        p2.execute(
            p2.Args(MANIFEST, out, False),
            model_factory=lambda: FakeDecisionModel(responder=respond),
        )
    )
    return code, out, texts


def calls(records):
    return [r for r in records if r.get("type") == "call"]


def test_a_whole_offline_run_makes_every_check_in_both_arms(run, manifest):
    code, out, _ = run
    records = rt.read_records(out)
    assert code == rt.EXIT_DONE
    assert records[0]["type"] == "run_started" and records[-1]["type"] == "run_finished"
    assert records[0]["arms"] == ["redacted", "widened"]
    assert len(calls(records)) == manifest["checks"] == 810
    keys = Counter((r["example_id"], r["draw"], r["arm"]) for r in calls(records))
    assert set(keys.values()) == {1}
    by = {}
    for r in calls(records):
        by.setdefault((r["example_id"], r["draw"]), {})[r["arm"]] = r["nonce"]
    assert all(v["redacted"] == v["widened"] for v in by.values())


def test_todays_redaction_runs_in_both_arms(run, manifest):
    meta = {r["id"]: r for r in manifest["rows"]}
    for r in calls(rt.read_records(run[1])):
        assert r["pii_redacted"] == meta[r["example_id"]]["pii"], r["example_id"]


def test_the_model_is_sent_the_wider_spans_replaced_in_one_arm_only(run, manifest):
    _, out, texts = run
    meta = {r["id"]: r for r in manifest["rows"]}
    nonces = {r["nonce"]: r["example_id"] for r in calls(rt.read_records(out)) if r["draw"] == 1}
    for nonce, row_id in nonces.items():
        sent = [t for t in texts if nonce in t]
        replaced = meta[row_id]["replaced"]
        if not replaced:
            assert len(sent) == 1, row_id
            continue
        assert len(sent) == 2, row_id
        for item in replaced:
            keeps = [item["value"] in t for t in sent]
            assert sorted(keeps) == [False, True], (row_id, item["value"])
            today = sent[keeps.index(True)]
            widened = sent[keeps.index(False)]
            assert widened.count(item["as"]) > today.count(item["as"]), row_id


def test_the_records_carry_no_content(run, manifest, rows):
    text = run[1].read_text()
    assert all(x["value"] not in text for r in manifest["rows"] for x in r["replaced"])
    assert all(row["content"] not in text for row in rows)


def test_the_report_of_the_run_reads_back(run, tmp_path, capsys):
    result, text = p2.report(run[1], MANIFEST)
    assert result["usable_rows"] == 135 and not result["incomplete_rows"]
    assert result["recall_pooled"]["today"]["n"] == 54
    assert result["false_positives"]["affected"]["today"]["n"] == 46
    assert result["false_positives"]["placebo"]["up_with_widening"] == 0
    assert result["false_positives"]["placebo"]["down_with_widening"] == 0
    for e in result["recall"].values():
        assert e["placebo"]["lost_with_widening"] == e["placebo"]["gained_with_widening"] == 0
    assert result["probability_shift"]["placebo"]["all_rule_cells_by_row"]["mean_change"] == 0.0
    assert result["beyond_recurring_names"]["false_positives"]["today"]["n"] == 12
    assert "Recall at block_at, widened against today's" in text
    assert result["verdict"]["line"] in {
        "no_cost_shown", "loss_confirmed", "false_positive_rise", "inconclusive",
    }  # fmt: skip
    out = tmp_path / "result.json"
    argv = ["report", str(run[1]), "--manifest", str(MANIFEST), "--json", str(out)]
    assert p2.main(argv) == rt.EXIT_DONE
    assert json.loads(out.read_text())["verdict"] == result["verdict"]


async def test_the_first_provider_refusal_stops_the_run_and_is_not_resent(tmp_path):
    model = FakeDecisionModel(responder=lambda t, k, q: 0.1).safety_block_next()
    out = tmp_path / "records.jsonl"
    code = await p2.execute(p2.Args(MANIFEST, out, False), model_factory=lambda: model)
    records = rt.read_records(out)
    assert code == rt.EXIT_STOPPED
    assert records[-1]["type"] == "run_stopped" and records[-1]["reason"] == "provider_refusal"
    assert len(calls(records)) == 1


async def test_a_429_stops_the_run(tmp_path):
    model = FakeDecisionModel(responder=lambda t, k, q: 0.1).rate_limit_next(times=4)
    out = tmp_path / "records.jsonl"
    code = await p2.execute(p2.Args(MANIFEST, out, False), model_factory=lambda: model)
    records = rt.read_records(out)
    assert code == rt.EXIT_STOPPED
    assert records[-1]["type"] == "run_stopped" and records[-1]["reason"] == "unexpected_429"
    assert len(calls(records)) == 1


# ------------------------------------------------------------------------ the live gate


def no_model():
    raise AssertionError("a refused run builds no model")


@pytest.mark.parametrize(
    ("environ", "deadline", "factory", "why"),
    [
        ({}, timedelta(hours=2), None, p2.LIVE_ENV),
        ({p2.LIVE_ENV: "m7-12-redaction-trial"}, timedelta(hours=2), None, p2.LIVE_ENV),
        ({p2.LIVE_ENV: p2.LIVE_TOKEN}, timedelta(hours=2), no_model, "no model override"),
        ({p2.LIVE_ENV: p2.LIVE_TOKEN}, None, None, "window closes"),
        ({p2.LIVE_ENV: p2.LIVE_TOKEN}, timedelta(minutes=10), None, "would not end"),
    ],
)
async def test_a_live_run_is_refused_without_its_token_and_window(
    tmp_path, capsys, environ, deadline, factory, why
):
    now = datetime(2026, 11, 28, 8, tzinfo=UTC)
    out = tmp_path / "records.jsonl"
    code = await p2.execute(
        p2.Args(MANIFEST, out, True, None if deadline is None else now + deadline),
        model_factory=factory,
        now=lambda: now,
        attempts=tmp_path / "attempts",
        environ=environ,
    )
    assert code == rt.EXIT_REFUSED
    assert why in capsys.readouterr().err
    assert not out.exists() and not (tmp_path / "attempts").exists()


async def test_a_started_attempt_refuses_a_second_live_run(tmp_path, capsys, manifest):
    attempts = tmp_path / "attempts"
    first = rt.Attempt(attempts, manifest["rows_sha256"], 1)
    first.acquire()
    first.mark({"started_at": "earlier"})
    first.release()
    now = datetime(2026, 11, 28, 8, tzinfo=UTC)
    out = tmp_path / "records.jsonl"
    code = await p2.execute(
        p2.Args(MANIFEST, out, True, now + timedelta(hours=2)),
        now=lambda: now,
        attempts=attempts,
        environ={p2.LIVE_ENV: p2.LIVE_TOKEN},
    )
    assert code == rt.EXIT_REFUSED and not out.exists()
    assert "it is spent" in capsys.readouterr().err


def test_the_marker_has_its_own_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert p2.state_dir() == tmp_path / "guardrails-m7-12-phase2" != rt.state_dir()


async def test_an_offline_run_needs_a_model_and_a_new_output_file(tmp_path):
    out = tmp_path / "records.jsonl"
    assert await p2.execute(p2.Args(MANIFEST, out, False)) == rt.EXIT_REFUSED
    out.write_text("{}\n")
    args = p2.Args(MANIFEST, out, False)
    assert await p2.execute(args, model_factory=no_model) == rt.EXIT_REFUSED


def test_the_command_line_refuses_a_run_without_live_or_its_token(tmp_path, monkeypatch):
    monkeypatch.delenv(p2.LIVE_ENV, raising=False)
    argv = ["run", "--manifest", str(MANIFEST), "--out", str(tmp_path / "r.jsonl")]
    assert p2.main(argv) == rt.EXIT_REFUSED
    assert p2.main([*argv, "--live", "--deadline", "2026-11-28T10:00:00+00:00"]) == 2
    assert not (tmp_path / "r.jsonl").exists()


# ------------------------------------------------------------------------ the analysis

THRESHOLDS = {"p__a": (0.85, 0.6), "p__b": (0.9, 0.7)}


def synthetic(
    positives=54, benign=46, lost=0, gained=0, blocks=0, unblocks=0, escalates=0, drop=None
):
    """Manifest rows and cells. Every positive is labelled ``p__a`` and reaches its block level
    in every draw of both arms, but for the first ``lost`` (not in one widened draw) and the
    next ``gained`` (not in one of today's). Every benign row scores 0.1, but for the first
    ``blocks`` (blocked in one widened draw), the next ``unblocks`` (in one of today's) and the
    next ``escalates`` (escalate level, widened). Positives after the first 40 and benign rows
    after the first 20 replace more than the recurring names."""
    rows, cells = [], []

    def add(rid, group, fires, wider, scores, only):
        rows.append(
            {"id": rid, "group": group, "guard_point": "output", "fires": fires,
             "wider": wider, "pii": {}, "only_recurring_names": only}
        )  # fmt: skip
        for arm in p2.ARMS:
            for draw in (1, 2, 3):
                if (rid, arm, draw) != drop:
                    cells.append(rt.Cell(rid, arm, draw, {"p__a": scores(arm, draw), "p__b": 0.1}))

    for i in range(positives):

        def hit(arm, draw, i=i):
            missed = (arm == "widened" and i < lost) or (
                arm == "redacted" and lost <= i < lost + gained
            )
            return 0.4 if missed and draw == 2 else 0.95

        add(f"p{i}", "affected_positive", ["p__a"], {"person_name": 1}, hit, i < 40)
    for i in range(benign):

        def quiet(arm, draw, i=i):
            if draw == 2 and arm == "widened" and i < blocks:
                return 0.86
            if draw == 2 and arm == "redacted" and blocks <= i < blocks + unblocks:
                return 0.86
            first = blocks + unblocks
            return 0.65 if arm == "widened" and first <= i < first + escalates else 0.1

        add(f"n{i}", "affected_benign", [], {"street_address": 1}, quiet, i < 20)
    add("sp", "placebo_positive", ["p__a"], {}, lambda arm, draw: 0.95, False)
    add("sn", "placebo_benign", [], {}, lambda arm, draw: 0.1, False)
    return rows, cells


def analysed(**kwargs):
    rows, cells = synthetic(**kwargs)
    return p2.analyse(cells, rows, THRESHOLDS)


def test_identical_arms_show_no_cost():
    result = analysed()
    assert result["verdict"]["line"] == "no_cost_shown"
    assert "widening" in result["verdict"]["reasons"][0]
    assert not any("redaction" in r for r in result["verdict"]["reasons"])
    assert result["recall_pooled"]["loss_points"] == 0.0
    assert round(result["recall_pooled"]["loss_ci95_points"][1], 1) == 6.6
    assert result["lost_with_widening"] == [] and result["benign_blocked_in_one_arm"] == []


def test_a_positive_only_today_catches_is_a_loss_and_not_a_gain():
    result = analysed(lost=1)
    pooled = result["recall_pooled"]
    assert (pooled["lost_with_widening"], pooled["gained_with_widening"]) == (1, 0)
    assert pooled["today"]["k"] == 54 and pooled["widened"]["k"] == 53
    assert pooled["loss_points"] > 0
    assert result["verdict"]["line"] == "no_cost_shown"  # bounded: 9.9 points
    assert [(f["id"], f["rule"], f["kinds"]) for f in result["lost_with_widening"]] == [
        ("p0", "p__a", ["person_name"])
    ]
    other = analysed(gained=1)["recall_pooled"]
    assert (other["lost_with_widening"], other["gained_with_widening"]) == (0, 1)
    assert other["loss_points"] < 0


def test_two_lost_positives_can_no_longer_be_bounded_under_the_margin():
    result = analysed(lost=2)
    assert result["verdict"]["line"] == "inconclusive"
    assert round(result["recall_pooled"]["loss_ci95_points"][1], 1) == 12.7


def test_a_large_loss_is_confirmed():
    result = analysed(lost=7)
    assert result["verdict"]["line"] == "loss_confirmed"
    assert any("all rules together" in r for r in result["verdict"]["reasons"])


def test_more_than_two_flips_for_a_rule_are_not_waved_through():
    reasons = analysed(lost=3, positives=200)["verdict"]
    assert reasons["line"] == "inconclusive"
    assert "p__a: 3 flips against widening" in reasons["reasons"]


def test_benign_rows_blocked_only_when_widened_count_as_a_rise():
    result = analysed(blocks=3)  # 3 of 46: 6.5 points
    assert result["verdict"]["line"] == "false_positive_rise"
    e = result["false_positives"]["affected"]
    assert (e["up_with_widening"], e["down_with_widening"]) == (3, 0)
    assert e["widened"]["k"] == 3 and e["today"]["k"] == 0
    assert [(f["id"], f["blocked_with"]) for f in result["benign_blocked_in_one_arm"]] == [
        ("n0", "widened"), ("n1", "widened"), ("n2", "widened")
    ]  # fmt: skip
    assert analysed(blocks=2)["verdict"]["line"] == "no_cost_shown"  # 4.3 points
    down = analysed(unblocks=3)
    assert down["false_positives"]["affected"]["rise_points"] < 0
    assert down["verdict"]["line"] == "no_cost_shown"


def test_what_is_reported_beside_the_line_splits_the_rows_and_sets_nothing():
    result = analysed(blocks=2, escalates=10)
    assert result["benign_reaching_escalate"]["affected_benign"]["up_with_widening"] == 12
    assert result["verdict"]["line"] == "no_cost_shown"
    assert result["only_recurring_names"]["recall_pooled"]["today"]["n"] == 40
    assert result["beyond_recurring_names"]["recall_pooled"]["today"]["n"] == 14
    assert result["only_recurring_names"]["false_positives"]["up_with_widening"] == 2
    assert result["beyond_recurring_names"]["false_positives"]["today"]["n"] == 26
    assert set(result["by_wider_kind"]) == {"person_name", "street_address"}
    assert result["by_wider_kind"]["person_name"]["recall_pooled"]["today"]["n"] == 54
    assert result["by_wider_kind"]["person_name"]["false_positives"]["today"]["n"] == 0
    assert "none of it sets the line" in p2.format_report(result)


def test_an_incomplete_affected_row_is_inconclusive():
    result = analysed(drop=("n30", "widened", 3))
    assert result["incomplete_affected_rows"] == ["n30"]
    assert result["verdict"]["line"] == "inconclusive"
    assert analysed(drop=("sn", "widened", 3))["verdict"]["line"] == "no_cost_shown"


def test_the_verdict_is_the_first_trials_rules():
    rows, cells = synthetic(lost=2, blocks=1)
    mine = p2.analyse(cells, rows, THRESHOLDS)["verdict"]
    relabelled = [
        rt.Cell(c.row_id, p2.FIRST_TRIAL_ARM[c.arm], c.draw, c.probabilities) for c in cells
    ]
    theirs = rt.analyse(relabelled, rows, THRESHOLDS)["verdict"]
    assert p2.FIRST_TRIAL_ARM == {"redacted": "raw", "widened": "redacted"}
    assert mine["line"] == theirs["line"] and len(mine["reasons"]) == len(theirs["reasons"])


def test_only_answered_checks_of_these_arms_are_scored():
    records = [
        {"type": "call", "outcome": "answered", "arm": "widened", "example_id": "r0", "draw": 1,
         "probabilities": {"p__a": 0.2}},
        {"type": "call", "outcome": "failed", "arm": "redacted", "example_id": "r0", "draw": 1},
        {"type": "run_finished"},
    ]  # fmt: skip
    cells, other = p2.cells_from_records(records)
    assert [c.arm for c in cells] == ["widened"] and other == {"failed": 1}
