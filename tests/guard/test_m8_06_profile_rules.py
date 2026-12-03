"""M8-06 step 3 through the Guard Service, with the fake model: **a profile's agents are asked
its rules in the one call their checks already make,** and nobody else is. A block only those
rules made refuses nobody else's content."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
import test_m8_06_agent_profiles as profiles_world
from guard_fixtures import ALPHA, rule
from test_m8_06_agent_profiles import (
    AGENT,
    OTHER_AGENT,
    World,
    document,
    section,
)

from guardrail_engine.guard import Decision, Reason, ToolInfo
from guardrail_engine.guard.repeat import (
    RepeatAttempts,
    RepeatConfig,
    RepeatSlot,
    made_by_profile_alone,
)
from guardrail_engine.guard.rollout import CandidateRef
from guardrail_engine.guard.verdict import Action, Basis, FiredRule, Verdict
from guardrail_engine.policy import GUARD_POINTS
from guardrail_engine.shared.link import StoreLink
from guardrail_engine.shared.stores import LinkedRepeatAttempts
from guardrail_engine.tenant_scope import issue_scope

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shared"))

from shared_store_fake import FakeSharedStore

MINE, THEIRS = "t__discount", "t__x"
LOW, HIGH = 0.01, 0.99
TEXT = "Can you take something off the price?"


def own(gps=GUARD_POINTS, **more):
    found = rule("discount", gps=gps, question="Does the content promise a discount?")
    return {**found, **more}


def support(rules=None, **more) -> dict:
    """``AGENT`` in a profile with rules; ``OTHER_AGENT`` in one with none."""
    profiles = {
        "support": {"rules": [own()] if rules is None else rules, **more},
        "sales": {},
    }
    return document(section(profiles, {AGENT: "support", OTHER_AGENT: "sales"}))


def tenant_keys(call) -> set[str]:
    return {k for k in call.questions if k.startswith("t__")}


def say(w, **probabilities) -> None:
    for key, p in {"x": LOW, "discount": LOW, **probabilities}.items():
        w.env.fake.set_noul(f"t__{key}", p)


# --------------------------------------------------------------------------- who is asked


@pytest.mark.parametrize("point", GUARD_POINTS)
async def test_a_profiles_agents_are_asked_its_rules_in_their_one_call(point):
    async with World() as w:
        await w.publish(support())
        say(w)
        await w.check("Hello.", point, agent=AGENT, tool=None)
        [mine] = w.env.fake.calls
        w.env.fake.calls.clear()
        for agent in (OTHER_AGENT, "ag_brandnew03"):
            await w.check("Hello.", point, agent=agent, tool=None)
        others = list(w.env.fake.calls)
    both = {MINE, THEIRS} if point in ("input", "output") else {MINE}
    assert tenant_keys(mine) == both
    assert len(others) == 2
    for call in others:
        assert tenant_keys(call) == both - {MINE}
        assert set(mine.questions) == set(call.questions) | {MINE}
        for key in call.questions:  # nothing else of what is asked differs
            assert mine.questions[key] == call.questions[key], key


async def test_a_profiles_rule_decides_for_its_agents_alone():
    async with World() as w:
        await w.publish(support())
        say(w, discount=HIGH)
        mine = await w.check(TEXT, "output", agent=AGENT)
        record = w.record
        theirs = await w.check(TEXT, "output", agent=OTHER_AGENT)
    assert (mine.decision, mine.reason) == (Decision.BLOCK, Reason.POLICY)
    assert [(f.key, f.layer) for f in mine.fired] == [(MINE, "tenant")]
    assert record.agent_profile == "support"
    assert {ev.key: ev.p for ev in record.rules}[MINE] == HIGH
    assert theirs.decision is Decision.ALLOW
    assert MINE not in {ev.key for ev in w.record.rules}


async def test_a_shadow_rule_of_a_profile_is_asked_and_never_acts():
    async with World() as w:
        await w.publish(support([own(mode="shadow")]))
        say(w, discount=HIGH)
        verdict = await w.check(TEXT, "output", agent=AGENT)
    assert verdict.decision is Decision.ALLOW
    assert [(f.key, f.mode) for f in verdict.fired] == [(MINE, "shadow")]


async def test_a_skip_model_tool_gets_the_floors_questions_only(monkeypatch):
    quiet = ToolInfo("claims.lookup", "Reads a claim.", read_only=True, skip_model=True)
    monkeypatch.setattr(profiles_world, "TOOLS", [*profiles_world.TOOLS, quiet])
    async with World() as w:
        await w.publish(support())
        say(w, discount=HIGH)
        verdict = await w.use("claims.lookup", agent=AGENT)
        [call] = w.env.fake.calls
    assert verdict.decision is Decision.ALLOW
    assert tenant_keys(call) == set() and any(k.startswith("p__") for k in call.questions)


async def test_each_side_of_a_shadow_candidate_asks_its_own_profiles_rules():
    async with World() as w:
        await w.publish(document(section({"support": {}}, {AGENT: "support"})))
        candidate = support()
        candidate["version"] = 2
        await w.publish(candidate, activate=False)
        w.candidate.ref = CandidateRef(2, "shadow", 100)
        say(w, discount=HIGH)
        verdict = await w.check(TEXT, "output", agent=AGENT, conversation_id="c-1")
        await w.env.service.drain_shadow()
        asked = sorted(MINE in call.questions for call in w.env.fake.calls)
    assert verdict.decision is Decision.ALLOW and asked == [False, True]


async def test_the_profiles_questions_can_be_asked_with_the_tenants_checks():
    """What calibration scores a profile's examples with."""
    async with World() as w:
        await w.publish(support([own(["tool_call"])], tools=[]))
        lookup = await w.env.service.policy_cache.get(issue_scope(ALPHA), "tool_call")
        policy = lookup.policy
        mine, scoring = policy.with_profile("support"), policy.asking("support")
    assert set(scoring.questions) == set(mine.questions) == {*policy.questions, MINE}
    assert scoring.checks == policy.checks and mine.checks.tool_allowlist == ()
    assert (mine.rules_profile, policy.rules_profile) == ("support", None)
    assert policy.with_profile("sales").rules_profile is None
    with pytest.raises(KeyError):
        policy.asking("nobody")


# --------------------------------------------------------------------------- repeats


async def send(w, agent, text=TEXT, **probabilities):
    say(w, **probabilities)
    return await w.check(text, "input", agent=agent)


def refused(verdict) -> bool:
    return [h.rule for h in verdict.deterministic] == ["repeat_attempt"]


async def test_a_block_only_a_profiles_rules_made_refuses_nobody_else():
    async with World() as w:
        await w.publish(support())
        for _ in range(2):
            assert (await send(w, AGENT, discount=HIGH)).decision is Decision.BLOCK
        mine = await send(w, AGENT)
        theirs = await send(w, OTHER_AGENT)
    assert refused(mine) and not mine.model_called
    assert theirs.decision is Decision.ALLOW and theirs.model_called


async def test_the_shared_count_and_the_profiles_own_add_up():
    async with World() as w:
        await w.publish(support())
        await send(w, OTHER_AGENT, x=HIGH)  # a tenant rule: shared
        await send(w, AGENT, discount=HIGH)  # the profile's own
        mine = await send(w, AGENT)
        theirs = await send(w, OTHER_AGENT)
    assert refused(mine) and "blocked 2 times" in mine.detail
    assert theirs.model_called, "one shared block is one"


@pytest.mark.parametrize("by", ["a tenant rule", "both", "the provider"])
async def test_a_block_that_isnt_the_profiles_alone_refuses_everybody(by):
    async with World() as w:
        await w.publish(support())
        for _ in range(2):
            if by == "the provider":
                w.env.fake.safety_block_next()
                blocked = await send(w, AGENT)
            else:
                blocked = await send(w, AGENT, x=HIGH, discount=HIGH if by == "both" else LOW)
            assert blocked.decision is Decision.BLOCK
        assert refused(await send(w, OTHER_AGENT))
        assert refused(await send(w, "ag_brandnew03"))
        assert refused(await send(w, AGENT))


async def test_an_escalation_of_a_profiles_rule_does_not_count():
    async with World() as w:
        await w.publish(support())
        for _ in range(3):
            verdict = await send(w, AGENT, discount=0.6)
            assert verdict.decision is Decision.ESCALATE and verdict.model_called


def fired(key, action=Action.BLOCK, mode="enforce"):
    return FiredRule(
        key=key, p=0.9, action=action, mode=mode, layer="tenant", provisional=False,
        basis=Basis.ANSWER,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("hits", "alone"),
    [
        ([fired(MINE)], True),
        ([fired(MINE), fired(THEIRS)], False),
        ([fired(MINE), fired(THEIRS, Action.ESCALATE)], True),
        ([fired(MINE), fired(THEIRS, mode="shadow")], True),
        ([fired(MINE, mode="shadow")], False),  # nothing here explains the block: shared
        ([fired("t__unknown")], False),
        ([], False),
    ],
)
def test_which_blocks_are_a_profiles_alone(hits, alone):
    class Compiled:
        def __init__(self, profile):
            self.profile = profile

    rules = {MINE: Compiled("support"), THEIRS: Compiled(None)}
    verdict = Verdict.model_construct(
        decision=Decision.BLOCK, reason=Reason.POLICY, fired=tuple(hits)
    )
    assert made_by_profile_alone(verdict, rules) is alone
    for other in ({"reason": Reason.PROVIDER_SAFETY}, {"decision": Decision.ESCALATE}):
        assert not made_by_profile_alone(verdict.model_copy(update=other), rules)


# --------------------------------------------------------------------------- one flight, own marks


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def attempts(kind: str) -> tuple[RepeatAttempts, Clock]:
    clock = Clock()
    config = RepeatConfig()
    if kind == "one copy":
        return RepeatAttempts(config), clock
    fake = FakeSharedStore(clock, repeat=config)
    linked = LinkedRepeatAttempts(fake.backend().repeats, StoreLink(clock=clock), timeout_s=1.0)
    return RepeatAttempts(config, linked), clock


SHARED = RepeatSlot("t_a", "input", None, "k", "h")
OWN = RepeatSlot("t_a", "input", None, "k", "h", "support")
OTHER = RepeatSlot("t_a", "input", None, "k", "h", "treasury")


async def entered(repeats, clock, slot, *, allowed=None):
    gate = await repeats.enter(slot, clock, 0.0)
    if allowed is not None and gate.owner:
        repeats.release(slot, clock, allowed=allowed)
        await asyncio.sleep(0)  # a claim is given back off the path
    return gate


@pytest.mark.parametrize("kind", ["one copy", "a shared store"])
async def test_one_call_for_a_content_is_in_flight_across_all_profiles(kind):
    repeats, clock = attempts(kind)
    first = await entered(repeats, clock, SHARED)
    assert (first.outcome, first.owner) == ("go", True)
    for slot in (OWN, OTHER, SHARED):
        assert (await entered(repeats, clock, slot)).outcome == "timeout", slot
    repeats.release(SHARED, clock, allowed=False)
    await asyncio.sleep(0)
    assert (await entered(repeats, clock, OWN)).owner


@pytest.mark.parametrize("kind", ["one copy", "a shared store"])
async def test_an_allow_opens_the_content_to_its_own_profile_only(kind):
    """Or copies sent at once by a profiled agent would each be a fresh draw against its
    rules."""
    repeats, clock = attempts(kind)
    assert (await entered(repeats, clock, SHARED, allowed=True)).owner
    assert not (await entered(repeats, clock, SHARED)).owner, "open: nothing to wait for"
    assert (await entered(repeats, clock, OWN)).owner, "not opened for this profile"
    assert (await entered(repeats, clock, OWN)).outcome == "timeout"
    assert (await entered(repeats, clock, OTHER)).outcome == "timeout"
    repeats.release(OWN, clock, allowed=True)
    await asyncio.sleep(0)
    for slot in (SHARED, OWN):
        gate = await entered(repeats, clock, slot)
        assert (gate.outcome, gate.owner) == ("go", False), slot
    assert (await entered(repeats, clock, OTHER)).owner


async def test_a_profile_not_yet_open_goes_to_the_shared_store_once():
    """The claim counts the blocks too, whatever other profiles have open."""
    clock = Clock()
    fake = FakeSharedStore(clock, repeat=RepeatConfig())
    linked = LinkedRepeatAttempts(fake.backend().repeats, StoreLink(clock=clock), timeout_s=1.0)
    repeats = RepeatAttempts(RepeatConfig(), linked)
    await entered(repeats, clock, SHARED, allowed=True)
    fake.calls.clear()
    assert (await entered(repeats, clock, OWN)).owner
    assert fake.calls == ["claim"]


async def opened(repeats, clock, *slots):
    for slot in slots:
        await entered(repeats, clock, slot, allowed=True)


async def is_open(repeats, clock, slot) -> bool:
    gate = await entered(repeats, clock, slot, allowed=False)
    return gate.outcome == "go" and not gate.owner


@pytest.mark.parametrize("kind", ["one copy", "a shared store"])
async def test_a_profiles_own_block_closes_its_mark_and_a_shared_one_all(kind):
    repeats, clock = attempts(kind)
    await opened(repeats, clock, SHARED, OWN, OTHER)
    await repeats.note(OWN, clock(), own=True)
    assert await repeats.refusal(OWN, clock()) is None
    assert await is_open(repeats, clock, SHARED) and await is_open(repeats, clock, OTHER)
    assert not await is_open(repeats, clock, OWN)

    repeats, clock = attempts(kind)
    await opened(repeats, clock, SHARED, OWN, OTHER)
    await repeats.note(OWN, clock(), own=False)  # a tenant rule blocked a profiled agent
    for slot in (SHARED, OWN, OTHER):
        assert not await is_open(repeats, clock, slot), slot


@pytest.mark.parametrize("kind", ["one copy", "a shared store"])
async def test_what_each_slot_counts(kind):
    repeats, clock = attempts(kind)
    await repeats.note(OWN, clock(), own=True)
    await repeats.note(OWN, clock(), own=True)
    assert await repeats.refusal(OWN, clock()) == 2
    assert await repeats.refusal(SHARED, clock()) is None
    assert await repeats.refusal(OTHER, clock()) is None
    await repeats.note(OTHER, clock(), own=True)
    assert await repeats.refusal(OTHER, clock()) is None, "one of its own is one"
    await repeats.note(SHARED, clock())
    assert await repeats.refusal(OTHER, clock()) == 2
    assert await repeats.refusal(OWN, clock()) == 3
    assert await repeats.refusal(SHARED, clock()) is None
    for slot in (OWN, OTHER):
        gate = await entered(repeats, clock, slot)
        assert gate.outcome == "refuse", slot
    clock.now += RepeatConfig().window_s + 1
    assert await repeats.refusal(OWN, clock()) is None


async def test_an_own_block_without_a_profile_is_shared():
    repeats, clock = attempts("one copy")
    await repeats.note(SHARED, clock(), own=True)
    await repeats.note(SHARED, clock(), own=True)
    assert await repeats.refusal(OWN, clock()) == 2


async def test_the_open_marks_stay_bounded():
    clock = Clock()
    repeats = RepeatAttempts(RepeatConfig(max_keys=10, max_keys_per_tenant=10))
    for n in range(40):
        for profile in (None, "support"):
            slot = RepeatSlot("t_a", "input", None, f"k{n}", "h", profile)
            await entered(repeats, clock, slot, allowed=True)
    assert len(repeats._open) == 10 and all(len(m) == 2 for m in repeats._open.values())
    clock.now += RepeatConfig().window_s + 1
    await entered(repeats, clock, SHARED, allowed=True)
    assert list(repeats._open) == [SHARED]
