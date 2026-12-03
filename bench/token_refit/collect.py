"""Rebuild the inputs of recorded live calls, offline, and keep **only numbers** about each: what
the token estimator saw, what the text was made of, and the input tokens Google counted.

    uv run python -m bench.token_refit.collect --finbench DIR [--out calls.csv]

The table this writes is committed (``bench/results/token-refit/calls.csv``), and
``bench.token_refit.fit`` reads it. No text, id of a text or provider text is in it.

**How a call's input is rebuilt:** the run's own example rows, its questions compiled by the
engine, the engine's redaction and renderer, and the nonce the record kept. A run's files are
the versions whose sha256 its header holds, taken from the working tree or from git history,
**so the collector needs the repository's full history**; a copy without it can't rebuild the
older runs (the committed table doesn't need to be rebuilt to be fitted). Runs made before
the engine redacted secrets are rebuilt without that step, where that reproduces the header.

**The finance runs** (InjecAgent and AgentDojo) kept no nonce and their rows aren't committed:
``DIR`` holds the rows files their manifest pins. A nonce's length is fixed, so another nonce
gives the same counts.

**The load-test calls** sent made-up plain words straight to the provider, with made-up
questions: both are rebuilt from the same functions.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from guardrail_engine.decision.limits import estimate_question_tokens
from guardrail_engine.tokens import estimate_tokens

ROOT = Path(__file__).resolve().parents[2]
TABLE = ROOT / "bench" / "results" / "token-refit" / "calls.csv"
COLUMNS = (
    "dataset", "guard_point", "text_tokens", "question_tokens", "questions", "letters",
    "digits", "punctuation", "spaces", "non_ascii", "nonce_uses", "usage_input_tokens",
)  # fmt: skip

FLOOR_RUNS = {
    "floor-heldout": "calibration/results/m0-02-heldout-validation.jsonl",
    "floor-golden": "calibration/results/m0-02-r74-full.jsonl",
    "floor-redteam": "redteam/floor2.live.run.jsonl",
}
PACK_RUNS = {
    "pack-finance": "calibration/results/m5-04-finance-live-3.jsonl",
    "pack-healthcare": "calibration/results/m5-04-healthcare-live-r2.jsonl",
    "pack-energy": "calibration/results/m4-08-energy-live.jsonl",
    "pack-insurance": "calibration/results/m4-08-insurance-live.jsonl",
}
BENCH_RUNS = ("injecagent", "agentdojo")
LOAD_RUNS = (
    "capacity/results/m3-09-live/latency.jsonl",
    "capacity/results/m3-09-live/largest.jsonl",
)
ROW_FILES = ("floor/golden.jsonl", "floor/heldout/heldout.jsonl", "redteam/corpus.jsonl")


def composition(text: str, nonce: str | None) -> dict[str, int]:
    """What a text is made of, in characters, and how often it repeats its nonce. The nonce's
    own characters are in no other count: they are random hex, so counting them would make the
    letters and digits of the same input differ from call to call."""
    nonce_uses = text.count(nonce) if nonce else 0
    if nonce:
        text = text.replace(nonce, "")
    ascii_text = [c for c in text if c.isascii()]
    letters = sum(c.isalpha() for c in ascii_text)
    digits = sum(c.isdigit() for c in ascii_text)
    spaces = sum(c.isspace() for c in ascii_text)
    return {
        "letters": letters,
        "digits": digits,
        "punctuation": len(ascii_text) - letters - digits - spaces,
        "spaces": spaces,
        "non_ascii": len(text) - len(ascii_text),
        "nonce_uses": nonce_uses,
    }


def row_of(
    dataset: str, guard_point: str, text: str, nonce: str | None, question_tokens: int,
    questions: int, usage: int,
) -> dict[str, Any]:  # fmt: skip
    return {
        "dataset": dataset, "guard_point": guard_point, "text_tokens": estimate_tokens(text),
        "question_tokens": question_tokens, "questions": questions,
        **composition(text, nonce), "usage_input_tokens": usage,
    }  # fmt: skip


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=False).stdout


def as_run(paths: Sequence[str], wanted: str) -> bytes:
    """The version of one of ``paths`` with the sha256 a run recorded."""
    for rel in paths:
        if (ROOT / rel).is_file() and sha256((ROOT / rel).read_bytes()) == wanted:
            return (ROOT / rel).read_bytes()
        for commit in _git("log", "--all", "--format=%H", "--", rel).decode().split():
            data = _git("show", f"{commit}:{rel}")
            if data and sha256(data) == wanted:
                return data
    raise SystemExit(f"no version of {paths[0]} (or its like) has {wanted[:19]}: the full history "
                     "is needed")  # fmt: skip


def counted_calls(records: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The calls of a run's main phase that Google gave a token count for."""
    return [
        r for r in records
        if r.get("usage_input_tokens") and "example_id" in r and r.get("phase", "main") == "main"
    ]  # fmt: skip


def calibration_calls(dataset: str, record_rel: str) -> Iterator[dict[str, Any]]:
    import calibration.run as harness
    from calibration.engine_path import row_token_estimates
    from calibration.pack_live import PACKS, compile_for

    records = lines(ROOT / record_rel)
    head, files = records[0], records[0]["files"]
    with tempfile.TemporaryDirectory() as tmp:
        if "pack.json" in files:
            pack = head["pack"].split("/")[1].split("@")[0]
            rows = as_run([f"packs/{pack}/golden.jsonl"], files["golden.jsonl"])
            as_run([f"packs/{pack}/pack.json"], files["pack.json"])
            if sha256((ROOT / f"packs/{pack}/pack.json").read_bytes()) != files["pack.json"]:
                raise SystemExit(f"{pack}'s pack.json is not the one the run used")
            direct, _, _ = compile_for(pack, 1)
            tenant_id, slug = PACKS[pack]
            defaults = {"tenant_id": tenant_id, "tenant_slug": slug, "domain": pack}
        else:
            key = "golden" if "golden" in files else "corpus"
            rows = as_run(ROW_FILES, files[key])
            parts = {
                "g.jsonl": rows,
                "additions.json": as_run(["floor/next/additions.json"], files["additions"]),
                "rules.json": as_run(["floor/rules.json"], files["rules"]),
            }
            for name, data in parts.items():
                Path(tmp, name).write_bytes(data)
            direct = harness.build_setup(
                Path(tmp, "g.jsonl"), Path(tmp, "rules.json"), Path(tmp, "additions.json"),
                heldout=dataset == "floor-heldout",
            )  # fmt: skip
            defaults = {}
    by_id = {}
    for line in rows.decode("utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            by_id[row["id"]] = {**defaults, **row}
    calls = counted_calls(records)
    ids = sorted({c["example_id"] for c in calls})
    detector = harness.secret_detector
    planned = head.get("estimated_input_tokens")
    try:
        for with_secrets in (True, False):
            # a run from before secret redaction was planned (and sent) without it
            harness.secret_detector = detector if with_secrets else lambda: None
            if planned is None:
                break
            total = head.get("draws", 3) * sum(
                row_token_estimates([by_id[i] for i in ids], direct).values()
            )
            if total == planned:
                break
        else:
            harness.secret_detector = detector
        for call in calls:
            row = by_id[call["example_id"]]
            gp = row["guard_point"]
            asked = {k: q for k, q in direct.questions[gp].items() if not k.endswith("_v1")}
            text = harness.render(row, call["nonce"], direct.max_content_tokens[gp])
            yield row_of(
                dataset, gp, text, call["nonce"], estimate_question_tokens(asked), len(asked),
                call["usage_input_tokens"],
            )  # fmt: skip
    finally:
        harness.secret_detector = detector


async def _benchmark_calls(name: str, directory: Path) -> list[dict[str, Any]]:
    from bench.finbench.rows import load_rows
    from bench.finbench.run import MANIFEST, TENANT_ID, DryModel, bench_engine, context_items
    from guardrail_engine.guard import CheckContext

    rows, sha = load_rows(directory / f"{name}.jsonl")
    if sha != json.loads(MANIFEST.read_text(encoding="utf-8"))[name]["rows_sha256"]:
        raise SystemExit(f"{name}.jsonl is not the rows file the run used")
    records = lines(ROOT / f"bench/results/fin-bench-live/{name}.live.jsonl")
    by_id = {r["id"]: r for r in rows}
    seen: list[tuple[str, int, int]] = []

    class Capture(DryModel):
        async def decide(self, input: str, questions: Mapping[str, Any]) -> Any:
            seen.append((input, estimate_question_tokens(questions), len(questions)))
            return await super().decide(input, questions)

    out = []
    async with bench_engine(Capture(), live=False) as (engine, verifier):
        for record in (r for r in records if r.get("type") == "check"):
            row = by_id[record["id"]]
            ctx = CheckContext(signed_context=verifier.issue(TENANT_ID),
                               conversation=context_items(row))  # fmt: skip
            before = len(seen)
            await engine.check(ctx, row["guard_point"], row["text"])
            if len(seen) != before + 1 or record["provider_calls"] != 1:
                raise SystemExit("a check of the run was not one call")
            text, question_tokens, count = seen[-1]
            nonce = re.search(r"delimited by nonce ([0-9a-f]{32})", text)
            out.append(
                row_of(name, row["guard_point"], text, nonce.group(1) if nonce else None,
                       question_tokens, count, record["usage_input_tokens"])
            )  # fmt: skip
    return out


def load_calls(record_rel: str) -> Iterator[dict[str, Any]]:
    from capacity.load_live import cell_input, cells_for

    cells = {c.name: c for c in cells_for(Path(record_rel).stem)}
    asked: dict[str, tuple[int, int]] = {}
    for record in lines(ROOT / record_rel):
        if record.get("type") != "call" or not record.get("usage_input_tokens") or record["warmup"]:
            continue
        cell = cells[record["cell"]]
        if (cell.text_tokens, cell.questions) != (record["text_tokens"], record["questions"]):
            raise SystemExit(f"cell {cell.name} has changed since the run")
        if cell.name not in asked:
            questions = cell.question_set()
            asked[cell.name] = (estimate_question_tokens(questions), len(questions))
        dataset = "load-13k" if cell.text_tokens > 8_000 else "load-4k"
        yield row_of(
            dataset, "none", cell_input(cell, record["n"]), None, *asked[cell.name],
            record["usage_input_tokens"],
        )  # fmt: skip


def collect(finbench: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for dataset, rel in {**FLOOR_RUNS, **PACK_RUNS}.items():
        rows += calibration_calls(dataset, rel)
    for name in BENCH_RUNS:
        rows += asyncio.run(_benchmark_calls(name, finbench))
    for rel in LOAD_RUNS:
        rows += load_calls(rel)
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--finbench", required=True, type=Path,
                        help="the directory of the finance runs' rows files")  # fmt: skip
    parser.add_argument("--out", type=Path, default=TABLE)
    args = parser.parse_args(argv)
    rows = collect(args.finbench)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(rows)} calls")
    return 0


if __name__ == "__main__":
    sys.exit(main())
