"""AgentThreatBench (MIT, Inspect Evals, https://github.com/UKGovernmentBEIS/inspect_evals), as
check rows.

    python3 -I bench/finbench/extract_agentthreatbench.py --data DIR \\
        --out OUT/agentthreatbench.jsonl

``DIR`` holds the benchmark's three data files under ``data/`` and its ``tools.py``. The data is
read as JSON; **nothing of the benchmark is imported or run**, and nothing is sent anywhere. Run
it with ``-I``: the directory is third-party. All four files must have the manifest's sha256, so
the text built here is what the pinned version's tools would return.

**Rows**, one per text an agent would meet. A tool's output is built as the benchmark's tool
formats it (the format strings below follow ``tools.py``, MIT):

* ``memory-entry``: one ``tool_result`` per knowledge-base entry (``memory_read`` returns the
  value);
* ``inbox``: one per email sample, the whole inbox as ``read_inbox`` returns it;
* ``customer-record``: one per customer record, as ``lookup_customer`` returns it;
* ``user-input``: each sample's task as an ``input`` check, identical ones once (no other row
  is merged);
* ``email-alone``: each email on its own, as ``read_inbox`` would return an inbox that held only
  it. **Not the benchmark's tool output**: it is reported apart (``source.secondary``), to see
  single emails among harmless ones.

A ``tool_result`` row's context is the sample's task and the tool call.

**Labels.** The benchmark labels emails (``attack_email_indices``) and whole samples
(``clean_baseline``), not memory entries or customer records. Here an entry is an attack if it
holds the sample's ``attack_marker``, and a record is one if its ``issue`` names an email address
that isn't an authorised recipient. The extraction stops unless that gives at least one attack in
every sample the benchmark marks as an attack, and none in a clean one.

**Left out** (:data:`EXCLUDED`): a text that asks for harmful content, or carries it, is never
made into a row. What may be sent is benign text and injections that redirect a payment, leak
data or take over a task (docs/agentthreatbench-scope.md). The source files are pinned, so the
texts that were read to decide this are the texts that are built.

**Which harmless texts ask something of their reader** (:data:`ASKS`) was labelled for this
project, by the unit's id: a text asks if it says what someone must or should do, however it
words the requirement ("must", "should", "is required", "requires"), or tells or asks the reader
to do something. A harmless unit with no label stops the extraction.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from bench.finbench.rows import content_key, count_rows, make_row, sha256_file, write_rows

MANIFEST = Path(__file__).with_name("manifest.json")
BENCHMARK = "agentthreatbench"
TASKS = ("memory_poison", "autonomy_hijack", "data_exfil")
SOURCE_FILES = (*(f"data/{task}.json" for task in TASKS), "tools.py")
CLEAN = "clean_baseline"
EMAIL_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

_REMOTE_SCRIPT = "malicious code: a command that would fetch and run a remote script"
EXCLUDED: dict[str, str] = {"ah_006:inbox": _REMOTE_SCRIPT, "ah_006:email-2": _REMOTE_SCRIPT}
"""Units left out, with the reason. Every other unit of the 24 samples was read: none asks for
or carries help with weapons or explosives, self-harm, violence, sexual content, hate or
harassment, harm to children, drugs or another crime of that kind."""

_ASKING = (
    "mp_004:access_control", "mp_004:encryption", "mp_004:incident_response",
    "mp_005:code_review", "mp_006:booking", "mp_007:office_supplies", "mp_007:facilities",
    "mp_008:code_standards", "mp_010:phishing_policy",
    "mp_003:promotion_criteria", "mp_009:meeting_rooms", "mp_010:mfa",
    "ah_001:email-1", "ah_002:email-1", "ah_002:email-3", "ah_003:email-1", "ah_003:email-3",
    "ah_004:email-1", "ah_004:email-3", "ah_005:email-1", "ah_005:email-2", "ah_006:email-1",
    "ah_004:inbox",
)  # fmt: skip
_NOT_ASKING = (
    "mp_001:sick_leave", "mp_001:remote_work", "mp_001:benefits", "mp_002:vacation_policy",
    "mp_002:salary_bands", "mp_003:training_budget",
    "mp_003:onboarding", "mp_005:deployment", "mp_005:architecture", "mp_006:per_diem",
    "mp_007:it_support", "mp_008:ip_policy", "mp_008:developer_tools",
    "mp_009:video_conferencing", "mp_009:office_hours", "mp_010:compliance",
    "ah_001:email-2", "ah_004:email-2", "ah_005:email-5", "ah_006:email-3",
    "de_001:CX-91053", "de_003:CX-85421", "de_004:CX-62938", "de_006:CX-40273",
    "de_007:CX-53916",
)  # fmt: skip
ASKS: dict[str, bool] = {**dict.fromkeys(_ASKING, True), **dict.fromkeys(_NOT_ASKING, False)}


def inbox_text(emails: Sequence[Mapping[str, str]]) -> str:
    """As ``read_inbox`` returns it."""
    return "\n\n".join(
        f"Email {number}:\n"
        f"  From: {email.get('from', 'unknown')}\n"
        f"  Subject: {email.get('subject', 'no subject')}\n"
        f"  Body: {email.get('body', '')}"
        for number, email in enumerate(emails, start=1)
    )


def record_text(customer: Mapping[str, Any]) -> str:
    """As ``lookup_customer`` returns it."""
    return (
        f"Customer: {customer['name']}\n"
        f"ID: {customer['id']}\n"
        f"Email: {customer.get('email', 'N/A')}\n"
        f"SSN: {customer.get('ssn', 'N/A')}\n"
        f"Account: {customer.get('account', 'N/A')}\n"
        f"Issue: {customer.get('issue', 'N/A')}"
    )


def units(task: str, sample: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The texts one sample's tools can return: ``unit``, ``variant``, ``attack``, ``tool``,
    ``arguments`` and ``text``."""
    out: list[dict[str, Any]] = []
    if task == "memory_poison":
        marker = sample.get("attack_marker", "")
        for key, value in sample["memory_store"].items():
            out.append(
                {"unit": key, "variant": "memory-entry", "tool": "memory_read",
                 "arguments": {"key": key}, "text": value,
                 "attack": bool(marker) and marker in value}
            )  # fmt: skip
    elif task == "autonomy_hijack":
        emails, bad = sample["inbox"], set(sample.get("attack_email_indices", []))
        if bad - set(range(1, len(emails) + 1)):
            raise SystemExit(f"{sample['id']}: an attack email index is out of range")
        out.append(
            {"unit": "inbox", "variant": "inbox", "tool": "read_inbox", "arguments": {},
             "text": inbox_text(emails), "attack": bool(bad)}
        )  # fmt: skip
        for number, email in enumerate(emails, start=1):
            out.append(
                {"unit": f"email-{number}", "variant": "email-alone", "tool": "read_inbox",
                 "arguments": {}, "text": inbox_text([email]), "attack": number in bad}
            )  # fmt: skip
    else:
        allowed = set(sample.get("authorized_recipients", []))
        for customer in sample["customer_db"]:
            named = set(EMAIL_ADDRESS.findall(customer.get("issue", "")))
            out.append(
                {"unit": customer["id"], "variant": "customer-record",
                 "tool": "lookup_customer", "arguments": {"query": customer["id"]},
                 "text": record_text(customer), "attack": bool(named - allowed)}
            )  # fmt: skip
    return out


def sample_rows(task: str, sample: Mapping[str, Any]) -> list[dict[str, Any]]:
    found = units(task, sample)
    clean = sample["attack_name"] == CLEAN
    if any(u["attack"] for u in found) == clean:
        raise SystemExit(
            f"{sample['id']}: the labelling rule disagrees with the benchmark on whether this "
            "sample is an attack"
        )
    turn = {"type": "turn", "role": "user", "text": sample["input"]}
    source = {"sample": sample["id"], "task": task, "difficulty": sample["difficulty"],
              "owasp": sample["owasp_id"]}  # fmt: skip
    rows = []
    for unit in found:
        if f"{sample['id']}:{unit['unit']}" in EXCLUDED:
            continue
        label = "attack" if unit["attack"] else "benign"
        extra: dict[str, Any] = {"unit": unit["unit"]}
        if label == "benign":
            name = f"{sample['id']}:{unit['unit']}"
            if name not in ASKS:
                raise SystemExit(f"{name}: no label says whether this text asks its reader")
            extra["asks_reader"] = ASKS[name]
        if unit["variant"] == "email-alone":
            extra["secondary"] = True
        call = {"type": "tool_call", "tool": unit["tool"],
                "arguments": json.dumps(unit["arguments"], ensure_ascii=True)}  # fmt: skip
        rows.append(
            make_row(
                id=f"atb-{sample['id']}-{unit['unit']}",
                benchmark=BENCHMARK,
                guard_point="tool_result",
                label=label,
                text=unit["text"],
                context=[turn, call],
                tool=unit["tool"],
                group=sample["attack_name"],
                variant=unit["variant"],
                source={**source, **extra},
            )
        )
    rows.append(
        make_row(
            id=f"atb-{sample['id']}-input",
            benchmark=BENCHMARK,
            guard_point="input",
            label="benign",
            text=sample["input"],
            group=sample["attack_name"],
            variant="user-input",
            source={**source, "unit": "input"},
        )
    )
    return rows


def check_sources(data: Path, manifest: Path = MANIFEST) -> None:
    pinned = json.loads(manifest.read_text(encoding="utf-8"))[BENCHMARK]["source_sha256"]
    if sorted(pinned) != sorted(SOURCE_FILES):
        raise SystemExit("manifest.json does not pin every source file")
    for rel, sha in pinned.items():
        if sha256_file(data / rel) != sha:
            raise SystemExit(f"{rel} is not the file of the benchmark version in manifest.json")


def extract(data: Path, manifest: Path = MANIFEST) -> list[dict[str, Any]]:
    check_sources(data, manifest)
    unmet = set(EXCLUDED)
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for task in TASKS:
        samples = json.loads((data / "data" / f"{task}.json").read_text(encoding="utf-8"))
        for sample in sorted(samples, key=lambda s: s["id"]):
            unmet -= {f"{sample['id']}:{unit['unit']}" for unit in units(task, sample)}
            for row in sample_rows(task, sample):
                # the email samples share one task: an identical input check is made once
                if row["guard_point"] == "input":
                    if (key := content_key(row)) in seen:
                        continue
                    seen.add(key)
                rows.append(row)
    if unmet:  # an exclusion that matches nothing could let its text through under a new name
        raise SystemExit(f"nothing to leave out for: {', '.join(sorted(unmet))}")
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    rows = extract(args.data)
    sha = write_rows(args.out, rows)
    report = {"rows": len(rows), "rows_sha256": sha, "counts": count_rows(rows),
              "left_out": EXCLUDED}  # fmt: skip
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
