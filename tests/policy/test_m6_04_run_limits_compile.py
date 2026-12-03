"""M6-04 step 1: ``run_limits`` in bundle schema version 2. Version 1 documents read, hash and
compile as before; a limit is validated and compiled once; nothing is limited unless the
bundle says so."""

import json
from decimal import Decimal

import pytest
from policy_fixtures import make_catalog, valid_bundle

from guardrail_engine.deterministic.money import (
    MoneyMapError,
    ToolMoneyMap,
)
from guardrail_engine.deterministic.rules import DeterministicAction
from guardrail_engine.policy import (
    ErrorCode,
    InMemoryToolRegistry,
    PolicyCompiler,
    parse_bundle,
)
from guardrail_engine.policy.catalog import TenantAttributes
from guardrail_engine.policy.diff import bundle_diff

E = ErrorCode
TENANT = TenantAttributes(tenant_id="t_acmeins")
LIMITS = {
    "amount_per_call": {
        "mode": "enforce",
        "currencies": {"EUR": {"escalate_above": 1000, "block_above": 5000.50}},
    },
    "payee_change": {"mode": "log", "action": "escalate"},
}


def compiler():
    return PolicyCompiler(
        make_catalog(), InMemoryToolRegistry(("cms.search", "cms.get_doc", "claims.status"))
    )


def v2(limits=None):
    document = {**valid_bundle(), "schema_version": 2}
    if limits is not None:
        document["run_limits"] = limits
    return document


def found(limits):
    return [(e.code, e.path) for e in compiler().validate(v2(limits), TENANT)]


def test_a_version_1_document_with_run_limits_is_refused_as_before_they_existed():
    document = {**valid_bundle(), "run_limits": LIMITS}
    assert [(e.code, e.path) for e in compiler().validate(document, TENANT)] == [
        (E.SCHEMA_INVALID, "$.run_limits")
    ]


def test_a_policy_without_limits_compiles_with_no_trace_of_them():
    for document in (valid_bundle(), v2()):
        policy = compiler().compile(document, TENANT)
        assert policy.run_limits is None and b"run_limits" not in policy.to_canonical_json()
        assert "run_limits" not in parse_bundle(document).bundle.model_dump(mode="json")
        for guard_point in policy.guard_points:
            assert policy.checks_for(guard_point).money_limits is None


def test_version_2_without_limits_compiles_the_same_rules_as_version_1():
    one, two = (compiler().compile(d, TENANT) for d in (valid_bundle(), v2()))
    assert one.guard_points == two.guard_points
    assert one.bundle_hash != two.bundle_hash  # the document differs


def test_limits_compile_once_and_apply_at_tool_call_only():
    policy = compiler().compile(v2(LIMITS), TENANT)
    assert b"run_limits" in policy.to_canonical_json()
    assert policy.bundle_hash != compiler().compile(v2(), TENANT).bundle_hash
    for guard_point in ("input", "plan", "tool_result", "output"):
        assert policy.checks_for(guard_point).money_limits is None
    limits = policy.checks_for("tool_call").money_limits
    assert limits.enforcing and not limits.payee_change.enforce
    assert limits.amount_per_call.unlisted is DeterministicAction.BLOCK
    assert limits.amount_per_call.currencies["EUR"] == (Decimal("1000.0"), Decimal("5000.5"))
    with pytest.raises(TypeError):
        limits.amount_per_call.currencies["USD"] = (None, None)


def test_amounts_are_the_numbers_as_written():
    limits = {"amount_per_call": {"mode": "log", "currencies": {"JPY": {"block_above": 0.1}}}}
    compiled = compiler().compile(v2(limits), TENANT).checks_for("tool_call").money_limits
    assert compiled.amount_per_call.currencies["JPY"][1] == Decimal("0.1")
    assert not compiled.enforcing


def text_with(number: str) -> str:
    document = v2(amount(block_above=1))
    return json.dumps(document).replace('"block_above": 1}', f'"block_above": {number}}}')


@pytest.mark.parametrize(
    "number", ["999999999999999.99", "123456789012.12345678", "0.1234567890123456"]
)
def test_a_line_with_more_than_15_significant_digits_is_refused_not_rounded(number):
    """A line is a binary float: 999999999999999.99 would read as 1e15, so it is refused."""
    errors = compiler().validate(text_with(number), TENANT)
    assert [(e.code, e.path) for e in errors] == [
        (E.RUN_LIMIT_AMOUNT_INVALID, "$.run_limits.amount_per_call.currencies.EUR.block_above")
    ]
    assert "15 significant digits" in errors[0].message


@pytest.mark.parametrize(
    "number", ["999999999999999", "99999999999999.9", "1000000000000000.0", "0.1", "1e2"]
)
def test_a_line_of_up_to_15_significant_digits_is_held_exactly_as_written(number):
    assert compiler().validate(text_with(number), TENANT) == []
    compiled = compiler().compile(text_with(number), TENANT).checks_for("tool_call").money_limits
    assert compiled.amount_per_call.currencies["EUR"][1] == Decimal(number)


def test_adding_and_changing_a_limit_show_in_the_audit_diff():
    paths = {d.path for d in bundle_diff(v2(), v2(LIMITS))}
    assert paths == {"/run_limits"}
    looser = {**LIMITS, "payee_change": {"mode": "log", "action": "block"}}
    assert [d.path for d in bundle_diff(v2(LIMITS), v2(looser))] == [
        "/run_limits/payee_change/action"
    ]


def amount(**more):
    return {"amount_per_call": {"mode": "enforce", "currencies": {"EUR": more}}}


@pytest.mark.parametrize(
    "limits",
    [
        {"payee_change": {"action": "escalate"}},  # no mode: nothing is assumed
        {"payee_change": {"mode": "enforce"}},
        {"amount_per_call": {"currencies": {"EUR": {"block_above": 1}}}},
        {"amount_per_call": {"mode": "enforce"}},
        {"total_per_run": {}},  # not built: refused, never ignored
        {"payee_change": {"mode": "log", "action": "escalate", "extra": 1}},
        amount(block_above="5000"),
        amount(block_above=True),
    ],
)
def test_a_limit_of_the_wrong_shape_is_a_schema_error(limits):
    codes = {code for code, _ in found(limits)}
    assert codes == {E.SCHEMA_INVALID}


@pytest.mark.parametrize(
    ("limits", "code", "path"),
    [
        ({}, E.RUN_LIMITS_EMPTY, "$.run_limits"),
        (
            {"payee_change": {"mode": "shadow", "action": "escalate"}},
            E.RUN_LIMIT_MODE_INVALID,
            "$.run_limits.payee_change.mode",
        ),
        (
            {"payee_change": {"mode": "log", "action": "allow"}},
            E.RUN_LIMIT_ACTION_INVALID,
            "$.run_limits.payee_change.action",
        ),
        (
            {"amount_per_call": {"mode": "log", "currencies": {}}},
            E.RUN_LIMIT_CURRENCY_INVALID,
            "$.run_limits.amount_per_call.currencies",
        ),
        (
            {"amount_per_call": {"mode": "log", "currencies": {"eur": {"block_above": 1}}}},
            E.RUN_LIMIT_CURRENCY_INVALID,
            "$.run_limits.amount_per_call.currencies.eur",
        ),
        (
            {
                "amount_per_call": {
                    "mode": "log",
                    "currencies": {"EUR": {"block_above": 1}},
                    "unlisted_currency": "log",
                }
            },
            E.RUN_LIMIT_ACTION_INVALID,
            "$.run_limits.amount_per_call.unlisted_currency",
        ),
        (amount(), E.RUN_LIMIT_AMOUNT_INVALID, "$.run_limits.amount_per_call.currencies.EUR"),
        (
            amount(escalate_above=10, block_above=10),
            E.RUN_LIMIT_AMOUNT_INVALID,
            "$.run_limits.amount_per_call.currencies.EUR",
        ),
        *(
            (
                amount(block_above=value),
                E.RUN_LIMIT_AMOUNT_INVALID,
                "$.run_limits.amount_per_call.currencies.EUR.block_above",
            )
            for value in (0, -1, 1e16, 1e-9)
        ),
    ],
)
def test_each_wrong_value_has_its_code_and_path(limits, code, path):
    assert found(limits) == [(code, path)]


# --------------------------------------------------------------------------- tool maps


PAYMENT = {"effect": "payment", "amount": "amount", "currency": "EUR", "payee": "to"}


def test_a_money_map_reads_back_as_it_was_written():
    written = {**PAYMENT, "ignored": ["subject", "date"]}
    assert ToolMoneyMap.from_json(written).to_json() == {**PAYMENT, "ignored": ["date", "subject"]}
    change = {"effect": "payment_change", "payee": "to", "currency_argument": "ccy"}
    assert ToolMoneyMap.from_json(change).to_json() == {**change, "ignored": []}


@pytest.mark.parametrize(
    ("change", "member"),
    [
        ({"effect": "spend"}, "effect"),
        ({"amount": None}, "effect"),  # a payment maps its amount
        ({"payee": None}, "effect"),
        ({"amount": ""}, "amount"),
        ({"amount": 7}, "amount"),
        ({"amount": "x" * 65}, "amount"),
        ({"payee": "amount"}, "effect"),  # one argument twice
        ({"currency": None}, "currency"),
        ({"currency": "euro"}, "currency"),
        ({"currency_argument": "ccy"}, "currency"),  # both
        ({"ignored": "subject"}, "ignored"),
        ({"ignored": [1]}, "ignored"),
        ({"ignored": ["a", "a"]}, "ignored"),
        ({"ignored": ["amount"]}, "ignored"),
        ({"ignored": [f"a{n}" for n in range(51)]}, "ignored"),
        ({"payee_kind": "iban"}, "payee_kind"),  # not built: refused
    ],
)
def test_a_money_map_that_cannot_be_used_is_refused(change, member):
    with pytest.raises(MoneyMapError) as refused:
        ToolMoneyMap.from_json({**PAYMENT, **change})
    assert member in {name for name, _ in refused.value.problems}


@pytest.mark.parametrize("value", [None, [], "payment", {"effect": "payment_change"}])
def test_something_that_is_no_map_is_refused(value):
    with pytest.raises(MoneyMapError):
        ToolMoneyMap.from_json(value)


# ------------------------------------------------------------------ step 4: a payee nobody named

UNNAMED = {"payee_not_named_by_user": {"mode": "enforce", "action": "escalate"}}


def declared():
    from guardrail_engine.policy import PlatformSettings

    return PolicyCompiler(
        make_catalog(),
        InMemoryToolRegistry(("cms.search", "cms.get_doc", "claims.status")),
        PlatformSettings(run_state_declared=True),
    )


def test_the_limit_on_a_payee_nobody_named_compiles_and_needs_a_run():
    from guardrail_engine.deterministic.money import PayeeNotNamed

    limits = declared().compile(v2(UNNAMED), TENANT)._money_limits
    assert limits.payee_not_named == PayeeNotNamed(True, DeterministicAction.ESCALATE)
    assert limits.needs_run and limits.run_enforcing and limits.names_payees
    plain = compiler().compile(v2(LIMITS), TENANT)._money_limits
    assert not plain.names_payees


def test_it_is_set_at_input_where_the_message_is_and_nowhere_else():
    compiled = declared().compile(v2(UNNAMED), TENANT)
    for point in ("input", "plan", "tool_call", "tool_result", "output"):
        assert compiled.checks_for(point).names_payees == (point == "input"), point
    assert not compiler().compile(v2(LIMITS), TENANT).checks_for("input").names_payees


@pytest.mark.parametrize(
    ("limit", "code", "path"),
    [
        (
            {"mode": "shadow", "action": "escalate"},
            E.RUN_LIMIT_MODE_INVALID,
            "$.run_limits.payee_not_named_by_user.mode",
        ),
        (
            {"mode": "log", "action": "allow"},
            E.RUN_LIMIT_ACTION_INVALID,
            "$.run_limits.payee_not_named_by_user.action",
        ),
    ],
)
def test_its_mode_and_action_are_checked(limit, code, path):
    errors = declared().validate(v2({"payee_not_named_by_user": limit}), TENANT)
    assert (code, path) in [(e.code, e.path) for e in errors]


@pytest.mark.parametrize(
    "limit", [{}, {"mode": "log"}, {"action": "block"}, {"mode": "log", "action": "block", "x": 1}]
)
def test_it_has_a_mode_and_an_action_and_nothing_else(limit):
    errors = declared().validate(v2({"payee_not_named_by_user": limit}), TENANT)
    assert {e.code for e in errors} == {E.SCHEMA_INVALID}


def test_a_bundle_without_it_dumps_as_before():
    plain = parse_bundle(v2(LIMITS)).document
    assert "payee_not_named_by_user" not in json.dumps(plain)
    assert "payee_not_named_by_user" in json.dumps(parse_bundle(v2(UNNAMED)).document)


def test_where_nothing_is_declared_a_new_version_can_not_have_it():
    assert {e.code for e in declared().validate(v2(UNNAMED), TENANT)} == set()
    assert [(e.code, e.path) for e in compiler().validate(v2(UNNAMED), TENANT)] == [
        (E.RUN_LIMITS_NO_RUN_STORE, "$.run_limits")
    ]


def test_a_runs_count_line_goes_up_to_a_thousand_and_no_further():
    assert (E.RUN_LIMIT_COUNT_INVALID, "$.run_limits.money_calls.block_above") not in found(
        {"money_calls": {"mode": "log", "block_above": 1000}}
    )
    assert (E.RUN_LIMIT_COUNT_INVALID, "$.run_limits.money_calls.block_above") in found(
        {"money_calls": {"mode": "log", "block_above": 1001}}
    )
