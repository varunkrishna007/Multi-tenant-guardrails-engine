"""M8-06 step 2 at the Admin API: **a publish approval names every agent the version gives a
loosening, with its caller setting and keys, and goes stale when either changes;** the publish
audit flags the agents whose loosening a change touches; and the keys of such an agent take a
second person for as long as a version that loosened it is stored."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from admin_fixtures import ALPHA, Admin
from test_m5_02_approvals import (
    ALICE,
    BOB,
    approve,
    decide,
    etag,
    promote,
    publish,
    request,
    rollback,
    set_percent,
)
from test_m8_06_publish import counting, doc

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "store"))

from registrar_env import FakeAuthority, public_jwk, thumbprint

from guardrail_engine.admin import agents as routes
from guardrail_engine.admin.adapters.fastapi_app import (
    _approval_json,
    _validation_json,
    _version_json,
)
from guardrail_engine.admin.agent_profiles import AgentProfileChecks
from guardrail_engine.admin.agents import AgentService
from guardrail_engine.admin.approvals import (
    ApprovalCancelledError,
    ApprovalNotRequiredError,
    ApprovalPendingError,
    ApprovalStaleError,
    ApproverPublishError,
)
from guardrail_engine.admin.lifecycle import (
    AlreadyActiveError,
    ApprovalRequiredError,
    NotPreviouslyActiveError,
    RollbackNeedsApprovalError,
    ShareNeedsApprovalError,
    StateConflictError,
)
from guardrail_engine.admin.service import DraftInvalidError
from guardrail_engine.admin.tool_registry import LifecycleToolUsage
from guardrail_engine.guard.tenants import TenantProfile
from guardrail_engine.policy import parse_bundle
from guardrail_engine.policy.loosening import LooseningChange
from guardrail_engine.registrar.memory import InMemoryRegistrarStore
from guardrail_engine.store.port import VersionNotFoundError
from guardrail_engine.tenant_scope import issue_scope

WIDE, MODEL, HOST = "ag_wideagent001", "ag_modelagent02", "ag_hostagent003"
LOOSENING = {"wide": {"loosens": {"tools": ["cms.search"]}}, "plain": {}}
LOOSE = doc(LOOSENING, agents={WIDE: "wide", MODEL: "plain"})
TIGHT = doc({"wide": {}, "plain": {}}, agents={WIDE: "wide", MODEL: "plain"})
PLAIN = doc()


class Registrar:
    """The real service over the real in-memory registry, wired as the engine wires it."""

    def __init__(self, a: Admin) -> None:
        self.a = a
        self.store = InMemoryRegistrarStore()
        self.store.versions = a.lifecycle
        a.lifecycle.agents = self.store
        counting(a, registry=self.store)
        self.checks: AgentProfileChecks = a.publisher._agent_profiles
        a.approvals._agent_profiles = self.checks
        self.ids = [HOST, MODEL, WIDE]
        self.authority = FakeAuthority()
        self.service = AgentService(
            self.store, self.authority, a.tenants, clock=lambda: a.now,
            new_id=lambda: self.ids.pop(), lifecycle=a.lifecycle,
        )  # fmt: skip

    async def decision(self, route, who=ALICE):
        return await self.a.decide(who, *route, ALPHA)

    async def register(self, caller="model"):
        body = {"name": "claims", "caller": caller, "key": public_jwk()}
        out = await self.service.register(
            await self.decision(routes.REGISTER), ALICE, json.dumps(body).encode()
        )
        return out.agent

    async def add_key(self, agent=WIDE, key=None, who=ALICE):
        body = json.dumps({"key": key or public_jwk()}).encode()
        return await self.service.add_key(
            await self.decision(routes.ADD_KEY, who), who, agent, body
        )

    async def call(self, name, *args, who=ALICE):
        route = getattr(routes, name.upper())
        return await getattr(self.service, name)(await self.decision(route, who), who, *args)

    async def set_caller(self, caller, agent=WIDE):
        body = json.dumps({"caller": caller}).encode()
        return await self.service.set_caller(
            await self.decision(routes.SET_CALLER), ALICE, agent, body
        )

    async def approve_change(self, change, who=BOB):
        body = {
            "agent_id": change.agent_id,
            "caller": change.caller,
            "keys": list(change.thumbprints),
        }
        return await self.service.approve(
            await self.decision(routes.APPROVE, who), who, change.id, json.dumps(body).encode()
        )

    async def record(self, agent=WIDE):
        return await self.store.scoped_for_registrar(issue_scope(ALPHA)).record(agent)


def takes(a, people: int) -> None:
    """The tenant as it was, with its publishes needing one person or two."""
    found = a.tenants._profiles[ALPHA]
    a.tenants._profiles[ALPHA] = TenantProfile.build(
        found.attributes, found.domain, found.tools.values(), slug=found.slug,
        require_two_person=people == 2,
    )  # fmt: skip


@pytest.fixture
async def a():
    admin = Admin()
    yield admin
    await admin.aclose()


@pytest.fixture
async def r(a):
    """The three agents, registered while the tenant needs one person."""
    made = Registrar(a)
    assert (await made.register()).agent_id == WIDE
    assert (await made.register()).agent_id == MODEL
    assert (await made.register("host-only")).agent_id == HOST
    return made


async def save(a, document):
    current = await a.drafts.scoped(issue_scope(ALPHA)).get(ALPHA)
    d = await decide(a, "PUT", "/draft")
    return await a.service.put_draft(
        d, ALICE, json.dumps(document).encode(), None if current is None else current.etag
    )


async def baseline(a, r, *, two_people=True):
    """An active version without profiles, then the tenant takes two people."""
    await save(a, PLAIN)
    await publish(a)
    if two_people:
        takes(a, 2)


async def approved(a, document=LOOSE):
    await save(a, document)
    approval = await request(a)
    return await approve(a, approval)


async def stored(a, approval):
    return await a.approval_store.scoped(issue_scope(ALPHA)).get(ALPHA, approval.id)


async def versions(a):
    return await a.lifecycle.scoped(issue_scope(ALPHA)).versions(ALPHA)


async def last_event(a):
    return (await a.lifecycle.scoped(issue_scope(ALPHA)).events(ALPHA))[-1]


# --------------------------------------------------------------------------- what is approved


async def test_a_request_names_each_loosened_agent_with_its_caller_and_keys(a, r):
    await baseline(a, r)
    await save(a, LOOSE)
    approval = await request(a)
    [named] = approval.loosened  # not the agent with the plain profile
    agent = await r.record()
    assert (named.agent_id, named.caller) == (WIDE, "model")
    assert named.keys == agent.thumbprints() and len(named.keys) == 1
    assert named.version == agent.version
    assert _approval_json(approval)["loosened_agents"] == [
        {"agent_id": WIDE, "caller": "model", "keys": list(named.keys)}
    ]


async def test_every_listed_key_is_named_one_being_removed_too(a, r):
    await baseline(a, r)
    second, third = public_jwk(), public_jwk()
    await r.add_key(key=second)
    await r.add_key(key=third)
    r.authority.next = ["refuse"]
    with pytest.raises(Exception, match=WIDE):
        await r.call("remove_key", WIDE, thumbprint(second))
    await save(a, LOOSE)
    [named] = (await request(a)).loosened
    assert len(named.keys) == 3 and thumbprint(second) in named.keys


async def test_a_version_that_loosens_nobody_names_nobody(a, r):
    await baseline(a, r)
    approval = await approved(a, TIGHT)
    assert approval.loosened == () and "loosened_agents" not in _approval_json(approval)
    assert (await publish(a, approval=approval)).version == 2


async def test_unchanged_agents_publish_with_the_approval(a, r):
    await baseline(a, r)
    approval = await approved(a)
    await r.add_key(MODEL)  # not one the version loosens
    await r.call("disable", HOST)
    assert (await publish(a, approval=approval)).version == 2
    assert (await stored(a, approval)).status == "consumed"


async def changes(r):
    """Each way the registry can change for the loosened agent."""
    return {
        "a key added": lambda: r.add_key(),
        "a caller changed": lambda: r.set_caller("host-only"),
        "disabled": lambda: r.call("disable", WIDE),
    }


@pytest.mark.parametrize("how", ["a key added", "a caller changed", "disabled"])
@pytest.mark.parametrize("when", ["before the approval", "before the publish"])
async def test_a_change_to_a_named_agent_makes_the_approval_stale(a, r, how, when):
    needs_one = how == "a caller changed"
    await baseline(a, r, two_people=False)
    if needs_one:  # to host-only waits where publishes need two: begin as host-only
        await r.set_caller("host-only")
    takes(a, 2)
    await save(a, LOOSE)
    approval = await request(a)
    change = (await changes(r))[how]
    if needs_one:  # to model applies at once, whoever asks
        change = lambda: r.set_caller("model")  # noqa: E731
    if when == "before the approval":
        await change()
        with pytest.raises(ApprovalStaleError):
            await approve(a, approval)
    else:
        approval = await approve(a, approval)
        await change()
        with pytest.raises(ApprovalStaleError):
            await publish(a, approval=approval)
        with pytest.raises(ApprovalCancelledError):
            await publish(a, approval=approval)
    found = await stored(a, approval)
    assert (found.status, found.close_reason) == ("cancelled", "an agent it names changed")
    assert [v.version for v in await versions(a)] == [1], "nothing was published"


async def test_a_key_added_and_taken_off_again_makes_it_stale(a, r):
    await baseline(a, r)
    approval = await approved(a)
    spare = public_jwk()
    await r.add_key(key=spare)
    await r.call("remove_key", WIDE, thumbprint(spare))
    assert (await r.record()).thumbprints() == approval.loosened[0].keys
    with pytest.raises(ApprovalStaleError):
        await publish(a, approval=approval)


async def test_a_key_list_that_changed_without_a_new_version_makes_it_stale(a, r):
    """An unconfirmed removal that the server then confirms drops the key and no more."""
    await baseline(a, r)
    spare = public_jwk()
    await r.add_key(key=spare)
    r.authority.next = ["refuse"]
    with pytest.raises(Exception, match=WIDE):
        await r.call("remove_key", WIDE, thumbprint(spare))
    approval = await approved(a)
    version = (await r.record()).version
    await r.call("sync", WIDE)
    assert (await r.record()).version == version
    with pytest.raises(ApprovalStaleError):
        await publish(a, approval=approval)


async def test_a_change_between_the_check_and_the_write_is_seen_in_the_write(a, r, monkeypatch):
    """The store reads the registry again in the step that spends the approval."""
    await baseline(a, r)
    approval = await approved(a)
    real = r.checks.keys_of

    async def then_a_key_arrives(scope, ids):
        found = await real(scope, ids)
        monkeypatch.setattr(r.checks, "keys_of", real)
        await r.add_key()
        return found

    monkeypatch.setattr(r.checks, "keys_of", then_a_key_arrives)
    with pytest.raises(ApprovalStaleError):
        await publish(a, approval=approval)
    assert [v.version for v in await versions(a)] == [1]
    assert (await stored(a, approval)).status == "approved", "a publish that fails spends none"


@pytest.mark.parametrize("missing", ["the lifecycle's registry", "the approvals' checks"])
async def test_where_the_agents_cannot_be_read_the_loosening_is_not_published(a, r, missing):
    await baseline(a, r)
    if missing == "the approvals' checks":
        a.approvals._agent_profiles = None
    approval = await approved(a)
    if missing == "the lifecycle's registry":
        a.lifecycle.agents = None
    with pytest.raises(ApprovalStaleError):
        await publish(a, approval=approval)
    assert [v.version for v in await versions(a)] == [1]


async def test_a_registrar_that_arrives_after_the_request_makes_it_stale(a, r):
    await baseline(a, r)
    registry, r.checks._registry = r.checks._registry, None
    approval = await approved(a)
    assert approval.loosened == ()
    r.checks._registry = registry
    with pytest.raises(ApprovalStaleError):
        await publish(a, approval=approval)


async def test_with_no_registrar_an_approval_names_nobody_and_serves(a):
    counting(a)
    await save(a, PLAIN)
    await publish(a)
    takes(a, 2)
    approval = await approved(a)
    assert approval.loosened == ()
    assert (await publish(a, approval=approval)).version == 2


async def test_an_unrelated_error_of_an_approval_keeps_its_own_code(a, r):
    await baseline(a, r)
    await save(a, LOOSE)
    pending = await request(a)
    await r.add_key()
    with pytest.raises(Exception) as why:
        await publish(a, approval=pending)
    assert type(why.value).__name__ == "ApprovalPendingError"


async def test_promoting_a_shadow_loosening_names_the_agents_again(a, r):
    """A shadow publish takes one person, and from then on the agent's keys take two."""
    await baseline(a, r)
    await save(a, LOOSE)
    await publish(a, mode="shadow")
    waiting = await r.add_key()
    assert waiting.change is not None, "the shadow version is stored"
    approval = await request(a, action="promote")
    [named] = approval.loosened
    assert named.keys == (await r.record()).thumbprints()
    await r.approve_change(waiting.change)
    with pytest.raises(ApprovalStaleError):
        await approve(a, approval)
    approval = await approve(a, await request(a, action="promote"))
    assert len(approval.loosened[0].keys) == 2
    assert (await promote(a, approval)).version == 2


async def test_a_promotion_is_checked_at_its_use_too(a, r):
    await baseline(a, r)
    await save(a, LOOSE)
    await publish(a, mode="shadow")
    approval = await approve(a, await request(a, action="promote"))
    await r.call("disable", WIDE)
    with pytest.raises(ApprovalStaleError):
        await promote(a, approval)


async def test_a_loosening_takes_what_any_enforcing_publish_takes(a, r):
    await baseline(a, r)
    await save(a, LOOSE)
    with pytest.raises(ApprovalRequiredError):
        await publish(a)
    takes(a, 1)
    assert (await publish(a)).version == 2


async def test_new_agents_cannot_be_given_a_loosening(a, r):
    await baseline(a, r, two_people=False)
    with pytest.raises(DraftInvalidError) as why:
        await save(a, doc(LOOSENING, agents={WIDE: "wide"}, unlisted="wide"))
    assert [e.code for e in why.value.errors] == ["agent_profiles.unlisted_invalid"]


# --------------------------------------------------------------------------- the agents' keys


@pytest.mark.parametrize("way", ["a key", "enabled"])
async def test_a_loosened_agents_way_in_takes_a_second_person(a, r, way):
    await baseline(a, r)
    approval = await approved(a)
    await publish(a, approval=approval)
    if way == "enabled":
        await r.call("disable", WIDE)
        out = await r.call("enable", WIDE)
    else:
        out = await r.add_key()
    assert out.agent is None and out.change.agent_id == WIDE
    before = await r.record()
    assert before.version == out.change.base_version, "nothing is written until approved"
    after = await r.approve_change(out.change)
    assert after.registration.enabled
    assert len(after.keys) == (2 if way == "a key" else 1)


async def test_it_lasts_as_long_as_the_version_is_stored(a, r):
    """A rollback by one person can bring the loosening back, so it counts when not active."""
    await baseline(a, r)
    await publish(a, approval=await approved(a))
    await promote(a, await approve(a, await request(a, action="promote")))
    await publish(a, approval=await approved(a, TIGHT))
    await a.publisher.abandon(await decide(a, "POST", "/candidate/abandon"), ALICE)
    await rollback(a, 1)
    assert (await r.add_key()).change is not None
    await r.call("disable", WIDE)
    assert (await r.call("enable", WIDE)).change is not None
    # the agent no version loosened, and a model one: at once
    assert (await r.add_key(MODEL)).agent is not None


async def test_a_version_published_while_one_person_sufficed_counts_once_two_are_needed(a, r):
    await baseline(a, r, two_people=False)
    await save(a, LOOSE)
    await publish(a)
    assert (await r.add_key()).agent is not None, "one person, as the tenant asks"
    takes(a, 2)
    assert (await r.add_key()).change is not None


async def test_what_takes_away_applies_at_once_for_a_loosened_agent(a, r):
    await baseline(a, r, two_people=False)
    await r.set_caller("host-only")
    await save(a, LOOSE)
    await publish(a)
    spare = public_jwk()
    await r.add_key(key=spare)
    takes(a, 2)
    assert (await r.set_caller("model")).agent.caller == "model"
    await r.call("remove_key", WIDE, thumbprint(spare))
    assert len((await r.record()).keys) == 1
    assert not (await r.call("disable", WIDE)).registration.enabled


# --------------------------------------------------------------------------- a rollback

NARROW = doc({"wide": {"loosens": {"tools": ["cms.search"]}}}, agents={WIDE: "wide"})


def amounts(line: int) -> dict:
    return {"amount_per_call": {"mode": "enforce", "currencies": {"EUR": {"block_above": line}}}}


WIDER = doc(
    {"wide": {"loosens": {"tools": ["cms.search"], "run_limits": amounts(5000)}}},
    agents={WIDE: "wide"},
    run_limits=amounts(100),
)


async def activate(a, document):
    """Publish and make active, with a second person where the tenant takes two."""
    await save(a, document)
    two = a.tenants._profiles[ALPHA].require_two_person
    await publish(a, approval=await approved(a, document) if two else None)
    state = await a.lifecycle.scoped(issue_scope(ALPHA)).state(ALPHA)
    if state.candidate is not None:
        await promote(a, await approve(a, await request(a, action="promote")) if two else None)
    return await active(a)


async def active(a):
    return (await a.lifecycle.scoped(issue_scope(ALPHA)).state(ALPHA)).active


async def published_by_one(a, r, *documents):
    """v1 without profiles, then each document as the next active version, all while the
    tenant takes one person; then it takes two."""
    await baseline(a, r, two_people=False)
    for number, document in enumerate(documents, start=2):
        assert await activate(a, document) == number
    takes(a, 2)


async def back_request(a, version, principal=ALICE):
    body = json.dumps({"action": "rollback", "version": version}).encode()
    d = await decide(a, "POST", "/draft/approvals", principal)
    return await a.approvals.request(d, principal, body, None)


async def back(a, version, approval=None, principal=ALICE):
    body = b"" if approval is None else json.dumps({"approval_id": approval.id}).encode()
    d = await decide(a, "POST", "/versions/{v}/rollback", principal)
    return await a.publisher.rollback(d, principal, version, body)


async def test_a_rollback_that_gives_back_a_loosening_takes_a_second_person(a, r):
    """The version was published while the tenant took one person. The agent's keys have been
    usable by one person since, so going back to it takes two."""
    await published_by_one(a, r, LOOSE, TIGHT)
    history = len(await a.lifecycle.scoped(issue_scope(ALPHA)).events(ALPHA))
    with pytest.raises(RollbackNeedsApprovalError):
        await back(a, 2)
    assert await active(a) == 3
    assert len(await a.lifecycle.scoped(issue_scope(ALPHA)).events(ALPHA)) == history

    asked = await back_request(a, 2)
    target = (await versions(a))[1]
    assert (asked.action, asked.version, asked.draft_hash) == ("rollback", 2, target.bundle_hash)
    [named] = asked.loosened
    assert (named.agent_id, named.keys) == (WIDE, (await r.record()).thumbprints())
    with pytest.raises(ApprovalPendingError):
        await back(a, 2, asked)
    agreed = await approve(a, asked)
    with pytest.raises(ApproverPublishError):
        await back(a, 2, agreed, principal=BOB)

    result = await back(a, 2, agreed)
    assert (result.version, result.state) == (2, "active") and await active(a) == 2
    assert (await stored(a, agreed)).status == "consumed"
    event = await last_event(a)
    assert event.action == "rollback" and event.note == f"two-person approval {agreed.id}"
    assert event.loosening == (LooseningChange(WIDE, None, "wide"),)


@pytest.mark.parametrize(
    ("published", "to"),
    [
        ((LOOSE,), 1),
        ((TIGHT, PLAIN), 2),
        ((LOOSE, LOOSE), 2),
        ((WIDER, NARROW), 1),
        ((WIDER, NARROW, WIDER), 3),
    ],
    ids=["takes it away", "neither loosens", "the same loosening", "to none", "to a narrower one"],
)
async def test_every_other_rollback_takes_one_person(a, r, published, to):
    await published_by_one(a, r, *published)
    with pytest.raises(ApprovalNotRequiredError):
        await back_request(a, to)
    assert (await back(a, to)).version == to
    assert (await last_event(a)).note == ""


@pytest.mark.parametrize("published", [(WIDER, NARROW), (LOOSE, TIGHT)], ids=["wider", "any"])
async def test_what_the_active_version_does_not_grant_needs_the_second_person(a, r, published):
    await published_by_one(a, r, *published)
    with pytest.raises(RollbackNeedsApprovalError):
        await back(a, 2)
    assert (await back(a, 2, await approve(a, await back_request(a, 2)))).version == 2


async def test_it_is_measured_against_the_active_version_not_a_candidate(a, r):
    await published_by_one(a, r, LOOSE, TIGHT)
    takes(a, 1)
    await save(a, LOOSE)
    await publish(a, mode="shadow")
    takes(a, 2)
    with pytest.raises(RollbackNeedsApprovalError):
        await back(a, 2)


async def test_where_one_person_publishes_one_person_rolls_back(a, r):
    await published_by_one(a, r, LOOSE, TIGHT)
    takes(a, 1)
    with pytest.raises(ApprovalNotRequiredError):
        await back_request(a, 2)
    assert (await back(a, 2)).version == 2


async def test_a_request_is_for_a_rollback_that_could_happen(a, r):
    await published_by_one(a, r, LOOSE, TIGHT)
    takes(a, 1)
    await save(a, WIDER)
    await publish(a, mode="shadow")  # v4: stored, never active
    takes(a, 2)
    refused = {
        9: VersionNotFoundError,
        3: AlreadyActiveError,
        4: NotPreviouslyActiveError,
        1: ApprovalNotRequiredError,
    }
    for version, error in refused.items():
        with pytest.raises(error):
            await back_request(a, version)


@pytest.mark.parametrize(
    "body",
    [{"action": "rollback"}, {"action": "rollback", "version": 0},
     {"action": "rollback", "version": True}, {"action": "rollback", "version": "2"},
     {"action": "publish", "version": 2}, {"action": "promote", "version": 2}],
    ids=["no version", "zero", "a bool", "words", "publish with one", "promote with one"],
)  # fmt: skip
async def test_only_a_rollbacks_request_names_a_version(a, r, body):
    await published_by_one(a, r, LOOSE, TIGHT)
    d = await decide(a, "POST", "/draft/approvals")
    with pytest.raises(DraftInvalidError) as why:
        await a.approvals.request(d, ALICE, json.dumps(body).encode(), await etag(a))
    assert [e.code for e in why.value.errors] == ["approval.version"]


@pytest.mark.parametrize(
    ("body", "code"),
    [(b"[]", "rollback.not_object"), (b'{"force": true}', "rollback.unknown_field")],
)
async def test_what_the_rollback_itself_takes(a, r, body, code):
    await published_by_one(a, r, LOOSE, TIGHT)
    d = await decide(a, "POST", "/versions/{v}/rollback")
    with pytest.raises(DraftInvalidError) as why:
        await a.publisher.rollback(d, ALICE, 2, body)
    assert [e.code for e in why.value.errors] == [code] and await active(a) == 3


async def test_an_approval_is_for_the_one_rollback_it_names(a, r):
    await published_by_one(a, r, LOOSE, WIDER, TIGHT)
    to_two = await approve(a, await back_request(a, 2))
    with pytest.raises(ApprovalStaleError):
        await back(a, 3, to_two)
    await save(a, LOOSE)
    with pytest.raises(ApprovalStaleError):
        await publish(a, approval=to_two)
    for_publish = await approved(a, LOOSE)
    with pytest.raises(ApprovalStaleError):
        await back(a, 2, for_publish)
    assert await active(a) == 4
    assert (await back(a, 2, to_two)).version == 2, "a draft edit does not cancel it"


async def test_a_key_added_after_the_request_makes_a_rollbacks_approval_stale(a, r):
    await published_by_one(a, r, LOOSE, TIGHT)
    agreed = await approve(a, await back_request(a, 2))
    takes(a, 1)
    await r.add_key()
    takes(a, 2)
    with pytest.raises(ApprovalStaleError):
        await back(a, 2, agreed)
    assert await active(a) == 3


@pytest.mark.parametrize("registrar", [True, False], ids=["a registrar", "no registrar"])
async def test_a_request_is_stale_once_its_rollback_has_happened(a, r, registrar):
    """With no registrar it names nobody, so only the rollback itself can make it stale."""
    await published_by_one(a, r, LOOSE, TIGHT)
    if not registrar:
        r.checks._registry = None
    asked = await back_request(a, 2)
    assert bool(asked.loosened) is registrar
    takes(a, 1)
    await back(a, 2)
    takes(a, 2)
    with pytest.raises(ApprovalStaleError):
        await approve(a, asked)


@pytest.mark.parametrize("repinned", [False, True], ids=["as it was", "re-pinned"])
async def test_a_rollbacks_approval_is_spent_only_with_the_rollback(a, r, monkeypatch, repinned):
    from guardrail_engine.admin.lifecycle import _ScopedMemoryLifecycle

    await published_by_one(a, r, LOOSE, TIGHT)
    if repinned:  # the path of a version on a floor below the minimum
        monkeypatch.setattr(a.publisher, "_floor_below_minimum", lambda document: True)
    with pytest.raises(RollbackNeedsApprovalError):
        await back(a, 2)
    agreed = await approve(a, await back_request(a, 2))

    async def lost(self, *args, **kwargs):
        raise StateConflictError()

    with monkeypatch.context() as m:
        m.setattr(_ScopedMemoryLifecycle, "_activate_new" if repinned else "_rollback", lost)
        with pytest.raises(StateConflictError):
            await back(a, 2, agreed)
    assert (await stored(a, agreed)).status == "approved" and await active(a) == 3

    result = await back(a, 2, agreed)
    assert result.version == (4 if repinned else 2)
    assert (await stored(a, agreed)).status == "consumed"
    event = await last_event(a)
    assert event.note.endswith(f"two-person approval {agreed.id}")
    assert event.note.startswith("rollback to v2 re-pinned") is repinned


async def test_the_admins_are_told_of_the_rollback_one_person_made(a, r, monkeypatch):
    told = []

    async def heard(scope, decision, principal, **what):
        told.append((what["change"], what["version"]))

    await published_by_one(a, r, LOOSE, TIGHT)
    monkeypatch.setattr(a.approvals, "notify_change", heard)
    await back(a, 2, await approve(a, await back_request(a, 2)))
    assert told == [], "two people made it"
    await back(a, 3)
    assert told == [("rollback", 3)]


# --------------------------------------------------------------------------- what a reader sees


async def test_the_publish_audit_flags_whose_loosening_changed(a, r):
    await baseline(a, r, two_people=False)
    assert (await last_event(a)).loosening == ()
    await save(a, LOOSE)
    await publish(a)
    assert (await last_event(a)).loosening == (LooseningChange(WIDE, None, "wide"),)
    await promote(a)
    # the profile loses its loosens: no assignment changes, so no path names the agent
    await save(a, TIGHT)
    await publish(a)
    event = await last_event(a)
    assert event.loosening == (LooseningChange(WIDE, "wide", None),)
    assert not any(WIDE in d.path for d in event.diff)
    await promote(a)
    await rollback(a, 2)  # brings it back, with no diff of its own
    assert (await last_event(a)).loosening == (LooseningChange(WIDE, None, "wide"),)
    d = await decide(a, "GET", "/versions")
    shown = {v.version: _version_json(v) for v in await a.publisher.versions(d)}
    assert "loosening" not in shown[1]
    assert shown[2]["loosening"] == [{"agent_id": WIDE, "before": None, "after": "wide"}]
    assert shown[3]["loosening"] == [{"agent_id": WIDE, "before": "wide", "after": None}]


async def test_validation_shows_whose_loosening_a_draft_changes(a, r):
    await baseline(a, r, two_people=False)

    async def validate():
        return await a.tools.validate(await decide(a, "POST", "/draft/validate"))

    await save(a, LOOSE)
    report = await validate()
    assert report.agents["loosening"] == [{"agent_id": WIDE, "before": None, "after": "wide"}]
    assert _validation_json(report)["agents"] == report.agents
    await publish(a)
    await promote(a)
    await save(a, PLAIN)  # no profiles at all, and one agent loses its loosening
    found = (await validate()).agents
    assert found["loosening"] == [{"agent_id": WIDE, "before": "wide", "after": None}]
    assert (found["first_profiles"], found["checks_without_agent"]) == (False, 0)


async def test_a_tool_only_a_published_loosens_names_counts_as_named(a, r):
    await baseline(a, r, two_people=False)
    await save(a, doc({"wide": {"loosens": {"tools": ["cms.search"]}}}, agents={WIDE: "wide"}))
    await publish(a)
    named = await LifecycleToolUsage(a.lifecycle).versions_naming(issue_scope(ALPHA), "cms.search")
    assert [version for version, _ in named] == [2]


async def test_a_loosening_version_can_be_measured_after_its_tool_is_gone(a):
    """Calibration stands a stub in for a tool a published version names and the registry no
    longer has."""
    named = doc({"wide": {"loosens": {"tools": ["gone.tool"]}}}, agents={WIDE: "wide"})
    found = a.tenants._profiles[ALPHA]
    measuring = a.calibration._measuring_profile(parse_bundle(named), found)
    assert set(measuring.tools) == {*found.tools, "gone.tool"}


# --------------------------------------------------------------------------- what is only logged

UNREAD = "no money limit enforced, so a money call of theirs that can't be read"
UNTRUSTED = "no limit over a run enforced, so a money call of theirs in a run that can't be trusted"


def per_call(mode: str) -> dict:
    return {"mode": mode, "currencies": {"EUR": {"block_above": 100}}}


def a_count(mode: str) -> dict:
    return {"mode": mode, "block_above": 3}


def a_change(mode: str) -> dict:
    return {"mode": mode, "action": "block"}


HELD = {"mode": "enforce", "action": "escalate"}


async def only_logged(a, tenant, replaced, *, added=None, tool_call=None) -> list[str]:
    profile = {"loosens": {"run_limits": replaced}}
    if added is not None:
        profile["run_limits"] = added
    found = doc({"wide": profile}, run_limits=tenant)
    if tool_call is not None:
        found["guard_points"] = {**found.get("guard_points", {}), "tool_call": tool_call}
    checks = AgentProfileChecks(a.lifecycle)  # it takes no registrar
    return await checks.warnings(issue_scope(ALPHA), parse_bundle(found))


@pytest.mark.parametrize(
    ("tenant", "replaced", "added", "said"),
    [
        ({"amount_per_call": per_call("enforce")}, {"amount_per_call": per_call("log")}, None,
         [UNREAD]),
        ({"money_calls": a_count("enforce")}, {"money_calls": a_count("log")}, None,
         [UNREAD, UNTRUSTED]),
        ({"money_calls": a_count("enforce"), "payee_change": a_change("enforce")},
         {"money_calls": a_count("log")}, None, [UNTRUSTED]),
        ({"money_calls": a_count("enforce")}, {"money_calls": a_count("log")},
         {"payee_change": a_change("enforce")}, [UNTRUSTED]),
        ({"money_calls": a_count("enforce")}, {"money_calls": a_count("log")},
         {"payees": a_count("enforce")}, []),
        ({"amount_per_call": per_call("enforce"), "payee_change": a_change("enforce")},
         {"amount_per_call": per_call("log")}, None, []),
        ({"money_calls": a_count("enforce"), "held_step": HELD},
         {"money_calls": a_count("log")}, None, []),
        ({"amount_per_call": per_call("enforce")}, {"amount_per_call": per_call("enforce")},
         None, []),
        ({"amount_per_call": per_call("log")}, {"amount_per_call": per_call("log")}, None, []),
    ],
    ids=["the one limit", "the one run limit", "another stays", "one added beside",
         "a run limit added", "a second stays", "a held step stays", "still enforced",
         "never enforced"],
)  # fmt: skip
async def test_a_warning_where_loosens_leaves_nothing_enforced(a, tenant, replaced, added, said):
    found = await only_logged(a, tenant, replaced, added=added)
    assert found == [
        f"loosens leaves the agents of these profiles {what} is only logged: wide" for what in said
    ]


async def test_no_warning_where_tool_calls_are_not_checked(a):
    tenant = {"amount_per_call": per_call("enforce")}
    replaced = {"amount_per_call": per_call("log")}
    assert await only_logged(a, tenant, replaced, tool_call={"enabled": False}) == []
    assert len(await only_logged(a, tenant, replaced, tool_call={"enabled": True})) == 1


async def test_the_approver_sees_it_in_validation_and_the_publish_answer(a, r):
    await baseline(a, r, two_people=False)
    logged = doc(
        {"wide": {"loosens": {"run_limits": {"amount_per_call": per_call("log")}}}},
        agents={WIDE: "wide"},
        run_limits={"amount_per_call": per_call("enforce")},
    )
    await save(a, logged)
    report = await a.tools.validate(await decide(a, "POST", "/draft/validate"))
    [warning] = report.agents["warnings"]
    assert "that can't be read" in warning and warning.endswith(": wide")
    assert warning in (await publish(a)).warnings


async def test_the_warning_names_each_such_profile_in_order(a):
    replaced = {"loosens": {"run_limits": {"amount_per_call": per_call("log")}}}
    still = {"loosens": {"run_limits": {"amount_per_call": per_call("enforce")}}}
    found = doc(
        {"wide": replaced, "kept": still, "also": replaced, "tight": {}},
        run_limits={"amount_per_call": per_call("enforce")},
    )
    checks = AgentProfileChecks(a.lifecycle)
    [warning] = await checks.warnings(issue_scope(ALPHA), parse_bundle(found))
    assert warning.endswith(": also, wide")


# --------------------------------------------------------------------------- a larger share


async def unapproved_loosening(a, r):
    """An enforce candidate with a loosening, published while one person sufficed."""
    await baseline(a, r, two_people=False)
    await save(a, LOOSE)
    await publish(a, mode="enforce", percent=10)
    takes(a, 2)


async def test_a_larger_share_of_a_loosening_candidate_names_its_agents_like_a_promotion(a, r):
    await unapproved_loosening(a, r)
    with pytest.raises(ShareNeedsApprovalError):
        await set_percent(a, 50)
    approval = await approve(a, await request(a, action="promote"))
    [named] = approval.loosened
    assert named.keys == (await r.record()).thumbprints()
    assert (await set_percent(a, 50, approval=approval)).rollout_percent == 50


async def test_a_larger_share_is_checked_against_the_agents_at_its_use_too(a, r):
    await unapproved_loosening(a, r)
    approval = await approve(a, await request(a, action="promote"))
    await r.call("disable", WIDE)
    with pytest.raises(ApprovalStaleError):
        await set_percent(a, 50, approval=approval)
    assert (await stored(a, approval)).status == "cancelled"
