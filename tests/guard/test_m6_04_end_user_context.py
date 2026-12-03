"""M6-04 step 5: the ``v4`` signed context, a ``v3`` context for a run begun for an end user: the
pseudonym (``eid``) and when the end-user key last changed (``eks``). Offline."""

from __future__ import annotations

import pytest
from guard_fixtures import ALPHA
from test_m8_04_agent_context import AGENT, RUN, forged, payload_of
from test_signed_context import NOW, Kit, refused

from guardrail_engine.guard.signed_context import END_USER_ID_PATTERN, VersionedContextVerifier

PSEUDONYM = "0123456789abcdef0123456789abcdef"
FIELDS = {"tid", "aid", "rid", "rst", "eid", "eks", "eko", "iat", "exp", "aud", "iss"}


def v4(kit, **over):
    claims = kit.claims(aid=AGENT, rid=RUN[0], rst=RUN[1], eid=PSEUDONYM, eks=0, eko=False, **over)
    return forged(kit, "v4", {k: v for k, v in claims.items() if v is not None})


def test_a_v4_context_carries_the_pseudonym_and_the_keys_time():
    kit = Kit()
    token = kit.signer.issue_for_agent(ALPHA, AGENT, run=RUN, end_user=(PSEUDONYM, int(NOW) - 5))
    assert token.startswith("v4.k1.") and set(payload_of(token)) == FIELDS
    verified = kit.verifier.verify(token)
    assert (verified.end_user, verified.end_user_key_since) == (PSEUDONYM, int(NOW) - 5)
    assert verified.end_user_key_outdated is False
    assert (verified.run_id, verified.run_started_at, verified.agent_id) == (*RUN, AGENT)


def test_a_run_of_an_older_key_says_so():
    kit = Kit()
    token = kit.signer.issue_for_agent(
        ALPHA, AGENT, run=RUN, end_user=(PSEUDONYM, int(NOW) - 5), key_outdated=True
    )
    assert kit.verifier.verify(token).end_user_key_outdated is True


def test_a_key_never_changed_is_time_zero():
    kit = Kit()
    verified = kit.verifier.verify(
        kit.signer.issue_for_agent(ALPHA, AGENT, run=RUN, end_user=(PSEUDONYM, 0))
    )
    assert verified.end_user_key_since == 0


def test_a_context_without_an_end_user_is_v3_as_before():
    kit = Kit()
    token = kit.signer.issue_for_agent(ALPHA, AGENT, run=RUN)
    assert token.startswith("v3.") and "eid" not in payload_of(token)
    verified = kit.verifier.verify(token)
    assert (verified.end_user, verified.end_user_key_since) == (None, None)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"end_user": (PSEUDONYM, 0)}, "only for a run"),
        ({"run": RUN, "end_user": ("A" * 32, 0)}, "pseudonym"),
        ({"run": RUN, "end_user": ("a" * 31, 0)}, "pseudonym"),
        ({"run": RUN, "end_user": ("a" * 33, 0)}, "pseudonym"),
        ({"run": RUN, "end_user": ("customer-4711", 0)}, "pseudonym"),
        ({"run": RUN, "end_user": (PSEUDONYM, -1)}, "past"),
        ({"run": RUN, "end_user": (PSEUDONYM, int(NOW) + 31)}, "past"),
        ({"run": RUN, "end_user": (PSEUDONYM, 1.5)}, "past"),
        ({"run": RUN, "end_user": (PSEUDONYM, True)}, "past"),
        ({"run": RUN, "end_user": (None, 0)}, "pseudonym"),
    ],
)
def test_the_signer_signs_only_what_the_verifier_takes(kwargs, message):
    with pytest.raises(ValueError, match=message):
        Kit().signer.issue_for_agent(ALPHA, AGENT, **kwargs)


@pytest.mark.parametrize(
    "change",
    [
        {"eid": None},  # every field of a v4 context, or none: eid missing
        {"eks": None},
        {"eko": None},
        {"eko": 0},
        {"eko": 1},
        {"eko": "false"},
        {"rid": None, "rst": None},  # an end user only with a run
        {"eid": "A" * 32},
        {"eid": "a" * 31},
        {"eid": "a" * 32 + "0"},
        {"eid": 5},
        {"eid": ["a" * 32]},
        {"eks": -1},
        {"eks": 1.0},
        {"eks": "0"},
        {"eks": True},
        {"eks": int(NOW) + 31},
        {"extra": 1},
        {"aid": None},
    ],
    ids=str,
)
def test_a_v4_payload_is_exactly_its_fields_and_each_is_checked(change):
    kit = Kit()
    claims = kit.claims(
        **{
            "aid": AGENT,
            "rid": RUN[0],
            "rst": RUN[1],
            "eid": PSEUDONYM,
            "eks": 0,
            "eko": False,
            **change,
        }
    )
    claims = {k: v for k, v in claims.items() if v is not None}
    assert refused(kit, forged(kit, "v4", claims)) == "malformed"


def test_a_v3_payload_with_an_end_user_and_a_v2_payload_with_one_are_refused():
    kit = Kit()
    with_user = {
        "aid": AGENT,
        "rid": RUN[0],
        "rst": RUN[1],
        "eid": PSEUDONYM,
        "eks": 0,
        "eko": False,
    }
    assert refused(kit, forged(kit, "v3", kit.claims(**with_user))) == "malformed"
    assert refused(kit, forged(kit, "v2", kit.claims(**with_user))) == "malformed"


def test_a_v4_payload_with_no_end_user_is_not_a_context():
    kit = Kit()
    for claims in (
        kit.claims(aid=AGENT),
        kit.claims(aid=AGENT, rid=RUN[0], rst=RUN[1]),
    ):
        assert refused(kit, forged(kit, "v4", claims)) == "malformed"


def test_the_signature_covers_the_version_so_v3_and_v4_cant_be_swapped():
    kit = Kit()
    v3 = kit.signer.issue_for_agent(ALPHA, AGENT, run=RUN)
    four = kit.signer.issue_for_agent(ALPHA, AGENT, run=RUN, end_user=(PSEUDONYM, 0))
    assert refused(kit, "v4" + v3[2:]) == "bad_signature"
    assert refused(kit, "v3" + four[2:]) == "bad_signature"
    assert refused(kit, "v2" + four[2:]) == "bad_signature"


def test_a_v4_that_is_signed_by_another_key_is_refused():
    assert refused(Kit(), v4(Kit())) == "bad_signature"


def test_the_versioned_verifier_passes_a_v4_to_the_signed_verifier():
    kit = Kit()
    token = kit.signer.issue_for_agent(ALPHA, AGENT, run=RUN, end_user=(PSEUDONYM, 0))
    assert VersionedContextVerifier(kit.verifier).verify(token).end_user == PSEUDONYM


def test_an_expired_v4_context_is_refused_as_any_other():
    kit = Kit()
    token = kit.signer.issue_for_agent(ALPHA, AGENT, run=RUN, end_user=(PSEUDONYM, 0), ttl_s=60)
    kit.clock.now += 200
    assert refused(kit, token) == "expired"


def test_the_pseudonym_pattern_is_32_lowercase_hex_characters():
    assert END_USER_ID_PATTERN.fullmatch(PSEUDONYM)
    for bad in (PSEUDONYM.upper(), PSEUDONYM[:-1], PSEUDONYM + "0", "g" * 32, "", " " * 32):
        assert END_USER_ID_PATTERN.fullmatch(bad) is None
