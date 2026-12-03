"""M8-06: the decision record names the agent profile that judged, the audit query filters by
it, and checks that named no agent can be counted. In memory; the same on Postgres is in
``tests/store/test_m4_07_decision_records_postgres.py``."""

from __future__ import annotations

from datetime import timedelta

import pytest
from audit_records import ACME, NOW, OTHER, make_record

from guardrail_engine.audit.query import BadParameterError, parse_query, present
from guardrail_engine.audit.store import InMemoryDecisionRecords
from guardrail_engine.tenant_scope import issue_scope

AGENT = "ag_claims0001"


def judged(profile=None, agent=AGENT, tenant=ACME, ts=NOW):
    return make_record(tenant, ts).model_copy(update={"agent_id": agent, "agent_profile": profile})


async def test_the_query_filters_by_profile_and_shows_it():
    store = InMemoryDecisionRecords()
    await store.append_many([judged("narrow"), judged("wide"), judged(), judged(agent=None)])
    query = parse_query({"agent_profile": "narrow"}, NOW + timedelta(minutes=1))
    [found] = await store.page(issue_scope(ACME), query.flt, query.limit, None)
    assert present(found.record, frozenset())["agent_profile"] == "narrow"
    every = parse_query({}, NOW + timedelta(minutes=1))
    shown = [
        present(d.record, frozenset())["agent_profile"]
        for d in await store.page(issue_scope(ACME), every.flt, every.limit, None)
    ]
    assert sorted(shown, key=str) == [None, None, "narrow", "wide"]


def test_a_record_written_before_profiles_shows_none():
    record = judged().model_dump(mode="json")
    del record["agent_profile"]
    assert present(record, frozenset())["agent_profile"] is None


@pytest.mark.parametrize("value", ["Narrow", "a-b", "ag_claims0001 ", "a" * 65, ""])
def test_a_profile_filter_has_to_be_a_profiles_name(value):
    with pytest.raises(BadParameterError) as why:
        parse_query({"agent_profile": value}, NOW)
    assert why.value.field == "agent_profile"


async def test_checks_that_named_no_agent_are_counted_for_one_tenant_from_a_time_up_to_a_most():
    store = InMemoryDecisionRecords()
    await store.append_many(
        [judged(agent=None, ts=NOW - timedelta(hours=h)) for h in range(4)]
        + [judged(ts=NOW), judged(agent=None, tenant=OTHER), judged(agent=None, tenant=None)]
    )
    scope = issue_scope(ACME)
    assert await store.count_without_agent(scope, NOW - timedelta(days=1), 100) == 4
    assert await store.count_without_agent(scope, NOW - timedelta(hours=2), 100) == 3
    assert await store.count_without_agent(scope, NOW - timedelta(days=1), 2) == 2
    assert await store.count_without_agent(scope, NOW + timedelta(seconds=1), 100) == 0
