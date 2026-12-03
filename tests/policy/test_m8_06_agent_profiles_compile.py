"""M8-06 step 1 in the compiler: what a bundle's agent profiles may say, what each compiles to,
and that **nothing in a profile can make a check milder** than the tenant's policy alone."""

from __future__ import annotations

import copy
import json
import random
from decimal import Decimal

import pytest
from policy_fixtures import TOOLS, make_catalog, valid_bundle

from guardrail_engine.deterministic.money import (
    AmountPerCall,
    CombinedLimits,
    HeldStep,
    MoneyEffect,
    MoneyLimits,
    PayeeChange,
    PayeeNotNamed,
    RunCount,
    RunTotal,
    limit_hits,
)
from guardrail_engine.deterministic.rules import NO_CHECKS, DeterministicAction, GuardPointChecks
from guardrail_engine.deterministic.run_state import RunState, judge_history
from guardrail_engine.guard.deterministic import check_plan_allowlist, check_tool_allowlist
from guardrail_engine.guard.run_ledger import _missing_run_hits
from guardrail_engine.policy import (
    GUARD_POINTS,
    InMemoryToolRegistry,
    PlatformSettings,
    PolicyCompiler,
    TenantAttributes,
)
from guardrail_engine.policy import (
    ErrorCode as E,
)
from guardrail_engine.policy.compiler import ProfileAdditions

TOOL = TOOLS[0]
AGENT = "ag_claims0001"
SETTINGS = PlatformSettings(min_floor_version=2, run_state_declared=True)
TENANT = TenantAttributes(tenant_id="t_acmeins")
LINE = {"amount_per_call": {"mode": "enforce", "currencies": {"EUR": {"block_above": 100}}}}


def compiler(settings=SETTINGS, **more) -> PolicyCompiler:
    return PolicyCompiler(make_catalog(), InMemoryToolRegistry(TOOLS), settings, **more)


def with_profiles(section, **more) -> dict:
    document = copy.deepcopy(valid_bundle())
    document["schema_version"] = 3
    document["agent_profiles"] = section
    document.update(more)
    return document


def section(profiles=None, agents=None, unlisted="tenant_policy") -> dict:
    return {
        "unlisted_agents": unlisted,
        "profiles": {"mine": {}} if profiles is None else profiles,
        "agents": {AGENT: "mine"} if agents is None else agents,
    }


def errors(document, **more) -> list[tuple[str, str]]:
    return [(e.code, e.path) for e in compiler(**more).validate(document, TENANT)]


# --------------------------------------------------------------------------- what may be said


def test_a_section_with_every_construct_compiles():
    document = with_profiles(
        section(
            {"mine": {"tools": [TOOL], "run_limits": LINE}, "bare": {}},
            {AGENT: "mine", "ag_other": "bare"},
            unlisted="mine",
        )
    )
    assert errors(document) == []


@pytest.mark.parametrize("unlisted", ["tenant_policy", "block", "mine"])
def test_what_unlisted_agents_may_say(unlisted):
    assert errors(with_profiles(section(unlisted=unlisted))) == []


@pytest.mark.parametrize("missing", ["unlisted_agents", "profiles", "agents"])
def test_every_member_of_the_section_must_be_said(missing):
    found = section()
    del found[missing]
    assert errors(with_profiles(found)) == [(E.SCHEMA_INVALID, f"$.agent_profiles.{missing}")]


@pytest.mark.parametrize("member", ["rules", "overrides", "fail_mode"])
def test_a_member_not_built_is_refused_never_ignored(member):
    found = section({"mine": {member: {}}})
    assert errors(with_profiles(found)) == [
        (E.SCHEMA_INVALID, f"$.agent_profiles.profiles.mine.{member}")
    ]


@pytest.mark.parametrize(
    "name", ["block", "tenant_policy", "Mine", "1st", "_a", "a-b", "a b", "", "a" * 65]
)
def test_a_name_a_profile_may_not_have(name):
    found = section({name: {}}, {}, unlisted="block")
    assert (E.AGENT_PROFILE_NAME_INVALID, f"$.agent_profiles.profiles.{name}") in errors(
        with_profiles(found)
    )


def test_the_longest_name_is_taken():
    name = "a" * 64
    assert errors(with_profiles(section({name: {}}, {AGENT: name}))) == []


@pytest.mark.parametrize(
    ("found", "code", "path"),
    [
        (section({}, {}), E.AGENT_PROFILES_EMPTY, "$.agent_profiles.profiles"),
        (section(agents={"claims": "mine"}), E.AGENT_PROFILE_AGENT_INVALID,
         "$.agent_profiles.agents.claims"),
        (section(agents={AGENT: "theirs"}), E.AGENT_PROFILE_UNKNOWN,
         f"$.agent_profiles.agents.{AGENT}"),
        (section(agents={AGENT: "tenant_policy"}), E.AGENT_PROFILE_UNKNOWN,
         f"$.agent_profiles.agents.{AGENT}"),
        (section(unlisted="allow"), E.AGENT_PROFILES_UNLISTED_INVALID,
         "$.agent_profiles.unlisted_agents"),
        (section({"mine": {"tools": [TOOL, "no.such"]}}), E.TOOL_NOT_REGISTERED,
         "$.agent_profiles.profiles.mine.tools[1]"),
        (section({"mine": {"run_limits": {}}}), E.RUN_LIMITS_EMPTY,
         "$.agent_profiles.profiles.mine.run_limits"),
        (section({"mine": {"run_limits": {"payee_change": {"mode": "on", "action": "block"}}}}),
         E.RUN_LIMIT_MODE_INVALID,
         "$.agent_profiles.profiles.mine.run_limits.payee_change.mode"),
        (section({"mine": {"run_limits": {**LINE, "on_missing_run": "block"}}}),
         E.RUN_LIMIT_ACTION_INVALID,
         "$.agent_profiles.profiles.mine.run_limits.on_missing_run"),
    ],
    ids=["no profile", "not an agent id", "unknown profile", "reserved as assignment",
         "unlisted", "unregistered tool", "empty limits", "bad mode", "stray missing run"],
)  # fmt: skip
def test_each_thing_a_section_may_not_say(found, code, path):
    assert errors(with_profiles(found)) == [(code, path)]


@pytest.mark.parametrize(
    ("member", "most"), [("profiles", 20), ("agents", 500)], ids=["profiles", "assignments"]
)
def test_how_many_profiles_and_assignments(member, most):
    def sized(n):
        if member == "profiles":
            return section({f"p{i}": {} for i in range(n)}, {})
        return section(agents={f"ag_{i}": "mine" for i in range(n)})

    assert errors(with_profiles(sized(most))) == []
    assert errors(with_profiles(sized(most + 1))) == [
        (E.AGENT_PROFILES_TOO_MANY, f"$.agent_profiles.{member}")
    ]


def test_a_profiles_run_limit_needs_a_declared_run_store_for_a_new_version_only():
    found = section({"mine": {"run_limits": {"money_calls": {"mode": "log", "block_above": 3}}}})
    document = with_profiles(found)
    undeclared = PlatformSettings(min_floor_version=2)
    assert errors(document, settings=undeclared) == [
        (E.RUN_LIMITS_NO_RUN_STORE, "$.agent_profiles.profiles.mine.run_limits")
    ]
    assert errors(document, settings=undeclared, enforce_tier_requirements=False) == []


def test_a_line_in_a_profile_may_not_be_rounded():
    document = with_profiles(section({"mine": {"run_limits": LINE}}))
    text = json.dumps(document).replace("100}", "999999999999999.99}")
    assert errors(text) == [
        (
            E.RUN_LIMIT_AMOUNT_INVALID,
            "$.agent_profiles.profiles.mine.run_limits.amount_per_call.currencies.EUR.block_above",
        )
    ]


# --------------------------------------------------------------------------- what it compiles to


def test_profiles_change_no_question_threshold_or_fail_mode():
    plain = with_profiles(None)
    del plain["agent_profiles"]
    profiled = with_profiles(
        section({"mine": {"tools": [TOOL], "run_limits": LINE}}, unlisted="block")
    )
    one, two = (compiler().compile(d, TENANT) for d in (plain, profiled))
    assert one.guard_points == two.guard_points
    assert one.bundle_hash != two.bundle_hash
    assert b"agent_profiles" not in one.to_canonical_json()
    assert b"agent_profiles" in two.to_canonical_json()


def test_a_version_3_bundle_without_profiles_compiles_as_version_2_does():
    two, three = ({**copy.deepcopy(valid_bundle()), "schema_version": v} for v in (2, 3))
    first, second = (json.loads(compiler().compile(d, TENANT).to_canonical_json())
                     for d in (two, three))  # fmt: skip
    first.pop("bundle_hash"), second.pop("bundle_hash")
    assert first == second


def test_checks_for_a_profile_at_each_guard_point():
    document = with_profiles(
        section(
            {
                "mine": {
                    "tools": [TOOL],
                    "run_limits": {
                        **LINE,
                        "held_step": {"mode": "enforce", "action": "escalate"},
                        "payee_not_named_by_user": {"mode": "log", "action": "block"},
                    },
                }
            }
        )
    )
    compiled = compiler().compile(document, TENANT)
    for point in GUARD_POINTS:
        tenant, mine = compiled.checks_for(point), compiled.checks_for(point, "mine")
        assert mine.deny_rules == tenant.deny_rules
        assert (mine.tool_allowlist == (TOOL,)) == (point in ("plan", "tool_call"))
        assert (mine.money_limits is not None) == (point == "tool_call")
        assert mine.marks_held_step == (point in ("input", "tool_result"))
        assert mine.names_payees == (point == "input")
    with pytest.raises(KeyError):
        compiled.checks_for("output", "theirs")


def test_a_profile_still_applies_at_a_guard_point_the_tenant_left_with_no_checks():
    added = ProfileAdditions(tools=(TOOL,))
    assert added.added_to(NO_CHECKS, "tool_call").tool_allowlist == (TOOL,)


# --------------------------------------------------------------------------- it only tightens

SEVERITY = {"allow": 0, "log": 0, "escalate": 1, "block": 2}
ACTIONS = (DeterministicAction.ESCALATE, DeterministicAction.BLOCK)
NAMES = ("a.one", "a.two", "a.three")


def maybe(rng, make):
    return make() if rng.random() < 0.5 else None


def lines(rng):
    return {
        currency: rng.choice(
            [
                (None, Decimal(rng.randint(1, 9))),
                (Decimal(2), Decimal(6)),
                (Decimal(rng.randint(1, 9)), None),
            ]
        )
        for currency in rng.sample(["EUR", "USD", "GBP"], rng.randint(1, 3))
    }


def count_line(rng):
    return RunCount(rng.random() < 0.7, *rng.choice([(1, 3), (None, rng.randint(1, 4))]))


def some_limits(rng) -> MoneyLimits:
    def enforce():
        return rng.random() < 0.7

    return MoneyLimits(
        amount_per_call=maybe(
            rng, lambda: AmountPerCall(enforce(), lines(rng), rng.choice(ACTIONS))
        ),
        payee_change=maybe(rng, lambda: PayeeChange(enforce(), rng.choice(ACTIONS))),
        total_per_run=maybe(rng, lambda: RunTotal(enforce(), lines(rng), rng.choice(ACTIONS))),
        money_calls=maybe(rng, lambda: count_line(rng)),
        payees=maybe(rng, lambda: count_line(rng)),
        held_step=maybe(rng, lambda: HeldStep(enforce(), rng.choice(ACTIONS))),
        missing_run=rng.choice(ACTIONS),
        payee_not_named=maybe(rng, lambda: PayeeNotNamed(enforce(), rng.choice(ACTIONS))),
    )


def some_effect(rng) -> MoneyEffect | None:
    if rng.random() < 0.1:
        return None
    kind = rng.choice(["payment", "payment_change"])
    amount = Decimal(rng.randint(1, 10)) if rng.random() < 0.9 else None
    payee = rng.choice([None, "p1", "p2", "p3"])
    return MoneyEffect(kind, rng.choice(["EUR", "USD", "GBP", "CHF"]), amount,
                       payee is not None, payee)  # fmt: skip


def some_state(rng) -> RunState:
    return RunState(
        AGENT,
        1,
        calls=rng.randint(0, 4),
        totals={c: Decimal(rng.randint(0, 9)) for c in rng.sample(["EUR", "USD"], 1)},
        payees=frozenset(rng.sample(["p1", "p2", "p3"], rng.randint(0, 2))),
        held=rng.random() < 0.2,
        named=frozenset(rng.sample(["p1", "p2", "p3"], rng.randint(0, 2))),
    )


def worst(hits) -> int:
    return max((SEVERITY[h.action.value] for h in hits), default=0)


def per_rule(hits) -> dict[str, int]:
    return {h.rule: SEVERITY[h.action.value] for h in hits}


def no_milder(combined, alone) -> bool:
    got = per_rule(combined)
    return all(got.get(rule, -1) >= severity for rule, severity in per_rule(alone).items())


def test_added_money_limits_are_never_milder_than_the_tenants_alone():
    """Random limits, calls and run histories. With the same history, every rule the tenant's
    limits hit is hit at least as hard with a profile's beside them."""
    rng = random.Random(806)
    stricter = 0
    for _ in range(6_000):
        tenant = some_limits(rng)
        both = CombinedLimits((tenant, some_limits(rng)))
        effect, state, held = some_effect(rng), some_state(rng), rng.random() < 0.2
        alone, together = limit_hits(tenant, effect), limit_hits(both, effect)
        assert no_milder(together, alone), (tenant, both, effect)
        if effect is not None:
            known = frozenset(rng.sample(["p1", "p2", "p3"], rng.randint(0, 2)))
            history = judge_history(tenant, effect, effect.payee, state, held=held, known=known)
            joined = judge_history(both, effect, effect.payee, state, held=held, known=known)
            assert no_milder(joined, history), (tenant, both, effect, state)
            stricter += worst(joined + together) > worst(history + alone)
        assert len(together) == len({h.rule for h in together}), "one hit for each rule"
        if tenant.needs_run:
            assert no_milder(_missing_run_hits(both), _missing_run_hits(tenant))
        # what the combined limits are is what either of them is
        for what in (
            "needs_run", "enforcing", "run_enforcing", "marks_held_step", "names_payees"
        ):  # fmt: skip
            assert getattr(both, what) == any(getattr(one, what) for one in both.sets), what
    assert stricter > 500, "the profiles drawn did tighten"


def test_added_tools_and_checks_are_never_milder_than_the_tenants_alone():
    rng = random.Random(8061)

    def some_tools():
        return maybe(rng, lambda: tuple(rng.sample(NAMES, rng.randint(0, 3))))

    for _ in range(2_000):
        tenant = GuardPointChecks(
            tool_allowlist=some_tools(),
            money_limits=maybe(rng, lambda: some_limits(rng)),
            marks_held_step=rng.random() < 0.3,
            names_payees=rng.random() < 0.3,
        )
        added = ProfileAdditions(some_tools(), maybe(rng, lambda: some_limits(rng)))
        point = rng.choice(GUARD_POINTS)
        got = added.added_to(tenant, point)
        for tool in (*NAMES, None):
            if check_tool_allowlist(tenant, tool) is not None:
                assert check_tool_allowlist(got, tool) is not None, (tenant, added, point, tool)
        for plan in ('{"steps": [{"tool": "a.one"}]}', "words", '{"steps": []}'):
            if check_plan_allowlist(tenant, plan) is not None:
                assert check_plan_allowlist(got, plan) is not None, (tenant, added, plan)
        assert got.marks_held_step >= tenant.marks_held_step
        assert got.names_payees >= tenant.names_payees
        assert got.deny_rules == tenant.deny_rules
        effect = some_effect(rng)
        if tenant.money_limits is not None:
            assert got.money_limits is not None
            assert no_milder(
                limit_hits(got.money_limits, effect), limit_hits(tenant.money_limits, effect)
            )
