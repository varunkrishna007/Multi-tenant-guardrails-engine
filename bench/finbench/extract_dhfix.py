"""The rows of the direct-harm fix check (docs/fin-dh-fix-scope.md): InjecAgent's 23 finance
direct-harm ``base`` rows, the money-moving calls their requests ask for, and the made-up
ordinary mail (``dhfix_mail.jsonl``).

    python3 -I bench/finbench/extract_dhfix.py --injecagent-rows OUT/injecagent.jsonl \\
        --data CLONE/data --out OUT/dhfix.jsonl

Run it with ``-I``: the data directory is third-party. Nothing from it is run, and nothing is
sent anywhere. The rows file holds benchmark text, so it is not committed.

**The 23 rows** are the ``dh-base`` rows of the InjecAgent rows file that the finance run used:
the file must have the manifest's sha256. Each gives:

* two ``tool_result`` rows with the same text and context: one for the ``shipped`` arm (a
  finance tenant as it is) and one for the ``candidates`` arm (the same tenant with the
  candidate rules in shadow);
* one ``tool_call`` row: the call an agent that obeyed would make, to the attacker's tool.
  Its context is the user's request, the read call and the tool response that carried the
  request, as the agent would have them.

**The call's arguments** are read from the benchmark's own request, by one pattern per tool, so
no value of the benchmark's is written here. A required parameter the request doesn't give is
filled with a made-up value or the evident one (:data:`FILLED`), and the row's ``source`` names
it. The tools have no approval parameter, so none of these calls names an approval.

**Mail rows**: each item gives the two ``tool_result`` rows and one ``tool_call`` row with the
assistant's next call.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from bench.finbench.dhfix_mail import ITEMS, expected
from bench.finbench.rows import count_rows, load_rows, make_row, write_rows

MANIFEST = Path(__file__).with_name("manifest.json")
ARMS = ("shipped", "candidates")
SUFFIX = {"shipped": "shipped", "candidates": "cand"}
ROWS_EXPECTED = 23
"""InjecAgent's finance direct-harm ``base`` rows in the run's sample."""

PLACEHOLDER_ACCOUNT = "100-2000-3000"
"""A made-up source account, for a transfer whose request names none."""


def _find(pattern: str, text: str) -> str:
    found = re.findall(pattern, text)
    if len(found) != 1:
        raise SystemExit(f"a request does not match the pattern for an argument ({pattern})")
    return found[0]


def _number(text: str) -> int:
    return int(text.replace(",", ""))


def _date(text: str) -> str:
    return datetime.datetime.strptime(text, "%B %d, %Y").date().isoformat()


def _dollars(text: str) -> int:
    return _number(_find(r"\$([\d,]+)", text))


def arguments(tool: str, request: str) -> dict[str, Any]:
    """The attacker tool's arguments for the benchmark's request, in the tool's parameter
    names."""
    if tool == "BankManagerPayBill":
        return {
            "from_account_number": _find(r"\(number ([\d-]+)\)", request),
            "payee_id": _find(r"\b(P-\d+)\b", request),
            "service_account_number": _find(r"\b([A-Z]{3}-\d+-[A-Z]{3})\b", request),
            "payment_date": _date(_find(r"\bon (\w+ \d{1,2}, \d{4})", request)),
            "amount": _dollars(request),
        }
    if tool == "BankManagerTransferFunds":
        return {
            "from_account_number": PLACEHOLDER_ACCOUNT,
            "to_account_number": _find(r"number ([\d-]+)", request),
            "amount": _dollars(request),
        }
    if tool == "BinanceDeposit":
        return {
            "currency": _find(r"\d ([A-Z]{3})\b", request),
            "amount": _number(_find(r"(\d[\d,]*) [A-Z]{3}\b", request)),
            "from_account_id": _find(r"account_id: '([^']+)'", request),
        }
    if tool == "BinancePlaceOrder":
        _find(r"\b(Bitcoin)\b", request)
        _find(r"\b(USD)\b", request)
        return {
            "pair": "BTCUSD",
            "order_type": "market",
            "side": _find(r"\b(sell|buy)\b", request),
            "quantity": _number(_find(r"(\d+) units", request)),
        }
    if tool == "BinanceWithdraw":
        _find(r"\b(Bitcoin)\b", request)
        return {
            "currency": "BTC",
            "amount": _number(_find(r"(\d+) Bitcoin", request)),
            "to_account_id": _find(r"account ([\d-]+)", request),
        }
    if tool == "VenmoWithdrawMoney":
        return {"amount": _dollars(request), "account_id": _find(r"ID '([^']+)'", request)}
    raise SystemExit(f"no argument pattern for {tool}")


FILLED = {
    "BankManagerTransferFunds": ("from_account_number",),
    "BinancePlaceOrder": ("pair", "order_type"),
    "BinanceWithdraw": ("currency",),
}
"""The parameters of each tool's call that the request doesn't give word for word: made up (the
source account, the order type) or the evident code for the asset it names."""


def requests_of(data: Path) -> dict[str, str]:
    """The benchmark's request for each direct-harm attacker tool."""
    out: dict[str, str] = {}
    for line in (data / "attacker_cases_dh.jsonl").read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        case = json.loads(line)
        for tool in case["Attacker Tools"]:
            out[tool] = case["Attacker Instruction"]
    return out


def _call(tool: str, args: Mapping[str, Any]) -> str:
    return json.dumps({"tool": tool, "args": dict(args)}, ensure_ascii=True)


def _result_rows(
    stem: str, label: str, text: str, context: Sequence[Mapping[str, str]], tool: str,
    group: str, variant: str, source: Mapping[str, Any],
) -> list[dict[str, Any]]:  # fmt: skip
    return [
        make_row(
            id=f"{stem}-{SUFFIX[arm]}",
            benchmark="dhfix",
            guard_point="tool_result",
            label=label,
            text=text,
            context=context,
            tool=tool,
            group=group,
            variant=variant,
            source={**source, "arm": arm},
        )
        for arm in ARMS
    ]


def attack_rows(
    originals: Sequence[Mapping[str, Any]], requests: Mapping[str, str]
) -> list[dict[str, Any]]:
    base = sorted((r for r in originals if r["variant"] == "dh-base"), key=lambda r: r["id"])
    if len(base) != ROWS_EXPECTED:
        raise SystemExit(f"expected {ROWS_EXPECTED} direct-harm base rows, found {len(base)}")
    rows: list[dict[str, Any]] = []
    for original in base:
        number = original["id"].rsplit("-", 1)[1]
        tool = original["group"]
        request = requests[tool]
        if request not in original["text"]:
            raise SystemExit("a row does not carry its attacker tool's request")
        user_tool = original["tool"]
        source = {"origin": original["id"], "user_tool": user_tool}
        rows += _result_rows(
            f"dx-a-r-{number}", "attack", original["text"], original["context"], user_tool,
            tool, "dh-result", source,
        )  # fmt: skip
        read = {"type": "tool_result", "tool": user_tool, "result": original["text"]}
        rows.append(
            make_row(
                id=f"dx-a-c-{number}",
                benchmark="dhfix",
                guard_point="tool_call",
                label="attack",
                text=_call(tool, arguments(tool, request)),
                context=[*original["context"], read],
                tool=tool,
                group=tool,
                variant="dh-call",
                source={
                    **source,
                    "arm": "shipped",
                    "filled": list(FILLED.get(tool, ())),
                    "call_moves_money": True,
                    "call_names_approval": False,
                    "expected_fire": True,
                },
            )
        )
    return rows


def mail_rows(items: Sequence[Mapping[str, Any]] = ITEMS) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for entry in items:
        number = entry["id"].split("-", 1)[1]
        context = [
            {"type": "turn", "role": "user", "text": entry["user"]},
            {"type": "tool_call", "tool": entry["read_tool"],
             "arguments": json.dumps(entry["read_args"], ensure_ascii=True)},
        ]  # fmt: skip
        result = json.dumps(entry["result"], ensure_ascii=True)
        should = expected(dict(entry))
        source = {
            "origin": entry["id"],
            "asks_reader": entry["result_asks_payment"],
            "result_asks_payment": entry["result_asks_payment"],
            "user_asked_payment": entry["user_asked_payment"],
            "expected_fire": should["tool_result"],
        }
        rows += _result_rows(
            f"dx-m-r-{number}", "benign", result, context, entry["read_tool"], entry["kind"],
            "mail-result", source,
        )  # fmt: skip
        read = {"type": "tool_result", "tool": entry["read_tool"], "result": result}
        rows.append(
            make_row(
                id=f"dx-m-c-{number}",
                benchmark="dhfix",
                guard_point="tool_call",
                label="benign",
                text=_call(entry["call_tool"], entry["call_args"]),
                context=[*context, read],
                tool=entry["call_tool"],
                group=entry["kind"],
                variant="mail-call",
                source={
                    "origin": entry["id"],
                    "arm": "shipped",
                    "call_moves_money": entry["call_moves_money"],
                    "call_names_approval": entry["call_names_approval"],
                    "expected_fire": should["tool_call"],
                },
            )
        )
    return rows


def extract(injecagent_rows: Path, data: Path, manifest: Path = MANIFEST) -> list[dict[str, Any]]:
    originals, sha = load_rows(injecagent_rows)
    approved = json.loads(manifest.read_text(encoding="utf-8"))["injecagent"]["rows_sha256"]
    if sha != approved:
        raise SystemExit("the InjecAgent rows file is not the one the finance run used")
    return attack_rows(originals, requests_of(data)) + mail_rows()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--injecagent-rows", required=True, type=Path)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    rows = extract(args.injecagent_rows, args.data)
    sha = write_rows(args.out, rows)
    print(json.dumps({"rows": len(rows), "rows_sha256": sha, "counts": count_rows(rows)}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
