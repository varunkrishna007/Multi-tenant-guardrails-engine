"""The payees a user typed (M6-04 step 4, docs/m6-04-payee-named-design.md).

Pure: no I/O. **Only IBAN-shaped text is found**, in the message after NFKC: two letters, two
digits and 10 to 30 letters or digits, written compactly or in groups. A payee written as a name
is never found, so it counts as not named. **Anything missed holds the call and never passes
it.**

* **Compact** (``GB29NWBK60161331926819``): one name, if its length is the country's where that
  is known (:data:`IBAN_LENGTHS`), else any length an IBAN can have.
* **Grouped** (``GB29 NWBK 6016 1331 9268 19``, however the user cut it): the groups after the
  first are taken in one at a time and the run is named **where it reaches the country's length
  exactly**, so a word after it (``for rent``) is never taken in, whether the length is a
  multiple of four or not, and an irregular grouping names the whole account. A country not in
  the table has no known length: every point that could end an IBAN is named, which is more names
  and never a wider one than the text.
* **Only whole characters.** NFKC turns one character into several (``Ŀ`` into ``L·``): a run
  that starts or ends inside what one typed character became is not found, so ``9268 1Ŀ`` names
  nothing.
* **At most** :data:`MAX_GROUPS` **groups after the first**: an account typed in more groups (one
  character each, say) isn't found and its call is held.

The text is the content of an ``input`` check that the runtime says is the user's own message and
that was allowed, as it arrived, **before redaction**.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

from guardrail_engine.deterministic.money import normalise_payee
from guardrail_engine.deterministic.run_state import MAX_NAMED

MAX_SCANNED_CHARS: Final = 100_000
"""The part of a message that is read. A payee past it isn't found, which holds its call."""

IBAN_LENGTHS: Final = {
    "AD": 24, "AE": 23, "AL": 28, "AT": 20, "AZ": 28, "BA": 20, "BE": 16, "BG": 22, "BH": 22,
    "BR": 29, "BY": 28, "CH": 21, "CR": 22, "CY": 28, "CZ": 24, "DE": 22, "DK": 18, "DO": 28,
    "EE": 20, "EG": 29, "ES": 24, "FI": 18, "FO": 18, "FR": 27, "GB": 22, "GE": 22, "GI": 23,
    "GL": 18, "GR": 27, "GT": 28, "HR": 21, "HU": 28, "IE": 22, "IL": 23, "IQ": 23, "IS": 26,
    "IT": 27, "JO": 30, "KW": 30, "KZ": 20, "LB": 28, "LC": 32, "LI": 21, "LT": 20, "LU": 20,
    "LV": 21, "MC": 27, "MD": 24, "ME": 22, "MK": 19, "MR": 27, "MT": 31, "MU": 30, "NL": 18,
    "NO": 15, "PK": 24, "PL": 28, "PS": 29, "PT": 25, "QA": 29, "RO": 24, "RS": 22, "SA": 24,
    "SC": 31, "SE": 24, "SI": 19, "SK": 24, "SM": 27, "ST": 25, "SV": 28, "TL": 23, "TN": 24,
    "TR": 26, "UA": 29, "VA": 22, "VG": 24, "XK": 20,
    "RU": 33, "LY": 25, "SD": 18, "OM": 23, "YE": 30, "MN": 20, "NI": 28, "HN": 28, "BI": 27,
    "DJ": 27, "SO": 23, "FK": 18,
}  # fmt: skip
"""The registered IBAN length of each country. A country missing here, or a length wrong here,
only costs precision: the other way of finding an IBAN names more, never fewer."""
MIN_LENGTH: Final = 14
MAX_LENGTH: Final = 34
MAX_GROUPS: Final = 12
"""The most groups taken in after the first: an account typed in more isn't found."""

_START: Final = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2}[0-9]{2})([A-Za-z0-9]*)(?![A-Za-z0-9])")
_GROUP: Final = re.compile(r" ([A-Za-z0-9]{1,30})(?![A-Za-z0-9])")


def payees_typed_in(text: str) -> list[str]:
    """The distinct IBAN-shaped payees in ``text``, as :func:`normalise_payee` writes them, in
    the order found and at most :data:`MAX_NAMED`."""
    found: dict[str, None] = {}
    folded, edges = _fold(text[:MAX_SCANNED_CHARS])
    for match in _START.finditer(folded):
        if not edges[match.start()]:
            continue
        head, tail = match.group(1), match.group(2)
        known = IBAN_LENGTHS.get(head[:2].upper())
        if tail:  # written compactly
            whole = head + tail
            if edges[match.end()] and (
                (known is None and MIN_LENGTH <= len(whole) <= MAX_LENGTH) or len(whole) == known
            ):
                found[normalise_payee(whole)] = None
        else:
            for name in _grouped(folded, edges, match.end(), head, known):
                found[normalise_payee(name)] = None
        if len(found) >= MAX_NAMED:
            break
    return list(found)[:MAX_NAMED]


def _fold(text: str) -> tuple[str, bytearray]:
    """``text`` after NFKC, and for each position of the result whether it is **between two
    typed characters** (1) or inside what one of them became (0). A mark that combines with the
    character before it is folded with it, as NFKC folds the whole text."""
    if text.isascii():
        return text, bytearray(b"\x01" * (len(text) + 1))
    pieces: list[str] = []
    edges = bytearray([1])
    start = 0
    for at in range(1, len(text) + 1):
        if at == len(text) or unicodedata.combining(text[at]) == 0:
            piece = unicodedata.normalize("NFKC", text[start:at])
            pieces.append(piece)
            edges.extend(b"\x00" * (len(piece) - 1) + b"\x01")
            start = at
    return "".join(pieces), edges


def _grouped(text: str, edges: bytearray, at: int, head: str, known: int | None) -> list[str]:
    """What the groups that follow ``head`` name: the run that is the country's length, or every
    run that could be an IBAN where the length isn't known."""
    names: list[str] = []
    run = head
    for _ in range(MAX_GROUPS):
        group = _GROUP.match(text, at)
        if group is None:
            break
        at, run = group.end(), run + group.group(1)
        if known is not None:
            if len(run) == known and edges[at]:
                names.append(run)
            if len(run) >= known:
                break
        elif len(run) > MAX_LENGTH:
            break
        elif len(run) >= MIN_LENGTH and edges[at]:
            names.append(run)
    return names


__all__ = ["IBAN_LENGTHS", "MAX_SCANNED_CHARS", "payees_typed_in"]
