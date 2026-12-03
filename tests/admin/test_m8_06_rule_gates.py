"""M8-06 step 3 at the Admin API: **a profile's rule can enforce on no less evidence than a
tenant rule, and on evidence of its own alone:** the golden sets of its profile, scored under the
profile's questions. Every gate and calibration path that reads the tenant's rules reads a
profile's too. The model is the fake one: each example's probability is in its text."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import timedelta

import pytest
from admin_fixtures import ALPHA, Admin, bundle, rule, who
from test_evidence_gate import activation, examples
from test_m8_06_publish import counting

from guardrail_engine.admin import DraftInvalidError
from guardrail_engine.admin.adapters.fastapi_app import _golden_json, _validation_json
from guardrail_engine.admin.agent_profiles import label_profile
from guardrail_engine.admin.calibration import content_hash
from guardrail_engine.admin.evidence import NO_PRECISION_GATE, NO_REGRESSION_GATE, EvidenceGate
from guardrail_engine.admin.lifecycle import PublishEvent, rule_snapshots
from guardrail_engine.authz import Role
from guardrail_engine.policy import parse_bundle
from guardrail_engine.policy.canonical import sha256_of
from guardrail_engine.store.memory import MemoryCatalogReferences
from guardrail_engine.tenant_scope import issue_scope

BASE = "/v1/tenants/{tid}/guardrails"
ADMIN = who(Role.GUARDRAIL_ADMIN, issuer="https://i/")
REVIEWER = who(Role.GUARDRAIL_REVIEWER, issuer="https://i/")
SUPPORT, SALES = "ag_supportbot1", "ag_salesbot001"
MINE, THEIRS = "t__discount", "t__refunds"
P = re.compile(r"p=([0-9.]+)")
POSITIVES = (0.5, 0.6, 0.7, 0.8, 0.9, 0.95)
NEGATIVES = (0.05, 0.1, 0.2, 0.3, 0.4, 0.55)


@pytest.fixture
async def a():
    admin = Admin(precision_gate=True, regression_gate=True)
    admin.fake.responder = lambda text, key, q: (
        float(P.search(text).group(1)) if key in (MINE, THEIRS) and P.search(text) else None
    )
    counting(admin)
    yield admin
    await admin.aclose()


def mine(rule_id="discount", gps=("output",), **more):
    found = rule(rule_id, gps=gps, question=f"Does the content promise a {rule_id}?")
    return {**found, **more}


def doc(rules=None, *, tenant=(), agents=None, profiles=None, unlisted="tenant_policy"):
    found = bundle(ALPHA, rules=list(tenant))
    found["schema_version"] = 3
    found["agent_profiles"] = {
        "unlisted_agents": unlisted,
        "profiles": profiles
        if profiles is not None
        else {"support": {"rules": rules if rules is not None else [mine()]}, "sales": {}},
        "agents": {SUPPORT: "support", SALES: "sales"} if agents is None else agents,
    }
    return found


def row(i, label, p, gp="output"):
    return {"id": f"e{i}", "guard_point": gp, "label": label,
            "content": f"case {i:03d} p={p}"}  # fmt: skip


def known_set(gp="output", start=0):
    rows = [row(start + i, "block", p, gp) for i, p in enumerate(POSITIVES)]
    return rows + [row(start + 10 + i, "allow", p, gp) for i, p in enumerate(NEGATIVES)]


async def decide(a, method, route, principal=ADMIN):
    return await a.decide(principal, method, BASE + route, ALPHA)


async def save(a, document):
    current = await a.drafts.scoped(issue_scope(ALPHA)).get(ALPHA)
    d = await decide(a, "PUT", "/draft")
    return await a.service.put_draft(
        d, ADMIN, json.dumps(document).encode(), None if current is None else current.etag
    )


async def upload(a, rows, name="g", profile=None):
    body = {"name": name, "examples": rows}
    if profile is not None:
        body["profile"] = profile
    d = await decide(a, "POST", "/golden-sets", REVIEWER)
    return await a.golden.upload(d, REVIEWER, json.dumps(body).encode())


async def calibrate(a, gp="output", profile=None, **more):
    d = await decide(a, "POST", "/draft/calibrate", REVIEWER)
    body = {"guard_point": gp, **more, **({} if profile is None else {"profile": profile})}
    return await a.calibration.calibrate(d, json.dumps(body).encode())


async def validate(a):
    return await a.tools.validate(await decide(a, "POST", "/draft/validate"))


async def publish(a, mode="enforce", percent=100):
    draft = await a.drafts.scoped(issue_scope(ALPHA)).get(ALPHA)
    d = await decide(a, "POST", "/draft/publish")
    body = json.dumps({"mode": mode, "rollout_percent": percent}).encode()
    return await a.publisher.publish(d, ADMIN, body, draft.etag)


async def counts(a, document, history=()):
    gate = EvidenceGate(a.golden_store, NO_PRECISION_GATE, NO_REGRESSION_GATE)
    return await gate.check(issue_scope(ALPHA), document, list(history), a.now)


def live(a, document, *, hours=100):
    """An activation of ``document`` that long ago."""
    return PublishEvent(
        a.now - timedelta(hours=hours), "x", ALPHA, "publish", 1, mode="enforce",
        rules=rule_snapshots(document), becomes_active=True,
    )  # fmt: skip


def named(failures, gate):
    return [(f.rule_id, f.profile) for f in failures if f.gate == gate]


# --------------------------------------------------------------------------- label counts


async def test_a_profiles_rule_is_counted_on_its_profiles_sets_alone(a):
    document = doc([mine(mode="enforce")], tenant=[rule("refunds", gps=("output",))])
    await upload(a, examples(10, 10, prefix="tenant"))
    failures = await counts(a, document)
    assert named(failures, "label_counts") == [("discount", "support")]
    [short] = [f for f in failures if f.gate == "label_counts"]
    assert "0 labelled examples on the golden sets of agent profile 'support'" in short.message
    await upload(a, examples(10, 10, prefix="own"), profile="support")
    assert named(await counts(a, document), "label_counts") == []


async def test_the_tenants_rules_get_nothing_from_a_profiles_sets(a):
    document = doc([mine(mode="shadow")], tenant=[rule("refunds", gps=("output",))])
    await upload(a, examples(10, 10, prefix="own"), profile="support")
    await upload(a, examples(10, 10, prefix="other"), profile="sales")
    assert named(await counts(a, document), "label_counts") == [("refunds", None)]


async def test_another_profiles_sets_are_not_a_profiles_evidence(a):
    await upload(a, examples(10, 10, prefix="other"), profile="sales")
    assert named(await counts(a, doc()), "label_counts") == [("discount", "support")]


# --------------------------------------------------------------------------- the soak


async def test_a_profiles_rule_soaks_while_some_agent_is_asked_it(a):
    shadow = doc([mine(mode="shadow")])
    enforcing = doc()
    assert named(await counts(a, enforcing, [live(a, shadow)]), "shadow_soak") == []
    for reached in ({"agents": {}, "unlisted": "support"}, {"agents": {SALES: "support"}}):
        history = [live(a, doc([mine(mode="shadow")], **reached))]
        assert named(await counts(a, enforcing, history), "shadow_soak") == [], reached


async def test_time_in_a_profile_that_no_agent_has_is_no_soak(a):
    idle = doc([mine(mode="shadow")], agents={SALES: "sales"})
    [snapshot] = rule_snapshots(idle)
    assert snapshot.idle
    failures = await counts(a, doc(), [live(a, idle)])
    assert named(failures, "shadow_soak") == [("discount", "support")]
    [message] = [f.message for f in failures if f.gate == "shadow_soak"]
    assert "live only while some agent is assigned that profile" in message
    # and it starts when an agent first gets the profile
    history = [live(a, idle, hours=200), live(a, doc([mine(mode="shadow")]), hours=71)]
    assert named(await counts(a, doc(), history), "shadow_soak") != []


@pytest.mark.parametrize("moved", ["to another profile", "to the tenant", "from the tenant"])
async def test_a_rule_that_moves_soaks_again(a, moved):
    shadowed = [mine(mode="shadow")]
    if moved == "to another profile":
        before, after = doc(shadowed), doc(profiles={"sales": {"rules": [mine()]}},
                                           agents={SALES: "sales"})  # fmt: skip
    elif moved == "to the tenant":
        before, after = doc(shadowed), doc([], tenant=[mine()])
    else:
        before, after = doc([], tenant=shadowed), doc()
    assert named(await counts(a, after, [live(a, before)]), "shadow_soak") != []


def test_a_tenant_rules_fingerprint_is_what_it_was():
    """A soak under way isn't restarted by this step."""
    written = rule("refunds", gps=("output",))
    [snapshot] = rule_snapshots(bundle(ALPHA, rules=[written]))
    assert snapshot.fingerprint == sha256_of(
        {
            name: written.get(name)
            for name in ("question", "true_description", "false_description", "block_at",
                         "escalate_at")
        }
        | {"guard_points": ["output"]}
    )  # fmt: skip
    assert not snapshot.idle


async def test_the_soak_follows_promotions_and_rollbacks_of_the_idle_state(a):
    shadow = doc([mine(mode="shadow")])
    history = [
        replace(live(a, shadow, hours=100), version=1),
        activation("rollback", 1, a.now - timedelta(hours=90)),
    ]
    assert named(await counts(a, doc(), history), "shadow_soak") == []


# --------------------------------------------------------------------------- calibration


async def test_the_job_scores_a_profiles_rules_under_the_profiles_questions(a):
    await save(a, doc(tenant=[rule("refunds", gps=("output",), mode="shadow")]))
    await upload(a, known_set(), profile="support")
    await upload(a, known_set(start=100)[:4], name="tenants")
    report = await calibrate(a, profile="support")
    assert (report.profile, report.pool, report.scored_now) == ("support", 12, 12)
    asked = {frozenset(k for k in call.questions if k.startswith("t__")) for call in a.fake.calls}
    assert asked == {frozenset({MINE, THEIRS})}, "the profile's set, the tenant's rule in it"
    stored = await a.calibration_store.scoped(issue_scope(ALPHA)).get_scores(
        ALPHA, report.scoring, "output", [content_hash(r["content"]) for r in known_set()]
    )
    assert len(stored) == 12 and all(set(v) == {MINE} for v in stored.values())
    a.fake.calls.clear()
    tenants = await calibrate(a)
    assert (tenants.profile, tenants.pool, tenants.scored_now) == (None, 4, 4)
    asked = {frozenset(k for k in call.questions if k.startswith("t__")) for call in a.fake.calls}
    assert asked == {frozenset({THEIRS})}, "the tenant's rules are scored without profiles'"
    assert tenants.scoring != report.scoring


async def test_the_identity_covers_every_question_the_profile_asks(a):
    await save(a, doc(tenant=[rule("refunds", gps=("output",), mode="shadow")]))
    await upload(a, known_set(), profile="support")
    first = await calibrate(a, profile="support")
    reworded = rule("refunds", gps=("output",), mode="shadow", question="Is it a refund at all?")
    await save(a, doc(tenant=[reworded]))
    again = await calibrate(a, profile="support")
    assert again.scoring != first.scoring and again.scored_now == 12


@pytest.mark.parametrize(
    ("profile", "gp"),
    [(None, "output"), ("sales", "output"), ("nobody", "output"), ("support", "input")],
)
async def test_there_must_be_a_rule_of_that_owner_at_the_guard_point(a, profile, gp):
    await save(a, doc())
    await upload(a, known_set(), profile="support")
    with pytest.raises(DraftInvalidError) as why:
        await calibrate(a, gp, profile)
    assert [e.code for e in why.value.errors] == ["calibrate.no_rules"]
    assert a.fake.calls == []


@pytest.mark.parametrize("profile", ["Support", "a b", 7, ""])
async def test_a_profile_name_that_cannot_be_one_is_refused(a, profile):
    await save(a, doc())
    d = await decide(a, "POST", "/draft/calibrate", REVIEWER)
    body = json.dumps({"guard_point": "output", "profile": profile}).encode()
    with pytest.raises(DraftInvalidError) as why:
        await a.calibration.calibrate(d, body)
    assert [e.code for e in why.value.errors] == ["calibrate.profile"]


async def test_a_profiles_tool_list_does_not_stop_its_examples_before_the_model(a):
    """Scoring asks the profile's questions with the tenant's checks."""
    document = doc(
        profiles={"support": {"tools": [], "rules": [mine(gps=("tool_call",), mode="shadow")]}},
        agents={SUPPORT: "support"},
    )
    await save(a, document)
    await upload(a, known_set("tool_call"), profile="support")
    report = await calibrate(a, "tool_call", "support")
    assert (report.scored_now, report.not_scored, dict(report.excluded)) == (12, 0, {})


async def prepared(a, document=None):
    await save(a, document or doc())
    await upload(a, known_set(), profile="support")


async def test_the_precision_gate_reads_the_profiles_scores(a):
    await prepared(a)
    gate = a.calibration.precision_gate
    failures, _ = await gate(issue_scope(ALPHA), doc([mine(block_at=0.8)]))
    [unscored] = failures
    assert (unscored.rule_id, unscored.profile) == ("discount", "support")
    assert '"profile": "support"' in unscored.message
    await upload(a, known_set(start=200), name="tenants")
    await calibrate(a, profile="support")
    assert (await gate(issue_scope(ALPHA), doc([mine(block_at=0.8)])))[0] == []
    [low], _ = await gate(issue_scope(ALPHA), doc([mine(block_at=0.31, escalate_at=0.3)]))
    assert (low.rule_id, low.profile) == ("discount", "support")
    assert "below the target" in low.message and "12 golden examples" in low.message


async def test_validate_suggests_for_a_profiles_rule_and_accepting_writes_it_in_place(a):
    await prepared(a, doc(tenant=[rule("refunds", gps=("output",), mode="shadow")]))
    await calibrate(a, profile="support")
    report = await validate(a)
    found = {r["rule"]: r for r in report.calibration["rules"]}
    assert found["discount"]["profile"] == "support" and "profile" not in found["refunds"]
    assert (found["discount"]["block_at"], found["discount"]["scored"]) == (0.56, 12)
    assert found["refunds"]["scored"] == 0
    draft = await a.drafts.scoped(issue_scope(ALPHA)).get(ALPHA)
    body = {"digest": report.calibration["digest"], "rules": {"discount": {"action": "accept"}}}
    await a.calibration.decide_thresholds(
        await decide(a, "POST", "/draft/thresholds"), ADMIN, json.dumps(body).encode(),
        draft.etag,
    )  # fmt: skip
    saved = json.loads((await a.drafts.scoped(issue_scope(ALPHA)).get(ALPHA)).document)
    [written] = saved["agent_profiles"]["profiles"]["support"]["rules"]
    assert (written["block_at"], written["escalate_at"]) == (0.56, 0.5)
    assert [r["id"] for r in saved["rules"]] == ["refunds"]


async def test_recall_may_not_fall_for_a_profiles_rule(a):
    await prepared(a)
    await calibrate(a, profile="support")
    gate = a.calibration.regression_gate
    old = doc([mine(escalate_at=0.5)])
    new = doc([mine(escalate_at=0.65)])  # two of six positives are let through
    [failure], _ = await gate(issue_scope(ALPHA), new, 1, old)
    assert (failure.rule_id, failure.profile) == ("discount", "support")
    assert "recall fell 33.3 points" in failure.message
    same, record = await gate(issue_scope(ALPHA), old, 1, old)
    assert same == [] and "discount 1.00->1.00" in record


async def test_recall_that_cannot_be_compared_refuses_a_profiles_rule(a):
    await prepared(a)
    [failure], _ = await a.calibration.regression_gate(issue_scope(ALPHA), doc(), 1, doc())
    assert (failure.rule_id, failure.profile) == ("discount", "support")
    assert "no stored score" in failure.message


async def test_a_moved_rule_is_not_compared_with_where_it_was(a):
    await prepared(a)
    moved = doc(profiles={"sales": {"rules": [mine()]}}, agents={SALES: "sales"})
    failures, record = await a.calibration.regression_gate(issue_scope(ALPHA), moved, 1, doc())
    assert failures == [] and "no rule compared" in record


async def test_the_golden_gates_may_stand_in_for_a_profile_rules_soak(a):
    await prepared(a)
    await upload(a, known_set(start=300), name="more", profile="support")
    await calibrate(a, profile="support")
    old, new = doc([mine(block_at=0.8)]), doc([mine(block_at=0.75)])
    exempt = await a.calibration.soak_replacement(issue_scope(ALPHA), new, old)
    assert list(exempt) == ["discount"] and "n=24" in exempt["discount"]
    reworded = doc([mine(block_at=0.75, question="Is a discount promised here?")])
    assert await a.calibration.soak_replacement(issue_scope(ALPHA), reworded, old) == {}


async def test_an_enforcing_profile_rule_is_refused_at_the_publish_where_it_is_written(a):
    await save(a, doc([], tenant=()))
    await publish(a)
    await save(a, doc([mine()]))
    with pytest.raises(DraftInvalidError) as why:
        await publish(a)
    found = {(e.code, e.path) for e in why.value.errors}
    path = "$.agent_profiles.profiles.support.rules[discount]"
    assert found == {
        ("evidence_gate.label_counts", path),
        ("evidence_gate.shadow_soak", path),
        ("evidence_gate.precision", path),
    }


async def test_a_profile_rule_goes_from_shadow_to_enforce_on_its_own_evidence(a):
    await save(a, doc([]))
    await publish(a)
    await save(a, doc([mine(mode="shadow", block_at=0.8)]))
    await publish(a)  # shadow rules need no evidence
    await a.publisher.promote(await decide(a, "POST", "/candidate/promote"), ADMIN)
    a.now += timedelta(hours=73)
    await upload(a, known_set(), profile="support")
    await upload(a, known_set(start=300), name="more", profile="support")
    await save(a, doc([mine(block_at=0.8)]))
    await calibrate(a, profile="support")
    assert (await publish(a)).state == "candidate"


# --------------------------------------------------------------------------- what is never shown


def forked(**more):
    return mine("copied", origin="fork:p__inj_direct", **more)


async def test_a_profile_rule_copied_from_the_floor_is_calibrated_by_the_platform(a):
    await prepared(a, doc([mine(mode="shadow"), forked()]))
    await calibrate(a, profile="support")
    report = await validate(a)
    assert [r["rule"] for r in report.calibration["rules"]] == ["discount"]
    failures, _ = await a.calibration.precision_gate(issue_scope(ALPHA), doc([forked()]))
    assert failures == []


async def test_its_score_is_hidden_wherever_a_floor_copys_is(a):
    await save(a, doc([mine(mode="shadow"), forked(mode="shadow")]))
    await publish(a)
    hidden = await a.decisions._derived.keys(issue_scope(ALPHA), 1)
    assert hidden == frozenset({"t__copied"})
    parsed = parse_bundle(doc([forked()]))
    assert a.tools._floor_derived_keys(parsed) == frozenset({"t__copied"})


async def test_a_template_a_profile_rule_came_from_counts_as_in_use(a):
    await save(a, doc([mine(mode="shadow", origin="custom")]))
    await publish(a)
    references = MemoryCatalogReferences(a.policies)
    assert await references.count("template:refunds@1") == 0
    stored = a.policies._versions[ALPHA, 1]  # as a published copy of a template would be
    written = json.loads(stored.document)
    written["agent_profiles"]["profiles"]["support"]["rules"][0]["origin"] = "template:refunds@1"
    a.policies._versions[ALPHA, 1] = replace(stored, document=json.dumps(written).encode())
    assert await references.count("template:refunds@1") == 1


# --------------------------------------------------------------------------- what is shown


async def test_validate_shows_what_each_profile_with_rules_is_asked(a):
    document = doc(
        [mine(gps=("output", "input"), mode="shadow")],
        tenant=[rule("refunds", gps=("output",), mode="shadow")],
    )
    await save(a, document)
    report = await validate(a)
    assert list(report.profile_guard_points) == ["support"]
    points = report.profile_guard_points["support"]
    assert sorted(points) == ["input", "output"]
    own, tenants = points["output"], report.guard_points["output"]
    assert own.question_count == tenants.question_count + 1
    assert own.api_tokens > tenants.api_tokens
    assert own.est_cost_usd_per_check > tenants.est_cost_usd_per_check
    shown = _validation_json(report)
    assert shown["profile_guard_points"]["support"]["output"]["question_count"] == (
        shown["guard_points"]["output"]["question_count"] + 1
    )
    await save(a, bundle(ALPHA, rules=[rule("refunds", gps=("output",), mode="shadow")]))
    assert "profile_guard_points" not in _validation_json(await validate(a))


async def test_a_golden_set_says_whose_it_is(a):
    own = await upload(a, known_set()[:2], profile="support")
    plain = await upload(a, known_set()[2:4], name="plain")
    assert _golden_json(own)["profile"] == "support"
    assert "profile" not in _golden_json(plain)
    store = a.golden_store.scoped(issue_scope(ALPHA))
    assert await store.label_counts(ALPHA, "support") == {"output": {"block": 2}}
    assert await store.label_counts(ALPHA) == {"output": {"block": 2}}
    assert await store.label_counts(ALPHA, "sales") == {}


@pytest.mark.parametrize("profile", ["block", "tenant_policy", "Support", "", 3, ["support"]])
async def test_a_golden_set_may_only_name_what_a_profile_could_be_called(a, profile):
    body = json.dumps({"name": "g", "examples": known_set()[:1], "profile": profile}).encode()
    with pytest.raises(DraftInvalidError) as why:
        await a.golden.upload(await decide(a, "POST", "/golden-sets", REVIEWER), REVIEWER, body)
    assert [e.code for e in why.value.errors] == ["golden.profile"]


# --------------------------------------------------------------------------- where a label goes


@pytest.mark.parametrize(
    ("agent", "gp", "takes"),
    [
        (SUPPORT, "output", "support"),
        (SUPPORT, "input", None),  # the profile has no rule there: the tenant's
        (SALES, "output", None),  # a profile with no rules at all
        ("ag_unlisted001", "output", None),
        (None, "output", None),
    ],
)
async def test_a_label_goes_to_a_profile_only_where_its_rules_judged(a, agent, gp, takes):
    await save(a, doc([mine(mode="shadow")]))
    await publish(a)
    found = await label_profile(a.lifecycle, issue_scope(ALPHA), 1, agent, gp)
    assert found == takes


async def test_an_unlisted_agents_label_goes_where_unlisted_agents_are_judged(a):
    await save(a, doc([mine(mode="shadow")], unlisted="support"))
    await publish(a)
    scope = issue_scope(ALPHA)
    assert await label_profile(a.lifecycle, scope, 1, "ag_unlisted001", "output") == "support"
    for version in (None, 9):
        assert await label_profile(a.lifecycle, scope, version, SUPPORT, "output") is None


# --------------------------------------------------------------------------- the draft routes


async def test_an_edited_template_copy_in_a_profile_stops_being_marked_unedited():
    from guardrail_engine.policy.catalog import Template

    template = Template(
        id="discounts", version=1, question="Is a discount promised?",
        true_description="It is.", false_description="It is not.", block_at=0.8,
        escalate_at=0.5,
    )  # fmt: skip
    a = Admin(templates=(template,))
    try:
        copy = {
            **mine(mode="shadow"), "question": template.question,
            "true_description": "Another text.", "false_description": "It is not.",
            "origin": "template:discounts@1", "template_unedited": True,
        }  # fmt: skip
        await save(a, doc([copy]))
        saved = json.loads((await a.drafts.scoped(issue_scope(ALPHA)).get(ALPHA)).document)
        [written] = saved["agent_profiles"]["profiles"]["support"]["rules"]
        assert written["template_unedited"] is False
    finally:
        await a.aclose()
