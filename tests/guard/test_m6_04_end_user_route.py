"""M6-04 step 5: ``GET …/guardrails/run-store``, what the validation of a draft says of the hold,
and the alert when the record of the end users' windows begins again."""

from __future__ import annotations

import json

import pytest
from guard_fixtures import ALPHA
from test_m6_04_end_user import HOUR, UserHarness, pay, per_user_calls, per_user_total
from test_m6_04_run_limits import limited
from test_signed_context import NOW

from guardrail_engine.admin.agent_profiles import _end_user_hold
from guardrail_engine.admin.run_store import (
    GET,
    RunStoreService,
    longest_window_hours,
)
from guardrail_engine.admin.service import DecisionError
from guardrail_engine.authz.authorizer import Authorizer, InMemoryAuthzAudit
from guardrail_engine.authz.model import Principal, Role
from guardrail_engine.gateway.sinks import ALERT_RUN_RECORD_RESET, AlertSeverity
from guardrail_engine.policy import parse_bundle

VIEWER = Principal("vic", ALPHA, frozenset({Role.VIEWER}), False, "https://idp.test.invalid/")


async def decision(tenant=ALPHA):
    got = await Authorizer(InMemoryAuthzAudit()).authorize(VIEWER, *GET, tenant_id=tenant)
    assert got.allowed, got.reason
    return got


def service(h, *, key_since=None, clock=None):
    async def record_since():
        return await h.ledger.record_since()

    async def key():
        return key_since

    return RunStoreService(
        h.env.store,
        record_since=record_since,
        key_since=None if key_since is None else key,
        clock=clock or (lambda: h.store._clock.now),
    )


async def test_the_route_says_when_the_record_began_and_when_the_windows_are_whole():
    async with UserHarness(per_user_total(window=24), record_age=HOUR) as h:
        found = await service(h).status(await decision())
    assert found.record_complete_since == int(NOW) - HOUR
    assert found.held_until == int(NOW) - HOUR + 24 * HOUR + 30
    assert found.longest_window_hours == 24


async def test_it_is_null_when_nothing_is_held_now():
    async with UserHarness(per_user_total(window=24), record_age=3 * 86_400) as h:
        found = await service(h).status(await decision())
    assert found.held_until is None and found.record_complete_since == int(NOW) - 3 * 86_400


async def test_the_longest_window_of_the_tenants_active_version_decides():
    limits = {**per_user_total(window=2), **per_user_calls(block=5, window=100)}
    async with UserHarness(limits, record_age=HOUR) as h:
        found = await service(h).status(await decision())
    assert found.longest_window_hours == 100
    assert found.held_until == int(NOW) - HOUR + 100 * HOUR + 30


async def test_a_change_of_the_end_user_key_moves_the_start_later_than_the_stores():
    async with UserHarness(per_user_total(window=24), record_age=3 * 86_400) as h:
        found = await service(h, key_since=int(NOW) - 600).status(await decision())
    assert found.record_complete_since == int(NOW) - 600
    assert found.held_until == int(NOW) - 600 + 24 * HOUR + 30


async def test_a_key_changed_before_the_store_began_adds_nothing():
    async with UserHarness(per_user_total(window=24), record_age=HOUR) as h:
        found = await service(h, key_since=int(NOW) - 5 * 86_400).status(await decision())
    assert found.record_complete_since == int(NOW) - HOUR


async def test_a_tenant_with_no_such_limit_has_no_hold_to_show():
    async with UserHarness({"money_calls": {"mode": "enforce", "block_above": 9}}) as h:
        found = await service(h).status(await decision())
    assert found.held_until is None and found.longest_window_hours is None
    assert found.record_complete_since is not None


async def test_a_store_that_cant_be_read_shows_no_start():
    async with UserHarness(per_user_total(window=24)) as h:
        h.store.failing = frozenset({"snapshot"})
        found = await service(h).status(await decision())
    assert (found.record_complete_since, found.held_until) == (None, None)


async def test_the_answer_names_no_amount_no_person_and_no_pseudonym():
    async with UserHarness(per_user_total(window=24), record_age=HOUR) as h:
        await pay(h, 10)
        found = await service(h).status(await decision())
        shown = json.dumps(found.__dict__ if hasattr(found, "__dict__") else str(found))
        text = repr(found)
    assert "1" * 32 not in text + shown and "EUR" not in text


async def test_it_wants_a_decision_made_for_it():
    async with UserHarness(per_user_total(window=24)) as h:
        wrong = await Authorizer(InMemoryAuthzAudit()).authorize(
            VIEWER, "GET", "/v1/tenants/{tid}/guardrails/versions", tenant_id=ALPHA
        )
        with pytest.raises(DecisionError):
            await service(h).status(wrong)


def test_the_longest_window_reads_the_tenants_and_every_profiles_limits():
    document = limited({**per_user_total(window=3)})
    assert longest_window_hours(parse_bundle(document).bundle) == 3
    document = limited({"money_calls": {"mode": "enforce", "block_above": 9}})
    assert longest_window_hours(parse_bundle(document).bundle) is None
    document = limited(
        {"total_per_user": {"mode": "log", "currencies": {"EUR": {"block_above": 1}}}}
    )
    assert longest_window_hours(parse_bundle(document).bundle) == 24  # the default


# --------------------------------------------------------------------------- the warning


def test_the_validation_of_a_draft_says_what_a_hold_would_cost_and_for_how_long():
    document = limited({**per_user_total(window=72), "on_missing_run": "escalate"})
    [warning] = _end_user_hold(parse_bundle(document).bundle)
    assert "72 hours" in warning and "sent to a person" in warning and "run__user_window" in warning
    refused = limited(per_user_total(window=24))
    [other] = _end_user_hold(parse_bundle(refused).bundle)
    assert "24 hours" in other and "refused" in other
    assert _end_user_hold(parse_bundle(limited(None)).bundle) == []


# --------------------------------------------------------------------------- the alert


class Sink:
    def __init__(self) -> None:
        self.alerts = []

    def emit(self, alert) -> None:
        self.alerts.append(alert)


async def test_a_copy_alerts_once_for_the_record_it_first_sees_and_again_when_it_moves():
    async with UserHarness(per_user_total(window=24), record_age=HOUR) as h:
        sink = Sink()
        h.env.service._alert_sink = sink
        await pay(h, 10)
        await pay(h, 10)
        await _drained(h)
        assert [a.kind for a in sink.alerts] == [ALERT_RUN_RECORD_RESET]
        first = sink.alerts[0]
        assert (first.severity, first.reason, first.tenant_id) == (
            AlertSeverity.WARNING,
            "store",
            "",
        )
        assert "24 h" in first.message and "Tell the tenants" in first.message
        h.store._since = NOW - 30  # the store began its record again
        await pay(h, 10, run=h.new_run())
        await _drained(h)
        assert [a.reason for a in sink.alerts] == ["store", "store"]


async def test_a_change_of_the_end_user_key_alerts_with_its_own_reason():
    async with UserHarness(per_user_total(window=24)) as h:
        sink = Sink()
        h.env.service._alert_sink = sink
        await pay(h, 10)
        h.key_since = int(NOW) - 5
        await pay(h, 10, run=h.new_run())
        await _drained(h)
        await pay(h, 10, run=h.new_run())  # the same time again: nothing new
        await _drained(h)
    assert [a.reason for a in sink.alerts] == ["store", "end_user_key"]


async def test_a_key_that_was_never_changed_alerts_for_nothing():
    async with UserHarness(per_user_total(window=24)) as h:
        sink = Sink()
        h.env.service._alert_sink = sink
        h.key_since = 0
        await pay(h, 10)
        await _drained(h)
    assert "end_user_key" not in [a.reason for a in sink.alerts]


async def test_a_sink_that_fails_doesnt_fail_the_check():
    class Broken:
        def emit(self, alert):
            raise RuntimeError("sink down")

    async with UserHarness(per_user_total(window=24)) as h:
        h.env.service._alert_sink = Broken()
        verdict = await pay(h, 10)
        await _drained(h)
    assert verdict.decision.value == "allow"


async def _drained(h) -> None:
    import asyncio

    await asyncio.sleep(0.05)
