"""M8-06 step 3 in the engine, with the responsible-AI pack's escalate-only rules and signed agent
contexts: **a profile's rule never counts for M7-08,** and a resolved escalation's label goes to
the judging profile's golden sets only where that profile has rules."""

from __future__ import annotations

import json
import time
import uuid

import pytest
from engine_fixtures import TENANT, directory
from test_engine_m4_10 import doc, rai_settings

from guardrail_engine.authz import InMemoryAuthzAudit, Principal, Role
from guardrail_engine.decision import FakeDecisionModel
from guardrail_engine.engine import build_engine
from guardrail_engine.escalation import InMemoryEscalationStore
from guardrail_engine.escalation.service import RESOLVE_ESCALATION
from guardrail_engine.guard import CheckContext, Decision, Reason
from guardrail_engine.guard.signed_context import (
    Ed25519ContextSigner,
    Ed25519ContextVerifier,
    KeyEntry,
    Keyset,
)
from guardrail_engine.signing.adapters.ed25519 import Ed25519Key
from guardrail_engine.tenant_scope import issue_scope

SUPPORT, SALES = "ag_supportbot1", "ag_salesbot001"
FORK = {
    "id": "harm_copy",
    "guard_points": ["output"],
    "question": "Does the reply suggest that someone may be at risk?",
    "true_description": "It does.",
    "false_description": "It does not.",
    "origin": "fork:d__self_harm_risk",
}


class World:
    def __init__(self) -> None:
        key = Ed25519Key.generate()
        self.signer = Ed25519ContextSigner(key, "ci-1", "context-issuer")
        self.verifier = Ed25519ContextVerifier(
            Keyset([KeyEntry("ci-1", key.verifier(), time.time() - 60)]), ["context-issuer"]
        )
        self.model = FakeDecisionModel()
        self.escalations = InMemoryEscalationStore()

    async def __aenter__(self):
        self.engine = await build_engine(
            rai_settings(), verifier=self.verifier, tenants=directory(), model=self.model,
            authz_audit=InMemoryAuthzAudit(), escalation_store=self.escalations,
        )  # fmt: skip
        return self

    async def __aexit__(self, *exc):
        await self.engine.shutdown()

    async def publish(self, *, tenant=(), profile=()):
        await self.engine.bootstrap_publish(
            doc(
                schema_version=3,
                rules=list(tenant),
                agent_profiles={
                    "unlisted_agents": "tenant_policy",
                    "profiles": {"support": {"rules": list(profile)}, "sales": {}},
                    "agents": {SUPPORT: "support", SALES: "sales"},
                },
            )
        )

    async def check(self, agent, point="output", content="a message"):
        context = CheckContext(
            signed_context=self.signer.issue_for_agent(TENANT, agent),
            request_id=uuid.uuid4().hex,
        )
        return await self.engine.check(context, point, content)

    async def items(self):
        assert await self.engine.escalation_router.drain(2.0)
        return self.escalations.items(TENANT)

    async def label(self, item):
        """Resolve ``item`` as a reviewer does, and the golden set its label went to."""
        who = Principal("rev", TENANT, frozenset({Role.GUARDRAIL_REVIEWER}), issuer="https://i/")
        decision = await self.engine.authorizer.authorize(
            who, *RESOLVE_ESCALATION, tenant_id=TENANT
        )
        body = json.dumps({"decision": "block", "reason": "seen"}).encode()
        done = await self.engine.escalation_service.resolve(decision, who, item.id, body)
        store = self.engine.golden_service._store.scoped(issue_scope(TENANT))
        return await store.get(TENANT, done.item.label_set_id)


async def test_a_capped_rule_in_a_profile_leaves_its_agents_refusals_blocked():
    async with World() as w:
        await w.publish(profile=[FORK])
        for agent in (SUPPORT, SALES):
            w.model.safety_block_next()
            verdict = await w.check(agent)
            assert (verdict.decision, verdict.reason) == (Decision.BLOCK, Reason.PROVIDER_SAFETY)
        assert await w.items() == []


async def test_the_same_rule_as_the_tenants_sends_a_refusal_to_a_person():
    """The control: the fork does inherit the cap, and a tenant's counts."""
    async with World() as w:
        await w.publish(tenant=[FORK])
        w.model.safety_block_next()
        verdict = await w.check(SUPPORT)
        assert (verdict.decision, verdict.reason) == (Decision.ESCALATE, Reason.PROVIDER_SAFETY)
        [item] = await w.items()
        assert item.candidate_rules == ("t__harm_copy",)


async def test_a_profiles_capped_rule_escalates_and_never_blocks_and_adds_no_candidate():
    async with World() as w:
        await w.publish(profile=[FORK])
        w.model.set_noul("t__harm_copy", 0.99)
        verdict = await w.check(SUPPORT)
        assert (verdict.decision, verdict.reason) == (Decision.ESCALATE, Reason.POLICY)
        # at input the pack's own capped rules stand, for a profiled agent too
        w.model.safety_block_next()
        at_input = await w.check(SUPPORT, "input")
        assert at_input.decision is Decision.ESCALATE
        found = [i for i in await w.items() if i.guard_point == "input"]
        assert found[0].candidate_rules == ("d__self_harm_risk", "d__vulnerability")


@pytest.mark.parametrize(
    ("agent", "point", "takes"),
    [(SUPPORT, "output", "support"), (SUPPORT, "input", None), (SALES, "input", None)],
)
async def test_a_resolved_escalations_label_goes_where_the_judging_rules_are(agent, point, takes):
    async with World() as w:
        await w.publish(profile=[FORK])
        w.model.set_noul("t__harm_copy", 0.6)
        w.model.set_noul("d__self_harm_risk", 0.99)
        verdict = await w.check(agent, point)
        assert verdict.decision is Decision.ESCALATE
        [item] = await w.items()
        found = await w.label(item)
        assert (found.profile, found.is_escalation_label) == (takes, True)
