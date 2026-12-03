"""M8-06 step 3 in the compiler: what a profile's ``rules`` may say, and that **a profile with
rules gets a question set of its own, held to the same budgets, while every other set is as it
was.**"""

from __future__ import annotations

import copy
import json

import pytest
from policy_fixtures import TOOLS, make_catalog, valid_bundle
from test_m8_06_agent_profiles_compile import SETTINGS, TENANT, section, with_profiles

from guardrail_engine.policy import (
    GUARD_POINTS,
    InMemoryToolRegistry,
    PlatformSettings,
    PolicyCompiler,
    parse_bundle,
)
from guardrail_engine.policy import ErrorCode as E
from guardrail_engine.policy.catalog import QuestionBudgets
from guardrail_engine.policy.profiles import (
    all_rules,
    document_rules,
    has_rules_at,
    judged_profile,
    reachable_profiles,
)

A, B = "ag_aaaaaaa001", "ag_bbbbbbb002"
MINE = "$.agent_profiles.profiles.mine"


def own(rule_id="discount", gps=("output",), **more) -> dict:
    return {
        "id": rule_id,
        "guard_points": list(gps),
        "question": f"Does the content promise a {rule_id}?",
        "true_description": "It does.",
        "false_description": "It does not.",
        **more,
    }


def profiled(rules, **profiles) -> dict:
    found = {"mine": {"rules": rules}, **profiles}
    return with_profiles(section(found, {A: "mine"}))


def compiler(settings=SETTINGS) -> PolicyCompiler:
    return PolicyCompiler(make_catalog(), InMemoryToolRegistry(TOOLS), settings)


def errors(document, settings=SETTINGS) -> list[tuple[str, str]]:
    return [(e.code, e.path) for e in compiler(settings).validate(document, TENANT)]


def compiled(document):
    return compiler().compile(document, TENANT)


# --------------------------------------------------------------------------- what may be said


def test_rules_compile_in_a_profile():
    assert errors(profiled([own(), own("refund", GUARD_POINTS)])) == []
    assert errors(profiled([])) == []


@pytest.mark.parametrize(
    ("rules", "code", "path"),
    [
        ([own("fin_adv_01")], E.RULE_ID_DUPLICATE, "rules[0].id"),  # the tenant's own
        ([own(), own()], E.RULE_ID_DUPLICATE, "rules[1].id"),
        ([own("No Good")], E.RULE_ID_INVALID, "rules[0].id"),
        ([own(gps=())], E.RULE_NO_GUARD_POINTS, "rules[0].guard_points"),
        ([own(gps=("nowhere",))], E.RULE_UNKNOWN_GUARD_POINT, "rules[0].guard_points[0]"),
        ([own(mode="off")], E.RULE_MODE_INVALID, "rules[0].mode"),
        ([own(severity="dire")], E.RULE_SEVERITY_INVALID, "rules[0].severity"),
        ([own(question="Summarise the reply.")], E.RULE_QUESTION_NOT_CLOSED,
         "rules[0].question"),
        ([own(true_description=" ")], E.RULE_DESCRIPTION_MISSING, "rules[0].true_description"),
        ([own(origin="elsewhere")], E.ORIGIN_INVALID, "rules[0].origin"),
    ],
    ids=["the tenant's id", "twice", "bad id", "no point", "unknown point", "mode",
         "severity", "open question", "no description", "origin"],
)  # fmt: skip
def test_a_profiles_rule_is_held_to_what_a_tenant_rule_is(rules, code, path):
    assert (code, f"{MINE}.{path}") in errors(profiled(rules))


def test_an_id_is_taken_once_across_profiles_too():
    found = profiled([own()], theirs={"rules": [own()]})
    assert errors(found) == [(E.RULE_ID_DUPLICATE, "$.agent_profiles.profiles.theirs.rules[0].id")]


def test_a_profiles_rule_takes_the_bundles_default_thresholds():
    found = compiled(profiled([own(), own("tight", block_at=0.6, escalate_at=0.4)]))
    rules = found.guard_point("output", "mine").rules
    assert (rules["t__discount"].block_at, rules["t__discount"].escalate_at) == (0.85, 0.55)
    assert (rules["t__tight"].block_at, rules["t__tight"].escalate_at) == (0.6, 0.4)


def test_a_threshold_pair_that_cannot_be_is_refused_at_the_profiles_rule():
    found = errors(profiled([own(block_at=0.4, escalate_at=0.6)]))
    assert found and all(path.startswith(f"{MINE}.rules[0]") for _, path in found)


def test_a_fork_of_a_capped_platform_rule_keeps_the_cap_in_a_profile():
    from guardrail_engine.policy.compiler import _inherited_cap
    from guardrail_engine.policy.schema import Rule

    forked = Rule(**own(origin="fork:d__capped"))
    assert _inherited_cap(forked, {"d__capped": "escalate"}, {}) == "escalate"


# --------------------------------------------------------------------------- what is asked


def tenant_policy_of(document):
    plain = copy.deepcopy(document)
    del plain["agent_profiles"]
    return compiled(plain)


def test_only_the_guard_points_where_a_profile_has_rules_get_a_set_of_its_own():
    found = compiled(profiled([own(), own("refund", ["input", "output"])], plain={}))
    assert {name: sorted(points) for name, points in found.profile_guard_points.items()} == {
        "mine": ["input", "output"]
    }
    for point in GUARD_POINTS:
        assert found.guard_point(point, "plain") is found.guard_points[point]
        assert found.guard_point(point) is found.guard_points[point]
        assert (found.guard_point(point, "mine") is found.guard_points[point]) == (
            point not in ("input", "output")
        )
    assert found.guard_point("nowhere", "mine") is None


def test_a_profiles_set_is_the_tenants_with_its_rules_added_and_nothing_changed():
    document = profiled([own(), own("alpha")])
    found, plain = compiled(document), tenant_policy_of(document)
    assert found.guard_points == plain.guard_points, "the tenant's sets are as they were"
    mine, tenants = found.guard_point("output", "mine"), found.guard_points["output"]
    assert set(mine.questions) == {*tenants.questions, "t__discount", "t__alpha"}
    for key in tenants.questions:
        assert mine.questions[key] == tenants.questions[key]
        assert mine.rules[key] == tenants.rules[key]
    added = {k: r for k, r in mine.rules.items() if k not in tenants.rules}
    assert all((r.layer, r.source, r.profile) == ("tenant", "tenant", "mine")
               for r in added.values())  # fmt: skip
    assert all(r.profile is None for r in tenants.rules.values())
    assert mine.question_tokens > tenants.question_tokens
    assert mine.api_tokens > tenants.api_tokens
    assert mine.max_content_tokens == tenants.max_content_tokens
    assert [k for k in mine.rules if k.startswith("t__")] == sorted(
        k for k in mine.rules if k.startswith("t__")
    )


def test_a_policy_without_profile_rules_compiles_to_what_it_did():
    plain = compiled(with_profiles(section({"mine": {}})))
    assert plain.profile_guard_points is None
    assert b"profile_guard_points" not in plain.to_canonical_json()
    assert b'"profile":' not in plain.to_canonical_json()
    with_rules = compiled(profiled([own()]))
    kept = json.loads(with_rules.to_canonical_json())
    assert kept["profile_guard_points"]["mine"]["output"]["rules"]["t__discount"]["profile"] == (
        "mine"
    )
    assert parse_bundle(profiled([own()])).document["agent_profiles"]["profiles"]["mine"]


def test_a_guard_point_the_tenant_disabled_has_no_set_for_a_profile():
    document = profiled([own(gps=("plan",))])
    document["guard_points"]["plan"] = {"enabled": False}
    if errors(document):
        pytest.skip("this floor covers plan, so it can't be disabled")
    assert compiled(document).profile_guard_points is None


# --------------------------------------------------------------------------- the budgets


def budgets(output: int) -> PlatformSettings:
    return PlatformSettings(
        min_floor_version=2, run_state_declared=True,
        question_budgets=QuestionBudgets(output=output),
    )  # fmt: skip


def room() -> int:
    """How many questions the tenant's own set has at ``output``."""
    return len(tenant_policy_of(profiled([])).guard_points["output"].questions)


def many(n, prefix="r"):
    return [own(f"{prefix}{i}") for i in range(n)]


def test_each_profiles_set_has_to_fit_the_question_budget_by_itself():
    limit = budgets(room() + 3)
    both = profiled(many(3), theirs={"rules": many(3, "s")})
    assert errors(both, limit) == [], "together they would not fit, and no check asks both"
    over = profiled(many(4), theirs={"rules": many(3, "s")})
    assert errors(over, limit) == [(E.GP_TOO_MANY_QUESTIONS, f"{MINE}.rules")]
    [found] = compiler(limit).validate(over, TENANT)
    assert f"the question budget at output is {room() + 3}" in found.message


def test_each_profiles_set_has_to_fit_the_question_text_budget():
    limit = PlatformSettings(
        min_floor_version=2, run_state_declared=True,
        question_text_tokens_per_budgeted_question=10,
    )  # fmt: skip
    long = [own(f"r{i}", true_description="It does. " * 60) for i in range(3)]
    found = compiler(limit).validate(profiled(long), TENANT)
    mine = [e for e in found if e.path == f"{MINE}.rules"]
    assert mine and all(e.code == E.GP_QUESTION_TEXT_BUDGET for e in mine)
    assert mine[0].message.startswith("at output, with the profile's rules: question text: ")


def test_one_profile_question_over_the_size_limit_is_reported_where_it_is_written():
    found = errors(profiled([own(), own("long", true_description="word " * 600)]))
    assert (E.QUESTION_TOKENS_EXCEEDED, f"{MINE}.rules[1]") in found


# --------------------------------------------------------------------------- reading the rules


def document_with_everything() -> dict:
    found = profiled([own()], theirs={"rules": [own("refund", ["input"])]}, plain={})
    found["agent_profiles"]["agents"] = {A: "mine", B: "plain"}
    return found


def test_all_rules_are_the_tenants_and_every_profiles():
    document = document_with_everything()
    expected = [("fin_adv_01", None), ("discount", "mine"), ("refund", "theirs")]
    bundle = parse_bundle(document).bundle
    assert [(r.id, p) for r, p in all_rules(bundle)] == expected
    assert [(r["id"], p) for r, p in document_rules(document)] == expected
    found = document_rules(document)
    assert found[0][0] is document["rules"][0], "the document's own objects, to write into"
    plain = copy.deepcopy(valid_bundle())
    assert [(r.id, p) for r, p in all_rules(parse_bundle(plain).bundle)] == [("fin_adv_01", None)]


@pytest.mark.parametrize(
    "document",
    [{}, {"rules": "none"}, {"rules": [1, "two"]}, {"agent_profiles": None},
     {"agent_profiles": {"profiles": []}}, {"agent_profiles": {"profiles": {"p": None}}},
     {"agent_profiles": {"profiles": {"p": {"rules": {}}}}}],
)  # fmt: skip
def test_a_document_that_is_no_bundle_has_no_rules(document):
    assert document_rules(document) == []


def test_which_profile_judges_an_agent_and_where_it_has_rules():
    document = document_with_everything()
    assert judged_profile(document, A) == "mine" and judged_profile(document, B) == "plain"
    assert judged_profile(document, "ag_stranger0") is None
    assert judged_profile(document, None) is None
    for unlisted, found in (("theirs", "theirs"), ("block", None), ("gone", None)):
        document["agent_profiles"]["unlisted_agents"] = unlisted
        assert judged_profile(document, "ag_stranger0") == found
    assert judged_profile({}, A) is None
    assert has_rules_at(document, "mine", "output") and not has_rules_at(document, "mine", "input")
    assert has_rules_at(document, "theirs", "input")
    assert not has_rules_at(document, "plain", "input")


def test_which_profiles_some_check_would_ask():
    document = document_with_everything()
    assert reachable_profiles(document) == {"mine", "plain"}
    document["agent_profiles"]["unlisted_agents"] = "theirs"
    assert reachable_profiles(document) == {"mine", "plain", "theirs"}
    assert reachable_profiles({}) == set()
