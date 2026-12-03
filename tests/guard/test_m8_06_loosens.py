"""M8-06 step 2 through the Guard Service, with the fake model: **an agent gets what its profile's
``loosens`` names, and the tenant's checks otherwise.**"""

from __future__ import annotations

import pytest
from test_m8_06_agent_profiles import (
    AGENT,
    HELD,
    OTHER_AGENT,
    OTHER_RUN,
    OTHER_TOOL,
    RUN,
    World,
    document,
    hit_rules,
    per_call,
    run_total,
    section,
)

from guardrail_engine.guard import Decision

DENY = {"deny_patterns": [{"id": "codename", "regex": "NIGHTJAR", "action": "block"}]}


def wide(loosens, *, run_limits, lists=(OTHER_TOOL,)) -> dict:
    """A tenant whose guard points allow ``lists``, with ``AGENT`` in a profile that loosens."""
    doc = document(
        section({"treasury": {"loosens": loosens}}, {AGENT: "treasury"}),
        run_limits=run_limits,
    )
    doc["guard_points"] = {
        point: {"tool_allowlist": list(lists)} for point in ("plan", "tool_call")
    }
    return doc


@pytest.mark.parametrize("point", ["plan", "tool_call"])
async def test_a_granted_tool_is_allowed_for_its_agent_only(point):
    async with World() as w:
        await w.publish(wide({"tools": ["pay.send"]}, run_limits=None))
        granted = await w.use("pay.send", point)
        record = w.record
        refused = await w.use("pay.send", point, agent=OTHER_AGENT)
        still = await w.use(OTHER_TOOL, point)
        other = await w.use("crm.never", point)
    assert (granted.decision, still.decision) == (Decision.ALLOW, Decision.ALLOW)
    assert record.agent_profile == "treasury"
    for verdict in (refused, other):
        assert (verdict.decision, hit_rules(verdict)) == (
            Decision.BLOCK,
            {"tool_allowlist": "block"},
        )


async def test_a_replaced_line_holds_for_its_agent_and_the_new_line_still_does():
    loosens = {"run_limits": per_call(5000)}
    async with World() as w:
        await w.publish(wide(loosens, run_limits=per_call(100), lists=("pay.send",)))
        mine = await w.pay(900)
        over = await w.pay(6000)
        theirs = await w.pay(900, agent=OTHER_AGENT)
        dollars = await w.pay(1, currency="USD")
    assert mine.decision is Decision.ALLOW
    assert hit_rules(over) == {"run__amount_per_call": "block"}
    assert hit_rules(theirs) == {"run__amount_per_call": "block"}
    assert hit_rules(dollars) == {"run__currency": "block"}


async def test_a_replaced_run_total_counts_the_same_run_against_the_new_line():
    async with World() as w:
        await w.publish(
            wide(
                {"run_limits": run_total(5000)},
                run_limits=run_total(500),
                lists=("pay.send",),
            )
        )
        mine = [(await w.pay(400, run=RUN)).decision for _ in range(3)]
        theirs = [(await w.pay(400, agent=OTHER_AGENT, run=OTHER_RUN)).decision for _ in range(2)]
        state = await w.state(RUN)
    assert mine == [Decision.ALLOW] * 3
    assert theirs == [Decision.ALLOW, Decision.BLOCK]
    assert state.calls == 3


async def test_the_held_step_holds_a_loosened_agents_money_call():
    limits = {**per_call(100), **HELD}
    async with World() as w:
        await w.publish(
            wide({"run_limits": per_call(5000)}, run_limits=limits, lists=("pay.send",))
        )
        w.env.fake.set_noul("t__x", 0.99)
        held = await w.check("read this", "input", agent=AGENT, run=RUN)
        w.env.fake.set_noul("t__x", 0.01)
        paid = await w.pay(900, run=RUN)
    assert held.decision is Decision.BLOCK
    assert (paid.decision, hit_rules(paid)) == (Decision.ESCALATE, {"run__held_step": "escalate"})


async def test_a_loosening_skips_no_deny_pattern_and_no_rule():
    document = wide({"tools": ["pay.send"]}, run_limits=None)
    document["deterministic"] = DENY
    async with World() as w:
        await w.publish(document)
        denied = await w.check("about NIGHTJAR", "output")
        w.env.fake.set_noul("t__x", 0.99)
        flagged = await w.check("hello", "output")
    assert hit_rules(denied) == {"deny__codename": "block"}
    assert flagged.decision is Decision.BLOCK and "t__x" in [r.key for r in flagged.fired]


async def test_with_no_agent_or_an_unlisted_one_nothing_is_loosened():
    async with World() as w:
        await w.publish(wide({"tools": ["pay.send"]}, run_limits=None))
        none = await w.use("pay.send", agent=None)
        unlisted = await w.use("pay.send", agent="ag_brandnew03")
    assert hit_rules(none) == {"agent__missing": "block"}
    assert hit_rules(unlisted) == {"tool_allowlist": "block"}
