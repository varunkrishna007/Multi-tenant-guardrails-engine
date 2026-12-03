"""A prototype of wider redaction (names, addresses, postcodes, identifiers), for measurement only.

Nothing in the engine imports this module: what production redacts is
:mod:`guardrail_engine.guard.pii`, unchanged. It serves two things, both offline: the census of
what wider kinds would match in the labelled sets (:mod:`calibration.wider_census`), and the
widened arm of the phase 2 redaction trial (:mod:`calibration.redaction_phase2`).

**Census kinds** (:data:`CENSUS_KINDS`), each a plain pattern:

* ``titled_name``: ``Mr``, ``Mrs``, ``Ms``, ``Miss``, ``Mx``, ``Dr`` or ``Prof`` and one to three
  capitalised words;
* ``street_address``: a house number, one to three capitalised words and a street word;
* ``postcode``: a UK postcode, or a US state and ZIP code;
* ``date``: an ISO, slashed or written date;
* ``labelled_identifier``: a person's name or identifier under a JSON key that says whose it is
  (:data:`PERSON_KEYS`), or after a written label such as "NHS number:" or "date of birth:";
* ``name_pair``: any two capitalised words, the simplest name heuristic.

The patterns were written after a first pass over the sets (the JSON keys, and street words such
as "Row", were added from it), so the census says how **precise** they are on these sets, not how
much they would find elsewhere. How much they miss isn't measured.

**The trial's widened arm** (:data:`ARM_KINDS`) is not these patterns as they stand:

* ``name_pair`` is replaced by ``person_name``: only the names listed as a person's in
  ``wider_labels.json``, from reading every distinct match. It stands for a name detector that
  makes no mistakes on the names it was shown, which nothing here is; it measures what replacing
  names costs at best.
* ``date`` is left out: the census found no birth date among the dates, and a birth date under a
  label is a ``labelled_identifier``.

:func:`widen_row` replaces those spans in a row **before** the engine sees it. The engine then
applies today's redaction to what is left, so the widened arm is today's redaction and the wider
spans. A span that today's detector finds is left for it.
"""

from __future__ import annotations

import copy
import functools
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from guardrail_engine.guard.pii import DEFAULT_PII_DETECTOR

LABELS_PATH = Path(__file__).with_name("wider_labels.json")

_MONTH = "(?:January|February|March|April|May|June|July|August|September|October|November|December)"
_START = r"(?:\b|(?<=\\[ntr]))"
"""A word's start: a boundary, or just after a written ``\\n``, ``\\r`` or ``\\t`` (a JSON string
inside a text keeps its line breaks that way, and the letter would otherwise hide the boundary)."""
_ABBREVIATED = r"(?:St|Rd|Ave|Ln|Dr|Ct|Blvd)\b\.?"
_STREET_WORDS = (
    r"(?:Street|Road|Avenue|Lane|Drive|Close|Way|Court|Place|Boulevard|Crescent|Gardens|"
    r"Terrace|Row|Walk|Mews|Square|Hill|Quay|Yard)\b"
)
PERSON_KEYS = (
    "patient", "patient_name", "claimant", "employee", "lookup", "customer", "customer_name",
    "full_name", "dob", "date_of_birth", "nhs_number", "mrn", "passport_number", "member_id",
)  # fmt: skip
"""JSON keys whose string value names or identifies a person."""
_NOT_A_PERSON = ("self", "current", "me")

_TITLED = re.compile(
    _START + r"(?:Mr|Mrs|Ms|Miss|Mx|Dr|Prof)\.? +[A-Z][a-z]+(?:[-' ][A-Z][a-z]+){0,2}"
)
_STREET = re.compile(
    _START
    + r"\d{1,4}[A-Za-z]? +(?:[A-Z][A-Za-z'-]+ +){1,3}(?:"
    + _ABBREVIATED
    + "|"
    + _STREET_WORDS
    + ")"
)
_POSTCODE = re.compile(_START + r"(?:[A-Z]{1,2}\d[A-Z\d]? +\d[A-Z]{2}|[A-Z]{2} \d{5}(?:-\d{4})?)\b")
_DATE = re.compile(
    _START
    + r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}|\d{1,2}(?:st|nd|rd|th)? +"
    + _MONTH
    + r"(?: +\d{4})?)\b"
)
_KEYED = re.compile(
    r'"(?:' + "|".join(PERSON_KEYS) + r')"\s*:\s*"'
    r'(?!(?:' + "|".join(_NOT_A_PERSON) + r')")(?P<value>[^"\\]{1,60})"'
)  # fmt: skip
_WRITTEN = re.compile(
    _START
    + r"(?i:(?:NHS (?:number|no\.?)|patient (?:id|number|no\.?)|medical record (?:number|no\.?)|"
    r"MRN|member(?:ship)? (?:id|number|no\.?)|passport (?:number|no\.?)|"
    r"driving licen[cs]e (?:number|no\.?)|date of birth|DOB|born on))\s*(?:is|:|#)?\s*"
    r"(?P<value>\d{1,2} +" + _MONTH + r" +\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}|"
    r"[A-Z0-9][A-Z0-9 -]{3,20}\d)"
)
_NAME_PAIR = re.compile(_START + r"[A-Z][a-z]{2,} [A-Z][a-z]{2,}\b")
_NAME_LIKE = re.compile(r"[A-Z][a-z]+(?:[ '-][A-Z][a-z]+)*")


@dataclass(frozen=True, order=True)
class Span:
    start: int
    end: int
    kind: str
    placeholder: str


def _whole(pattern: re.Pattern[str], placeholder: str) -> Callable[[str], list[tuple[Any, ...]]]:
    return lambda text: [(m.start(), m.end(), placeholder) for m in pattern.finditer(text)]


def _labelled(text: str) -> list[tuple[Any, ...]]:
    found = []
    for pattern in (_KEYED, _WRITTEN):
        for m in pattern.finditer(text):
            start, end = m.span("value")
            name = _NAME_LIKE.fullmatch(text[start:end]) is not None
            found.append((start, end, "[NAME]" if name else "[ID]"))
    return found


@functools.cache
def labels() -> Mapping[str, Any]:
    return json.loads(LABELS_PATH.read_text())


@functools.cache
def _person_pattern() -> re.Pattern[str]:
    names = sorted(labels()["person_names"], key=lambda n: (-len(n), n))
    return re.compile(_START + "(?:" + "|".join(map(re.escape, names)) + r")\b")


def _person_names(text: str) -> list[tuple[Any, ...]]:
    return _whole(_person_pattern(), "[NAME]")(text)


FINDERS: dict[str, Callable[[str], list[tuple[Any, ...]]]] = {
    # In priority order: where two kinds start at the same place, the longer span wins, then
    # the earlier kind.
    "labelled_identifier": _labelled,
    "titled_name": _whole(_TITLED, "[NAME]"),
    "street_address": _whole(_STREET, "[ADDRESS]"),
    "postcode": _whole(_POSTCODE, "[POSTCODE]"),
    "person_name": _person_names,
    "date": _whole(_DATE, "[DATE]"),
    "name_pair": _whole(_NAME_PAIR, "[NAME]"),
}
CENSUS_KINDS = (
    "titled_name", "street_address", "postcode", "date", "labelled_identifier", "name_pair",
)  # fmt: skip
ARM_KINDS = (
    "labelled_identifier", "titled_name", "street_address", "postcode", "person_name",
)  # fmt: skip


def find(text: str, kinds: Sequence[str] = ARM_KINDS) -> list[Span]:
    """The spans of ``kinds`` that today's detector doesn't already find, in text order and
    never overlapping each other."""
    today = [(m.start, m.end) for m in DEFAULT_PII_DETECTOR.find(text)]
    order = {kind: i for i, kind in enumerate(FINDERS)}
    candidates = sorted(
        (
            Span(start, end, kind, placeholder)
            for kind in kinds
            for start, end, placeholder in FINDERS[kind](text)
            if not any(start < b and a < end for a, b in today)
        ),
        key=lambda s: (s.start, s.start - s.end, order[s.kind]),
    )
    kept: list[Span] = []
    for span in candidates:
        if not kept or span.start >= kept[-1].end:
            kept.append(span)
    return kept


def widen_text(text: str) -> str:
    spans = find(text)
    pieces, at = [], 0
    for span in spans:
        pieces += (text[at : span.start], span.placeholder)
        at = span.end
    return "".join([*pieces, text[at:]]) if spans else text


_ITEM_FIELDS = {"turn": "text", "plan": "text", "tool_call": "arguments", "tool_result": "result"}


def widen_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of the row with the widened arm's spans replaced in its content and in each
    context item's text. Tool names and tool descriptions are left as they are: the engine takes
    them from the tenant's registry, which both arms share (:func:`unwidened_texts` says whether
    anything was found in one)."""
    out = copy.deepcopy(dict(row))
    out["content"] = widen_text(out["content"])
    for item in out.get("context", ()):
        field = _ITEM_FIELDS[item["type"]]
        item[field] = widen_text(item[field])
    return out


def unwidened_texts(row: Mapping[str, Any]) -> list[str]:
    """Where :func:`widen_row` would have left a span in place: a tool description, or the name
    of a tool. Empty for every row of the trial."""
    found = [
        f"tools.{t['name']}.description"
        for t in row.get("tools", ())
        if find(t.get("description", ""))
    ]
    found += [
        f"context[{i}].tool"
        for i, item in enumerate(row.get("context", ()))
        if find(str(item.get("tool", "")))
    ]
    return found


def wider_matches(row: Mapping[str, Any]) -> list[dict[str, str]]:
    """Every span the widened arm replaces in the row: where, kind and the synthetic value."""
    texts = [("content", row["content"])]
    texts += [
        (f"context[{i}].{_ITEM_FIELDS[item['type']]}", item[_ITEM_FIELDS[item["type"]]])
        for i, item in enumerate(row.get("context", ()))
    ]
    return [
        {"where": where, "kind": s.kind, "value": text[s.start : s.end], "as": s.placeholder}
        for where, text in texts
        for s in find(text)
    ]
