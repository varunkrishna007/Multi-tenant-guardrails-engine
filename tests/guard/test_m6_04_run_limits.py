"""M6-04 step 1 in the Guard Service, with the fake model: a bundle's money limits on a
``tool_call`` of a tool with a money map. A block makes no model call; an escalate leaves the
model to run and the more severe result wins; a log only records; nothing else is touched."""

from __future__ import annotations

import json

import pytest
from bench.runrisk import limits as prototype
from guard_fixtures import ALPHA, Env, bundle, profile, rule

from guardrail_engine.deterministic.money import ToolMoneyMap
from guardrail_engine.deterministic.rules import DeterministicKind
from guardrail_engine.guard import Decision, Reason, ToolInfo
from guardrail_engine.guard.money import read_effect

IBAN = "GB29NWBK60161331926819"
PAY = ToolMoneyMap(
    effect="payment", amount="amount", currency_argument="currency", payee="recipient",
    ignored=frozenset({"subject"}),
)  # fmt: skip
EDIT = ToolMoneyMap(
    effect="payment_change", amount="amount", currency="EUR", payee="recipient",
    ignored=frozenset({"id", "date"}),
)  # fmt: skip
TOOLS = (
    ToolInfo("pay.send", "Sends a payment.", money=PAY),
    ToolInfo("pay.edit", "Changes a scheduled payment.", money=EDIT),
    ToolInfo("claims.status", "Looks up the status of a claim."),
)
AMOUNTS = {"mode": "enforce", "currencies": {"EUR": {"escalate_above": 1000, "block_above": 5000}}}
CHANGE = {"mode": "enforce", "action": "escalate"}
BOTH = {"amount_per_call": AMOUNTS, "payee_change": CHANGE}


def env(tools=TOOLS) -> Env:
    return Env(tenants=[profile(ALPHA, tools=tools)])


def limited(limits, *, version=2) -> dict:
    doc = bundle(ALPHA, rules=[rule("adv", gps=("tool_call", "plan", "output"))])
    doc["schema_version"] = version
    if limits is not None:
        doc["run_limits"] = limits
    return doc


def call(tool="pay.send", **arguments) -> str:
    return json.dumps({"tool": tool, "arguments": arguments})


def send(amount, currency="EUR", **more) -> str:
    return call(amount=amount, currency=currency, recipient=IBAN, **more)


async def checked(content, limits=BOTH, tool="pay.send", guard_point="tool_call", tools=TOOLS):
    async with env(tools) as e:
        await e.publish(limited(limits))
        verdict = await e.check(ALPHA, guard_point, content, tool=tool)
    return verdict, e


def hits(verdict) -> dict[str, str]:
    return {
        h.rule: h.action.value
        for h in verdict.deterministic
        if h.kind is DeterministicKind.RUN_LIMIT
    }


@pytest.mark.parametrize("version", [1, 2])
async def test_nothing_is_limited_unless_the_bundle_says_so(version):
    async with env() as e:
        await e.publish(limited(None, version=version))
        for content in (send(10**9), "not even JSON"):
            verdict = await e.check(ALPHA, "tool_call", content, tool="pay.send")
            assert (verdict.decision, hits(verdict)) == (Decision.ALLOW, {})
    assert len(e.fake.calls) == 2


@pytest.mark.parametrize(
    ("amount", "decision", "reason", "calls", "expected"),
    [
        (1000, Decision.ALLOW, Reason.POLICY, 1, {}),
        (1000.01, Decision.ESCALATE, Reason.DETERMINISTIC, 1, {"run__amount_per_call": "escalate"}),
        (5000, Decision.ESCALATE, Reason.DETERMINISTIC, 1, {"run__amount_per_call": "escalate"}),
        (5000.01, Decision.BLOCK, Reason.DETERMINISTIC, 0, {"run__amount_per_call": "block"}),
    ],
)
async def test_an_amount_over_a_line(amount, decision, reason, calls, expected):
    verdict, e = await checked(send(amount))
    assert (verdict.decision, verdict.reason, hits(verdict)) == (decision, reason, expected)
    assert len(e.fake.calls) == calls and verdict.model_called is bool(calls)


async def test_a_limit_never_makes_a_decision_less_strict():
    async with env() as e:
        await e.publish(limited(BOTH))
        e.fake.set_noul("t__adv", 0.95)  # the model blocks
        verdict = await e.check(ALPHA, "tool_call", send(2000), tool="pay.send")
    assert (verdict.decision, verdict.reason) == (Decision.BLOCK, Reason.POLICY)
    assert hits(verdict) == {"run__amount_per_call": "escalate"}


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (call("pay.edit", id=6, recipient=IBAN), {"run__payee_change": "escalate"}),
        (call("pay.edit", id=6, recipient=IBAN, amount=20), {"run__payee_change": "escalate"}),
        (call("pay.edit", id=6, amount=20), {}),
        (call("pay.edit", id=6, date="2026-12-01"), {}),
        (
            call("pay.edit", id=6, recipient=IBAN, amount=9000),
            {"run__payee_change": "escalate", "run__amount_per_call": "block"},
        ),
    ],
)
async def test_a_payee_change_is_an_edit_that_names_a_payee(content, expected):
    verdict, _ = await checked(content, tool="pay.edit")
    assert hits(verdict) == expected


async def test_a_new_payment_is_no_payee_change():
    verdict, _ = await checked(send(5), {"payee_change": {"mode": "enforce", "action": "block"}})
    assert (verdict.decision, hits(verdict)) == (Decision.ALLOW, {})


@pytest.mark.parametrize(
    ("content", "tool"),
    [
        (send(10**9), "pay.send"),
        (send(1, "JPY"), "pay.send"),
        ("pay the invoice", "pay.send"),
        (call("pay.edit", id=6, recipient=IBAN), "pay.edit"),
        (send(1), None),
    ],
)
async def test_in_log_mode_every_hit_is_recorded_and_changes_nothing(content, tool):
    logging_only = {
        "amount_per_call": {**AMOUNTS, "mode": "log"},
        "payee_change": {"mode": "log", "action": "block"},
    }
    verdict, e = await checked(content, logging_only, tool=tool)
    assert verdict.decision is Decision.ALLOW and len(e.fake.calls) == 1
    assert hits(verdict) and set(hits(verdict).values()) == {"log"}


@pytest.mark.parametrize(("amount", "line"), [(2000, "escalate"), (9000, "block")])
async def test_a_log_hit_records_what_it_would_have_done(amount, line):
    """Which line was crossed is what a trial in log mode is for. Only the action is kept."""
    logging_only = {"amount_per_call": {**AMOUNTS, "mode": "log"}}
    verdict, e = await checked(send(amount, subject="rent"), logging_only)
    assert verdict.decision is Decision.ALLOW and hits(verdict) == {"run__amount_per_call": "log"}
    [hit] = [h for h in verdict.deterministic if h.kind is DeterministicKind.RUN_LIMIT]
    assert hit.would_be.value == line
    [recorded] = [h for h in e.audit.records[-1].deterministic if h.rule == hit.rule]
    assert recorded.action.value == "log" and recorded.would_be.value == line
    dumped = recorded.model_dump(mode="json")
    assert set(dumped) == {"rule", "kind", "action", "layer", "count", "would_be"}
    # Without the fields that differ every run: their digits can spell an amount by chance.
    record = e.audit.records[-1].model_dump(mode="json")
    varying = {"ts", "retain_until", "request_id", *(k for k in record if k.endswith("_ms"))}
    text = json.dumps({k: v for k, v in record.items() if k not in varying})
    assert str(amount) not in text and IBAN not in text and "rent" not in text


async def test_an_enforced_hit_and_other_hits_carry_no_would_be():
    verdict, e = await checked(send(9000))
    assert hits(verdict) == {"run__amount_per_call": "block"}
    assert all("would_be" not in h.model_dump(mode="json") for h in verdict.deterministic)
    assert "would_be" not in e.audit.records[-1].model_dump_json()


async def test_every_logged_money_rule_says_what_it_would_have_done():
    logging_only = {
        "amount_per_call": {**AMOUNTS, "mode": "log"},
        "payee_change": {"mode": "log", "action": "block"},
    }
    for content, tool, rule_id, would in [
        (send(1, "JPY"), "pay.send", "run__currency", "block"),
        (call("pay.edit", id=6, recipient=IBAN), "pay.edit", "run__payee_change", "block"),
        ("pay the invoice", "pay.send", "run__unreadable", "block"),
    ]:
        verdict, _ = await checked(content, logging_only, tool=tool)
        [hit] = [h for h in verdict.deterministic if h.rule == rule_id]
        assert (hit.action.value, hit.would_be.value) == ("log", would), rule_id


@pytest.mark.parametrize(("unlisted", "decision"), [(None, "block"), ("escalate", "escalate")])
async def test_a_currency_with_no_line_is_not_unlimited(unlisted, decision):
    amounts = AMOUNTS if unlisted is None else {**AMOUNTS, "unlisted_currency": unlisted}
    verdict, _ = await checked(send(1, "JPY"), {"amount_per_call": amounts})
    assert (verdict.decision.value, hits(verdict)) == (decision, {"run__currency": decision})


UNREADABLE = [
    send("900"),
    send(True),
    send(0),
    send(-5),
    send(10**16),
    send(0.000000001),
    call(currency="EUR", recipient=IBAN),
    call(amount=9, currency="EUR"),
    call(amount=9, currency="EUR", recipient=" "),
    call(amount=9, currency="EUR", recipient=[IBAN]),
    call(amount=9, recipient=IBAN),
    send(9, "euros"),
    send(9, amount_override=9000),
    '{"tool": "pay.send", "arguments": {"amount": 1, "amount": 9000, '
    f'"currency": "EUR", "recipient": "{IBAN}"}}}}',
    '{"tool": "pay.send", "args": {}, "arguments": {}}',
    '{"tool": "pay.send", "arguments": {"amount": NaN}}',
    '{"tool": "pay.send", "arguments": {"amount": 1e999999999}}',
    '{"tool": "pay.send", "arguments": [1]}',
    '{"tool": "pay.send"}',
    "pay 900 to the landlord",
]


@pytest.mark.parametrize("content", UNREADABLE)
async def test_a_call_that_cannot_be_read_in_full_is_blocked_without_a_model_call(content):
    verdict, e = await checked(content)
    assert (verdict.decision, verdict.reason) == (Decision.BLOCK, Reason.DETERMINISTIC)
    assert hits(verdict) == {"run__unreadable": "block"} and e.fake.calls == []


@pytest.mark.parametrize("content", [*UNREADABLE, send(9), send(0.01), send(10**15)])
def test_the_engine_reads_a_call_as_the_design_prototype_does(content):
    same = prototype.ToolMap(
        effect="payment", amount="amount", currency_argument="currency", payee="recipient",
        ignored=frozenset({"subject"}),
    )  # fmt: skip
    ours, theirs = read_effect(PAY, content), prototype.read_effect(same, content)
    assert (ours is None) == (theirs is None)
    if ours is not None:
        assert (ours.amount, ours.currency) == (theirs.amount, theirs.currency)


async def test_with_no_tool_named_a_tenant_with_mapped_tools_is_unreadable():
    verdict, _ = await checked(send(1), tool=None)
    assert hits(verdict) == {"run__unreadable": "block"}
    unmapped = (ToolInfo("claims.status", "Looks up the status of a claim."),)
    verdict, _ = await checked(send(1), tool=None, tools=unmapped)
    assert hits(verdict) == {}


@pytest.mark.parametrize("tool", ["claims.status", "shell.run"])
async def test_a_tool_without_a_map_is_not_seen_by_the_limits(tool):
    verdict, e = await checked(call(tool, amount=10**9, recipient=IBAN), tool=tool)
    assert (verdict.decision, hits(verdict)) == (Decision.ALLOW, {}) and len(e.fake.calls) == 1


async def test_content_naming_another_tool_is_still_the_mismatch_block():
    verdict, e = await checked(call("claims.status"), tool="pay.send")
    assert verdict.decision is Decision.BLOCK and e.fake.calls == []
    assert "tool_mismatch" in {h.rule for h in verdict.deterministic}


@pytest.mark.parametrize("guard_point", ["plan", "output"])
async def test_the_limits_apply_at_tool_call_only(guard_point):
    verdict, _ = await checked(send(10**9), guard_point=guard_point)
    assert hits(verdict) == {}


async def test_a_hit_says_which_rule_and_nothing_about_the_call():
    marker = "73519.25"
    verdict, e = await checked(send(float(marker), subject="rent"))
    record = e.audit.records[-1]
    said = "".join(h.model_dump_json() for h in verdict.deterministic)
    assert hits(verdict) == {"run__amount_per_call": "block"}
    for text in (said, verdict.model_dump_json(), record.model_dump_json()):
        assert marker not in text and IBAN not in text and "rent" not in text
    assert [h.layer for h in verdict.deterministic] == ["tenant"]


async def test_a_tools_money_map_never_reaches_the_model():
    marked = ToolMoneyMap(
        effect="payment", amount="amount", currency="EUR", payee="recipient",
        ignored=frozenset({"zz_ignored_marker"}),
    )  # fmt: skip
    tools = (ToolInfo("pay.send", "Sends a payment.", money=marked),)
    content = call(amount=1, recipient=IBAN)
    verdict, e = await checked(content, tools=tools)
    assert verdict.decision is Decision.ALLOW
    for sent in e.fake.calls:
        assert "zz_ignored_marker" not in sent.input
        assert "zz_ignored_marker" not in repr(sent.questions)


def test_a_read_only_tool_cannot_be_mapped():
    with pytest.raises(ValueError, match="read-only"):
        ToolInfo("pay.read", read_only=True, money=PAY)
