"""M8-06 step 2 in the compiler: what a profile's ``loosens`` may say, and what it does to the
tenant's checks: **a grant widens a tool list in force, a replacement takes the place of one of
the tenant's limits, and nothing else changes.**"""

from __future__ import annotations

import copy
import json
import random
from decimal import Decimal

import pytest
from policy_fixtures import TOOLS, make_catalog, valid_bundle
from test_m8_06_agent_profiles_compile import (
    LINE,
    NAMES,
    SETTINGS,
    TENANT,
    maybe,
    no_milder,
    per_rule,
    section,
    some_effect,
    some_limits,
    some_state,
    with_profiles,
)

from guardrail_engine.deterministic.money import (
    CombinedLimits,
    MoneyEffect,
    MoneyLimits,
    limit_hits,
    merged,
)
from guardrail_engine.deterministic.rules import NO_CHECKS, GuardPointChecks
from guardrail_engine.deterministic.run_state import RunState, judge_history
from guardrail_engine.policy import (
    GUARD_POINTS,
    InMemoryToolRegistry,
    PlatformSettings,
    PolicyCompiler,
)
from guardrail_engine.policy import (
    ErrorCode as E,
)
from guardrail_engine.policy.compiler import ProfileAdditions
from guardrail_engine.policy.loosening import (
    LooseningChange,
    gained_loosenings,
    loosened_agents,
    loosening_changes,
)
from guardrail_engine.policy.schema import LoosenedRunLimits

PAY, REFUND = "pay.send", "pay.refund"
REGISTERED = (*TOOLS, PAY, REFUND)
MINE = "$.agent_profiles.profiles.mine"
TENANT_LIMITS = {
    "amount_per_call": {"mode": "enforce", "currencies": {"EUR": {"block_above": 100}}},
    "total_per_run": {"mode": "enforce", "currencies": {"EUR": {"block_above": 500}}},
    "money_calls": {"mode": "enforce", "block_above": 3},
    "payees": {"mode": "enforce", "block_above": 2},
    "payee_change": {"mode": "enforce", "action": "block"},
    "held_step": {"mode": "enforce", "action": "escalate"},
    "on_missing_run": "block",
}
HIGHER = {"mode": "enforce", "currencies": {"EUR": {"block_above": 5000}}}


def compiler(settings=SETTINGS, **more) -> PolicyCompiler:
    return PolicyCompiler(make_catalog(), InMemoryToolRegistry(REGISTERED), settings, **more)


def loosening(loosens, *, tenant_limits=TENANT_LIMITS, unlisted="tenant_policy", **profile):
    document = with_profiles(section({"mine": {**profile, "loosens": loosens}}, unlisted=unlisted))
    if tenant_limits is not None:
        document["run_limits"] = copy.deepcopy(tenant_limits)
    return document


def errors(document, **more) -> list[tuple[str, str]]:
    return [(e.code, e.path) for e in compiler(**more).validate(document, TENANT)]


def compiled(document):
    return compiler().compile(document, TENANT)


# --------------------------------------------------------------------------- what may be said


def test_every_construct_of_loosens_compiles():
    everything = {name: TENANT_LIMITS[name] for name in TENANT_LIMITS}
    del everything["held_step"], everything["on_missing_run"]
    assert errors(loosening({"tools": [PAY], "run_limits": everything}, tools=[REFUND])) == []


@pytest.mark.parametrize(
    ("loosens", "code", "path"),
    [
        ({}, E.AGENT_PROFILE_LOOSENS_EMPTY, "loosens"),
        ({"tools": []}, E.AGENT_PROFILE_LOOSENS_EMPTY, "loosens.tools"),
        ({"run_limits": {}}, E.RUN_LIMITS_EMPTY, "loosens.run_limits"),
        ({"tools": [PAY, "no.such"]}, E.TOOL_NOT_REGISTERED, "loosens.tools[1]"),
        ({"rules": []}, E.SCHEMA_INVALID, "loosens.rules"),
        ({"overrides": []}, E.SCHEMA_INVALID, "loosens.overrides"),
        ({"deterministic": {}}, E.SCHEMA_INVALID, "loosens.deterministic"),
        ({"run_limits": {"held_step": TENANT_LIMITS["held_step"]}},
         E.SCHEMA_INVALID, "loosens.run_limits.held_step"),
        ({"run_limits": {"on_missing_run": "escalate"}},
         E.SCHEMA_INVALID, "loosens.run_limits.on_missing_run"),
        ({"run_limits": {"payee_not_named_by_user": {"mode": "log", "action": "block"}}},
         E.SCHEMA_INVALID, "loosens.run_limits.payee_not_named_by_user"),
        ({"run_limits": {"money_calls": {"mode": "off", "block_above": 3}}},
         E.RUN_LIMIT_MODE_INVALID, "loosens.run_limits.money_calls.mode"),
    ],
    ids=["nothing", "no tool", "no limit", "unregistered", "rules", "overrides",
         "deterministic", "held step", "missing run", "payee not named", "bad mode"],
)  # fmt: skip
def test_what_loosens_may_not_say(loosens, code, path):
    assert errors(loosening(loosens)) == [(code, f"{MINE}.{path}")]


def test_loosens_null_is_as_leaving_it_out():
    assert errors(loosening(None)) == []
    assert loosened_agents(loosening(None)) == {}


def test_a_limit_is_added_or_replaced_never_both_in_one_profile():
    found = loosening({"run_limits": {"amount_per_call": HIGHER}}, run_limits=LINE)
    assert errors(found) == [
        (E.AGENT_PROFILE_LIMIT_TWICE, f"{MINE}.loosens.run_limits.amount_per_call")
    ]
    other = {"money_calls": {"mode": "enforce", "block_above": 1}}
    assert errors(loosening({"run_limits": {"amount_per_call": HIGHER}}, run_limits=other)) == []


@pytest.mark.parametrize(
    "tenant_limits",
    [None, {"payee_change": TENANT_LIMITS["payee_change"]}],
    ids=["no run_limits", "other limits"],
)
def test_there_must_be_a_tenant_limit_to_replace(tenant_limits):
    found = loosening({"run_limits": {"amount_per_call": HIGHER}}, tenant_limits=tenant_limits)
    assert errors(found) == [
        (E.AGENT_PROFILE_NOTHING_TO_REPLACE, f"{MINE}.loosens.run_limits.amount_per_call")
    ]


def test_new_agents_get_no_loosening():
    found = loosening({"tools": [PAY]}, unlisted="mine")
    assert errors(found) == [
        (E.AGENT_PROFILES_UNLISTED_INVALID, "$.agent_profiles.unlisted_agents")
    ]


def test_a_replacement_that_judges_a_run_needs_a_declared_run_store():
    found = loosening(
        {"run_limits": {"money_calls": {"mode": "log", "block_above": 9}}},
        tenant_limits={"money_calls": {"mode": "enforce", "block_above": 3}},
    )
    undeclared = PlatformSettings(min_floor_version=2)
    assert errors(found, settings=undeclared) == [
        (E.RUN_LIMITS_NO_RUN_STORE, "$.run_limits"),
        (E.RUN_LIMITS_NO_RUN_STORE, f"{MINE}.loosens.run_limits"),
    ]


def test_a_replacement_line_may_not_be_rounded():
    document = loosening({"run_limits": {"amount_per_call": HIGHER}})
    text = json.dumps(document).replace("5000}", "999999999999999.99}")
    assert errors(text) == [
        (
            E.RUN_LIMIT_AMOUNT_INVALID,
            f"{MINE}.loosens.run_limits.amount_per_call.currencies.EUR.block_above",
        )
    ]


def test_loosens_changes_no_question_threshold_fail_mode_or_deny_pattern():
    plain = loosening({"tools": [PAY]})
    del plain["agent_profiles"]
    found = loosening({"tools": [PAY], "run_limits": {"amount_per_call": HIGHER}})
    one, two = compiled(plain), compiled(found)
    assert one.guard_points == two.guard_points
    assert one.deterministic == two.deterministic
    for point in GUARD_POINTS:
        assert two.checks_for(point, "mine").deny_rules == two.checks_for(point).deny_rules
        assert two.checks_for(point) == one.checks_for(point), "the tenant's own are unchanged"


def test_the_section_is_kept_as_written():
    loosens = {"tools": [PAY], "run_limits": {"amount_per_call": HIGHER}}
    kept = compiled(loosening(loosens)).model_dump(mode="json", exclude_none=True)
    written = kept["agent_profiles"]["profiles"]["mine"]
    assert set(written) == {"loosens"}
    assert set(written["loosens"]) == {"tools", "run_limits"}
    assert set(written["loosens"]["run_limits"]) == {"amount_per_call"}


# --------------------------------------------------------------------------- tools


@pytest.mark.parametrize(
    ("tenant", "profile", "granted", "got"),
    [
        (("a.one",), None, ("a.two",), ("a.one", "a.two")),
        (("a.one", "a.two"), ("a.two",), ("a.three",), ("a.two", "a.three")),
        # whatever the profile's list says, and the tenant's
        (("a.one", "a.two"), ("a.two",), ("a.one",), ("a.two", "a.one")),
        (("a.one",), (), ("a.one", "a.two"), ("a.one", "a.two")),
        (None, ("a.one",), ("a.two",), ("a.one", "a.two")),
        ((), None, ("a.two",), ("a.two",)),
        (("a.one",), None, ("a.one",), ("a.one",)),
        # no list in force: a grant does nothing, and so restricts nothing
        (None, None, ("a.two",), None),
    ],
)
def test_a_grant_widens_a_list_that_is_in_force(tenant, profile, granted, got):
    added = ProfileAdditions(tools=profile, granted=granted)
    for point in ("plan", "tool_call"):
        checks = added.added_to(GuardPointChecks(tool_allowlist=tenant), point)
        assert checks.tool_allowlist == got, point
    for point in ("input", "tool_result", "output"):
        assert added.added_to(NO_CHECKS, point).tool_allowlist is None, point


def test_a_grant_is_for_both_guard_points_whatever_each_list_says():
    document = loosening({"tools": [PAY, PAY]})
    document["guard_points"]["tool_call"]["tool_allowlist"] = ["cms.search"]
    found = compiled(document)
    assert found.checks_for("plan", "mine").tool_allowlist == (*TOOLS, PAY)
    assert found.checks_for("tool_call", "mine").tool_allowlist == ("cms.search", PAY)


# --------------------------------------------------------------------------- money limits


def hits(checks, amount, currency="EUR", kind="payment"):
    effect = MoneyEffect(kind, currency, Decimal(amount), True, "p1")
    return per_rule(limit_hits(checks.money_limits, effect))


def test_a_replaced_limit_judges_in_place_of_the_tenants():
    found = compiled(loosening({"run_limits": {"amount_per_call": HIGHER}}))
    tenant, mine = found.checks_for("tool_call"), found.checks_for("tool_call", "mine")
    assert hits(tenant, 400) == {"run__amount_per_call": 2}
    assert hits(mine, 400) == {}
    assert hits(mine, 6000) == {"run__amount_per_call": 2}
    assert hits(mine, 1, "USD") == {"run__currency": 2}, "its own unlisted currency"
    assert hits(mine, 1, kind="payment_change") == {"run__payee_change": 2}, "not replaced"
    kept = mine.money_limits
    assert isinstance(kept, MoneyLimits)
    for member in ("payee_change", "total_per_run", "money_calls", "payees", "held_step"):
        assert getattr(kept, member) == getattr(tenant.money_limits, member), member
    assert kept.missing_run == tenant.money_limits.missing_run


def test_added_limits_still_judge_beside_a_replaced_one():
    added = {"total_per_run": {"mode": "enforce", "currencies": {"EUR": {"block_above": 50}}}}
    found = compiled(loosening({"run_limits": {"amount_per_call": HIGHER}}, run_limits=added))
    mine = found.checks_for("tool_call", "mine").money_limits
    assert isinstance(mine, CombinedLimits) and len(mine.sets) == 2
    effect = MoneyEffect("payment", "EUR", Decimal(400), True, "p1")
    assert limit_hits(mine, effect) == []
    history = judge_history(mine, effect, "p1", RunState("ag_claims0001", 1), held=False)
    assert per_rule(history) == {"run__total_amount": 2}, "the added total, 50"


@pytest.mark.parametrize("member", ["money_calls", "payees", "total_per_run"])
def test_a_run_limit_replaced_with_log_only_logs(member):
    quiet = copy.deepcopy(TENANT_LIMITS[member])
    quiet["mode"] = "log"
    found = compiled(loosening({"run_limits": {member: quiet}}))
    effect = MoneyEffect("payment", "EUR", Decimal(100), True, "p9")
    state = RunState(
        "ag_claims0001", 1, calls=3, totals={"EUR": Decimal(450)},
        payees=frozenset(["p1", "p2"]),
    )  # fmt: skip
    rule = {
        "money_calls": "run__money_calls",
        "payees": "run__payees",
        "total_per_run": "run__total_amount",
    }
    alone = per_rule(
        judge_history(found.checks_for("tool_call").money_limits, effect, "p9", state, held=False)
    )
    mine = per_rule(
        judge_history(
            found.checks_for("tool_call", "mine").money_limits, effect, "p9", state, held=False
        )
    )
    assert alone[rule[member]] == 2
    assert mine == {**alone, rule[member]: 0}, "the others still block"


def test_held_step_still_marks_and_holds_a_loosened_agents_run():
    found = compiled(loosening({"run_limits": {"amount_per_call": HIGHER}}))
    for point in ("input", "tool_result"):
        assert found.checks_for(point, "mine").marks_held_step
    effect = MoneyEffect("payment", "EUR", Decimal(1), True, "p1")
    held = judge_history(
        found.checks_for("tool_call", "mine").money_limits, effect, "p1",
        RunState("ag_claims0001", 1, held=True), held=False,
    )  # fmt: skip
    assert per_rule(held) == {"run__held_step": 1}


def test_a_replacement_adds_no_limit_where_the_tenants_arent_in_force():
    document = loosening({"run_limits": {"amount_per_call": HIGHER}})
    document["guard_points"]["tool_call"] = {"enabled": False}
    found = compiler(PlatformSettings(min_floor_version=2, run_state_declared=True))
    if found.validate(document, TENANT):
        pytest.skip("this floor covers tool_call, so it can't be disabled")
    assert found.compile(document, TENANT).checks_for("tool_call", "mine").money_limits is None


def test_a_replacement_alone_adds_no_limits_to_none():
    added = ProfileAdditions(replaced=(("amount_per_call", object()),))
    assert added.added_to(NO_CHECKS, "tool_call").money_limits is None


# --------------------------------------------------------------------------- against a reference

MEMBERS = ("amount_per_call", "payee_change", "total_per_run", "money_calls", "payees")
RULES_OF = {
    "amount_per_call": {"run__amount_per_call", "run__currency"},
    "payee_change": {"run__payee_change"},
    "total_per_run": {"run__total_amount", "run__currency"},
    "money_calls": {"run__money_calls"},
    "payees": {"run__payees"},
}


def test_only_what_is_loosened_can_be_milder_than_the_tenant():
    """Random tenant limits, replacements, grants and additions. **What the profile does is the
    tenant's set with those members swapped, beside what it adds,** judged as step 1 judges two
    sets. And a rule of no replaced member is never hit more softly than the tenant's."""
    rng = random.Random(8062)
    milder = 0
    for _ in range(6_000):
        tenant, other, added = some_limits(rng), some_limits(rng), maybe(rng, lambda: 1)
        added = None if added is None else some_limits(rng)
        names = [
            name
            for name in MEMBERS
            if getattr(tenant, name) is not None
            and getattr(other, name) is not None
            and rng.random() < 0.6
        ]
        replaced = tuple((name, getattr(other, name)) for name in names)
        got = ProfileAdditions(money_limits=added, replaced=replaced).added_to(
            GuardPointChecks(money_limits=tenant), "tool_call"
        )
        swapped = MoneyLimits(
            **{m: getattr(other if m in names else tenant, m) for m in MEMBERS},
            held_step=tenant.held_step,
            missing_run=tenant.missing_run,
            payee_not_named=tenant.payee_not_named,  # no profile replaces it
        )
        want = swapped if added is None else CombinedLimits((swapped, added))
        assert got.money_limits == want
        effect, state, held = some_effect(rng), some_state(rng), rng.random() < 0.2
        if effect is None:  # unreadable follows what is enforced, which a replacement changes
            continue
        alone = merged(
            limit_hits(tenant, effect)
            + judge_history(tenant, effect, effect.payee, state, held=held)
        )
        mine = merged(
            limit_hits(got.money_limits, effect)
            + judge_history(got.money_limits, effect, effect.payee, state, held=held)
        )
        loosened = set().union(*(RULES_OF[name] for name in names), set())
        kept = [h for h in alone if h.rule not in loosened]
        assert no_milder([h for h in mine if h.rule not in loosened], kept), (tenant, replaced)
        milder += not no_milder(mine, alone)
    assert milder > 100, "the replacements drawn did loosen"


def test_a_grant_allows_only_what_it_names():
    rng = random.Random(8063)
    for _ in range(2_000):
        tenant = maybe(rng, lambda: tuple(rng.sample(NAMES, rng.randint(0, 3))))
        profile = maybe(rng, lambda: tuple(rng.sample(NAMES, rng.randint(0, 3))))
        granted = tuple(rng.sample(NAMES, rng.randint(0, 2)))
        base = GuardPointChecks(tool_allowlist=tenant)
        point = rng.choice(["plan", "tool_call"])
        without = ProfileAdditions(tools=profile).added_to(base, point).tool_allowlist
        with_grant = ProfileAdditions(tools=profile, granted=granted).added_to(base, point)
        if without is None:
            assert with_grant.tool_allowlist is None
        else:
            assert set(with_grant.tool_allowlist) == set(without) | set(granted)
            assert len(with_grant.tool_allowlist) == len(set(with_grant.tool_allowlist))


# --------------------------------------------------------------------------- which agents

A, B, C, D = "ag_a", "ag_b", "ag_c", "ag_d"


def doc(agents, **profiles) -> dict:
    return {"agent_profiles": {"profiles": profiles, "agents": agents}}


LOOSE = {"loosens": {"tools": [PAY]}}


def test_an_agent_is_loosened_by_the_profile_it_is_assigned():
    found = doc({A: "wide", B: "tight", C: "gone"}, wide=LOOSE, tight={"tools": []}, spare=LOOSE)
    assert loosened_agents(found) == {A: "wide"}


@pytest.mark.parametrize(
    "document",
    [None, {}, {"agent_profiles": None}, {"agent_profiles": []}, "words", [],
     {"agent_profiles": {"profiles": {}}}],
)  # fmt: skip
def test_a_document_without_profiles_loosens_nobody(document):
    assert loosened_agents(document) == {}


def test_the_flags_are_the_agents_whose_loosening_differs():
    before = doc(
        {A: "plain", B: "wide", C: "wide", D: "other"},
        plain={}, wide=LOOSE, other=LOOSE,
    )  # fmt: skip
    after = doc(
        {A: "wide", B: "plain", C: "other", D: "other"},
        plain={}, wide=LOOSE, other={"loosens": {"tools": [REFUND]}},
    )  # fmt: skip
    # D keeps its profile, whose loosens changed: the diff's path has "loosens"
    assert loosening_changes(before, after) == (
        LooseningChange(A, None, "wide"),
        LooseningChange(B, "wide", None),
        LooseningChange(C, "wide", "other"),
    )


def test_a_profile_that_gains_or_loses_loosens_flags_its_agents():
    """No assignment changes, so no path of the diff names them."""
    tight, wide = doc({A: "p", B: "p"}, p={}), doc({A: "p", B: "p"}, p=LOOSE)
    assert loosening_changes(tight, wide) == (
        LooseningChange(A, None, "p"),
        LooseningChange(B, None, "p"),
    )
    assert loosening_changes(wide, tight) == (
        LooseningChange(A, "p", None),
        LooseningChange(B, "p", None),
    )
    assert loosening_changes(wide, wide) == ()


def test_leaving_the_list_and_dropping_the_section_are_flagged():
    wide = doc({A: "p"}, p=LOOSE)
    assert loosening_changes(None, wide) == (LooseningChange(A, None, "p"),)
    assert loosening_changes(wide, doc({}, p=LOOSE)) == (LooseningChange(A, "p", None),)
    assert loosening_changes(wide, {}) == (LooseningChange(A, "p", None),)


# --------------------------------------------------------------------------- what is gained


def wide_by(**loosens) -> dict:
    return doc({A: "p"}, p={"loosens": loosens})


MONEY = {"mode": "enforce", "block_above": 3}
BOTH = wide_by(tools=[PAY, REFUND], run_limits={"money_calls": MONEY, "payees": MONEY})


@pytest.mark.parametrize(
    "running",
    [None, {}, doc({A: "p"}, p={}), doc({B: "p"}, p=LOOSE)],
    ids=["no version", "no profiles", "a tight profile", "another agent's"],
)
def test_a_loosening_the_agent_has_none_of_is_gained(running):
    assert gained_loosenings(running, wide_by(tools=[PAY])) == (A,)


@pytest.mark.parametrize(
    "target",
    [
        BOTH,
        wide_by(tools=[PAY], run_limits={"money_calls": MONEY, "payees": MONEY}),
        wide_by(tools=[REFUND, PAY]),
        wide_by(run_limits={"payees": MONEY}),
        doc({A: "p"}, p={}),
        doc({}, p=LOOSE),
        {},
        None,
    ],
    ids=["the same", "fewer tools", "no limits", "one limit", "tight", "unassigned",
         "no profiles", "no version"],
)  # fmt: skip
def test_the_same_or_less_is_not_gained(target):
    assert gained_loosenings(BOTH, target) == ()


@pytest.mark.parametrize(
    ("running", "target"),
    [
        (wide_by(tools=[PAY]), wide_by(tools=[PAY, REFUND])),
        (wide_by(tools=[PAY]), wide_by(tools=[REFUND])),
        (wide_by(tools=[PAY]), wide_by(tools=[PAY], run_limits={"money_calls": MONEY})),
        (
            wide_by(run_limits={"money_calls": MONEY}),
            wide_by(run_limits={"money_calls": {**MONEY, "block_above": 4}}),
        ),
        (  # lines aren't compared: a stricter replacement that differs counts as new
            wide_by(run_limits={"money_calls": MONEY}),
            wide_by(run_limits={"money_calls": {**MONEY, "block_above": 2}}),
        ),
        (
            wide_by(run_limits={"money_calls": MONEY}),
            wide_by(run_limits={"money_calls": {**MONEY, "mode": "log"}}),
        ),
    ],
    ids=["a tool more", "another tool", "a limit", "a higher line", "a lower line", "only logged"],
)
def test_more_or_different_is_gained_under_the_same_profile_name(running, target):
    assert gained_loosenings(running, target) == (A,)


def test_gains_are_measured_per_agent_and_by_content_not_by_profile_name():
    running = doc({A: "one", B: "one"}, one=LOOSE)
    renamed = doc({A: "two", B: "two", C: "two"}, two=LOOSE)
    assert gained_loosenings(running, renamed) == (C,)
    swapped = doc(
        {B: "more", A: "one"}, one=LOOSE, more={"loosens": {"tools": [PAY, REFUND]}}
    )  # fmt: skip
    assert gained_loosenings(running, swapped) == (B,)


def test_a_default_written_out_is_the_same_as_one_left_out():
    line = {"mode": "enforce", "currencies": {"EUR": {"block_above": 100}}}
    short = wide_by(run_limits={"total_per_run": line})
    full = LoosenedRunLimits.model_validate({"total_per_run": line}).model_dump(mode="json")
    assert full["total_per_run"] != line, "the schema fills something in"
    assert gained_loosenings(short, wide_by(run_limits=full)) == ()


def test_a_stored_limit_the_schema_will_not_take_is_compared_as_written():
    odd = wide_by(run_limits={"money_calls": {"later": 1}})
    assert gained_loosenings(odd, odd) == ()
    assert gained_loosenings(odd, wide_by(run_limits={"money_calls": {"later": 2}})) == (A,)


def test_the_fixture_still_has_the_tools_the_grants_add_to():
    assert tuple(valid_bundle()["guard_points"]["plan"]["tool_allowlist"]) == TOOLS
