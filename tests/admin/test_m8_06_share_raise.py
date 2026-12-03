"""Where publishing takes two people, raising the share of an enforce candidate that was published
without an approval takes a ``promote`` approval of that candidate (M8-06)."""

import pytest
from admin_fixtures import ALPHA, Admin
from test_m5_02_approvals import (
    ALICE,
    BOB,
    approve,
    needs_approval,
    promote,
    publish,
    request,
    row,
    save,
    set_percent,
)

from guardrail_engine.admin.approvals import (
    ApprovalStaleError,
    ApprovalUsedError,
    ApproverPublishError,
)
from guardrail_engine.admin.lifecycle import (
    ApprovalRequiredError,
    ShareNeedsApprovalError,
    StateConflictError,
    _ScopedMemoryLifecycle,
)
from guardrail_engine.admin.service import DraftInvalidError
from guardrail_engine.gateway.sinks import ALERT_APPROVED_VERSION_CHANGE
from guardrail_engine.tenant_scope import issue_scope


@pytest.fixture
async def a():
    admin = Admin()
    yield admin
    await admin.aclose()


async def unapproved_candidate(a, percent=10, mode="enforce"):
    """v1 active and v2 a candidate published while the tenant took one person; then the tenant
    needs two."""
    await save(a)
    await publish(a)
    await save(a, "r2", if_match="*")
    await publish(a, mode, percent)
    needs_approval(a)
    a.alerts.alerts.clear()


async def share(a):
    state = await a.lifecycle.scoped(issue_scope(ALPHA)).state(ALPHA)
    return state.candidate.rollout_percent


async def abandon(a):
    d = await a.decide(ALICE, "POST", "/v1/tenants/{tid}/guardrails/candidate/abandon", ALPHA)
    await a.publisher.abandon(d, ALICE)


async def approval_to_promote(a):
    return await approve(a, await request(a, action="promote"))


async def test_one_person_cannot_raise_it(a):
    await unapproved_candidate(a)
    with pytest.raises(ShareNeedsApprovalError):
        await set_percent(a, 50)
    with pytest.raises(ShareNeedsApprovalError):  # to every conversation, as much
        await set_percent(a, 100)
    assert await share(a) == 10
    assert [e.action for e in await a.lifecycle.scoped(issue_scope(ALPHA)).events(ALPHA)][-1] == (
        "publish"
    )  # nothing was written
    assert a.alerts.alerts == []


async def test_it_is_still_the_error_that_names_enforcing(a):
    """It is a kind of the error for an enforce that needs an approval."""
    await unapproved_candidate(a)
    with pytest.raises(ApprovalRequiredError):
        await set_percent(a, 50)


async def test_a_promote_approval_of_the_candidate_lets_one_person_raise_it(a):
    await unapproved_candidate(a)
    approval = await approval_to_promote(a)
    assert (await set_percent(a, 50, approval=approval)).rollout_percent == 50
    assert await share(a) == 50
    spent = await row(a, approval)
    assert (spent.status, spent.consumed_by) == ("consumed", "https://i/#alice")
    last = (await a.lifecycle.scoped(issue_scope(ALPHA)).events(ALPHA))[-1]
    assert (last.action, last.rollout_percent) == ("set_percent", 50)
    assert f"two-person approval {approval.id}" in last.note
    assert a.alerts.alerts == []  # two people did it: nobody needs telling


async def test_the_approval_is_spent_by_the_raise_and_the_promotion_takes_its_own(a):
    await unapproved_candidate(a)
    approval = await approval_to_promote(a)
    await set_percent(a, 50, approval=approval)
    with pytest.raises(ApprovalUsedError):
        await set_percent(a, 80, approval=approval)
    with pytest.raises(ApprovalRequiredError):
        await promote(a)
    with pytest.raises(ApprovalUsedError):
        await promote(a, approval)
    assert (await promote(a, await approval_to_promote(a))).state == "active"


async def test_every_raise_takes_one(a):
    await unapproved_candidate(a)
    await set_percent(a, 30, approval=await approval_to_promote(a))
    with pytest.raises(ShareNeedsApprovalError):
        await set_percent(a, 60)
    await set_percent(a, 60, approval=await approval_to_promote(a))
    assert await share(a) == 60


async def test_an_approval_is_spent_by_whichever_uses_it_first(a):
    await unapproved_candidate(a)
    approval = await approval_to_promote(a)
    assert (await promote(a, approval)).state == "active"
    assert (await row(a, approval)).status == "consumed"


async def test_lowering_and_abandoning_take_one_person(a):
    await unapproved_candidate(a, 40)
    assert (await set_percent(a, 5)).rollout_percent == 5
    assert (await set_percent(a, 5)).rollout_percent == 5  # the same share is not a raise
    await abandon(a)
    assert (await a.lifecycle.scoped(issue_scope(ALPHA)).state(ALPHA)).candidate is None


async def test_a_shadow_candidate_is_raised_by_one_person(a):
    await unapproved_candidate(a, 10, "shadow")
    assert (await set_percent(a, 90)).rollout_percent == 90


async def test_a_candidate_published_under_an_approval_is_raised_by_one_person_who_tells_the_admins(
    a,
):
    await save(a)
    await publish(a)
    needs_approval(a)
    await save(a, "r2", if_match="*")
    await publish(a, "enforce", 10, approval=await approve(a, await request(a)))
    a.alerts.alerts.clear()
    await set_percent(a, 50)
    (alert,) = a.alerts.alerts
    assert (alert.kind, alert.reason) == (ALERT_APPROVED_VERSION_CHANGE, "set_percent")


async def test_a_tenant_that_takes_one_person_raises_it_without_an_approval(a):
    await save(a)
    await publish(a)
    await save(a, "r2", if_match="*")
    await publish(a, "enforce", 10)
    assert (await set_percent(a, 70)).rollout_percent == 70
    assert a.alerts.alerts == []


async def test_the_one_who_approved_it_cannot_raise_the_share_with_it(a):
    await unapproved_candidate(a)
    approval = await approval_to_promote(a)  # alice asked, bob approved
    with pytest.raises(ApproverPublishError):
        await set_percent(a, 50, principal=BOB, approval=approval)
    assert (await row(a, approval)).status == "approved" and await share(a) == 10
    assert (await set_percent(a, 50, principal=ALICE, approval=approval)).rollout_percent == 50


async def test_an_approval_for_something_else_does_not_do(a):
    await unapproved_candidate(a)
    for_a_draft = await approve(a, await request(a))  # a publish approval
    with pytest.raises(ApprovalStaleError):
        await set_percent(a, 50, approval=for_a_draft)
    assert await share(a) == 10 and (await row(a, for_a_draft)).status == "approved"


async def test_an_approval_for_another_candidate_does_not_do(a):
    await unapproved_candidate(a)
    old = await approval_to_promote(a)  # for v2
    await abandon(a)
    needs_approval(a, tier="standard")
    await save(a, "r3", if_match="*")
    await publish(a, "enforce", 10)  # v3, again while the tenant took one person
    needs_approval(a)
    with pytest.raises(ApprovalStaleError):
        await set_percent(a, 50, approval=old)
    assert (await row(a, old)).status == "approved" and await share(a) == 10
    await set_percent(a, 50, approval=await approval_to_promote(a))  # one for v3 does


async def test_the_tier_of_today_is_checked_before_the_approval_is_read(a):
    """The codes a publish would get come first, and the approval is still good."""
    a.catalog._tier_packs = {"regulated": frozenset({"claims"})}
    await unapproved_candidate(a)
    approval = await approval_to_promote(a)
    with pytest.raises(DraftInvalidError):
        await set_percent(a, 50, approval=approval)
    assert (await row(a, approval)).status == "approved" and await share(a) == 10


async def test_a_write_that_fails_gives_the_approval_back(a, monkeypatch):
    await unapproved_candidate(a)
    approval = await approval_to_promote(a)

    async def moved(self, *args, **kwargs):
        raise StateConflictError()

    monkeypatch.setattr(_ScopedMemoryLifecycle, "_set_percent", moved)
    with pytest.raises(StateConflictError):
        await set_percent(a, 50, approval=approval)
    assert (await row(a, approval)).status == "approved" and await share(a) == 10
    monkeypatch.undo()
    assert (await set_percent(a, 50, approval=approval)).rollout_percent == 50


async def test_without_an_approval_service_it_is_refused(a):
    await unapproved_candidate(a)
    a.publisher._approvals = None
    with pytest.raises(ShareNeedsApprovalError):
        await set_percent(a, 50)


async def test_the_request_is_checked(a):
    await unapproved_candidate(a)
    d = await a.decide(ALICE, "PATCH", "/v1/tenants/{tid}/guardrails/candidate", ALPHA)
    for body in (
        b'{"rollout_percent": 50, "force": true}',
        b'{"approval_id": "apr_x"}',
        b'{"rollout_percent": 50, "approval_id": "nope"}',
        b'{"rollout_percent": 50, "approval_id": 5}',
    ):
        with pytest.raises(DraftInvalidError):
            await a.publisher.set_percent(d, ALICE, body)
    assert await share(a) == 10
