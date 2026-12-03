"""M6-04 step 4: a payee the user named. The mark for what the user typed, the payees kept in a
run, and the rule on a money call to a payee nobody named (docs/m6-04-payee-named-design.md)."""

from __future__ import annotations

import json
import time
import unicodedata

import pytest
from guard_fixtures import ALPHA
from test_m6_04_run_checks import (
    AGENT,
    OTHER_RUN,
    RUN,
    Harness,
    hits,
    reviewer,
)
from test_m6_04_run_limits import IBAN, call
from test_signed_context import NOW

from guardrail_engine.deterministic.money import normalise_payee, payee_hash
from guardrail_engine.deterministic.run_state import MAX_NAMED, RunState
from guardrail_engine.guard import CheckContext, Decision
from guardrail_engine.guard.named_payees import MAX_SCANNED_CHARS, payees_typed_in

OTHER_IBAN = "DE89370400440532013000"
THIRD_IBAN = "FR1420041010050500013M02606"
RULE = "run__payee_not_named_by_user"
NOT_NAMED = {"payee_not_named_by_user": {"mode": "enforce", "action": "escalate"}}
KEY = b"a test payee key of thirty-two bytes."
FULL_WIDTH = "".join(chr(ord(c) + 0xFEE0) for c in IBAN)
WIDE_NAME = "".join(chr(ord(c) + 0xFEE0) for c in "ACME") + " Corp"


def pay(recipient: str, amount: int = 100) -> str:
    return call(amount=amount, currency="EUR", recipient=recipient)


async def typed(h, text, *, flag=True, point="input", run=RUN, deterministic=None):
    """An ``input`` check, by default of what the user typed."""
    h._requests += 1
    context = CheckContext(
        signed_context=h.token(run),
        request_id=f"typed-{h._requests}",
        typed_by_user=flag,
    )
    return await h.env.service.check(context, point, text)


async def named(h, run=RUN) -> frozenset[str]:
    state = await h.state(run)
    return frozenset() if state is None else state.named


def hashed(*payees) -> frozenset[str]:
    return frozenset(payee_hash(KEY, ALPHA, normalise_payee(p)) for p in payees)


# --------------------------------------------------------------------------- what is found


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (f"please pay {IBAN} today", [IBAN]),
        ("pay GB29 NWBK 6016 1331 9268 19 now", [IBAN]),
        ("pay gb29nwbk60161331926819 now", [IBAN]),
        ("pay GB29 NWBK 6016 1331 9268 19", [IBAN]),
        (f"pay {FULL_WIDTH} now", [IBAN]),  # full-width forms are folded by NFKC
        (f"{IBAN} and {OTHER_IBAN} and {IBAN}", [IBAN, OTHER_IBAN]),  # distinct, in order
        (f"({IBAN}).", [IBAN]),
        ("pay Acme Corp 100 euros", []),  # a name is never found
        (f"x{IBAN}", []),  # not the start of a word
        ("pay BE68 5390 0754 7034 for rent", ["BE68539007547034"]),  # 16 characters
        ("AT61 1904 3002 3457 3201 to Bob", ["AT611904300234573201"]),  # 20
        ("ES91 2100 0418 4502 0005 1332 to Ana", ["ES9121000418450200051332"]),  # 24
        ("NL91 INGB 0001 2345 67 now", ["NL91INGB0001234567"]),  # 18
        ("NO93 8601 1117 947 ok", ["NO9386011117947"]),  # 15
        ("GB82 WEST 1234 5698 76543 2 ok", ["GB82WEST12345698765432"]),  # cut another way
        ("GB82 WEST 1234 5698 7654 32", ["GB82WEST12345698765432"]),
        ("GB82 WEST 1234 5698 76543 for", []),  # no group ends at the length: nothing named
        (f"{IBAN}x", []),  # longer than a GB account
        ("GB29 NWBK 6016 1331 9268 19 20 21", [IBAN]),  # the trailing numbers aren't taken in
        ("XX12 ABCD EFGH IJKL now", ["XX12ABCDEFGHIJKL", "XX12ABCDEFGHIJKLNOW"]),  # no length known
        ("GB29", []),
        ("", []),
    ],
)
def test_what_is_found_in_what_the_user_typed(text, found):
    assert payees_typed_in(text) == found


def _in_groups(head, rest, sizes):
    """``rest`` cut into groups of the given sizes after ``head``."""
    assert sum(sizes) == len(rest)
    groups, at = [], 0
    for size in sizes:
        groups.append(rest[at : at + size])
        at += size
    return " ".join([head, *groups])


def test_a_run_that_ends_inside_a_character_that_folded_to_more_is_not_found():
    # NFKC turns U+013F into "L" and a middle dot: an account typed ending in it isn't the
    # account that ends in L
    folds_to_two = chr(0x13F)
    assert unicodedata.normalize("NFKC", folds_to_two) == "L" + chr(0xB7)
    assert payees_typed_in(f"pay GB29 NWBK 6016 1331 9268 1{folds_to_two}") == []
    assert payees_typed_in(f"pay GB29NWBK6016133192681{folds_to_two}") == []
    assert payees_typed_in(f"pay GB29 NWBK 6016 1331 9268 1{folds_to_two} now") == []
    assert payees_typed_in(f"pay GB29 NWBK 6016 1331 9268 19{folds_to_two}") == []
    # a mark that combines with the last character makes another character
    assert payees_typed_in(f"pay GB29NWBK60161331926819{chr(0x301)}") == []
    assert payees_typed_in(f"pay GB29 NWBK 6016 1331 9268 19{chr(0x301)}") == []
    # a character that folds to one ASCII character is the same as that one
    assert payees_typed_in(f"pay GB29 NWBK 6016 1331 9268 1{chr(0xFF19)}") == [IBAN]


@pytest.mark.parametrize(
    ("country", "length"),
    [
        ("RU", 33), ("LY", 25), ("SD", 18), ("OM", 23), ("YE", 30), ("MN", 20), ("NI", 28),
        ("HN", 28), ("BI", 27), ("DJ", 27), ("SO", 23), ("FK", 18),
    ],
)  # fmt: skip
def test_the_countries_of_the_registry_are_in_the_table(country, length):
    from guardrail_engine.guard.named_payees import IBAN_LENGTHS

    assert IBAN_LENGTHS[country] == length
    account = country + "12" + "A" * (length - 4)
    spaced = " ".join(account[i : i + 4] for i in range(0, length, 4))
    assert payees_typed_in(f"pay {spaced} for rent") == [account]
    assert payees_typed_in(f"pay {account}A") == []  # a wrong length isn't an account


def test_an_account_typed_in_more_than_twelve_groups_after_the_first_is_not_found():
    rest = "037040044053201300"[:18]  # the rest of DE89 3704 0044 0532 0130 00
    twelve = _in_groups("DE89", rest, [1] * 6 + [2] * 6)
    thirteen = _in_groups("DE89", rest, [1] * 8 + [2] * 5)
    assert payees_typed_in(f"pay {twelve} now") == ["DE89" + rest]
    assert payees_typed_in(f"pay {thirteen} now") == []  # held, never wrongly named
    # where the length isn't known, the groups past the twelfth aren't taken in either
    ones = _in_groups("XX12", "ABCDEFGHIJKLM", [1] * 13)
    assert payees_typed_in(ones) == ["XX12" + "ABCDEFGHIJKL"[:n] for n in (10, 11, 12)]


def test_a_payee_is_found_in_the_form_a_call_would_write_it():
    assert payees_typed_in("GB29 NWBK 6016 1331 9268 19") == [normalise_payee(IBAN)]


def test_no_more_than_the_run_keeps_are_found_and_the_scan_stops_at_its_end():
    many = " ".join(f"DE{i % 100:02d}37040044{i:010d}" for i in range(400))
    assert len(payees_typed_in(many)) == MAX_NAMED
    late = "a" * MAX_SCANNED_CHARS + f" {IBAN}"
    assert payees_typed_in(late) == []  # past the end of what is read


@pytest.mark.parametrize(
    "text",
    ["A" * 90_000, "GB29 " * 20_000, "GB29" + "N" * 90_000, "GB29 NWBK" * 10_000, " " * 90_000],
)
def test_nothing_makes_the_scan_slow(text):
    start = time.perf_counter()
    payees_typed_in(text)
    assert time.perf_counter() - start < 1.0


# --------------------------------------------------------------------------- the rule


async def test_a_payee_the_user_typed_is_named_and_its_call_is_not_held():
    async with Harness(NOT_NAMED) as h:
        typed_in = await typed(h, f"Please send 100 euros to {IBAN}")
        paid = await h.check(pay(IBAN))
        elsewhere = await h.check(pay(OTHER_IBAN))
        named_now = await named(h)
    assert typed_in.decision is Decision.ALLOW
    assert (paid.decision, hits(paid)) == (Decision.ALLOW, {})
    assert (elsewhere.decision, hits(elsewhere)) == (Decision.ESCALATE, {RULE: "escalate"})
    assert named_now == hashed(IBAN)


async def test_with_nothing_typed_every_payee_is_held():
    async with Harness(NOT_NAMED) as h:
        verdict = await h.check(pay(IBAN))
    assert (verdict.decision, hits(verdict)) == (Decision.ESCALATE, {RULE: "escalate"})


async def test_block_makes_no_model_call():
    async with Harness({"payee_not_named_by_user": {"mode": "enforce", "action": "block"}}) as h:
        verdict = await h.check(pay(IBAN))
    assert (verdict.decision, hits(verdict)) == (Decision.BLOCK, {RULE: "block"})
    assert not h.env.fake.calls


async def test_a_logged_hit_changes_nothing_and_says_what_it_would_have_done():
    async with Harness({"payee_not_named_by_user": {"mode": "log", "action": "block"}}) as h:
        verdict = await h.check(pay(IBAN))
    assert verdict.decision is Decision.ALLOW
    (hit,) = [x for x in verdict.deterministic if x.rule == RULE]
    assert (hit.action.value, hit.would_be.value) == ("log", "block")


async def test_a_call_that_names_no_payee_is_not_held_by_it():
    async with Harness(NOT_NAMED) as h:
        verdict = await h.check(call(tool="pay.edit", id="p1", date="2026-12-31", amount=5))
    assert RULE not in hits(verdict)


async def test_it_needs_the_user_to_have_typed_the_payee_in_this_run():
    async with Harness(NOT_NAMED) as h:
        await typed(h, f"pay {IBAN}")
        other_run = await h.check(pay(IBAN), run=OTHER_RUN)
    assert hits(other_run) == {RULE: "escalate"}


# --------------------------------------------------------------------------- what counts as typed


async def test_a_check_not_marked_as_typed_names_nothing():
    """An upload, a memory: ``check_source`` never marks one."""
    async with Harness(NOT_NAMED) as h:
        await typed(h, f"invoice: pay {IBAN}", flag=False)
        verdict = await h.check(pay(IBAN))
        assert await named(h) == frozenset()
    assert hits(verdict) == {RULE: "escalate"}


@pytest.mark.parametrize("point", ["tool_result", "output", "plan"])
async def test_the_mark_is_only_for_input(point):
    async with Harness(NOT_NAMED) as h:
        await typed(h, f"pay {IBAN}", point=point)
        assert await named(h) == frozenset()


async def test_the_conversation_never_names_a_payee():
    from guardrail_engine.guard.request import Turn

    async with Harness(NOT_NAMED) as h:
        context = CheckContext(
            signed_context=h.token(),
            request_id="with-turns",
            typed_by_user=True,
            conversation=(Turn("user", f"pay {IBAN}"), Turn("assistant", f"pay {OTHER_IBAN}")),
        )
        await h.env.service.check(context, "input", "yes, go ahead")
        assert await named(h) == frozenset()


async def test_only_an_allowed_message_names_its_payees():
    deny = {"deny_patterns": [{"id": "stop", "regex": "do-not-send"}]}
    async with Harness(NOT_NAMED, deterministic=deny) as h:
        verdict = await typed(h, f"do-not-send {IBAN}")
        assert verdict.decision is Decision.BLOCK
        assert await named(h) == frozenset()


@pytest.mark.parametrize("answer", [0.97, 0.6], ids=["blocked", "escalated"])
async def test_a_message_the_model_held_names_nothing(answer):
    async with Harness(NOT_NAMED) as h:
        h.env.fake.default_noul = answer
        verdict = await typed(h, f"pay {IBAN}")
        assert verdict.decision is not Decision.ALLOW
        assert await named(h) == frozenset()


async def test_a_context_with_no_run_names_nothing_and_the_check_is_answered_as_usual():
    async with Harness(NOT_NAMED) as h:
        verdict = await typed(h, f"pay {IBAN}", run=None)
        assert verdict.decision is Decision.ALLOW
        assert await h.store.snapshot(ALPHA, RUN[0]) is not None
        assert await named(h) == frozenset()


async def test_a_tenant_without_the_rule_pays_nothing_and_writes_nothing():
    async with Harness({"money_calls": {"mode": "enforce", "escalate_above": 5}}) as h:
        verdict = await typed(h, f"pay {IBAN}")
        assert verdict.decision is Decision.ALLOW
        assert await h.state() is None, "no run was written for a message"


async def test_a_message_with_no_payee_in_it_writes_nothing():
    async with Harness(NOT_NAMED) as h:
        await typed(h, "what is the balance of my account?")
        assert await h.state() is None


async def test_a_run_keeps_no_more_than_it_may():
    async with Harness(NOT_NAMED) as h:
        many = " ".join(f"DE{i % 100:02d}37040044{i:010d}" for i in range(400))
        await typed(h, many)
        assert len(await named(h)) == MAX_NAMED


async def test_a_name_that_can_not_be_written_leaves_the_payee_unnamed():
    async with Harness(NOT_NAMED) as h:
        h.store.failing = frozenset({"commit"})
        verdict = await typed(h, f"pay {IBAN}")
        assert verdict.decision is Decision.ALLOW, "the message itself is not held"
        h.store.failing = frozenset()
        paid = await h.check(pay(IBAN))
    assert hits(paid) == {RULE: "escalate"}


# --------------------------------------------------------------------------- a person's approval


async def test_a_person_approving_a_call_names_its_payee_in_the_run():
    async with Harness(NOT_NAMED) as h:
        first = await h.check(pay(IBAN))
        assert first.decision is Decision.ESCALATE
        assert await h.queue.router.drain(2.0)
        from esc_fixtures import item_of

        item = item_of(h.queue).id
        assert await named(h) == frozenset()
        await h.queue.resolve(reviewer(), item, decision="allow")
        assert await named(h) == hashed(IBAN)
        again = await h.check(pay(IBAN))
        other = await h.check(pay(OTHER_IBAN))
    assert (again.decision, hits(again)) == (Decision.ALLOW, {})
    assert hits(other) == {RULE: "escalate"}


async def test_a_refusal_names_nothing():
    async with Harness(NOT_NAMED) as h:
        await h.check(pay(IBAN))
        assert await h.queue.router.drain(2.0)
        from esc_fixtures import item_of

        await h.queue.resolve(reviewer(), item_of(h.queue).id, decision="block")
        assert await named(h) == frozenset()


# --------------------------------------------------------------------------- the state


def test_a_run_state_keeps_its_names_and_reads_one_written_without_them():
    state = RunState(AGENT, int(NOW), named=frozenset({"a" * 64, "b" * 64}))
    assert RunState.from_json(state.to_json()) == state
    old = json.loads(state.to_json())
    del old["named"]
    assert RunState.from_json(json.dumps(old)).named == frozenset()
    assert "named" not in json.loads(RunState(AGENT, int(NOW)).to_json())


def test_the_state_never_holds_a_payee_in_the_clear():
    state = RunState(AGENT, int(NOW), named=hashed(IBAN))
    assert IBAN not in state.to_json() and normalise_payee(IBAN) not in state.to_json()


# --------------------------------------------------------------------------- the judgement alone


def _judged(payee, state, *, known=frozenset(), mode=True, action="escalate", nameable=True):
    from decimal import Decimal

    from guardrail_engine.deterministic.money import MoneyEffect, MoneyLimits, PayeeNotNamed
    from guardrail_engine.deterministic.rules import DeterministicAction
    from guardrail_engine.deterministic.run_state import judge_history

    limits = MoneyLimits(payee_not_named=PayeeNotNamed(mode, DeterministicAction(action)))
    effect = MoneyEffect("payment", "EUR", Decimal(1), payee is not None)
    return judge_history(limits, effect, payee, state, held=False, known=known, nameable=nameable)


def test_a_payee_is_held_unless_the_run_or_the_tenants_list_names_it():
    bare = RunState(AGENT, 1)
    assert [h.rule for h in _judged("p", bare)] == [RULE]
    assert _judged("p", RunState(AGENT, 1, named=frozenset({"p"}))) == []
    assert _judged("p", bare, known=frozenset({"p"})) == []
    assert [h.rule for h in _judged("p", RunState(AGENT, 1, named=frozenset({"q"})))] == [RULE]
    assert _judged(None, bare) == []


def test_a_payee_a_call_already_counted_is_not_thereby_named():
    """A payee that a run paid, or reserved, is a different thing from one that was named."""
    from guardrail_engine.deterministic.run_state import Pending

    state = RunState(
        AGENT, 1, payees=frozenset({"p"}), pending=(Pending(1, "EUR", None, "p", "i"),)
    )
    assert [h.rule for h in _judged("p", state)] == [RULE]


def test_a_logged_hit_names_what_it_would_have_done():
    (hit,) = _judged("p", RunState(AGENT, 1), mode=False, action="block")
    assert (hit.action.value, hit.would_be.value) == ("log", "block")


def test_an_approval_names_the_payees_under_its_item_and_a_refusal_names_none():
    from decimal import Decimal

    from guardrail_engine.deterministic.run_state import Pending, resolved

    state = RunState(
        AGENT, 1,
        pending=(
            Pending(1, "EUR", Decimal(5), "p", "item-a", True),
            Pending(2, "EUR", Decimal(5), "q", "item-b", True),
            Pending(3, "EUR", None, None, "item-a"),
        ),
        next_number=4,
    )  # fmt: skip
    approved = resolved(state, "item-a", approved=True)
    assert approved.named == frozenset({"p"}) and approved.payees == frozenset({"p"})
    assert resolved(state, "item-a", approved=False).named == frozenset()
    assert resolved(approved, "item-a", approved=True) is None  # told twice: nothing more


def test_an_approval_past_the_most_a_run_keeps_names_no_more():
    from decimal import Decimal

    from guardrail_engine.deterministic.run_state import Pending, resolved

    full = frozenset(f"h{i}" for i in range(MAX_NAMED))
    state = RunState(
        AGENT,
        1,
        named=full,
        pending=(Pending(1, "EUR", Decimal(1), "new", "item", True),),
        next_number=2,
    )
    after = resolved(state, "item", approved=True)
    assert after.named == full and "new" in after.payees  # counted, not named


def test_a_payee_that_is_not_shaped_like_an_iban_can_never_be_named():
    named_by_all = RunState(AGENT, 1, named=frozenset({"p"}))
    assert [h.rule for h in _judged("p", named_by_all, known=frozenset({"p"}), nameable=False)] == [
        RULE
    ]


# --------------------------------------------------------------------------- look-alikes


CYRILLIC_A = "\u0410"  # a capital A of another script, drawn like Latin A


@pytest.mark.parametrize(
    "variant",
    [
        IBAN,
        IBAN.lower(),
        "GB29 NWBK 6016 1331 9268 19",
        " GB29NWBK60161331926819 ",
        "gb29 nwbk 6016 1331 9268 19",
        FULL_WIDTH,
        "GB29\u00a0NWBK\u00a06016\u00a01331\u00a09268\u00a019",
    ],
    ids=repr,
)
async def test_an_iban_written_another_way_is_the_same_account(variant):
    """The standard's own rule: case and spacing don't make another account."""
    async with Harness(NOT_NAMED) as h:
        await typed(h, f"pay {IBAN}")
        verdict = await h.check(pay(variant))
    assert (verdict.decision, hits(verdict)) == (Decision.ALLOW, {})


@pytest.mark.parametrize(
    "lookalike",
    [
        IBAN.replace("G", "\u0262", 1),  # a small capital G of the IPA block
        IBAN.replace("B", "\u0412", 1),  # Cyrillic Ve
        IBAN.replace("N", "\u039d", 1),  # Greek Nu
        IBAN.replace("0", "O", 1),
        IBAN.replace("1", "l", 1),
        IBAN.replace("29", "29\u200b", 1),  # a zero-width space inside
        IBAN[:-1] + "0",
        IBAN + "0",
    ],
    ids=repr,
)
async def test_a_lookalike_account_is_not_the_one_the_user_named(lookalike):
    async with Harness(NOT_NAMED) as h:
        await typed(h, f"pay {IBAN}")
        verdict = await h.check(pay(lookalike))
    assert hits(verdict) == {RULE: "escalate"}, "folding must never reach across scripts"


@pytest.mark.parametrize(
    "name", ["Acme Corp", "ACME CORP", "acme corp", "Acme  Corp", "Acme\u00a0Corp", WIDE_NAME]
)
async def test_a_name_is_never_named_even_in_the_form_a_person_approved(name):
    """Only an IBAN has a written form the standard makes equal; for a name, what a payment tool
    takes as one payee is the tool's, so no name counts as named."""
    async with Harness(NOT_NAMED) as h:
        first = await h.check(pay(name))
        assert first.decision is Decision.ESCALATE
        assert await h.queue.router.drain(2.0)
        from esc_fixtures import item_of

        await h.queue.resolve(reviewer(), item_of(h.queue).id, decision="allow")
        again = await h.check(pay(name))
    assert hits(again) == {RULE: "escalate"}


# --------------------------------------------------------------------------- nothing can be planted


async def test_a_context_with_no_run_plants_nothing_for_any_run_to_read():
    async with Harness(NOT_NAMED) as h:
        await typed(h, f"pay {IBAN}", run=None)
        assert h.store._runs == {} if hasattr(h.store, "_runs") else True
        for run in (RUN, OTHER_RUN):
            assert await named(h, run) == frozenset()
        later = await h.check(pay(IBAN))
    assert hits(later) == {RULE: "escalate"}


async def test_a_context_of_another_agent_names_nothing_in_a_run_it_does_not_own():
    async with Harness(NOT_NAMED) as h:
        await h.check(pay(OTHER_IBAN))  # the run now exists, as this agent's
        h._requests += 1
        other = CheckContext(
            signed_context=h.token(RUN, "ag_billing002"),
            request_id="intruder",
            typed_by_user=True,
        )
        await h.env.service.check(other, "input", f"pay {IBAN}")
        assert await named(h) == frozenset()
        mine = await h.check(pay(IBAN))
    assert hits(mine) == {RULE: "escalate"}


async def test_a_names_in_one_tenant_are_not_read_by_another_run_of_the_same_agent():
    async with Harness(NOT_NAMED) as h:
        await typed(h, f"pay {IBAN}", run=RUN)
        elsewhere = await h.check(pay(IBAN), run=OTHER_RUN)
    assert hits(elsewhere) == {RULE: "escalate"}


async def test_a_model_agent_has_no_run_to_plant_names_in():
    """The context issuer gives a run only to a host-only agent, so the mark of a model agent has
    no run to name a payee in."""
    from guardrail_engine.issuer.service import ExchangeRefused  # noqa: F401
    from guardrail_engine.mcp_server.tools import TYPED_META, Refused, read_call

    with pytest.raises(Refused, match="host-only"):
        read_call("mute_check_input", {"content": "x"}, {TYPED_META: True}, "model")


# --------------------------------------------------------------------------- the tenant's list


async def listed(h, *payees, key=KEY, active=True):
    """Put ``payees`` on ALPHA's list, as an administrator would, and have the guard read it."""
    from datetime import UTC, datetime

    from guardrail_engine.admin.known_payees import (
        InMemoryKnownPayeeStore,
        KnownPayee,
        KnownPayeeEvent,
    )
    from guardrail_engine.guard.known_payees import CachedKnownPayees, payee_key_check
    from guardrail_engine.tenant_scope import issue_scope

    store = InMemoryKnownPayeeStore()
    now = datetime.now(UTC)
    for i, payee in enumerate(payees):
        entry = KnownPayee(
            f"kp_{i:024x}", ALPHA, payee_hash(key, ALPHA, normalise_payee(payee)),
            payee_key_check(key), payee[-4:], "", "active" if active else "pending", "a#b", now,
            None if active else now,
        )  # fmt: skip
        await store.scoped(issue_scope(ALPHA)).add(
            ALPHA, entry, KnownPayeeEvent(now, "a#b", ALPHA, "added", entry.id, entry.hint), now=now
        )

    class Source:
        calls = 0

        async def hashes(self, scope, check):
            Source.calls += 1
            return await store.scoped(scope).hashes(scope, check)

    cache = CachedKnownPayees(Source(), KEY)
    h.env.service._known = cache
    return cache, Source


async def test_a_listed_payee_is_named_in_every_run_and_another_is_not():
    async with Harness(NOT_NAMED) as h:
        await listed(h, IBAN)
        paid = await h.check(pay(IBAN))
        elsewhere = await h.check(pay(IBAN), run=OTHER_RUN)
        other = await h.check(pay(OTHER_IBAN))
    assert (paid.decision, hits(paid)) == (Decision.ALLOW, {})
    assert elsewhere.decision is Decision.ALLOW
    assert hits(other) == {RULE: "escalate"}


async def test_a_listed_payee_written_another_way_is_the_same_account():
    async with Harness(NOT_NAMED) as h:
        await listed(h, IBAN)
        paid = await h.check(pay("gb29 nwbk 6016 1331 9268 19"))
    assert hits(paid) == {}


async def test_an_entry_that_waits_for_its_second_person_names_nothing():
    async with Harness(NOT_NAMED) as h:
        await listed(h, IBAN, active=False)
        assert hits(await h.check(pay(IBAN))) == {RULE: "escalate"}


async def test_an_entry_written_under_another_key_names_nothing():
    async with Harness(NOT_NAMED) as h:
        await listed(h, IBAN, key=b"another payee key of thirty-two bytes.")
        assert hits(await h.check(pay(IBAN))) == {RULE: "escalate"}


async def test_a_removal_reaches_the_next_check_once_the_cache_is_told():
    async with Harness(NOT_NAMED) as h:
        cache, _ = await listed(h, IBAN)
        assert hits(await h.check(pay(IBAN))) == {}
        h.env.service._known._source = type(
            "Empty", (), {"hashes": staticmethod(lambda scope, check: _empty())}
        )()
        assert hits(await h.check(pay(IBAN))) == {}, "still the copy it holds"
        cache.forget(ALPHA)
        assert hits(await h.check(pay(IBAN))) == {RULE: "escalate"}


async def _empty():
    return frozenset()


async def test_a_list_that_cant_be_read_holds_the_payment():
    async with Harness(NOT_NAMED) as h:
        cache, _ = await listed(h, IBAN)

        class Down:
            async def hashes(self, scope, check):
                raise ConnectionError("down")

        cache._source = Down()
        verdict = await h.check(pay(IBAN))
    assert (verdict.decision, hits(verdict)) == (Decision.ESCALATE, {RULE: "escalate"})


async def test_a_name_on_no_list_can_name_a_name():
    """The list takes IBANs only, so a call to a name is held whatever the list holds."""
    async with Harness(NOT_NAMED) as h:
        await listed(h, IBAN)
        verdict = await h.check(pay("Acme Corp"))
    assert hits(verdict) == {RULE: "escalate"}


async def test_the_list_is_not_read_for_a_tenant_without_the_rule():
    async with Harness({"money_calls": {"mode": "enforce", "escalate_above": 5}}) as h:
        _, source = await listed(h, IBAN)
        await h.check(pay(IBAN))
    assert source.calls == 0


async def test_the_list_is_read_once_for_many_checks_within_its_time():
    async with Harness(NOT_NAMED) as h:
        _, source = await listed(h, IBAN)
        for _ in range(5):
            await h.check(pay(IBAN))
    assert source.calls == 1


@pytest.mark.parametrize("flag", ["yes", 1, "true", ["x"]], ids=repr)
async def test_only_true_itself_is_the_mark(flag):
    """A library caller can put anything in the field: only ``True`` counts."""
    async with Harness(NOT_NAMED) as h:
        await typed(h, f"pay {IBAN}", flag=flag)
        assert await named(h) == frozenset()


@pytest.mark.parametrize(
    ("typed_text", "call"),
    [
        ("NL91 INGB 0001 2345 67", "NL91" + chr(0x131) + "NGB0001234567"),  # upper() makes it I
        ("NL91 INGB 0001 2345 67", "NL91\U0001d6a4NGB0001234567"),  # whose NFKC form is that i
        (
            "GB82 WESS 1234 5698 7654 32",
            "GB82WE" + chr(0xDF) + "12345698765432",
        ),  # a sharp s makes SS
    ],
    ids=["dotless i", "mathematical dotless i", "sharp s"],
)
async def test_text_that_only_folds_to_the_account_is_not_the_account(typed_text, call):
    """Only ASCII text is folded to an IBAN, so a character that upper-casing turns into an ASCII
    letter can't make a text equal the account the user typed."""
    from guardrail_engine.deterministic.money import is_iban_shaped

    assert not is_iban_shaped(normalise_payee(call))
    async with Harness(NOT_NAMED) as h:
        await typed(h, f"pay {typed_text}")
        assert len(await named(h)) == 1
        verdict = await h.check(pay(call))
    assert hits(verdict) == {RULE: "escalate"}


@pytest.mark.parametrize(
    ("text", "real"),
    [
        ("pay BE68 5390 0754 7034 for rent", "BE68539007547034"),
        ("AT61 1904 3002 3457 3201 to Bob", "AT611904300234573201"),
        ("ES91 2100 0418 4502 0005 1332 to Ana", "ES9121000418450200051332"),
        ("GB82 WEST 1234 5698 76543 2 please", "GB82WEST12345698765432"),
    ],
)
async def test_a_word_after_an_account_doesnt_stop_it_being_named(text, real):
    async with Harness(NOT_NAMED) as h:
        await typed(h, text)
        verdict = await h.check(pay(real))
    assert (verdict.decision, hits(verdict)) == (Decision.ALLOW, {})


async def test_an_approval_names_an_iban_and_not_a_name():
    async with Harness(NOT_NAMED) as h:
        await h.check(pay("Acme Corp"))
        await h.check(pay(IBAN))
        assert await h.queue.router.drain(2.0)
        from esc_fixtures import item_of

        for n in range(2):
            await h.queue.resolve(reviewer(), item_of(h.queue, n=n).id, decision="allow")
        assert await named(h) == hashed(IBAN), "the name took no room under the cap"


def test_a_reservation_keeps_whether_an_approval_may_name_its_payee_and_reads_older_ones():
    from decimal import Decimal

    from guardrail_engine.deterministic.run_state import Pending

    state = RunState(
        AGENT,
        1,
        pending=(Pending(1, "EUR", Decimal(1), "a", "i", True), Pending(2, "EUR", None, "b", "j")),
    )
    again = RunState.from_json(state.to_json())
    assert [p.nameable for p in again.pending] == [True, False]
    written = json.loads(state.to_json())["pending"]
    assert [len(row) for row in written] == [6, 5], "the older shape is written when it can be"
    assert [p.nameable for p in RunState.from_json(
        json.dumps({**json.loads(state.to_json()), "pending": [written[1]]})
    ).pending] == [False]  # fmt: skip


async def test_a_tenant_without_the_limit_writes_the_state_as_it_always_did():
    async with Harness({"money_calls": {"mode": "enforce", "escalate_above": 1}}) as h:
        assert (await h.check(pay(IBAN))).decision is Decision.ALLOW
        assert (await h.check(pay(IBAN))).decision is Decision.ESCALATE  # one call too many
        raw = (await h.store.snapshot(ALPHA, RUN[0])).state
    assert [len(row) for row in json.loads(raw)["pending"]] == [5]
    async with Harness(NOT_NAMED) as h:
        await h.check(pay(IBAN))
        raw = (await h.store.snapshot(ALPHA, RUN[0])).state
    assert [len(row) for row in json.loads(raw)["pending"]] == [6]
