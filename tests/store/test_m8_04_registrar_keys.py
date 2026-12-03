"""M8-04 step 5: the public keys an administrator may send."""

from __future__ import annotations

import base64
import json

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm
from registrar_env import public_jwk

from guardrail_engine.registrar.keys import (
    PRIVATE_MEMBERS,
    PublicKeyError,
    is_thumbprint,
    key_from_json,
    parse_public_key,
)

# RFC 7638, section 3.1: the example key and its thumbprint.
RFC_7638_KEY = {
    "kty": "RSA",
    "n": (
        "0vx7agoebGcQSuuPiLJXZptN9nndrQmbXEps2aiAFbWhM78LhWx4cbbfAAtVT86zwu1RK7aPFFxuhDR1L6tSoc_"
        "BJECPebWKRXjBZCiFV4n3oknjhMstn64tZ_2W-5JsGY4Hc5n9yBXArwl93lqt7_RN5w6Cf0h4QyQ5v-65YGjQR0"
        "_FDW2QvzqY368QQMicAtaSqzs8KJZgnYb9c7d0zgdAZHzu6qMQvRL5hajrn1n91CbOpbISD08qNLyrdkt-bFTWh"
        "AI4vMQFh6WeZu0fM4lFd2NcRwr3XPksINHaQ-G_xBniIqbw0Ls1jF44-csFCur-kEgU8awapJzKnqDKgw"
    ),
    "e": "AQAB",
    "alg": "RS256",
    "kid": "2011-04-29",
}


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def number(value: int) -> str:
    return b64(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def value_of(member: str) -> int:
    return int.from_bytes(base64.urlsafe_b64decode(member + "=="), "big")


def test_a_keys_id_is_its_rfc_7638_thumbprint_whatever_id_it_was_sent_with():
    key = parse_public_key(RFC_7638_KEY)
    assert key.thumbprint == "NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs"
    assert key.jwk()["kid"] == key.thumbprint and key.algorithm == "RS256"
    assert is_thumbprint(key.thumbprint)


@pytest.mark.parametrize("kind", ["EC", "RSA"])
def test_what_is_kept_is_the_public_key_alone_and_it_verifies_a_signature(kind):
    if kind == "EC":
        private = ec.generate_private_key(ec.SECP256R1())
        sent = json.loads(ECAlgorithm.to_jwk(private.public_key()))
        algorithm = "ES256"
    else:
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        sent = json.loads(RSAAlgorithm.to_jwk(private.public_key()))
        algorithm = "RS256"
    extras = {"kid": "mine", "x5c": ["abc"], "x5t": "t", "x5u": "https://x.invalid", "ext": True}
    key = parse_public_key({**sent, **extras, "key_ops": ["verify"], "use": "sig"})
    assert key == parse_public_key({k: v for k, v in sent.items() if k != "key_ops"})
    assert set(key.jwk()) == {*dict(key.members), "kid", "alg", "use"}
    assert key_from_json(key.to_json()) == key
    signed = jwt.encode({"a": 1}, private, algorithm=algorithm)
    assert jwt.decode(signed, jwt.PyJWK(key.jwk()).key, algorithms=[algorithm]) == {"a": 1}


@pytest.mark.parametrize("member", sorted(PRIVATE_MEMBERS))
def test_a_key_with_any_private_part_is_refused_and_not_repeated(member):
    with pytest.raises(PublicKeyError, match="exposed") as refused:
        parse_public_key({**public_jwk("RSA"), member: "c2VjcmV0LXBhcnQ"})
    assert "c2VjcmV0" not in str(refused.value)


EC_KEY, RSA_KEY = public_jwk("EC"), public_jwk("RSA")
MODULUS = value_of(RSA_KEY["n"])


def bad(base: dict, **change) -> dict:
    made = {**base, **change}
    return {k: v for k, v in made.items() if v is not ...}


@pytest.mark.parametrize(
    "jwk",
    [
        None,
        [],
        "key",
        {},
        {1: "x"},
        {"kty": "oct"},
        {"kty": "OKP", "crv": "Ed25519", "x": EC_KEY["x"]},
        bad(EC_KEY, crv="P-384"),
        bad(EC_KEY, use="enc"),
        bad(EC_KEY, alg="ES384"),
        bad(EC_KEY, alg="RS256"),
        bad(EC_KEY, y=...),
        bad(EC_KEY, y=5),
        bad(EC_KEY, y=""),
        bad(EC_KEY, n=RSA_KEY["n"]),
        bad(EC_KEY, jku="https://keys.invalid"),
        bad(EC_KEY, x=EC_KEY["x"] + "="),
        bad(EC_KEY, x=EC_KEY["x"][:-4]),
        bad(EC_KEY, x="!" * 43),
        bad(EC_KEY, x=b64(b"\xff" * 32)),
        bad(EC_KEY, y=b64((value_of(EC_KEY["y"]) ^ 1).to_bytes(32, "big"))),
        bad(EC_KEY, x=b64(bytes(32)), y=b64(bytes(32))),
        bad(RSA_KEY, alg="RS512"),
        bad(RSA_KEY, alg="PS256"),
        bad(RSA_KEY, e="Aw"),
        bad(RSA_KEY, e=number(65_539 - 1)),
        bad(RSA_KEY, e=b64(b"\x00\x01\x00\x01")),
        bad(RSA_KEY, n=b64(b"\x00" + MODULUS.to_bytes(256, "big"))),
        bad(RSA_KEY, n=number(MODULUS - 1)),
        bad(RSA_KEY, n=number(MODULUS >> 1 | 1)),
        bad(RSA_KEY, n=number((1 << 8192) | 1)),
        bad(RSA_KEY, n="A" * 100_000),
    ],
    ids=lambda j: str(j)[:40],
)
def test_what_is_not_a_good_public_key_is_refused(jwk):
    with pytest.raises(PublicKeyError):
        parse_public_key(jwk)


def test_the_smallest_and_largest_rsa_keys_are_taken():
    for bits in (2048, 8192):
        parse_public_key({"kty": "RSA", "e": "AQAB", "n": number((1 << (bits - 1)) | 1)})


@pytest.mark.parametrize("value", [None, 5, "", "a" * 42, "a" * 44, "a" * 42 + "=", "é" * 43])
def test_what_is_not_a_thumbprint(value):
    assert not is_thumbprint(value)
