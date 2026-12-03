"""M6-04 step 5: the limits for each end user in ``run_limits``: ``total_per_user``,
``money_calls_per_user`` and ``max_users_per_tenant``. Validated and compiled once; off unless the
bundle sets them."""

import json
from decimal import Decimal

import pytest
from policy_fixtures import make_catalog, valid_bundle

from guardrail_engine.deterministic.money import UserCount, UserTotal
from guardrail_engine.deterministic.rules import DeterministicAction
from guardrail_engine.policy import (
    ErrorCode,
    InMemoryToolRegistry,
    PlatformSettings,
    PolicyCompiler,
    parse_bundle,
)
from guardrail_engine.policy.catalog import TenantAttributes

E = ErrorCode
TENANT = TenantAttributes(tenant_id="t_acmeins")
TOTAL = {
    "mode": "enforce",
    "window_hours": 48,
    "currencies": {"EUR": {"escalate_above": 2000, "block_above": 5000}},
}
CALLS = {"mode": "log", "escalate_above": 10}


def declared():
    return PolicyCompiler(
        make_catalog(),
        InMemoryToolRegistry(("cms.search", "cms.get_doc", "claims.status")),
        PlatformSettings(run_state_declared=True),
    )


def v2(limits):
    return {**valid_bundle(), "schema_version": 2, "run_limits": limits}


def found(limits):
    return [(e.code, e.path) for e in declared().validate(v2(limits), TENANT)]


def test_the_limits_compile_with_their_windows_and_need_a_run():
    limits = (
        declared()
        .compile(v2({"total_per_user": TOTAL, "money_calls_per_user": CALLS}), TENANT)
        ._money_limits
    )
    assert limits.total_per_user == UserTotal(
        True,
        48,
        {"EUR": (Decimal(2000), Decimal(5000))},
        DeterministicAction.BLOCK,
    )
    assert limits.money_calls_per_user == UserCount(False, 24, 10, None)  # the default window
    assert limits.needs_run and limits.needs_user and limits.run_enforcing
    assert [type(x) for x in limits.per_user] == [UserTotal, UserCount]


def test_a_tenant_without_them_needs_no_end_user():
    limits = declared().compile(v2({"money_calls": {"mode": "log", "block_above": 3}}), TENANT)
    assert not limits._money_limits.needs_user and limits._money_limits.max_users is None


@pytest.mark.parametrize("window", [0, -1, 169, 1000])
def test_a_window_is_a_whole_number_of_hours_from_one_to_168(window):
    assert (E.RUN_LIMIT_WINDOW_INVALID, "$.run_limits.total_per_user.window_hours") in found(
        {"total_per_user": {**TOTAL, "window_hours": window}}
    )


@pytest.mark.parametrize("window", [1, 24, 168])
def test_the_ends_of_the_range_are_taken(window):
    assert found({"total_per_user": {**TOTAL, "window_hours": window}}) == []


@pytest.mark.parametrize("window", [1.5, "24", True])
def test_a_window_that_is_not_a_whole_number_is_not_a_limit(window):
    errors = found({"money_calls_per_user": {**CALLS, "window_hours": window}})
    assert {code for code, _ in errors} == {E.SCHEMA_INVALID}


def test_the_window_is_checked_for_the_count_too():
    assert (E.RUN_LIMIT_WINDOW_INVALID, "$.run_limits.money_calls_per_user.window_hours") in found(
        {"money_calls_per_user": {**CALLS, "window_hours": 200}}
    )


@pytest.mark.parametrize(
    ("limit", "code"),
    [
        ({**TOTAL, "mode": "shadow"}, E.RUN_LIMIT_MODE_INVALID),
        ({**TOTAL, "currencies": {}}, E.RUN_LIMIT_CURRENCY_INVALID),
        ({**TOTAL, "currencies": {"eur": {"block_above": 1}}}, E.RUN_LIMIT_CURRENCY_INVALID),
        ({**TOTAL, "currencies": {"EUR": {"block_above": -1}}}, E.RUN_LIMIT_AMOUNT_INVALID),
        ({**TOTAL, "currencies": {"EUR": {}}}, E.RUN_LIMIT_AMOUNT_INVALID),
        ({**TOTAL, "unlisted_currency": "allow"}, E.RUN_LIMIT_ACTION_INVALID),
    ],
)
def test_the_total_is_checked_as_a_run_total_is(limit, code):
    assert code in {c for c, _ in found({"total_per_user": limit})}


@pytest.mark.parametrize(
    "limit",
    [
        {"mode": "log"},
        {"mode": "log", "escalate_above": 0},
        {"mode": "log", "escalate_above": 100_001},
        {"mode": "log", "escalate_above": 5, "block_above": 5},
    ],
)
def test_the_count_is_checked_as_a_run_count_is(limit):
    assert E.RUN_LIMIT_COUNT_INVALID in {c for c, _ in found({"money_calls_per_user": limit})}


def test_a_count_line_may_be_far_higher_than_a_runs():
    assert found({"money_calls_per_user": {"mode": "log", "block_above": 100_000}}) == []


def test_a_member_that_isnt_one_is_refused():
    assert {c for c, _ in found({"total_per_user": {**TOTAL, "x": 1}})} == {E.SCHEMA_INVALID}


def test_the_cap_is_the_tenants_and_needs_a_limit_for_each_end_user():
    ok = {"total_per_user": TOTAL, "max_users_per_tenant": 5000}
    assert found(ok) == []
    assert declared().compile(v2(ok), TENANT)._money_limits.max_users == 5000
    alone = found({"money_calls": {"mode": "log", "block_above": 3}, "max_users_per_tenant": 5})
    assert (E.RUN_LIMIT_USERS_INVALID, "$.run_limits.max_users_per_tenant") in alone


@pytest.mark.parametrize("cap", [0, -3, 1_000_001])
def test_the_cap_is_from_one_to_a_million(cap):
    errors = found({"total_per_user": TOTAL, "max_users_per_tenant": cap})
    assert (E.RUN_LIMIT_USERS_INVALID, "$.run_limits.max_users_per_tenant") in errors


AGENT = "ag_payer00001"


def profiled(profile, run_limits=None):
    document = {**valid_bundle(), "schema_version": 3}
    if run_limits is not None:
        document["run_limits"] = run_limits
    document["agent_profiles"] = {
        "unlisted_agents": "tenant_policy",
        "profiles": {"payer": profile},
        "agents": {AGENT: "payer"},
    }
    return document


def test_a_profile_may_add_a_limit_but_not_set_the_cap():
    document = profiled(
        {"run_limits": {"total_per_user": TOTAL, "max_users_per_tenant": 9}},
        {"money_calls": {"mode": "log", "block_above": 9}},
    )
    errors = [(e.code, e.path) for e in declared().validate(document, TENANT)]
    assert (
        E.RUN_LIMIT_USERS_INVALID,
        "$.agent_profiles.profiles.payer.run_limits.max_users_per_tenant",
    ) in errors


def test_a_profile_can_not_replace_the_tenants_limit_for_each_end_user():
    document = profiled(
        {"loosens": {"run_limits": {"total_per_user": {**TOTAL, "mode": "log"}}}},
        {"total_per_user": TOTAL},
    )
    errors = [(e.code, e.path) for e in declared().validate(document, TENANT)]
    assert {code for code, _ in errors} == {E.SCHEMA_INVALID}


def test_a_profile_adds_its_limit_beside_the_tenants_and_each_is_judged_by_itself():
    document = profiled(
        {"run_limits": {"total_per_user": TOTAL}},
        {"money_calls_per_user": {"mode": "enforce", "block_above": 5}},
    )
    compiled = declared().compile(document, TENANT)
    sets = compiled.checks_for("tool_call", "payer").money_limits.sets
    assert [one.needs_user for one in sets] == [True, True]
    assert sets[0].total_per_user is None and sets[1].money_calls_per_user is None


def test_where_nothing_is_declared_a_new_version_can_not_have_them():
    plain = PolicyCompiler(
        make_catalog(), InMemoryToolRegistry(("cms.search", "cms.get_doc", "claims.status"))
    )
    errors = [(e.code, e.path) for e in plain.validate(v2({"total_per_user": TOTAL}), TENANT)]
    assert errors == [(E.RUN_LIMITS_NO_RUN_STORE, "$.run_limits")]


def test_a_bundle_without_them_dumps_as_before():
    plain = parse_bundle(v2({"money_calls": {"mode": "log", "block_above": 3}})).document
    text = json.dumps(plain)
    assert "total_per_user" not in text and "max_users" not in text
    with_them = parse_bundle(v2({"total_per_user": TOTAL, "max_users_per_tenant": 7})).document
    assert "total_per_user" in json.dumps(with_them) and "max_users_per_tenant" in json.dumps(
        with_them
    )
