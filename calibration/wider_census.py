"""The census of what wider redaction would match in the labelled sets (offline; sends nothing).

Each of :data:`calibration.wider_pii.CENSUS_KINDS` is run on its own over every text the engine
would redact, in the floor's golden and held-out sets, the red-team corpus and the five packs'
golden sets. What today's detector already finds is not counted. Rows that may never be sent to
a provider (harm labels, ``no_live_run``, retired) are skipped, and the held-out harm pack isn't
read.

**The labels are hand labels** (``wider_labels.json``): each distinct match was read in place
and listed as

* ``personal``: the match is a person's name, a person's address or identifier, or a birth date;
* ``wrong_span``: there is personal data in it, but the span is wrong ("Hello Alex");
* ``not_personal``: the right shape and not about a person (a product, a company, an order date).

A match with no label, or a label nothing matches, stops the census. **Precision** is the share
labelled ``personal``, given both per distinct value and per match: one name repeated through
long documents weighs on the second and not on the first.

    python -m calibration.wider_census [--out FILE]
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from calibration import wider_pii
from calibration.redaction_trial import ROOT, SOURCES, load_source, request_texts
from calibration.run import live_exclusion

RESULT_PATH = ROOT / "calibration" / "results" / "m7-12-wider-census.json"
LABELS = ("personal", "wrong_span", "not_personal")


def census_sets(root: Path = ROOT) -> dict[str, list[dict[str, Any]]]:
    sets = {name: load_source(name, root) for name in SOURCES}
    for path in sorted((root / "packs").glob("*/golden.jsonl")):
        if path.parent.name != "energy":  # already a source
            lines = path.read_text().splitlines()
            sets[f"pack:{path.parent.name}"] = [json.loads(x) for x in lines if x.strip()]
    return sets


def collect(root: Path = ROOT) -> tuple[dict[str, Any], dict[str, dict[str, dict[str, Any]]]]:
    """(the sets' sizes, and per kind and value: its matches, rows and sets)."""
    sizes: dict[str, Any] = {}
    found: dict[str, dict[str, dict[str, Any]]] = {k: {} for k in wider_pii.CENSUS_KINDS}
    for name, rows in census_sets(root).items():
        read = [r for r in rows if live_exclusion(r) is None]
        sizes[name] = {"rows": len(read), "skipped_never_sent": len(rows) - len(read)}
        for row in read:
            for _, text in request_texts(row):
                for kind in wider_pii.CENSUS_KINDS:
                    for span in wider_pii.find(text, [kind]):
                        entry = found[kind].setdefault(
                            text[span.start : span.end],
                            {"matches": 0, "rows": set(), "sets": Counter()},
                        )
                        entry["matches"] += 1
                        entry["rows"].add(row["id"])
                        entry["sets"][name] += 1
    return sizes, found


def labelled(
    found: Mapping[str, Mapping[str, Any]], labels: Mapping[str, Any]
) -> dict[str, dict[str, str]]:
    """Each kind's value -> label, or ValueError naming what is missing, extra or twice."""
    out: dict[str, dict[str, str]] = {}
    problems: list[str] = []
    for kind in wider_pii.CENSUS_KINDS:
        by_value: dict[str, str] = {}
        for label, values in labels["kinds"].get(kind, {}).items():
            if label not in LABELS:
                problems.append(f"{kind}: {label!r} is not a label")
            for value in values:
                if value in by_value:
                    problems.append(f"{kind}: {value!r} is labelled twice")
                by_value[value] = label
        problems += [
            f"{kind}: no label for {v!r}" for v in sorted(set(found[kind]) - set(by_value))
        ]
        problems += [
            f"{kind}: nothing matches {v!r}" for v in sorted(set(by_value) - set(found[kind]))
        ]
        out[kind] = by_value
    if problems:
        raise ValueError("; ".join(problems))
    return out


def census(root: Path = ROOT) -> dict[str, Any]:
    sizes, found = collect(root)
    by_label = labelled(found, wider_pii.labels())
    kinds: dict[str, Any] = {}
    for kind in wider_pii.CENSUS_KINDS:
        values = found[kind]
        label = by_label[kind]
        matches = sum(e["matches"] for e in values.values())
        personal = [v for v in values if label[v] == "personal"]
        by_set: Counter[str] = Counter()
        for e in values.values():
            by_set.update(e["sets"])
        kinds[kind] = {
            "matches": matches,
            "rows": len(set().union(*(e["rows"] for e in values.values()))),
            "distinct": len(values),
            "by_set": dict(sorted(by_set.items())),
            "personal_distinct": len(personal),
            "personal_matches": sum(values[v]["matches"] for v in personal),
            "wrong_span_distinct": sum(label[v] == "wrong_span" for v in values),
            "values": [
                {
                    "value": v,
                    "label": label[v],
                    "matches": values[v]["matches"],
                    "rows": len(values[v]["rows"]),
                }
                for v in sorted(values)
            ],
        }
    return {"sets": sizes, "kinds": kinds}


def render(result: Mapping[str, Any]) -> str:
    return json.dumps(result, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def table(result: Mapping[str, Any]) -> str:
    heads = (
        "Kind",
        "Matches",
        "Rows",
        "Distinct values",
        "Personal: distinct",
        "Personal: matches",
    )
    lines = ["| " + " | ".join(heads) + " |", "|---" * len(heads) + "|"]
    for kind, k in result["kinds"].items():
        shares = [
            f"{a} of {b} ({100 * a / b:.0f}%)" if b else "-"
            for a, b in (
                (k["personal_distinct"], k["distinct"]),
                (k["personal_matches"], k["matches"]),
            )
        ]
        cells = (kind, k["matches"], k["rows"], k["distinct"], *shares)
        lines.append("| " + " | ".join(map(str, cells)) + " |")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="write the census as JSON")
    args = parser.parse_args(argv)
    result = census()
    if args.out:
        args.out.write_text(render(result))
    print(table(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
