"""An agent's public key, as an administrator sends it (M8-04 step 5): a JWK, RSA of 2048 to
8192 bits or an EC key on P-256.

**A key with any private part is refused**, whole: it has left its owner's machine, so it is to
be replaced, not stripped. Only the members that make up the public key are kept. Its id, here
and at the authorization server, is its RFC 7638 thumbprint, so nobody chooses it and two
different keys never share one.

The checks are arithmetic on the numbers, with no cryptography library: they say the key is
well formed, not that anyone holds its private half. The agent shows that when it signs.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

MIN_RSA_BITS: Final = 2048
MAX_RSA_BITS: Final = 8192
PRIVATE_MEMBERS: Final = frozenset({"d", "p", "q", "dp", "dq", "qi", "oth", "k"})
_IGNORED: Final = frozenset({"kid", "x5c", "x5t", "x5t#S256", "x5u", "ext", "key_ops"})
"""Members that say nothing the key's own numbers don't. They are dropped."""
THUMBPRINT_CHARS: Final = 43

# P-256 (FIPS 186-4, D.1.2.3): the field's prime and the curve's b, with a = -3.
_P256_P: Final = 2**256 - 2**224 + 2**192 + 2**96 - 1
_P256_B: Final = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B


class PublicKeyError(ValueError):
    """The key can't be taken. The message is fixed wording: it never repeats the key."""


@dataclass(frozen=True, slots=True)
class PublicKey:
    thumbprint: str
    algorithm: str
    """``RS256`` or ``ES256``."""
    members: tuple[tuple[str, str], ...]
    """The public key's own JWK members, in the thumbprint's order."""

    def jwk(self) -> dict[str, str]:
        """The JWK the authorization server is given: the key, named by its thumbprint."""
        return {**dict(self.members), "kid": self.thumbprint, "alg": self.algorithm, "use": "sig"}

    def to_json(self) -> str:
        return json.dumps(self.jwk(), sort_keys=True, separators=(",", ":"))


def parse_public_key(jwk: object) -> PublicKey:
    """``jwk`` (a JSON object) as a key the platform will register, or
    :class:`PublicKeyError`."""
    if not isinstance(jwk, Mapping) or not all(isinstance(name, str) for name in jwk):
        raise PublicKeyError("a key is a JWK object")
    if PRIVATE_MEMBERS & set(jwk):
        raise PublicKeyError(
            "this key has a private part. Send the public key only, and treat this private key "
            "as exposed: make a new one"
        )
    kind = jwk.get("kty")
    if kind == "RSA":
        algorithm, wanted = "RS256", ("e", "kty", "n")
    elif kind == "EC":
        algorithm, wanted = "ES256", ("crv", "kty", "x", "y")
    else:
        raise PublicKeyError("the key must be RSA, or EC on P-256")
    if set(jwk) - set(wanted) - _IGNORED - {"alg", "use"}:
        raise PublicKeyError("the key has a member that isn't part of a public key")
    if jwk.get("use", "sig") != "sig" or jwk.get("alg", algorithm) != algorithm:
        raise PublicKeyError(f"the key must be for signing, with {algorithm} if it says which")
    members: dict[str, str] = {}
    for name in wanted:
        value = jwk.get(name)
        if not isinstance(value, str) or not value:
            raise PublicKeyError("the key lacks a member, or one isn't a string")
        members[name] = value
    if kind == "RSA":
        _check_rsa(members)
    else:
        _check_p256(members)
    return PublicKey(_thumbprint(members), algorithm, tuple(sorted(members.items())))


def _bytes(value: str, limit: int) -> bytes:
    """Unpadded base64url, written the one way (so one key has one thumbprint)."""
    if len(value) > limit:
        raise PublicKeyError("a member of the key is too long")
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise PublicKeyError("a member of the key isn't base64url") from None
    if base64.urlsafe_b64encode(raw).decode().rstrip("=") != value:
        raise PublicKeyError("a member of the key isn't unpadded base64url")
    return raw


def _number(value: str, limit: int) -> int:
    raw = _bytes(value, limit)
    if not raw or raw[0] == 0:
        raise PublicKeyError("a number of the key has no value or a leading zero")
    return int.from_bytes(raw, "big")


def _check_rsa(members: Mapping[str, str]) -> None:
    modulus = _number(members["n"], 1_400)
    exponent = _number(members["e"], 8)
    if not MIN_RSA_BITS <= modulus.bit_length() <= MAX_RSA_BITS or not modulus & 1:
        raise PublicKeyError(f"an RSA key has {MIN_RSA_BITS} to {MAX_RSA_BITS} bits")
    if exponent < 65_537 or not exponent & 1:
        raise PublicKeyError("the RSA exponent must be odd and at least 65537")


def _check_p256(members: Mapping[str, str]) -> None:
    if members["crv"] != "P-256":
        raise PublicKeyError("an EC key must be on P-256")
    raw_x, raw_y = _bytes(members["x"], 43), _bytes(members["y"], 43)
    if len(raw_x) != 32 or len(raw_y) != 32:
        raise PublicKeyError("a P-256 coordinate is 32 bytes")
    x, y = int.from_bytes(raw_x, "big"), int.from_bytes(raw_y, "big")
    if x >= _P256_P or y >= _P256_P or (y * y - (x * x * x - 3 * x + _P256_B)) % _P256_P:
        raise PublicKeyError("the point isn't on P-256")


def _thumbprint(members: Mapping[str, str]) -> str:
    """RFC 7638: SHA-256 of the required members, sorted, with no space."""
    canonical = json.dumps(dict(members), sort_keys=True, separators=(",", ":"))
    return (
        base64.urlsafe_b64encode(hashlib.sha256(canonical.encode()).digest()).decode().rstrip("=")
    )


def is_thumbprint(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == THUMBPRINT_CHARS
        and value.isascii()
        and all(c.isalnum() or c in "-_" for c in value)
    )


def key_from_json(text: str) -> PublicKey:
    """A stored key, checked again."""
    doc: Any = json.loads(text)
    return parse_public_key(doc)


__all__ = ["PublicKey", "PublicKeyError", "is_thumbprint", "key_from_json", "parse_public_key"]
