"""M8-06 step 1 at the Admin API: **the first profiles to enforce need every recent check to
have named an agent**, assigned ids are registered ones, and a draft can be tried as one
profile's agents."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta

import pytest
from admin_fixtures import ALPHA, BETA, Admin, bundle, rule, who

from guardrail_engine.admin import DraftInvalidError, agent_profiles
from guardrail_engine.admin.adapters.fastapi_app import _result_json, _test_json, _validation_json
from guardrail_engine.admin.agent_profiles import AgentProfileChecks
from guardrail_engine.admin.publish import PublishResult
from guardrail_engine.admin.tool_registry import LifecycleToolUsage
from guardrail_engine.authz import Role
from guardrail_engine.guard import Decision, Reason, Verdict
from guardrail_engine.guard.audit import AuditRecord
from guardrail_engine.policy.catalog import PlatformSettings
from guardrail_engine.tenant_scope import issue_scope

BASE = "/v1/tenants/{tid}/guardrails"
ADMIN = who(Role.GUARDRAIL_ADMIN, issuer="https://i/")
REVIEWER = who(Role.GUARDRAIL_REVIEWER, issuer="https://i/")
HOST, MODEL = "ag_hostagent01", "ag_modelagent2"
CALLERS = "agent_profiles.callers_without_agent"
UNKNOWN = "agent_profiles.callers_unknown"


@dataclass
class Listed:
    agent_id: str
    caller: str


class Registry:
    """The registrar's store, as far as a publish reads it."""

    def __init__(self, **tenants) -> None:
        self.tenants = tenants or {
            ALPHA: [Listed(HOST, "host-only"), Listed(MODEL, "model")],
            BETA: [Listed("ag_betasonly1", "host-only")],
        }

    def scoped_for_registrar(self, scope):
        listed = self.tenants.get(scope.tenant_id, [])

        class Scoped:
            async def records(self):
                return listed

        return Scoped()


@pytest.fixture
async def a():
    admin = Admin()
    counting(admin)
    yield admin
    await admin.aclose()


def counting(a, *, records="the fixture's", registry=None) -> None:
    """The publish and validate checks over ``records`` (the engine's store of them)."""
    found = AgentProfileChecks(
        a.lifecycle,
        records=a.decision_records if records == "the fixture's" else records,
        registry=registry,
        clock=lambda: a.now,
    )
    a.publisher._agent_profiles = a.tools._agent_profiles = found


def run_state_kept(a) -> None:
    declared = PlatformSettings(run_state_declared=True)
    a.publisher._settings = a.tools._settings = a.service._settings = declared
    a.calibration._settings = declared


def doc(profiles=None, *, agents=None, unlisted="tenant_policy", run_limits=None) -> dict:
    found = bundle(ALPHA, rules=[rule("r", mode="shadow")])
    if run_limits is not None:
        found.update(schema_version=2, run_limits=run_limits)
    if profiles is not None:
        found["schema_version"] = 3
        found["agent_profiles"] = {
            "unlisted_agents": unlisted,
            "profiles": profiles,
            "agents": {} if agents is None else agents,
        }
    return found


PLAIN = doc()
PROFILED = doc({"narrow": {"tools": ["cms.search"]}})


async def decide(a, method, route, principal=ADMIN):
    return await a.decide(principal, method, BASE + route, ALPHA)


async def save(a, document):
    current = await a.drafts.scoped(issue_scope(ALPHA)).get(ALPHA)
    d = await decide(a, "PUT", "/draft")
    return await a.service.put_draft(
        d, ADMIN, json.dumps(document).encode(), None if current is None else current.etag
    )


async def publish(a, document, mode="enforce", percent=100) -> PublishResult:
    draft = await save(a, document)
    draft = await a.drafts.scoped(issue_scope(ALPHA)).get(ALPHA)
    body = json.dumps({"mode": mode, "rollout_percent": percent}).encode()
    return await a.publisher.publish(
        await decide(a, "POST", "/draft/publish"), ADMIN, body, draft.etag
    )


async def promote(a):
    return await a.publisher.promote(await decide(a, "POST", "/candidate/promote"), ADMIN)


async def refusals(call) -> list[tuple[str, str]]:
    with pytest.raises(DraftInvalidError) as why:
        await call
    return [(e.code, e.path) for e in why.value.errors]


async def checked(a, *, agent=None, ago=timedelta(hours=1), tenant=ALPHA) -> None:
    """A decision record of one check, as the Guard Service writes it."""
    verdict = Verdict(
        request_id="req-1", tenant_id=tenant, agent_id=agent, guard_point="output",
        decision=Decision.ALLOW, reason=Reason.NO_QUESTIONS, checked_at=a.now - ago,
        latency_ms=1.0,
    )  # fmt: skip
    await a.decision_records.append_many([AuditRecord.from_verdict(verdict)])


async def active_version(a):
    return (await a.lifecycle.scoped(issue_scope(ALPHA)).state(ALPHA)).active


# --------------------------------------------------------------------------- the first publish


async def test_where_checks_cannot_be_counted_no_first_profiles_can_enforce():
    a = Admin()  # as built without being told where the records are
    try:
        await publish(a, PLAIN)  # nothing about profiles: nothing asked
        assert await refusals(publish(a, PROFILED)) == [(UNKNOWN, "$.agent_profiles")]
        assert await active_version(a) == 1
    finally:
        await a.aclose()


@pytest.mark.parametrize("records", [None, object()], ids=["none", "a sink that can't count"])
async def test_a_store_that_cannot_count_is_not_a_count_of_none(a, records):
    counting(a, records=records)
    assert await refusals(publish(a, PROFILED)) == [(UNKNOWN, "$.agent_profiles")]


async def test_a_count_that_fails_refuses_and_says_nothing_of_why(a, caplog):
    class Broken:
        async def count_without_agent(self, *args):
            raise ConnectionError("postgresql://u:hunter2@db/x refused")

    counting(a, records=Broken())
    with pytest.raises(DraftInvalidError) as why:
        await publish(a, PROFILED)
    assert [e.code for e in why.value.errors] == [UNKNOWN]
    assert "hunter2" not in str([e.message for e in why.value.errors]) + caplog.text


async def test_with_no_check_that_named_no_agent_the_first_profiles_enforce(a):
    await publish(a, PLAIN)
    await checked(a, agent=HOST)
    await checked(a, tenant=BETA)
    await checked(a, tenant=None)
    await checked(a, ago=timedelta(days=7, seconds=1))
    assert (await publish(a, PROFILED, percent=100)).state == "candidate"


@pytest.mark.parametrize("ago", [timedelta(0), timedelta(days=6), timedelta(days=7)])
async def test_one_recent_check_that_named_no_agent_refuses_it(a, ago):
    await publish(a, PLAIN)
    await checked(a, ago=ago)
    with pytest.raises(DraftInvalidError) as why:
        await publish(a, PROFILED)
    [error] = why.value.errors
    assert (error.code, error.path) == (CALLERS, "$.agent_profiles")
    assert error.message.startswith("1 checks in the last 7 days named no agent")
    a.now += timedelta(days=7, seconds=1)  # the way on: the callers moved, and time passed
    assert (await publish(a, PROFILED)).version == 2


async def test_a_tenants_first_publish_ever_is_held_to_it_too(a):
    await checked(a)
    assert await refusals(publish(a, PROFILED)) == [(CALLERS, "$.agent_profiles")]
    assert await active_version(a) is None


async def test_the_count_stops_at_its_most_and_says_so(a, monkeypatch):
    monkeypatch.setattr(agent_profiles, "MOST_COUNTED", 3)
    for _ in range(5):
        await checked(a)
    with pytest.raises(DraftInvalidError) as why:
        await publish(a, PROFILED)
    assert why.value.errors[0].message.startswith("at least 3 checks")


async def test_a_shadow_publish_is_not_held_and_its_promotion_is(a):
    await publish(a, PLAIN)
    await checked(a)
    assert (await publish(a, PROFILED, "shadow")).state == "candidate"
    assert await refusals(promote(a)) == [(CALLERS, "$.agent_profiles")]
    assert await active_version(a) == 1
    a.now += timedelta(days=8)
    assert (await promote(a)).version == 2


async def test_an_enforce_candidate_at_any_share_is_held_and_so_is_its_promotion(a):
    await publish(a, PLAIN)
    await checked(a)
    assert await refusals(publish(a, PROFILED, "enforce", 1)) == [(CALLERS, "$.agent_profiles")]
    a.now += timedelta(days=8)
    await publish(a, PROFILED, "enforce", 1)
    await checked(a)  # the canary's own blocks of unmoved callers count against its promotion
    assert await refusals(promote(a)) == [(CALLERS, "$.agent_profiles")]


async def share(a, percent):
    body = json.dumps({"rollout_percent": percent}).encode()
    return await a.publisher.set_percent(await decide(a, "PATCH", "/candidate"), ADMIN, body)


async def test_a_larger_share_for_an_enforce_candidate_counts_again(a):
    await publish(a, PLAIN)
    await publish(a, PROFILED, "enforce", 10)
    assert (await share(a, 20)).rollout_percent == 20
    await checked(a)  # a caller that hasn't moved shows up during the canary
    assert await refusals(share(a, 21)) == [(CALLERS, "$.agent_profiles")]
    for percent in (20, 5):  # no larger: backing out is never held
        assert (await share(a, percent)).rollout_percent == percent
    assert await refusals(share(a, 6)) == [(CALLERS, "$.agent_profiles")]
    a.now += timedelta(days=8)
    assert (await share(a, 50)).rollout_percent == 50


async def test_a_larger_share_where_checks_cannot_be_counted_is_refused(a):
    await publish(a, PLAIN)
    await publish(a, PROFILED, "enforce", 10)
    counting(a, records=None)
    assert await refusals(share(a, 11)) == [(UNKNOWN, "$.agent_profiles")]
    assert (await share(a, 1)).rollout_percent == 1


@pytest.mark.parametrize("candidate", ["a shadow one", "one without profiles"])
async def test_a_larger_share_that_blocks_nobody_new_counts_nothing(a, candidate):
    await publish(a, PLAIN)
    await checked(a)
    if candidate == "a shadow one":
        await publish(a, PROFILED, "shadow", 10)
    else:
        await publish(a, PLAIN, "enforce", 10)
    assert (await share(a, 90)).rollout_percent == 90


async def test_a_larger_share_counts_nothing_once_the_active_version_has_profiles(a):
    await publish(a, PROFILED)
    await publish(a, doc({"narrow": {"tools": []}}), "enforce", 10)
    await checked(a)
    assert (await share(a, 90)).rollout_percent == 90


async def test_once_the_active_version_has_profiles_later_ones_are_not_held(a):
    await publish(a, PROFILED)
    await checked(a)  # blocked checks of an unmoved caller are records without an agent too
    await publish(a, doc({"narrow": {"tools": []}}))
    assert (await promote(a)).version == 2


async def test_a_rollback_is_not_held_and_adding_profiles_again_is(a):
    await publish(a, PROFILED)
    await publish(a, PLAIN)
    await promote(a)
    await checked(a)
    assert await refusals(publish(a, PROFILED)) == [(CALLERS, "$.agent_profiles")]
    rolled = await a.publisher.rollback(await decide(a, "POST", "/versions/{v}/rollback"), ADMIN, 1)
    assert rolled.version == 1 and await active_version(a) == 1


# --------------------------------------------------------------------------- registered agents


@pytest.mark.parametrize("mode", ["enforce", "shadow"])
@pytest.mark.parametrize("stranger", ["ag_betasonly1", "ag_nosuchagent"])
async def test_an_assigned_id_that_is_not_the_tenants_is_refused(a, mode, stranger):
    counting(a, registry=Registry())
    await publish(a, PLAIN)
    found = doc({"mine": {}}, agents={HOST: "mine", stranger: "mine"})
    assert await refusals(publish(a, found, mode)) == [
        ("agent_profiles.agent_not_registered", f"$.agent_profiles.agents.{stranger}")
    ]


async def test_with_no_registrar_an_assigned_id_only_has_to_look_like_one(a):
    await publish(a, doc({"mine": {}}, agents={"ag_nosuchagent": "mine"}))
    assert await active_version(a) == 1


# --------------------------------------------------------------------------- warnings

RUN = {"money_calls": {"mode": "enforce", "block_above": 3}}
CALL = {"payee_change": {"mode": "enforce", "action": "escalate"}}


@pytest.mark.parametrize(
    ("document", "warned"),
    [
        (doc({"p": {"run_limits": RUN}}, agents={MODEL: "p"}), True),
        (doc({"p": {"run_limits": RUN}}, agents={HOST: "p"}), False),
        (doc({"p": {"run_limits": CALL}}, agents={MODEL: "p"}), False),
        (doc({"p": {"run_limits": RUN}}, unlisted="p"), True),
        (doc({"p": {}}, run_limits=RUN), True),
        (doc({"p": {}}, unlisted="block", run_limits=RUN), False),
        (doc({"p": {}}, agents={MODEL: "p"}, unlisted="block", run_limits=RUN), True),
        (doc({"p": {"run_limits": {"held_step": {"mode": "log", "action": "block"}}}},
             agents={MODEL: "p"}), True),
    ],
    ids=["its profile", "a host-only agent's", "one call only", "as unlisted",
         "the tenant's own", "blocked anyway", "listed and the tenant's", "a held step"],
)  # fmt: skip
async def test_a_publish_warns_of_a_model_agent_under_a_limit_over_a_run(a, document, warned):
    counting(a, registry=Registry())
    run_state_kept(a)
    result = await publish(a, document)
    assert len(result.warnings) == int(warned)
    if warned:
        assert MODEL in result.warnings[0] and HOST not in result.warnings[0]
    assert ("warnings" in _result_json(result)) == warned


# --------------------------------------------------------------------------- validate and test


async def validate(a):
    return await a.tools.validate(await decide(a, "POST", "/draft/validate"))


async def test_validation_shows_the_count_before_anyone_publishes(a):
    counting(a, registry=Registry())
    run_state_kept(a)
    await publish(a, PLAIN)
    await checked(a)
    await checked(a)
    await save(a, doc({"p": {"run_limits": RUN}}, agents={MODEL: "p"}))
    report = await validate(a)
    assert report.valid
    assert report.agents == {
        "first_profiles": True,
        "checks_without_agent": 2,
        "window_days": 7,
        "counted_up_to": 10_000,
        "warnings": list(report.agents["warnings"]),
        "loosening": [],
    }
    assert len(report.agents["warnings"]) == 1
    assert _validation_json(report)["agents"] == report.agents


async def test_validation_says_nothing_of_agents_for_a_draft_without_profiles(a):
    await publish(a, PLAIN)
    report = await validate(a)
    assert report.agents is None and "agents" not in _validation_json(report)


async def test_validation_counts_nothing_once_the_active_version_has_profiles(a):
    await publish(a, PROFILED)
    await checked(a)
    report = await validate(a)
    assert report.agents["first_profiles"] is False
    assert report.agents["checks_without_agent"] == 0


async def test_validation_refuses_an_unregistered_id_as_a_publish_would(a):
    await save(a, doc({"mine": {}}, agents={"ag_nosuchagent": "mine"}))
    counting(a, registry=Registry())
    report = await validate(a)
    assert not report.valid and [e.code for e in report.errors] == [
        "agent_profiles.agent_not_registered"
    ]


async def run_test(a, **body):
    request = {
        "guard_point": "tool_call",
        "samples": [{"id": "one", "content": '{"tool": "claims.status"}', "tool": "claims.status"}],
        **body,
    }
    decision = await decide(a, "POST", "/draft/test", REVIEWER)
    return await a.tools.test(decision, json.dumps(request).encode())


async def test_a_draft_is_tried_as_a_profiles_agents_would_be_judged(a):
    await save(a, doc({"narrow": {"tools": ["cms.search"]}}, unlisted="block"))
    plain = await run_test(a)
    narrow = await run_test(a, profile="narrow")
    assert (plain.results[0].decision, plain.profile) == ("allow", None)
    assert (narrow.results[0].decision, narrow.results[0].reason) == ("block", "deterministic")
    assert narrow.profile == "narrow" and _test_json(narrow)["profile"] == "narrow"
    assert "profile" not in _test_json(plain)


@pytest.mark.parametrize("value", ["theirs", "block", "tenant_policy", "", 5, None])
async def test_a_test_names_a_profile_of_the_draft_or_none(a, value):
    await save(a, PROFILED)
    assert await refusals(run_test(a, profile=value)) == [("test.profile", "$.profile")]
    assert a.fake.calls == []


async def test_a_draft_without_profiles_has_none_to_try(a):
    await save(a, PLAIN)
    assert await refusals(run_test(a, profile="narrow")) == [("test.profile", "$.profile")]


# --------------------------------------------------------------------------- the tool registry


async def test_a_tool_a_published_profile_names_counts_as_named(a):
    await publish(a, PLAIN)
    usage = LifecycleToolUsage(a.lifecycle)
    assert await usage.versions_naming(issue_scope(ALPHA), "cms.search") == []
    await publish(a, PROFILED, "shadow")
    assert await usage.versions_naming(issue_scope(ALPHA), "cms.search") == [(2, "candidate")]
    assert await usage.versions_naming(issue_scope(ALPHA), "claims.status") == []
    await promote(a)
    assert await usage.versions_naming(issue_scope(ALPHA), "cms.search") == [(2, "active")]
