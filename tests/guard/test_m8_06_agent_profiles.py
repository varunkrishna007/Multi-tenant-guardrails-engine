"""M8-06 step 1 through the Guard Service, with the fake model: **the verified context's agent
picks the profile**, and a profile only tightens.

Once the deciding version has profiles, a check whose context names no agent is blocked."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from guard_fixtures import ALPHA, Env, bundle, profile, rule
from test_m6_04_run_limits import IBAN
from test_m6_04_run_limits import TOOLS as MONEY_TOOLS
from test_signed_context import NOW, Kit

from guardrail_engine.deterministic.run_state import RunState
from guardrail_engine.guard import CheckContext, Decision, Reason, ToolInfo
from guardrail_engine.guard.rollout import CandidateRef
from guardrail_engine.guard.run_ledger import InMemoryRunStateStore, RunLedger
from guardrail_engine.guard.shadow import InMemoryShadowStats
from guardrail_engine.guard.signed_context import VersionedContextVerifier
from guardrail_engine.policy import GUARD_POINTS, PlatformSettings, PolicyCompiler, parse_bundle
from guardrail_engine.sdk.result import GuardResult
from guardrail_engine.service.wire import result_to_wire
from guardrail_engine.tenant_scope import issue_scope

AGENT, OTHER_AGENT, NEW_AGENT = "ag_claims0001", "ag_billing002", "ag_brandnew03"
RUN = ("run_7f3a", int(NOW) - 60)
OTHER_RUN = ("run_9c1e", int(NOW) - 30)
TOOLS = [*MONEY_TOOLS, ToolInfo("claims.status", "Looks up a claim.")]
OTHER_TOOL = "claims.status"


def section(profiles, agents=None, unlisted="tenant_policy") -> dict:
    return {
        "unlisted_agents": unlisted,
        "profiles": profiles,
        "agents": {AGENT: next(iter(profiles))} if agents is None else agents,
    }


def document(agent_profiles=None, *, run_limits=None, version=1, **more) -> dict:
    doc = bundle(ALPHA, version=version, rules=[rule("x", gps=["input", "output"])], **more)
    doc["schema_version"] = 3
    if run_limits is not None:
        doc["run_limits"] = run_limits
    if agent_profiles is not None:
        doc["agent_profiles"] = agent_profiles
    return doc


def per_call(block_above, mode="enforce", currency="EUR", **more) -> dict:
    lines = {currency: {"block_above": block_above}}
    return {"amount_per_call": {"mode": mode, "currencies": lines, **more}}


def run_total(block_above, **more) -> dict:
    lines = {"EUR": {"block_above": block_above}}
    return {"total_per_run": {"mode": "enforce", "currencies": lines}, **more}


HELD = {"held_step": {"mode": "enforce", "action": "escalate"}}


def payment(amount=900, currency="EUR") -> str:
    arguments = {"amount": amount, "currency": currency, "recipient": IBAN}
    return json.dumps({"tool": "pay.send", "arguments": arguments})


class Candidate:
    def __init__(self) -> None:
        self.ref: CandidateRef | None = None

    async def candidate(self, scope):
        return self.ref


class World:
    """A Guard Service with a run ledger, a candidate source and signed contexts of every
    version."""

    def __init__(self, *, keeps_runs=True, **ledger) -> None:
        clock = {"now": NOW - 600}
        self.store = InMemoryRunStateStore(clock=lambda: clock["now"])
        clock["now"] = NOW
        self.kit = Kit()
        self.env = Env(
            tenants=[profile(ALPHA, tools=TOOLS)],
            settings=PlatformSettings(min_chunk_tokens=1, run_state_declared=True),
            run_ledger=RunLedger(self.store, payee_key=b"k" * 32, **ledger) if keeps_runs else None,
        )
        self.candidate = Candidate()
        self.env.service.attach_rollout(self.candidate, InMemoryShadowStats())
        self._requests = 0

    async def __aenter__(self):
        await self.env.__aenter__()
        self.env.service._verifier = VersionedContextVerifier(self.kit.verifier, self.env.verifier)
        return self

    async def __aexit__(self, *exc):
        await self.env.__aexit__(*exc)

    async def publish(self, doc, *, activate=True) -> None:
        parsed = parse_bundle(doc)
        tenant = profile(ALPHA, tools=TOOLS)
        compiled = PolicyCompiler(self.env.catalog, tenant, self.env.settings).compile(
            parsed, tenant.attributes
        )
        await self.env.inner_store.put_version(ALPHA, parsed, bundle_hash=compiled.bundle_hash)
        if activate:
            await self.env.inner_store.set_active_version(ALPHA, parsed.bundle.version)

    def token(self, agent=AGENT, run=None) -> str:
        """``agent`` None: a ``v2`` context, which names no agent."""
        if agent is None:
            return self.kit.signer.issue(ALPHA)
        return self.kit.signer.issue_for_agent(ALPHA, agent, run=run)

    async def check(
        self, content="Hello.", point="output", *, agent=AGENT, run=None, token=None, **context
    ):
        self._requests += 1
        context.setdefault("request_id", f"req-{self._requests}")
        ctx = CheckContext(signed_context=token or self.token(agent, run), **context)
        return await self.env.service.check(ctx, point, content)

    async def pay(self, amount=900, *, agent=AGENT, run=None, currency="EUR", tool="pay.send"):
        return await self.check(
            payment(amount, currency), "tool_call", agent=agent, run=run, tool=tool
        )

    async def use(self, tool, point="tool_call", *, agent=AGENT):
        if point == "plan":
            content = json.dumps({"steps": [{"tool": tool}]})
            return await self.check(content, "plan", agent=agent)
        content = json.dumps({"tool": tool, "arguments": {}})
        return await self.check(content, "tool_call", agent=agent, tool=tool)

    async def state(self, run=RUN) -> RunState | None:
        seen = await self.store.snapshot(ALPHA, run[0])
        return None if seen.state is None else RunState.from_json(seen.state)

    @property
    def record(self):
        return self.env.audit.records[-1]


def hit_rules(verdict) -> dict[str, str]:
    return {h.rule: h.action.value for h in verdict.deterministic}


# --------------------------------------------------------------------------- who is judged how


async def test_a_policy_without_profiles_judges_every_context_as_before():
    async with World() as w:
        await w.publish(document())
        for token in (w.env.verifier.issue(ALPHA), w.token(None), w.token(AGENT)):
            verdict = await w.check(token=token)
            assert (verdict.decision, verdict.agent_profile) == (Decision.ALLOW, None)
            assert w.record.agent_profile is None


@pytest.mark.parametrize("point", GUARD_POINTS)
@pytest.mark.parametrize("context", ["v1", "v2"])
async def test_with_profiles_a_context_that_names_no_agent_is_blocked_everywhere(point, context):
    async with World() as w:
        await w.publish(document(section({"open": {}})))
        token = w.env.verifier.issue(ALPHA) if context == "v1" else w.token(None)
        verdict = await w.check("Hello.", point, token=token, tool=None)
        record = w.record
    assert (verdict.decision, verdict.reason) == (Decision.BLOCK, Reason.DETERMINISTIC)
    assert hit_rules(verdict) == {"agent__missing": "block"} and not verdict.retryable
    assert [(h.kind.value, h.layer) for h in verdict.deterministic] == [("agent_profile", "tenant")]
    assert not verdict.model_called and w.env.fake.calls == []
    shown = result_to_wire(GuardResult.from_verdict(verdict))  # what a remote or MCP caller gets
    assert (shown["decision"], shown["reason"], shown["fired"]) == ("block", "deterministic", [])
    assert not shown["retryable"] and "agent" not in json.dumps(shown)
    assert (record.agent_id, record.agent_profile, record.decision) == (None, None, "block")
    assert [h.rule for h in record.deterministic] == ["agent__missing"]
    assert record.bundle_version == 1 and record.content_sha256 is not None


@pytest.mark.parametrize("point", GUARD_POINTS)
async def test_an_unlisted_agent_may_be_blocked_everywhere(point):
    async with World() as w:
        await w.publish(document(section({"open": {}}, unlisted="block")))
        blocked = await w.check("Hello.", point, agent=NEW_AGENT)
        record = w.record
    assert (blocked.decision, hit_rules(blocked)) == (Decision.BLOCK, {"agent__unlisted": "block"})
    assert (record.agent_id, record.agent_profile) == (NEW_AGENT, None)
    assert w.env.fake.calls == []


async def test_a_listed_agent_gets_its_profile_and_an_unlisted_one_what_the_policy_says():
    narrow = {"tools": [OTHER_TOOL]}
    async with World() as w:
        await w.publish(
            document(
                section(
                    {"narrow": narrow, "none": {"tools": []}},
                    {AGENT: "narrow"},
                    unlisted="tenant_policy",
                )
            )
        )
        mine = await w.use("pay.send")
        mine_record = w.record
        unlisted = await w.use("pay.send", agent=NEW_AGENT)
        unlisted_record = w.record
        await w.publish(
            document(
                section(
                    {"narrow": narrow, "none": {"tools": []}}, {AGENT: "narrow"}, unlisted="none"
                ),
                version=2,
            )
        )
        w.env.service.policy_cache.invalidate(ALPHA)
        restricted = await w.use("pay.send", agent=NEW_AGENT)
        restricted_record = w.record
    assert (mine.decision, hit_rules(mine)) == (Decision.BLOCK, {"tool_allowlist": "block"})
    assert (mine_record.agent_profile, mine_record.agent_id) == ("narrow", AGENT)
    assert (unlisted.decision, unlisted_record.agent_profile) == (Decision.ALLOW, None)
    assert (restricted.decision, restricted_record.agent_profile) == (Decision.BLOCK, "none")


async def test_the_caller_is_never_told_the_profile():
    async with World() as w:
        await w.publish(document(section({"secret_name": {"tools": []}})))
        verdict = await w.use("pay.send")
    assert verdict.agent_profile == "secret_name"  # for the record
    assert "secret_name" not in verdict.model_dump_json()
    assert "agent_profile" not in verdict.model_dump(mode="json")


async def test_nothing_in_a_request_names_or_changes_a_profile():
    """Only the signed agent does: the same context gets the same profile whatever else the
    request says, and what it says can't borrow another agent's."""
    profiles = {"narrow": {"tools": [OTHER_TOOL]}, "open": {}}
    async with World() as w:
        await w.publish(document(section(profiles, {AGENT: "narrow", OTHER_AGENT: "open"})))
        said = [
            {},
            {"conversation_id": OTHER_AGENT},
            {"request_id": OTHER_AGENT},
            {"conversation": ()},
            {"payload_tenant_id": ALPHA},
        ]
        content = json.dumps(
            {"tool": "pay.send", "arguments": {"agent": OTHER_AGENT, "profile": "open"}}
        )
        got = []
        for extra in said:
            verdict = await w.check(content, "tool_call", tool="pay.send", **extra)
            got.append((verdict.agent_profile, verdict.decision))
    assert got == [("narrow", Decision.BLOCK)] * len(said)


# --------------------------------------------------------------------------- tool lists


@pytest.mark.parametrize("point", ["tool_call", "plan"])
async def test_a_profiles_tools_and_the_tenants_list_must_both_allow_a_tool(point):
    tenant_list = {point: {"tool_allowlist": [OTHER_TOOL, "pay.send"]}}
    profiles = {"mine": {"tools": ["pay.send", "pay.edit"]}}
    async with World() as w:
        await w.publish(document(section(profiles), guard_points=tenant_list))
        got = {
            (agent, tool): (await w.use(tool, point, agent=agent)).decision
            for agent in (AGENT, OTHER_AGENT)
            for tool in ("pay.send", "pay.edit", OTHER_TOOL)
        }
    assert {k for k, v in got.items() if v is Decision.ALLOW} == {
        (AGENT, "pay.send"),  # on both
        (OTHER_AGENT, "pay.send"),  # the tenant's list alone
        (OTHER_AGENT, OTHER_TOOL),
    }


async def test_with_no_tenant_list_the_profiles_list_is_the_list_and_empty_allows_nothing():
    async with World() as w:
        await w.publish(
            document(
                section(
                    {"mine": {"tools": ["pay.send"]}, "none": {"tools": []}},
                    {AGENT: "mine", OTHER_AGENT: "none"},
                )
            )
        )
        assert (await w.use("pay.send")).decision is Decision.ALLOW
        assert (await w.use(OTHER_TOOL)).decision is Decision.BLOCK
        assert (await w.use("pay.send", agent=OTHER_AGENT)).decision is Decision.BLOCK
        unnamed = await w.check("{}", "tool_call", tool=None)
        unreadable = await w.check("do things", "plan")
        # only plan and tool_call have tools
        for point in ("input", "tool_result", "output"):
            assert (await w.check("Hello.", point, agent=OTHER_AGENT)).decision is Decision.ALLOW
    assert hit_rules(unnamed) == {"tool_allowlist": "block"}
    assert hit_rules(unreadable) == {"tool_allowlist": "block"}


# --------------------------------------------------------------------------- limits on one call


async def test_a_profiles_line_holds_its_agents_and_nobody_else():
    async with World() as w:
        await w.publish(document(section({"small": {"run_limits": per_call(100)}})))
        mine = await w.pay(101)
        at_line = await w.pay(100)
        other = await w.pay(101, agent=OTHER_AGENT)
    assert (mine.decision, hit_rules(mine)) == (Decision.BLOCK, {"run__amount_per_call": "block"})
    assert at_line.decision is Decision.ALLOW and other.decision is Decision.ALLOW


@pytest.mark.parametrize(
    "own",
    [per_call(10_000), per_call(1, mode="log"), per_call(10_000, mode="log")],
    ids=["higher", "lower but log", "higher and log"],
)
async def test_a_profile_never_relaxes_a_tenants_line(own):
    async with World() as w:
        await w.publish(document(section({"mine": {"run_limits": own}}), run_limits=per_call(500)))
        over = await w.pay(501)
        under = await w.pay(400)
    assert (over.decision, hit_rules(over)) == (Decision.BLOCK, {"run__amount_per_call": "block"})
    assert under.decision is Decision.ALLOW


@pytest.mark.parametrize(("says", "got"), [("block", "block"), ("escalate", "escalate")])
async def test_a_profiles_table_has_its_own_unlisted_currency(says, got):
    own = per_call(100, unlisted_currency=says)
    tenant = {
        "amount_per_call": {
            "mode": "enforce",
            "currencies": {"EUR": {"block_above": 5000}, "USD": {"block_above": 5000}},
        }
    }
    async with World() as w:
        await w.publish(document(section({"mine": {"run_limits": own}}), run_limits=tenant))
        mine = await w.pay(50, currency="USD")
        other = await w.pay(50, currency="USD", agent=OTHER_AGENT)
    assert hit_rules(mine) == {"run__currency": got}
    assert other.decision is Decision.ALLOW


async def test_a_call_that_cannot_be_read_is_held_by_either_set_of_limits():
    async with World() as w:
        await w.publish(
            document(
                section({"mine": {"run_limits": per_call(100)}}),
                run_limits=per_call(500, mode="log"),
            )
        )
        broken = json.dumps({"tool": "pay.send", "arguments": {"surprise": 1}})
        mine = await w.check(broken, "tool_call", tool="pay.send")
        other = await w.check(broken, "tool_call", tool="pay.send", agent=OTHER_AGENT)
    assert hit_rules(mine) == {"run__unreadable": "block"}
    assert hit_rules(other) == {"run__unreadable": "log"}


# --------------------------------------------------------------------------- limits over a run


async def test_a_profiles_run_total_bounds_each_of_its_agents_runs():
    async with World() as w:
        await w.publish(document(section({"mine": {"run_limits": run_total(1000)}})))
        first = await w.pay(900, run=RUN)
        second = await w.pay(101, run=RUN)
        elsewhere = await w.pay(900, run=OTHER_RUN)
        state = await w.state(RUN)
    assert (first.decision, elsewhere.decision) == (Decision.ALLOW, Decision.ALLOW)
    assert hit_rules(second) == {"run__total_amount": "block"}
    assert (state.total("EUR"), state.calls) == (Decimal(900), 1)


async def test_one_call_is_judged_by_both_totals_and_counted_once():
    async with World() as w:
        await w.publish(
            document(section({"mine": {"run_limits": run_total(5000)}}), run_limits=run_total(1000))
        )
        first = await w.pay(600, run=RUN)
        second = await w.pay(600, run=RUN)
        state = await w.state(RUN)
    assert first.decision is Decision.ALLOW
    assert hit_rules(second) == {"run__total_amount": "block"}, "the tenant's lower line"
    assert (state.total("EUR"), state.calls, state.pending) == (Decimal(600), 1, ())


async def test_a_profiles_calls_line_applies_beside_the_tenants_total():
    own = {"money_calls": {"mode": "enforce", "escalate_above": 1}}
    async with World() as w:
        await w.publish(
            document(section({"mine": {"run_limits": own}}), run_limits=run_total(1000))
        )
        got = [hit_rules(await w.pay(600, run=RUN)) for _ in range(2)]
    assert got == [{}, {"run__total_amount": "block", "run__money_calls": "escalate"}]


@pytest.mark.parametrize(
    ("tenant", "own", "takes"),
    [("escalate", "block", "block"), ("block", "escalate", "block"),
     ("escalate", "escalate", "escalate")],
)  # fmt: skip
async def test_with_no_run_the_stricter_missing_run_action_wins(tenant, own, takes):
    async with World() as w:
        await w.publish(
            document(
                section({"mine": {"run_limits": run_total(1000, on_missing_run=own)}}),
                run_limits=run_total(1000, on_missing_run=tenant),
            )
        )
        verdict = await w.pay(1, run=None)
    assert hit_rules(verdict) == {"run__state": takes}


async def test_a_profile_with_no_run_limit_has_no_say_about_a_missing_run():
    async with World() as w:
        await w.publish(
            document(
                section({"mine": {"run_limits": per_call(5000)}}),
                run_limits=run_total(1000, on_missing_run="escalate"),
            )
        )
        verdict = await w.pay(1, run=None)
    assert hit_rules(verdict) == {"run__state": "escalate"}


async def test_a_profile_may_judge_a_run_where_the_tenant_limits_only_single_calls():
    async with World() as w:
        await w.publish(
            document(section({"mine": {"run_limits": run_total(1000)}}), run_limits=per_call(5000))
        )
        got = [hit_rules(await w.pay(900, run=RUN)) for _ in range(2)]
        state = await w.state()
    assert got == [{}, {"run__total_amount": "block"}]
    assert (state.total("EUR"), state.calls) == (Decimal(900), 1)


async def test_where_no_runs_are_kept_a_profiles_run_limit_holds_its_agents_payments():
    """The tenant's own limit is on one call, so only the profile's says runs matter."""
    async with World(keeps_runs=False) as w:
        await w.publish(
            document(section({"mine": {"run_limits": run_total(1000)}}), run_limits=per_call(5000))
        )
        mine = await w.pay(1, run=RUN)
        other = await w.pay(1, run=RUN, agent=OTHER_AGENT)
    assert (mine.decision, hit_rules(mine)) == (Decision.BLOCK, {"run__state": "block"})
    assert other.decision is Decision.ALLOW


async def test_a_run_that_holds_all_it_may_blocks_under_a_profiles_limit_alone():
    async with World(max_calls_per_run=1) as w:
        await w.publish(
            document(section({"mine": {"run_limits": run_total(1000)}}), run_limits=per_call(5000))
        )
        got = [await w.pay(1, run=RUN) for _ in range(2)]
    assert [v.decision for v in got] == [Decision.ALLOW, Decision.BLOCK]
    assert hit_rules(got[1]) == {"run__state": "block"}


async def test_a_logged_missing_run_says_what_the_limits_over_a_run_would_do():
    """A profile that limits single calls only has nothing to say about it."""
    logged = {"total_per_run": {"mode": "log", "currencies": {"EUR": {"block_above": 9}}},
              "on_missing_run": "escalate"}  # fmt: skip
    async with World() as w:
        await w.publish(
            document(section({"mine": {"run_limits": per_call(5000)}}), run_limits=logged)
        )
        verdict = await w.pay(1, run=None)
    assert [(h.rule, h.action.value, h.would_be.value) for h in verdict.deterministic] == [
        ("run__state", "log", "escalate")
    ]


@pytest.mark.parametrize("point", ["input", "tool_result"])
async def test_a_profiles_held_step_marks_only_its_agents_runs(point):
    async with World() as w:
        await w.publish(document(section({"mine": {"run_limits": HELD}})))
        w.env.fake.set_noul("p__inj_direct", 0.99)
        held = await w.check("bad", point, run=RUN)
        elsewhere = await w.check("bad", point, agent=OTHER_AGENT, run=OTHER_RUN)
        w.env.fake.set_noul("p__inj_direct", 0.01)
        mine = await w.pay(1, run=RUN)
        other = await w.pay(1, agent=OTHER_AGENT, run=OTHER_RUN)
        states = await w.state(RUN), await w.state(OTHER_RUN)
    assert held.decision is Decision.BLOCK and elsewhere.decision is Decision.BLOCK
    assert hit_rules(mine) == {"run__held_step": "escalate"}
    assert other.decision is Decision.ALLOW
    assert states[0].held and states[1] is None


async def test_an_unlisted_agents_blocked_step_holds_its_run_where_the_tenant_says_so():
    """The run stays the agent's: once listed, its payments in it still wait."""
    blocked = section({"open": {}}, {}, unlisted="block")
    listed = section({"open": {}}, {AGENT: "open"}, unlisted="block")
    async with World() as w:
        await w.publish(document(blocked, run_limits=HELD))
        step = await w.check("anything", "input", run=RUN)
        await w.publish(document(listed, run_limits=HELD, version=2))
        w.env.service.policy_cache.invalidate(ALPHA)
        later = await w.pay(1, run=RUN)
    assert hit_rules(step) == {"agent__unlisted": "block"}
    assert (later.bundle_version, hit_rules(later)) == (2, {"run__held_step": "escalate"})


# --------------------------------------------------------------------------- repeats


async def test_a_block_for_having_no_profile_is_never_counted_as_a_repeat():
    async with World() as w:
        await w.publish(document(section({"open": {}}, unlisted="block")))
        got = [hit_rules(await w.check("the same text", "input", agent=NEW_AGENT))
               for _ in range(5)]  # fmt: skip
        listed = await w.check("the same text", "input")
    assert got == [{"agent__unlisted": "block"}] * 5
    assert listed.decision is Decision.ALLOW


# --------------------------------------------------------------------------- candidates


async def test_a_shadow_candidate_with_profiles_shows_what_it_would_block():
    async with World() as w:
        await w.publish(document())
        await w.publish(document(section({"open": {}}), version=2), activate=False)
        w.candidate.ref = CandidateRef(2, "shadow", 100)
        unnamed = await w.check(agent=None, conversation_id="c-1")
        unnamed_record = w.record
        named = await w.check(conversation_id="c-2")
        named_record = w.record
    assert unnamed.decision is Decision.ALLOW and unnamed_record.agent_profile is None
    assert (unnamed_record.candidate_decision, unnamed_record.candidate_reason) == (
        "block",
        "deterministic",
    )
    assert named_record.candidate_decision == "allow"
    assert named.decision is Decision.ALLOW and named_record.agent_profile is None


async def test_an_enforce_candidate_picks_by_its_own_profiles_and_assignments():
    old = section({"narrow": {"tools": []}}, {AGENT: "narrow"})
    new = section({"open": {}}, {AGENT: "open"})
    async with World() as w:
        await w.publish(document(old))
        await w.publish(document(new, version=2), activate=False)
        w.candidate.ref = CandidateRef(2, "enforce", 100)
        sampled = await w.use("pay.send")
        no_conversation = await w.check(
            json.dumps({"tool": "pay.send", "arguments": {}}), "tool_call", tool="pay.send"
        )
        in_sample = await w.check(
            json.dumps({"tool": "pay.send", "arguments": {}}), "tool_call", tool="pay.send",
            conversation_id="c-9",
        )  # fmt: skip
    assert (sampled.agent_profile, sampled.bundle_version) == ("narrow", 1)
    assert (no_conversation.agent_profile, no_conversation.bundle_version) == ("narrow", 1)
    assert (in_sample.agent_profile, in_sample.bundle_version) == ("open", 2)
    assert in_sample.decision is Decision.ALLOW


# --------------------------------------------------------------------------- draft evaluation


async def test_work_with_no_context_judges_the_tenants_policy_unless_told_a_profile():
    async with World() as w:
        policies = w.env.service.policy_cache.compile_draft(
            ALPHA,
            parse_bundle(document(section({"none": {"tools": []}}, unlisted="block"))),
            profile(ALPHA, tools=TOOLS),
        )
        scope = issue_scope(ALPHA)
        content = json.dumps({"tool": "pay.send", "arguments": {}})
        plain = await w.env.service.evaluate_draft(
            scope, policies["tool_call"], content, tool="pay.send"
        )
        as_profile = await w.env.service.evaluate_draft(
            scope, policies["tool_call"].with_profile("none"), content, tool="pay.send"
        )
    assert (plain.decision, plain.agent_profile) == (Decision.ALLOW, None)
    assert (as_profile.decision, as_profile.agent_profile) == (Decision.BLOCK, "none")
    assert policies["tool_call"].profile_names == ("none",)
