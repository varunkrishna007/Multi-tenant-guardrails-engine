"""M6-04 step 1: money maps in the tool registry. A map reaches the tenant's profile with its
tool. For a tenant whose publishes need a second person, changing or removing an accepted
tool's map waits for one, a review names the map it saw, and neither deleting the tool nor
editing someone else's held tool gets round that."""

from __future__ import annotations

import json

import pytest
from admin_fixtures import ALPHA, Admin, who
from test_tool_registry import (
    ADMIN,
    ADMIN_AND_REVIEWER,
    ADMIN_BOB,
    PLAIN,
    REVIEWER,
    accepted_tools,
    decide,
    entries,
    events,
    put,
    real_floor_catalog,
)

from guardrail_engine.admin import DraftInvalidError
from guardrail_engine.admin.tool_registry import (
    RegistryTools,
    ToolConflictError,
    ToolMapAdminReviewError,
    ToolMoneyMapChangedError,
    ToolMoneyMapDeleteError,
    ToolOperatorReviewError,
    ToolSelfReviewError,
    ToolServiceAccountReviewError,
    entry_json,
    money_hash,
)
from guardrail_engine.authz import Principal, Role
from guardrail_engine.deterministic.money import ToolMoneyMap
from guardrail_engine.guard.tenants import TenantProfile
from guardrail_engine.policy.catalog import TenantAttributes

MAP = {"effect": "payment", "amount": "amount", "currency": "EUR", "payee": "to"}
LOOSER = {**MAP, "ignored": ["fee"]}
CAROL = who(Role.GUARDRAIL_ADMIN, Role.GUARDRAIL_REVIEWER, subject="carol", issuer="https://i/")
"""Another administrator who also holds the reviewer role the tool review route asks for."""
NAME = "claims.lookup"


@pytest.fixture
async def a():
    admin = Admin(screen_catalog=real_floor_catalog())
    yield admin
    await admin.aclose()


def two_person(a):
    a.tenants._profiles[ALPHA] = TenantProfile.build(
        TenantAttributes(tenant_id=ALPHA), "insurance", slug="alpha", require_two_person=True
    )


def parsed(value):
    return None if value is None else ToolMoneyMap.from_json(value)


async def only(a):
    [entry] = await entries(a)
    return entry


async def review(a, decision, entry, principal=CAROL, **named):
    d = await decide(a, "POST", "/tools/{name}/review", principal)
    held = entry.pending or entry
    raw = {"decision": decision, "description_hash": held.description_hash, **named}
    return await a.tool_service.review(d, principal, entry.name, json.dumps(raw).encode())


async def delete(a, name=NAME):
    d = await decide(a, "DELETE", "/tools/{name}")
    await a.tool_service.delete(d, ADMIN, name)


async def profile_map(a):
    tools = {t.name: t.money for t in await RegistryTools(a.tool_store)(ALPHA)}
    return tools.get(NAME)


# --------------------------------------------------------------------------- the map itself


async def test_a_map_is_stored_shown_audited_and_reaches_the_profile(a):
    entry, created = await put(a, money=MAP)
    assert created and entry.money == parsed(MAP)
    assert await profile_map(a) == parsed(MAP)
    shown = entry_json(entry)
    assert shown["money"] == {**MAP, "ignored": []}
    assert shown["money_hash"] == money_hash(entry.money)
    [event] = await events(a)
    assert (event.action, event.money) == ("put", parsed(MAP))
    assert len(a.fake.calls) == 1  # the description is screened; the map is not sent


async def test_a_put_without_money_keeps_the_map_and_null_removes_it(a):
    await put(a, money=MAP)
    entry, _ = await put(a, description="Looks up a claim by its number.")
    assert entry.money == parsed(MAP)
    entry, _ = await put(a, description="Looks up a claim by its number.")
    assert entry.version == 2  # nothing changed
    entry, _ = await put(a, description="Looks up a claim by its number.", money=None)
    assert entry.money is None and await profile_map(a) is None
    assert (await events(a))[-1].money is None
    assert len(a.fake.calls) == 2  # a change of map alone isn't screened again


@pytest.mark.parametrize(
    ("extra", "path"),
    [
        ({"money": {**MAP, "currency": "euro"}}, "$.money.currency"),
        ({"money": {**MAP, "payee_kind": "iban"}}, "$.money.payee_kind"),
        ({"money": "payment"}, "$.money.effect"),
        ({"money": MAP, "read_only": True}, "$.money"),
    ],
)
async def test_a_map_that_cannot_be_used_is_refused_and_nothing_is_saved(a, extra, path):
    with pytest.raises(DraftInvalidError) as refused:
        await put(a, **extra)
    assert path in {e.path for e in refused.value.errors}
    assert await entries(a) == [] and a.fake.calls == []


async def test_making_a_mapped_tool_read_only_takes_removing_its_map_with_it(a):
    await put(a, money=MAP)
    with pytest.raises(DraftInvalidError):
        await put(a, read_only=True)
    entry, _ = await put(a, read_only=True, money=None)
    assert entry.read_only and entry.money is None


# --------------------------------------------------------------------------- one person


@pytest.mark.parametrize("change", [LOOSER, None])
async def test_where_one_person_publishes_a_map_changes_at_once(a, change):
    await put(a, money=MAP)
    entry, _ = await put(a, money=change)
    assert entry.pending is None and entry.money == parsed(change)
    assert await profile_map(a) == parsed(change)


async def test_where_one_person_publishes_a_mapped_tool_can_be_deleted(a):
    await put(a, money=MAP)
    await delete(a)
    assert await entries(a) == []
    last = (await events(a))[-1]
    assert (last.action, last.money) == ("delete", parsed(MAP))


# --------------------------------------------------------------------------- two people


async def test_a_first_map_only_tightens_so_it_applies_at_once(a):
    two_person(a)
    await put(a)
    entry, _ = await put(a, money=MAP)
    assert entry.pending is None and await profile_map(a) == parsed(MAP)


@pytest.mark.parametrize("change", [LOOSER, None])
async def test_changing_or_removing_a_map_waits_for_another_person(a, change):
    two_person(a)
    await put(a, money=MAP)
    entry, _ = await put(a, money=change)
    assert entry.money == parsed(MAP) and await profile_map(a) == parsed(MAP)
    assert (entry.pending.hold_reason, entry.pending.money) == ("money_map", parsed(change))
    assert entry_json(entry)["pending"]["money_hash"] == money_hash(parsed(change))
    last = (await events(a))[-1]
    assert (last.status, last.reason, last.money) == ("held", "money_map", parsed(change))

    with pytest.raises(ToolSelfReviewError):
        await review(a, "approve", entry, ADMIN_AND_REVIEWER, money_hash=money_hash(parsed(change)))
    approved = await review(a, "approve", entry, money_hash=money_hash(parsed(change)))
    assert approved.pending is None and approved.money == parsed(change)
    assert approved.reviewed_by == "https://i/#carol"
    assert await profile_map(a) == parsed(change)


@pytest.mark.parametrize("change", [LOOSER, None])
async def test_a_map_change_needs_another_administrator_not_only_a_reviewer(a, change):
    """Loosening a limit takes what loosening a threshold takes: a second ``guardrail_admin``."""
    two_person(a)
    await put(a, money=MAP)
    entry, _ = await put(a, money=change)
    named = {"money_hash": money_hash(parsed(change))}
    with pytest.raises(ToolMapAdminReviewError):
        await review(a, "approve", entry, REVIEWER, **named)
    with pytest.raises(ToolSelfReviewError):  # the submitter, even as an administrator
        await review(a, "approve", entry, ADMIN_AND_REVIEWER, **named)
    operator = who(
        Role.GUARDRAIL_ADMIN,
        Role.GUARDRAIL_REVIEWER,
        subject="op",
        operator=True,
        issuer="https://i/",
    )
    with pytest.raises(ToolOperatorReviewError):
        await review(a, "approve", entry, operator, **named)
    machine = Principal(
        "svc",
        ALPHA,
        frozenset({Role.GUARDRAIL_ADMIN, Role.GUARDRAIL_REVIEWER}),
        issuer="https://i/",
        service_account=True,
    )
    with pytest.raises(ToolServiceAccountReviewError):  # a machine can't be the second person
        await review(a, "approve", entry, machine, **named)
    assert (await only(a)).money == parsed(MAP) and await profile_map(a) == parsed(MAP)
    approved = await review(a, "approve", entry, CAROL, **named)  # another administrator
    assert approved.money == parsed(change) and await profile_map(a) == parsed(change)


async def test_a_reviewer_may_still_reject_a_map_change(a):
    two_person(a)
    await put(a, money=MAP)
    entry, _ = await put(a, money=LOOSER)
    rejected = await review(a, "reject", entry, REVIEWER, money_hash=money_hash(parsed(LOOSER)))
    assert rejected.pending is None and rejected.money == parsed(MAP)


async def test_a_review_that_leaves_the_map_alone_keeps_the_reviewers_role(a):
    """A held edit that keeps the map in force, and a new tool's first map, are a reviewer's."""
    two_person(a)
    await put(a, money=MAP)
    a.fake.set_noul("p__inj_indirect", 0.7)
    entry, _ = await put(a, description="Finds a claim by its number.")
    assert entry.pending.hold_reason == "screening" and entry.pending.money == parsed(MAP)
    approved = await review(a, "approve", entry, REVIEWER)
    assert approved.description == "Finds a claim by its number." and approved.money == parsed(MAP)

    fresh, _ = await put(a, name="claims.other", money=MAP)
    assert fresh.status == "held"
    approved = await review(a, "approve", fresh, REVIEWER, money_hash=money_hash(parsed(MAP)))
    assert approved.status == "accepted" and approved.money == parsed(MAP)


async def test_where_one_person_publishes_a_reviewer_still_approves_a_held_edit(a):
    await put(a, money=MAP)
    a.fake.set_noul("p__inj_indirect", 0.7)
    entry, _ = await put(a, description="Finds a claim by its number.", money=LOOSER)
    assert entry.pending.money == parsed(LOOSER) and entry.money == parsed(MAP)
    approved = await review(a, "approve", entry, REVIEWER, money_hash=money_hash(parsed(LOOSER)))
    assert approved.money == parsed(LOOSER)


async def test_a_rejected_change_leaves_the_map_in_force(a):
    two_person(a)
    await put(a, money=MAP)
    entry, _ = await put(a, money=None)
    rejected = await review(a, "reject", entry, money_hash=money_hash(None))
    assert rejected.pending is None and rejected.money == parsed(MAP)


@pytest.mark.parametrize("named", [{}, {"money_hash": money_hash(parsed(MAP))}])
async def test_a_review_names_the_map_it_saw(a, named):
    """The description's hash doesn't change with the map, so it can't stand for it."""
    two_person(a)
    await put(a, money=MAP)
    seen, _ = await put(a, money=LOOSER)
    await put(a, money=None)  # the held edit is replaced after it was read
    with pytest.raises(ToolMoneyMapChangedError):
        await review(a, "approve", seen, **named)
    with pytest.raises(ToolMoneyMapChangedError):
        await review(a, "approve", seen, money_hash=money_hash(parsed(LOOSER)))
    assert (await only(a)).money == parsed(MAP)


async def test_withdrawing_a_held_change_keeps_the_map(a):
    two_person(a)
    await put(a, money=MAP)
    await put(a, money=LOOSER)
    entry, _ = await put(a)  # no money member: the approved map, and the held edit goes
    assert entry.pending is None and entry.money == parsed(MAP)


async def test_a_new_description_with_a_changed_map_is_held_as_one_edit(a):
    two_person(a)
    await put(a, money=MAP)
    entry, _ = await put(a, description="Finds a claim by its number.", money=LOOSER)
    assert entry.description == PLAIN and entry.money == parsed(MAP)
    assert entry.pending.hold_reason == "money_map"
    approved = await review(a, "approve", entry, money_hash=money_hash(parsed(LOOSER)))
    assert approved.description == "Finds a claim by its number."
    assert approved.money == parsed(LOOSER)


async def test_a_description_held_by_screening_carries_the_map_and_names_it(a):
    two_person(a)
    await put(a, money=MAP)
    a.fake.set_noul("p__inj_indirect", 0.7)
    entry, _ = await put(a, description="Finds a claim.", money=LOOSER)
    assert entry.pending.hold_reason == "screening" and entry.money == parsed(MAP)
    with pytest.raises(ToolMoneyMapChangedError):
        await review(a, "approve", entry)
    approved = await review(a, "approve", entry, money_hash=money_hash(parsed(LOOSER)))
    assert approved.money == parsed(LOOSER)


async def test_a_mapped_tool_cannot_be_deleted_to_get_round_the_second_person(a):
    two_person(a)
    await put(a, money=MAP)
    for _ in range(2):  # also while the removal is still waiting
        with pytest.raises(ToolMoneyMapDeleteError):
            await delete(a)
        held, _ = await put(a, money=None)
    await review(a, "approve", held, money_hash=money_hash(None))
    await delete(a)
    assert await entries(a) == []


async def test_a_new_held_tools_map_is_part_of_what_is_reviewed(a):
    a.fake.set_noul("p__inj_indirect", 0.7)
    entry, _ = await put(a, money=MAP)
    assert entry.status == "held" and await accepted_tools(a) == []
    with pytest.raises(ToolConflictError):  # or they could approve their own map
        await put(a, money=LOOSER, principal=ADMIN_BOB)
    with pytest.raises(ToolMoneyMapChangedError):
        await review(a, "approve", entry)
    approved = await review(a, "approve", entry, money_hash=money_hash(parsed(MAP)))
    assert approved.status == "accepted" and await profile_map(a) == parsed(MAP)


async def test_the_submitter_may_still_change_their_held_tools_map(a):
    a.fake.set_noul("p__inj_indirect", 0.7)
    await put(a, money=MAP)
    entry, _ = await put(a, money=LOOSER)
    assert entry.status == "held" and entry.money == parsed(LOOSER)


async def test_if_the_tenant_cannot_be_read_a_map_is_not_changed(a):
    from guardrail_engine.admin.service import TenantUnavailableError

    await put(a, money=MAP)
    a.tenants.remove(ALPHA)
    with pytest.raises(TenantUnavailableError):
        await put(a, money=None)
    with pytest.raises(TenantUnavailableError):
        await delete(a)
    assert (await only(a)).money == parsed(MAP)
