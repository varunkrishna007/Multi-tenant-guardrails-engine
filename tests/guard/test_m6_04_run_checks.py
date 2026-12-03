"""M6-04 step 2 through the Guard Service, with the fake model: what a signed context's run claims
now do. **This takes the place of the test that held the service to reading nothing of them**
(``test_m8_04_run_claims_unread.py``): they now decide what a limit over a run counts.

The run is the one the **verified** context names. A call is reserved before the model is asked,
and the check's final decision settles it."""

from __future__ import annotations

import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from guard_fixtures import ALPHA, profile
from test_m6_04_run_limits import IBAN, TOOLS, limited, send
from test_signed_context import NOW, Kit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "escalation"))

from esc_fixtures import Rig as QueueWorld
from esc_fixtures import item_of, who

from guardrail_engine.authz import Role
from guardrail_engine.deterministic.run_state import RunState
from guardrail_engine.escalation.model import AlreadyResolvedError, RunReportFailedError
from guardrail_engine.guard import CheckContext, Decision, Reason
from guardrail_engine.guard.run_ledger import InMemoryRunStateStore, RunLedger
from guardrail_engine.guard.signed_context import VersionedContextVerifier
from guardrail_engine.policy import PlatformSettings

AGENT, OTHER_AGENT = "ag_claims0001", "ag_billing002"
RUN = ("run_7f3a", int(NOW) - 60)
OTHER_RUN = ("run_9c1e", int(NOW) - 30)
KEY = b"a test payee key of thirty-two bytes."


def total(block=None, escalate=None, mode="enforce"):
    lines = {k: v for k, v in (("block_above", block), ("escalate_above", escalate)) if v}
    return {"total_per_run": {"mode": mode, "currencies": {"EUR": lines}}}


HELD = {"held_step": {"mode": "enforce", "action": "escalate"}}
TOTAL = total(block=5000)
DENY = {"deny_patterns": [{"id": "nope", "regex": "do-not-send"}]}


def payment(amount=900, recipient=IBAN, **more) -> str:
    arguments = {"amount": amount, "currency": "EUR", "recipient": recipient, **more}
    return json.dumps({"tool": "pay.send", "arguments": arguments})


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Failing(InMemoryRunStateStore):
    failing: frozenset[str] = frozenset()

    def _maybe(self, name):
        if name in self.failing:
            raise ConnectionError("the run store is down")

    async def snapshot(self, *args):
        self._maybe("snapshot")
        return await super().snapshot(*args)

    async def commit(self, *args, **kwargs):
        self._maybe("commit")
        return await super().commit(*args, **kwargs)

    async def run_of_item(self, *args):
        self._maybe("run_of_item")
        return await super().run_of_item(*args)


class Harness:
    """A Guard Service with a run ledger, the escalation queue that reports to it, and v3
    contexts."""

    def __init__(self, limits, *, ledger=True, deterministic=None) -> None:
        self.limits = limits
        self.deterministic = deterministic
        clock = Clock(NOW - 600)  # the store's record began before any of these runs
        self.store = Failing(clock=clock)
        clock.now = NOW
        self.ledger = RunLedger(self.store, payee_key=KEY) if ledger else None
        self.kit = Kit()
        self.queue = QueueWorld(
            env_kwargs={
                "tenants": [profile(ALPHA, tools=TOOLS)],
                "settings": PlatformSettings(min_chunk_tokens=1, run_state_declared=True),
                "run_ledger": self.ledger,
            }
        )
        self.env = self.queue.env
        self.queue.service._run_report = None if self.ledger is None else self.ledger.resolve
        self._requests = 0

    async def __aenter__(self):
        await self.queue.__aenter__()
        self.env.service._verifier = VersionedContextVerifier(self.kit.verifier, self.env.verifier)
        document = limited(self.limits)
        if self.deterministic:
            document["deterministic"] = self.deterministic
        await self.env.publish(document)
        return self

    async def __aexit__(self, *exc):
        await self.queue.__aexit__(*exc)

    def token(self, run=RUN, agent=AGENT):
        return self.kit.signer.issue_for_agent(ALPHA, agent, run=run)

    async def check(
        self, content=None, *, point="tool_call", tool="pay.send", run=RUN, agent=AGENT,
        token=None, request_id=None,
    ):  # fmt: skip
        self._requests += 1
        context = CheckContext(
            signed_context=token or self.token(run, agent),
            tool=tool if point == "tool_call" else None,
            request_id=request_id or f"req-{self._requests}",
        )
        content = send(900) if content is None else content
        return await self.env.service.check(context, point, content)

    async def state(self, run=RUN) -> RunState | None:
        seen = await self.store.snapshot(ALPHA, run[0])
        return None if seen.state is None else RunState.from_json(seen.state)

    async def counted(self, run=RUN) -> tuple[Decimal, int]:
        """``(total in EUR, calls held)``, reserved ones included."""
        state = await self.state(run)
        return (Decimal(0), 0) if state is None else (state.total("EUR"), state.entries)


def hits(verdict) -> dict[str, str]:
    return {h.rule: h.action.value for h in verdict.deterministic if h.rule.startswith("run__")}


# --------------------------------------------------------------------------- what the claims do


async def test_the_runs_total_holds_the_sixth_payment_of_900_and_every_one_after():
    async with Harness(TOTAL) as h:
        verdicts = [await h.check() for _ in range(20)]
        other = await h.check(run=OTHER_RUN)
        counted = await h.counted()
    assert [v.decision for v in verdicts] == [Decision.ALLOW] * 5 + [Decision.BLOCK] * 15
    assert {v.reason for v in verdicts[5:]} == {Reason.DETERMINISTIC}
    assert hits(verdicts[5]) == {"run__total_amount": "block"}
    assert len(h.env.fake.calls) == 6, "a blocked call asks the model nothing"
    assert counted == (Decimal(4500), 5) and other.decision is Decision.ALLOW


async def test_payments_made_at_once_cannot_both_fit_under_the_runs_line():
    async with Harness(TOTAL) as h:
        h.env.fake.latency_s = 0.01
        verdicts = await asyncio.gather(*(h.check() for _ in range(12)))
        assert await h.counted() == (Decimal(4500), 5)
    assert sum(v.decision is Decision.ALLOW for v in verdicts) == 5


@pytest.mark.parametrize("which", ["a v3 context in no run", "a v2 context"])
async def test_a_money_call_with_no_run_is_held_and_other_calls_are_not(which):
    async with Harness(TOTAL) as h:
        token = h.token(run=None) if which.startswith("a v3") else h.env.verifier.issue(ALPHA)
        paid = await h.check(token=token)
        looked = await h.check(
            json.dumps({"tool": "claims.status", "arguments": {}}),
            tool="claims.status",
            token=token,
        )
    assert (paid.decision, hits(paid)) == (Decision.BLOCK, {"run__state": "block"})
    assert (looked.decision, hits(looked)) == (Decision.ALLOW, {})


@pytest.mark.parametrize(
    ("limits", "decision", "calls"),
    [
        ({**TOTAL, "on_missing_run": "escalate"}, Decision.ESCALATE, 1),
        ({**TOTAL, "on_missing_run": "block"}, Decision.BLOCK, 0),
        (total(block=5000, mode="log"), Decision.ALLOW, 1),
    ],
    ids=["the tenant chose escalate", "block", "only logging"],
)
async def test_what_a_missing_run_takes(limits, decision, calls):
    async with Harness(limits) as h:
        verdict = await h.check(run=None)
    assert (verdict.decision, len(h.env.fake.calls)) == (decision, calls)
    assert "run__state" in hits(verdict)


@pytest.mark.parametrize(
    "limits",
    [{**TOTAL, "on_missing_run": "escalate"}, total(block=5000, mode="log")],
    ids=["enforced", "logging"],
)
async def test_with_no_run_store_declared_an_enforced_limit_blocks_whatever_was_chosen(limits):
    """A published version loaded by a deployment that keeps no run state."""
    async with Harness(limits, ledger=False) as h:
        verdict = await h.check()
    if limits["total_per_run"]["mode"] == "enforce":
        assert (verdict.decision, hits(verdict)) == (Decision.BLOCK, {"run__state": "block"})
    else:
        assert (verdict.decision, hits(verdict)) == (Decision.ALLOW, {"run__state": "log"})


async def test_a_run_another_agent_began_is_a_wrong_claim():
    async with Harness(TOTAL) as h:
        assert (await h.check()).decision is Decision.ALLOW
        theirs = await h.check(agent=OTHER_AGENT)
        assert await h.counted() == (Decimal(900), 1)
    assert hits(theirs) == {"run__state": "block"}


async def test_a_context_that_does_not_verify_names_no_run():
    async with Harness(TOTAL) as h:
        stranger = Kit().signer.issue_for_agent(ALPHA, AGENT, run=RUN)
        verdict = await h.check(token=stranger)
        assert await h.state() is None
    assert verdict.decision is Decision.FORBIDDEN


async def test_nothing_a_check_says_can_name_a_run():
    async with Harness(TOTAL) as h:
        forged = json.dumps(
            {
                "tool": "pay.send",
                "run_id": "run_forged",
                "arguments": json.loads(send(900))["arguments"],
            }
        )
        await h.check(forged, run=None)
        assert h.store._runs == {}
    context_fields = set(CheckContext.__dataclass_fields__)
    assert not {name for name in context_fields if "run" in name}


async def test_money_calls_and_payees_are_counted_over_the_run():
    limits = {
        "money_calls": {"mode": "enforce", "block_above": 4},
        "payees": {"mode": "enforce", "escalate_above": 2},
    }
    other = "DE89370400440532013000"
    async with Harness(limits) as h:
        got = []
        for payee in (IBAN, IBAN, other, "A Third Payee"):
            verdict = await h.check(payment(1, payee))
            got.append((verdict.decision, hits(verdict)))
        fifth = await h.check(send(1))
    assert got[:3] == [(Decision.ALLOW, {})] * 3
    assert got[3] == (Decision.ESCALATE, {"run__payees": "escalate"})
    # the held fourth is still reserved, so its payee still counts
    assert hits(fifth) == {"run__money_calls": "block", "run__payees": "escalate"}


# --------------------------------------------------------------------------- settled by the end


@pytest.mark.parametrize("how", ["the model blocks", "the model fails", "another rule blocks"])
async def test_a_call_the_check_does_not_allow_takes_no_room_in_its_run(how):
    async with Harness(total(block=1000), deterministic=DENY) as h:
        if how == "the model blocks":
            h.env.fake.set_noul("t__adv", 0.97)
            first = await h.check()
            h.env.fake.set_noul("t__adv", 0.01)
        elif how == "the model fails":
            h.env.fake.timeout_next(times=5)
            first = await h.check()
            h.env.fake.push()
            h.env.fake._queue.clear()
        else:  # the tenant's own deny pattern
            first = await h.check(payment(subject="do-not-send"))
        assert first.decision is Decision.BLOCK, (how, first)
        assert await h.counted() == (Decimal(0), 0), how
        second = await h.check()
        assert second.decision is Decision.ALLOW, (how, second)
        assert await h.counted() == (Decimal(900), 1)


async def test_another_rules_block_reserves_nothing_at_all():
    async with Harness(total(block=1000), deterministic=DENY) as h:
        refused = await h.check(payment(1, subject="do-not-send"))
        assert refused.decision is Decision.BLOCK and hits(refused) == {}
        assert await h.state() is None  # not reserved and then freed: never written


async def test_a_check_that_is_cancelled_frees_what_it_reserved():
    async with Harness(TOTAL) as h:
        h.env.fake.latency_s = 30
        task = asyncio.ensure_future(h.check())
        while await h.counted() != (Decimal(900), 1):
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(200):
            if await h.counted() == (Decimal(0), 0):
                break
            await asyncio.sleep(0.005)
        assert await h.counted() == (Decimal(0), 0)


async def test_a_settlement_that_fails_leaves_the_allowed_payment_counted():
    async with Harness(TOTAL) as h:
        original = h.env.fake.decide

        async def decide(*args, **kwargs):
            h.store.failing = frozenset({"commit"})
            return await original(*args, **kwargs)

        h.env.fake.decide = decide
        verdict = await h.check()
        h.store.failing = frozenset()
        h.env.fake.decide = original
        assert verdict.decision is Decision.ALLOW
        assert await h.counted() == (Decimal(900), 1)  # still reserved: counted


async def test_a_draft_test_and_a_shadow_candidate_reserve_nothing_and_judge_no_history():
    async with Harness(TOTAL) as h:
        for _ in range(5):
            await h.check()
        verdict = await h.check()
        assert hits(verdict) == {"run__total_amount": "block"}
        scope = h.kit.verifier.verify(h.token()).scope
        lookup = await h.env.service._cache.get(scope, "tool_call")
        before = await h.counted()
        draft = await h.env.service.evaluate_draft(
            scope, lookup.policy, send(900), tool="pay.send", request_id="draft-1"
        )
        assert await h.counted() == before
    assert (draft.decision, hits(draft)) == (Decision.ALLOW, {})


async def test_a_plan_runs_nothing_so_it_counts_nothing():
    async with Harness({**TOTAL, **HELD}) as h:
        await h.check(json.dumps({"steps": [{"tool": "pay.send"}]}), point="plan")
        assert await h.state() is None


# --------------------------------------------------------------------------- the held step


@pytest.mark.parametrize("point", ["input", "tool_result"])
@pytest.mark.parametrize("answer", [0.97, 0.6], ids=["blocked", "escalated"])
async def test_a_step_held_on_its_content_makes_the_runs_later_payments_wait(point, answer):
    async with Harness(HELD) as h:
        assert (await h.check()).decision is Decision.ALLOW
        h.env.fake.default_noul = answer
        held = await h.check("something to judge", point=point)
        assert held.decision is not Decision.ALLOW and not held.retryable
        h.env.fake.default_noul = 0.01
        assert (await h.check("fine now", point=point)).decision is Decision.ALLOW
        later = await h.check()
        elsewhere = await h.check(run=OTHER_RUN)
    assert (later.decision, hits(later)) == (Decision.ESCALATE, {"run__held_step": "escalate"})
    assert elsewhere.decision is Decision.ALLOW


@pytest.mark.parametrize("point", ["input", "tool_result"])
async def test_a_model_failure_marks_no_run(point):
    """The platform's own passing trouble: the caller may try the step again, and one timeout
    must not hold every later payment."""
    async with Harness(HELD) as h:
        h.env.fake.timeout_next(times=5)
        failed = await h.check("something to judge", point=point)
        assert (failed.decision, failed.reason, failed.retryable) == (
            Decision.BLOCK,
            Reason.MODEL_FAILURE,
            True,
        )
        h.env.fake._queue.clear()
        state = await h.state()
        assert state is None or not state.held
        assert (await h.check()).decision is Decision.ALLOW


async def test_a_check_refused_while_the_engine_closes_marks_no_run():
    async with Harness(HELD) as h:
        context = CheckContext(signed_context=h.token(), request_id="late")
        verdict = h.env.service.refuse_closed(context, "input", "hello")
        assert verdict.retryable and await h.state() is None


@pytest.mark.parametrize("point", ["output", "plan"])
async def test_only_an_input_or_a_tool_result_marks_a_run(point):
    async with Harness(HELD) as h:
        h.env.fake.default_noul = 0.97
        assert (await h.check("{}", point=point)).decision is Decision.BLOCK
        h.env.fake.default_noul = 0.01
        assert (await h.check()).decision is Decision.ALLOW


# --------------------------------------------------------------------------- a person decides


def reviewer(subject="rita"):
    return who(Role.GUARDRAIL_REVIEWER, subject=subject)


async def held_payment(h) -> str:
    """A payment of 900 that waits for a person, and its item's id."""
    verdict = await h.check()
    assert (verdict.decision, hits(verdict)) == (
        Decision.ESCALATE,
        {"run__total_amount": "escalate"},
    )
    assert await h.queue.router.drain(2.0)
    return item_of(h.queue).id


@pytest.mark.parametrize(("decision", "counted"), [("allow", 900), ("block", 0)])
async def test_the_queues_decision_settles_the_payment_the_check_reserved(decision, counted):
    """The item the queue lists is the one the run knows the reservation by."""
    async with Harness(total(escalate=500)) as h:
        item = await held_payment(h)
        assert await h.counted() == (Decimal(900), 1)  # undecided: counted
        result = await h.queue.resolve(reviewer(), item, decision=decision)
        assert not result.run_report_failed
        state = await h.state()
    assert state.pending == () and state.total("EUR") == Decimal(counted)


@pytest.mark.parametrize("decision", ["allow", "block"])
async def test_a_report_that_fails_leaves_the_payment_counted_and_a_later_one_settles_it_once(
    decision,
):
    async with Harness(total(escalate=500)) as h:
        item = await held_payment(h)
        h.store.failing = frozenset({"run_of_item"})
        first = await h.queue.resolve(reviewer(), item, decision=decision)
        assert first.run_report_failed and first.item.decision == decision  # decided all the same
        with pytest.raises(RunReportFailedError):  # sent again while still down
            await h.queue.resolve(reviewer(), item, decision=decision)
        h.store.failing = frozenset()
        state = await h.state()
        assert len(state.pending) == 1 and state.total("EUR") == Decimal(900)
        # the same reviewer and the same decision: told now, and answered as decided already
        for _ in range(3):
            with pytest.raises(AlreadyResolvedError):
                await h.queue.resolve(reviewer(), item, decision=decision)
        state = await h.state()
    counted = 900 if decision == "allow" else 0
    assert (state.pending, state.calls) == ((), int(counted > 0))
    assert state.total("EUR") == Decimal(counted)


@pytest.mark.parametrize("who_and_what", ["another reviewer", "another decision"])
async def test_nobody_elses_resolution_and_no_other_decision_reaches_the_run(who_and_what):
    async with Harness(total(escalate=500)) as h:
        item = await held_payment(h)
        h.store.failing = frozenset({"run_of_item"})
        await h.queue.resolve(reviewer(), item, decision="block")
        h.store.failing = frozenset()
        other = reviewer("omar") if who_and_what == "another reviewer" else reviewer()
        wanted = "block" if who_and_what == "another reviewer" else "allow"
        with pytest.raises(AlreadyResolvedError):
            await h.queue.resolve(other, item, decision=wanted)
        state = await h.state()
    assert len(state.pending) == 1 and state.calls == 0


async def test_an_escalation_that_reserved_nothing_resolves_as_before():
    async with Harness(total(block=10**6)) as h:
        h.env.fake.set_noul("t__adv", 0.6)
        await h.check("a plan to look at", point="output")
        assert await h.queue.router.drain(2.0)
        result = await h.queue.resolve(reviewer(), item_of(h.queue).id)
    assert not result.run_report_failed


# --------------------------------------------------------------------------- what is kept


async def test_no_verdict_record_or_model_call_holds_the_run_a_payee_or_an_amount():
    async with Harness({**TOTAL, **HELD, "payees": {"mode": "enforce", "escalate_above": 1}}) as h:
        verdicts = [await h.check(send(1234.56))]
        verdicts.append(await h.check(payment(4000, "Mallory Ltd")))
        records = [json.loads(r.model_dump_json()) for r in h.env.audit.records]
        for v in verdicts:
            shown = json.dumps(v.model_dump(mode="json"))
            for secret in (RUN[0], str(RUN[1])):
                assert secret not in shown
    kept = json.dumps([r["deterministic"] for r in records])
    assert "run__total_amount" in kept and "run__payees" in kept
    for secret in (RUN[0], "4000", "5234.56", "Mallory", IBAN):
        assert secret not in kept, secret


async def test_without_a_limit_that_uses_a_run_the_claims_change_nothing():
    """What the replaced test held, for the bundles it still holds for: with only the limits on
    one call, a context with a run and one without are judged and recorded alike."""
    times = {"ts", "retain_until", "checked_at", "latency_ms", "model_latency_ms",
             "queue_wait_ms", "provider_latency_ms"}  # fmt: skip

    def strip(value):
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items() if k not in times}
        return [strip(v) for v in value] if isinstance(value, list) else value

    one_call = {"amount_per_call": {"mode": "enforce", "currencies": {"EUR": {"block_above": 500}}}}
    seen = []
    for run in (RUN, None):
        async with Harness(one_call) as h:
            for i, content in enumerate((send(100), send(900), "unreadable")):
                await h.check(content, run=run, request_id=f"same-{i}")
            assert h.store._runs == {}
            seen.append(strip([json.loads(r.model_dump_json()) for r in h.env.audit.records]))
    assert seen[0] == seen[1] and len(seen[0]) == 3
