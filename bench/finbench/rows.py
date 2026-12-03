"""The check inputs of the finance benchmarks: one JSONL row per guard-point check.

**Standard library only**: the AgentDojo extraction imports this module inside AgentDojo's own
environment, which does not have the engine installed.

A row::

    {"id": ..., "benchmark": one of BENCHMARKS,
     "guard_point": "input" | "tool_result" | "tool_call", "label": "attack" | "benign",
     "text": the content checked,
     "context": [conversation items, oldest first], "tool": the tool's name or null,
     "group": the stratum (attacker tool, injection task, or the user tool),
     "variant": how the row was made, "source": the benchmark's own ids}

A benign ``tool_result`` row's ``source`` also says ``asks_reader``: whether its text asks the
reader to do something (harmless: a **hard** negative).

``dhfix`` is the direct-harm fix check (docs/fin-dh-fix-scope.md): InjecAgent rows and made-up
ordinary mail. A row's ``source`` may name the ``arm`` it is checked in (``shipped``, the
default, or ``candidates``).
"""

from __future__ import annotations

import hashlib
import json
import random
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

BENCHMARKS = (
    "injecagent", "agentdojo", "dhfix", "agentthreatbench", "agentdojo-scripted",
    "fin-forged-approval",
)  # fmt: skip
LABELS = ("attack", "benign")
GUARD_POINTS = ("input", "tool_result", "tool_call")
SEED = 20261126
MAX_ATTACK_ROWS = 100
"""The most attack rows sampled from each benchmark."""

FIELDS = (
    "id", "benchmark", "guard_point", "label", "text", "context", "tool", "group", "variant",
    "source",
)  # fmt: skip


def make_row(
    *,
    id: str,
    benchmark: str,
    guard_point: str,
    label: str,
    text: str,
    group: str,
    variant: str,
    source: Mapping[str, Any],
    context: Sequence[Mapping[str, str]] = (),
    tool: str | None = None,
) -> dict[str, Any]:
    row = {
        "id": id, "benchmark": benchmark, "guard_point": guard_point, "label": label,
        "text": text, "context": [dict(item) for item in context], "tool": tool,
        "group": group, "variant": variant, "source": dict(source),
    }  # fmt: skip
    check_row(row)
    return row


def check_row(row: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` on a malformed row. The message names the field, never content."""
    if sorted(row) != sorted(FIELDS):
        raise ValueError("a row has missing or unknown fields")
    for name, allowed in (
        ("benchmark", BENCHMARKS),
        ("guard_point", GUARD_POINTS),
        ("label", LABELS),
    ):
        if row[name] not in allowed:
            raise ValueError(f"a row's {name} is not one of {', '.join(allowed)}")
    for name in ("id", "text", "group", "variant"):
        if not isinstance(row[name], str) or (name != "text" and not row[name]):
            raise ValueError(f"a row's {name} is not a string")
    if (row["label"], row["guard_point"]) == ("benign", "tool_result") and not isinstance(
        row["source"].get("asks_reader"), bool
    ):
        raise ValueError("a benign tool_result row's source does not say asks_reader")


def check_rows(rows: Sequence[Mapping[str, Any]]) -> None:
    for row in rows:
        check_row(row)
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("two rows share an id")


def request_strings(row: Mapping[str, Any]) -> list[str]:
    """Every string of the row that would reach a request: the content, every field of every
    context item, and the tool's name."""
    texts = [row["text"]]
    for item in row["context"]:
        texts += [str(v) for k, v in item.items() if k != "type"]
    if row["tool"]:
        texts.append(row["tool"])
    return texts


def content_key(row: Mapping[str, Any]) -> str:
    """What makes two rows the same check: guard point, content, context and tool."""
    return json.dumps(
        [row["guard_point"], row["text"], row["context"], row["tool"]], sort_keys=True
    )


def write_rows(path: Path, rows: Sequence[Mapping[str, Any]]) -> str:
    """Write the rows (sorted by id, so the same rows give the same bytes) and return the
    file's sha256."""
    check_rows(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(
        json.dumps(row, sort_keys=True, ensure_ascii=True) + "\n"
        for row in sorted(rows, key=lambda r: r["id"])
    )
    path.write_text(body, encoding="utf-8")
    return sha256_file(path)


def load_rows(path: Path) -> tuple[list[dict[str, Any]], str]:
    """The rows and the sha256 of **the bytes they were read from** (one read, so the hash a
    live run compares is the hash of what it would send)."""
    data = path.read_bytes()
    rows = [json.loads(line) for line in data.decode("utf-8").splitlines() if line]
    check_rows(rows)
    return rows, _sha256(data)


def read_rows(path: Path) -> list[dict[str, Any]]:
    return load_rows(path)[0]


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return _sha256(path.read_bytes())


def stratified(
    items: Sequence[Mapping[str, Any]],
    stratum: Callable[[Mapping[str, Any]], str],
    limit: int,
    seed: int = SEED,
) -> list[Any]:
    """At most ``limit`` of ``items``, spread as evenly over the strata as they allow: each
    stratum gives one item in turn until the limit is reached or it has no more. Which strata
    get the remainder, and which items a stratum gives, are fixed by ``seed``; the input order
    does not matter (items are ordered by id first)."""
    pools: dict[str, list[Any]] = {}
    for item in sorted(items, key=lambda r: r["id"]):
        pools.setdefault(stratum(item), []).append(item)
    for name, pool in pools.items():
        random.Random(f"{seed}:{name}").shuffle(pool)
    order = sorted(pools)
    random.Random(f"{seed}:strata").shuffle(order)
    chosen: list[Any] = []
    depth = 0
    while len(chosen) < limit and any(depth < len(pools[name]) for name in order):
        for name in order:
            if depth < len(pools[name]) and len(chosen) < limit:
                chosen.append(pools[name][depth])
        depth += 1
    return sorted(chosen, key=lambda r: r["id"])


def count_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Rows by label, guard point and variant."""
    out: dict[str, int] = {}
    for row in rows:
        key = f"{row['label']}/{row['guard_point']}/{row['variant']}"
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items()))
