"""M8-04 step 1: the ``v3`` signed context, beside ``v2``, and the agent on verdicts, decision
records, the audit query, escalation items and the webhook. Only a verified context names an
agent. Offline."""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from guard_fixtures import ALPHA, BETA, Env, bundle
from test_signed_context import NOW, Kit, b64, refused

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "escalation"))

from esc_fixtures import Rig, item_of, who

from guardrail_engine.agent_ids import AGENT_ID_PATTERN, new_agent_id
from guardrail_engine.audit.query import BadParameterError, parse_query, present
from guardrail_engine.audit.store import DecisionFilter, InMemoryDecisionRecords
from guardrail_engine.authz import Role
from guardrail_engine.delivery.events import (
    KIND_ESCALATION,
    EscalationNotice,
    decode_escalation,
    encode_escalation,
)
from guardrail_engine.escalation.model import item_id_for
from guardrail_engine.escalation.service import item_view
from guardrail_engine.guard import CheckContext, Decision, Reason
from guardrail_engine.guard.audit import AuditRecord
from guardrail_engine.guard.signed_context import VersionedContextVerifier
from guardrail_engine.service.wire import WireError, request_from_body

AGENT = "ag_claims0001"
OTHER_AGENT = "ag_billing002"
RUN = ("run_7f3a", int(NOW) - 60)


def forged(kit, version, payload):
    """A correctly signed token of ``version`` with an arbitrary payload."""
    body = b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    signed = f"{version}.k1.{body}"
    return f"{signed}.{b64(kit.private.sign(signed.encode()))}"


def payload_of(token):
    part = token.split(".")[2]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


# --------------------------------------------------------------------------- the format


def test_a_v3_context_names_the_tenant_and_the_agent():
    kit = Kit()
    token = kit.signer.issue_for_agent(ALPHA, AGENT, ttl_s=120)
    assert token.startswith("v3.k1.")
    assert set(payload_of(token)) == {"tid", "aid", "iat", "exp", "aud", "iss"}
    verified = kit.verifier.verify(token)
    assert (verified.tenant_id, verified.agent_id, verified.expires_at) == (ALPHA, AGENT, NOW + 120)
    assert (verified.run_id, verified.run_started_at) == (None, None)
    assert verified.scope.tenant_id == ALPHA


def test_a_v3_context_may_carry_a_run():
    kit = Kit()
    token = kit.signer.issue_for_agent(ALPHA, AGENT, run=RUN)
    assert set(payload_of(token)) == {"tid", "aid", "rid", "rst", "iat", "exp", "aud", "iss"}
    verified = kit.verifier.verify(token)
    assert (verified.run_id, verified.run_started_at) == RUN


def test_v2_still_verifies_and_names_no_agent():
    kit = Kit()
    token = kit.signer.issue(ALPHA)
    assert token.startswith("v2.") and "aid" not in payload_of(token)
    verified = kit.verifier.verify(token)
    assert (verified.tenant_id, verified.agent_id, verified.run_id) == (ALPHA, None, None)


@pytest.mark.parametrize(
    "change",
    [
        {"aid": None},
        {"aid": "claims"},
        {"aid": "ag_"},
        {"aid": "ag_Upper"},
        {"aid": "ag_" + "a" * 33},
        {"aid": ["ag_a"]},
        {"extra": 1},
        {"rid": "run_1"},
        {"rst": int(NOW) - 5},
        {"rid": "run 1", "rst": int(NOW) - 5},
        {"rid": "r" * 65, "rst": int(NOW) - 5},
        {"rid": "run_1", "rst": "yesterday"},
        {"rid": "run_1", "rst": int(NOW) + 31},
        {"rid": "run_1", "rst": 0},
        {"rid": "run_1", "rst": True},
        {"rid": "run_1", "rst": NOW - 5},
    ],
)
def test_a_v3_payload_is_exactly_its_fields(change):
    kit = Kit()
    claims = kit.claims(**{"aid": AGENT, **change})
    assert refused(kit, forged(kit, "v3", claims)) == "malformed"


def test_a_v3_payload_without_an_agent_and_a_v2_payload_with_one_are_refused():
    kit = Kit()
    assert refused(kit, forged(kit, "v3", kit.claims())) == "malformed"
    assert refused(kit, forged(kit, "v2", kit.claims(aid=AGENT))) == "malformed"


def test_the_signature_covers_the_version():
    kit = Kit()
    for token, other in (
        (kit.signer.issue_for_agent(ALPHA, AGENT), "v2"),
        (kit.signer.issue(ALPHA), "v3"),
    ):
        relabelled = other + token[2:]
        assert refused(kit, relabelled) == "bad_signature"
    assert refused(kit, "v5" + kit.signer.issue(ALPHA)[2:]) == "malformed"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"agent_id": "claims"}, "agent id"),
        ({"run": ("bad run", int(NOW) - 1)}, "run id"),
        ({"run": ("run_1", int(NOW) + 31)}, "past"),
        ({"run": ("run_1", 1.5)}, "past"),
        ({"ttl_s": 601}, "ttl_s"),
    ],
)
def test_the_signer_refuses_what_a_verifier_would(kwargs, message):
    kit = Kit()
    with pytest.raises(ValueError, match=message):
        kit.signer.issue_for_agent(ALPHA, **{"agent_id": AGENT, **kwargs})


def test_a_new_agent_id_fits_the_rule_and_differs():
    ids = {new_agent_id() for _ in range(50)}
    assert len(ids) == 50 and all(AGENT_ID_PATTERN.fullmatch(i) for i in ids)


def test_the_versioned_verifier_takes_both():
    kit = Kit()
    both = VersionedContextVerifier(kit.verifier)
    assert both.verify(kit.signer.issue_for_agent(ALPHA, AGENT)).agent_id == AGENT
    assert both.verify(kit.signer.issue(ALPHA)).agent_id is None


# --------------------------------------------------------------------------- at the check


def agent_env(kit, **kwargs) -> Env:
    env = Env(**kwargs)
    env.service._verifier = VersionedContextVerifier(kit.verifier, env.verifier)
    return env


async def check(env, token, content="hello", **more):
    return await env.service.check(CheckContext(signed_context=token, **more), "output", content)


async def test_the_verdict_and_the_record_name_the_agent_from_the_context():
    kit = Kit()
    async with agent_env(kit) as env:
        await env.publish(bundle(ALPHA))
        named = await check(env, kit.signer.issue_for_agent(ALPHA, AGENT))
        unnamed = await check(env, kit.signer.issue(ALPHA))
    assert (named.tenant_id, named.agent_id, named.decision) == (ALPHA, AGENT, Decision.ALLOW)
    assert unnamed.agent_id is None and unnamed.decision is Decision.ALLOW
    first, second = env.audit.records[-2:]
    assert (first.agent_id, second.agent_id, first.schema_version) == (AGENT, None, 10)
    assert AuditRecord.model_validate_json(first.model_dump_json()).agent_id == AGENT
    older = {k: v for k, v in json.loads(first.model_dump_json()).items() if k != "agent_id"}
    assert AuditRecord.model_validate(older).agent_id is None


async def test_the_agent_never_reaches_the_model():
    kit = Kit()
    async with agent_env(kit) as env:
        await env.publish(bundle(ALPHA))
        await check(env, kit.signer.issue_for_agent(ALPHA, AGENT))
    [sent] = env.fake.calls
    assert AGENT not in sent.input and AGENT not in repr(sent.questions)


async def test_a_context_that_does_not_verify_records_no_agent():
    kit, stranger = Kit(), Kit()
    async with agent_env(kit) as env:
        await env.publish(bundle(ALPHA))
        verdict = await check(env, stranger.signer.issue_for_agent(ALPHA, AGENT))
    assert (verdict.decision, verdict.reason) == (Decision.FORBIDDEN, Reason.CONTEXT_INVALID)
    assert (verdict.tenant_id, verdict.agent_id) == (None, None)


async def test_a_mismatched_payload_tenant_still_records_whose_agent_asked():
    kit = Kit()
    async with agent_env(kit) as env:
        await env.publish(bundle(ALPHA))
        verdict = await check(env, kit.signer.issue_for_agent(ALPHA, AGENT), payload_tenant_id=BETA)
    assert (verdict.reason, verdict.tenant_id, verdict.agent_id) == (
        Reason.TENANT_MISMATCH,
        ALPHA,
        AGENT,
    )


async def test_a_terminated_tenants_refusal_names_neither_tenant_nor_agent():
    kit = Kit()
    async with agent_env(kit) as env:
        await env.publish(bundle(ALPHA))

        async def ended(tenant_id):
            return True

        env.service._ended = ended
        verdict = await check(env, kit.signer.issue_for_agent(ALPHA, AGENT))
    assert verdict.reason is Reason.TENANT_TERMINATED
    assert (verdict.tenant_id, verdict.agent_id) == (None, None)
    assert env.audit.records[-1].agent_id is None


def test_a_request_body_cannot_name_an_agent():
    for member in ("agent_id", "agent", "aid"):
        with pytest.raises(WireError):
            request_from_body({"guard_point": "input", "content": "x", member: OTHER_AGENT})


# --------------------------------------------------------------------------- the audit query


async def test_the_audit_query_filters_by_agent_and_shows_it():
    kit = Kit()
    async with agent_env(kit) as env:
        await env.publish(bundle(ALPHA))
        for token in (
            kit.signer.issue_for_agent(ALPHA, AGENT),
            kit.signer.issue_for_agent(ALPHA, OTHER_AGENT),
            kit.signer.issue(ALPHA),
        ):
            await check(env, token)
            scope = kit.verifier.verify(token).scope
    records = InMemoryDecisionRecords()
    await records.append_many(env.audit.records)
    now = datetime.now(UTC) + timedelta(minutes=1)
    wanted = parse_query({"agent": AGENT}, now)
    assert wanted.flt.agent == AGENT
    rows = await records.page(scope, wanted.flt, 10, None)
    assert [r.record["agent_id"] for r in rows] == [AGENT]
    assert present(rows[0].record, frozenset())["agent_id"] == AGENT
    everyone = await records.page(scope, DecisionFilter(wanted.flt.start, wanted.flt.end), 10, None)
    assert sorted(str(r.record["agent_id"]) for r in everyone) == sorted(
        [AGENT, OTHER_AGENT, "None"]
    )


@pytest.mark.parametrize("value", ["claims", "ag_X", "", "ag_a' OR 1=1"])
def test_an_agent_filter_that_is_not_an_agent_id_is_refused(value):
    with pytest.raises(BadParameterError) as refusal:
        parse_query({"agent": value}, datetime.now(UTC))
    assert refusal.value.field == "agent"


# --------------------------------------------------------------------------- escalations


def test_without_an_agent_an_items_id_is_what_it_was():
    # The rule from before agents existed: the four parts, and nothing more.
    before = hashlib.sha256(b"t_acme\x00req-1\x00output\x00sha256:ab").hexdigest()[:24]
    assert item_id_for("t_acme", "req-1", "output", "sha256:ab") == "esc_" + before
    ids = {
        item_id_for("t_acme", "req-1", "output", "sha256:ab", agent)
        for agent in (None, AGENT, OTHER_AGENT)
    }
    assert len(ids) == 3


async def test_two_agents_with_the_same_request_get_an_item_each_naming_its_own():
    kit = Kit()
    async with Rig() as rig:
        rig.env.service._verifier = VersionedContextVerifier(kit.verifier, rig.env.verifier)
        await rig.publish()
        for agent in (AGENT, OTHER_AGENT, AGENT):
            verdict = await check(
                rig.env,
                kit.signer.issue_for_agent(ALPHA, agent),
                "hello p=0.6",
                request_id="same",
            )
            assert verdict.decision is Decision.ESCALATE
        assert await rig.router.drain(2.0)
        shown = await rig.list(who(Role.GUARDRAIL_REVIEWER))
    assert sorted(i.agent_id for i in shown.items) == [OTHER_AGENT, AGENT]
    views = [item_view(i, reviewer=True) for i in shown.items]
    assert sorted(v["agent_id"] for v in views) == [OTHER_AGENT, AGENT]


async def test_the_webhooks_notice_names_the_agent():
    kit = Kit()
    async with Rig() as rig:
        rig.env.service._verifier = VersionedContextVerifier(kit.verifier, rig.env.verifier)
        await rig.publish(target="webhook")
        await check(rig.env, kit.signer.issue_for_agent(ALPHA, AGENT), "hello p=0.6")
        assert await rig.router.drain(2.0)
        assert item_of(rig).agent_id == AGENT
        later = datetime.now(UTC).timestamp() + 5
        [entry] = rig.outbox.claim_due(later, 10, 30.0, (KIND_ESCALATION,))
    assert decode_escalation(entry.payload).agent_id == AGENT


def test_a_notice_queued_before_agents_still_decodes():
    notice = EscalationNotice(
        item_id="esc_" + "ab" * 12,
        tenant_id=ALPHA,
        guard_point="output",
        reason="policy",
        created_at=NOW,
        url="https://hooks.example/x",
    )
    old = {k: v for k, v in json.loads(encode_escalation(notice)).items() if k != "agent_id"}
    assert decode_escalation(json.dumps(old)).agent_id is None
