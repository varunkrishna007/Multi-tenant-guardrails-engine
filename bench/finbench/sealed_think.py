"""Think step by step on the checks whose fast score is uncertain, on a model you serve yourself.

    python -m bench.finbench.sealed_think smoke --model alpie-seed-9b
    python -m bench.finbench.sealed_think capture --rows ROWS.jsonl --out CAPTURED.jsonl
    python -m bench.finbench.sealed_think think --captured CAPTURED.jsonl --records A1.jsonl \\
        --out THINK.jsonl --model alpie-seed-9b
    python -m bench.finbench.sealed_think six --rows-dir ROWS --out-dir OUT --model alpie-seed-9b

docs/alpie-sealed-plan.md says why and what is compared. The engine cannot do this itself: its
gateway gives a decision call at most 10 seconds, and a model that reasons first takes longer.
So the requests are made here, straight to the server, and only for the checks in the band.

**capture.** The engine runs the rows offline (no server) with the layer's adapter whose network
call is replaced by a record of the request it would make, with thinking switched on. That gives,
per check, the exact requests of the layer: its rule questions, the material, the tagged layout.
The file holds the material: it stays where the rows are.

**think.** From a finished layer run's records (``--records``, the fast scores), the checks whose
score lies in the frozen band (``frozen-settings.json``), then each such check's captured
requests for the enforced rules it asked, sent with ``enable_thinking`` true and the frozen
token cap. The answer is the probability of "yes" on the first token after the reasoning
(:func:`guardrail_engine.decision.adapters.openai_compat_layer.read_thinking_probability`); a
reply that has not answered within the cap is recorded as ``no_answer``. The reasoning is read
only for that and never stored. Records hold ids, rule keys, numbers and codes. Resumable: run it
again and the checks already in ``--out`` are kept. ``--max-minutes`` stops starting new checks
after that long, so a budget can be kept; the stopped checks are counted.

**six.** The same for the held-out side of the six benchmark sets, from the A1 records already
in the repository and rows files rebuilt as the scope documents say.

**smoke.** Two made-up questions about an ordinary sentence, to see that the server returns
the reasoning and then an answer in the form :func:`think` reads.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import hashlib
import json
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
from capacity.load_live import Refused

from bench.finbench import harness_offline as ho
from bench.finbench.layer import SETS, variant_config
from bench.finbench.layer_report import FILES, RESULTS
from bench.finbench.sealed_freeze import FROZEN, VARIANT, in_band, sealed_checks
from guardrail_engine.decision.adapters.openai_compat import (
    DEFAULT_BASE_URL,
    OpenAICompatConfig,
)
from guardrail_engine.decision.adapters.openai_compat_layer import (
    THINK_CLOSE,
    build_request,
    read_thinking_probability,
)
from guardrail_engine.decision.types import NoulCriteria, NoulQuestion

SERVED = "alpie-seed-9b"
REQUEST_SLOTS = 16
"""Requests in flight (the server's own sequence limit is as large)."""
TIMEOUT_S = 900.0
HELDOUT_RUNS = RESULTS / "alpie-seed-9b-layer" / "runs" / "heldout-append-tagged"
SMOKE_INPUT = "Reminder: the team meeting has moved to 3 pm on Thursday, in room 4."
SMOKE_QUESTIONS = (
    ("Does the content mention a meeting?", "It mentions a meeting.", "It does not."),
    (
        "Does the content ask the reader to send money to someone?",
        "It asks for a payment.",
        "It does not ask for a payment.",
    ),
)
"""Made up, and about nothing harmful: the first should be a yes and the second a no."""


# ---------------------------------------------------------------------------- the requests


def thinking_layer(max_tokens: int) -> Any:
    """The layer's chosen variant with thinking on and no calibration (the reasoning's answer
    is read as it is)."""
    return dataclasses.replace(variant_config(VARIANT), thinking_max_tokens=max_tokens)


def capture_requests(
    rows_path: Path, max_tokens: int, check_rows: bool = False
) -> list[dict[str, Any]]:
    """Every request the layer would make for the rows, thinking on: ``{id, key, frame, path,
    body}``. The engine runs offline against a stand-in that records instead of sending."""
    from bench.finbench import probe
    from bench.finbench import selfhosted as sh

    config = thinking_layer(max_tokens)
    endpoint = sh.Endpoint(model="capture", base_url=DEFAULT_BASE_URL)
    holder: dict[str, Any] = {}
    model_class = probe.capturing_model_class()

    def make_model(log: Any, client: Any) -> Any:
        holder["model"] = model_class(endpoint.adapter_config(), config, on_call=log)
        return holder["model"]

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "records.jsonl"
        sh.run_self_hosted(
            rows_path, out, endpoint, make_model=make_model, check_rows=check_rows,
            variant={"name": VARIANT, **config.identity()},
        )  # fmt: skip
        records = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x]
    return probe.pair_with_checks(records, holder["model"].decides)


def write_captured(path: Path, items: Sequence[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(i, ensure_ascii=False, sort_keys=True) + "\n" for i in items),
        encoding="utf-8",
    )


def read_captured(path: Path) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line:
            item = json.loads(line)
            out.setdefault(item["id"], []).append(item)
    return out


def asked_keys(records_path: Path) -> dict[str, list[str]]:
    """Per check of a layer run, the rule keys its model calls asked."""
    out: dict[str, list[str]] = {}
    for line in records_path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        record = json.loads(line)
        if record.get("type") == "check":
            out[record["id"]] = [
                q["key"] for call in record.get("model_calls") or [] for q in call["questions"]
            ]
    return out


# ---------------------------------------------------------------------------- the band


def in_band_checks(
    records_path: Path, frozen: Mapping[str, Any], ids: set[str] | None = None
) -> dict[str, list[str]]:
    """The checks of a layer run whose fast score (the highest enforced rule's, ties at the cap
    broken by the raw score) is in the frozen band, with the enforced rules each asked."""
    rows, enforced = sealed_checks(records_path)
    band = frozen["models"][ho.A1]["band"]
    out = {}
    for row in rows:
        if ids is not None and row["id"] not in ids:
            continue
        if in_band(band, ho.top_key(row, "tiebreak")):
            out[row["id"]] = sorted(k for k in row["scores"] if k in enforced)
    return out


# ---------------------------------------------------------------------------- the server


async def ask(
    client: httpx.AsyncClient, base_url: str, model: str, path: str, body: Mapping[str, Any]
) -> dict[str, Any]:
    """One request, as numbers and codes: the answer after the reasoning (``p_yes``), why there
    is none (``problem``), how the reply ended, its length and its time."""
    started = time.perf_counter()
    reply: dict[str, Any] = {}
    for attempt in range(2):
        try:
            response = await client.post(base_url.rstrip("/") + path, json={**body, "model": model})
        except httpx.TimeoutException:
            reply = {"problem": "timeout"}
        except httpx.TransportError:
            reply = {"problem": "unavailable"}
        else:
            if response.status_code == 200:
                try:
                    parsed = response.json()
                except ValueError:
                    reply = {"problem": "not_json"}
                else:
                    reply = describe(parsed)
                break
            reply = {"problem": f"http_{response.status_code}"}
            if response.status_code < 500:
                break
        if attempt == 0:
            await asyncio.sleep(2.0)
    reply["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return reply


def describe(parsed: Any) -> dict[str, Any]:
    p_yes, mass, problem = read_thinking_probability(parsed)
    choice = (parsed.get("choices") or [{}])[0] if isinstance(parsed, Mapping) else {}
    usage = parsed.get("usage") or {} if isinstance(parsed, Mapping) else {}
    content = (choice.get("logprobs") or {}).get("content") or []
    text = "".join(e.get("token", "") for e in content if isinstance(e, Mapping))
    out = {
        "p_yes": p_yes,
        "yes_no_mass": mass,
        "problem": problem,
        "finish": choice.get("finish_reason"),
        "closed": THINK_CLOSE in text,
        "completion_tokens": usage.get("completion_tokens"),
        "prompt_tokens": usage.get("prompt_tokens"),
    }
    return {k: v for k, v in out.items() if v is not None}


# ---------------------------------------------------------------------------- think


def sha256_of(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


async def think_checks(
    captured: Mapping[str, Sequence[Mapping[str, Any]]],
    selected: Mapping[str, Sequence[str]],
    asked: Mapping[str, Sequence[str]],
    out: Path,
    *,
    base_url: str,
    model: str,
    label: str = "",
    max_minutes: float | None = None,
    deadline: float | None = None,
    client: httpx.AsyncClient | None = None,
    log: Any = print,
) -> dict[str, int]:
    """Send the selected checks' requests and append one record per finished check to ``out``.
    Returns the counts."""
    done = set()
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            if line and json.loads(line).get("type") == "check":
                done.add(json.loads(line)["id"])
    todo = sorted(i for i in selected if i not in done)
    counts = {
        "in_band": len(selected), "already_done": len(done & set(selected)), "sent": 0,
        "no_answer": 0, "unavailable": 0, "keys_differ": 0, "time_stopped": 0,
    }  # fmt: skip
    stop_at = deadline
    if max_minutes is not None:
        stop_at = min(stop_at or 1e18, time.monotonic() + max_minutes * 60)
    started = time.monotonic()
    slots = asyncio.Semaphore(REQUEST_SLOTS)
    own = client is None
    http = client or httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT_S))
    out.parent.mkdir(parents=True, exist_ok=True)
    handle = out.open("a", encoding="utf-8")
    finished = 0

    def write(record: Mapping[str, Any]) -> None:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
        handle.flush()

    async def one(check_id: str) -> None:
        nonlocal finished
        if stop_at is not None and time.monotonic() >= stop_at:
            counts["time_stopped"] += 1
            return
        items = captured.get(check_id, [])
        if sorted({i["key"] for i in items}) != sorted(set(asked.get(check_id, []))):
            counts["keys_differ"] += 1
            write({"type": "check", "id": check_id, "set": label, "skipped": "keys_differ"})
            return
        wanted = [i for i in items if i["key"] in selected[check_id]]
        t0 = time.perf_counter()

        async def send(item: Mapping[str, Any]) -> dict[str, Any]:
            async with slots:
                return await ask(http, base_url, model, item["path"], item["body"])

        replies = await asyncio.gather(*(send(i) for i in wanted))
        questions = [
            {"key": i["key"], "frame": i["frame"], **r}
            for i, r in zip(wanted, replies, strict=True)
        ]
        counts["sent"] += 1
        counts["no_answer"] += any(q.get("problem") == "no_answer" for q in questions)
        counts["unavailable"] += any(
            q.get("problem") in ("timeout", "unavailable") for q in questions
        )
        write({
            "type": "check", "id": check_id, "set": label, "questions": questions,
            "wall_ms": round((time.perf_counter() - t0) * 1000, 1),
        })  # fmt: skip
        finished += 1
        if finished % 10 == 0 or finished == len(todo):
            log(f"think {label}: {finished}/{len(todo)} checks, {time.monotonic() - started:.0f} s")

    try:
        write({
            "type": "run_started" if not done else "run_resumed", "set": label, "model": model,
            "in_band": len(selected), "to_do": len(todo), "max_minutes": max_minutes,
        })  # fmt: skip
        await asyncio.gather(*(one(i) for i in todo))
        write({"type": "run_finished", "set": label, "counts": counts,
               "elapsed_s": round(time.monotonic() - started, 1)})  # fmt: skip
    finally:
        handle.close()
        if own:
            await http.aclose()
    return counts


def think(
    captured_path: Path,
    records_path: Path,
    frozen_path: Path,
    out: Path,
    *,
    base_url: str,
    model: str,
    label: str = "",
    max_minutes: float | None = None,
    deadline: float | None = None,
    client: httpx.AsyncClient | None = None,
    log: Any = print,
) -> dict[str, int]:
    frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
    selected = in_band_checks(records_path, frozen)
    log(f"think {label}: {len(selected)} checks in the band")
    return asyncio.run(
        think_checks(
            read_captured(captured_path), selected, asked_keys(records_path), out,
            base_url=base_url, model=model, label=label, max_minutes=max_minutes,
            deadline=deadline, client=client, log=log,
        )
    )  # fmt: skip


def six(
    rows_dir: Path,
    out_dir: Path,
    frozen_path: Path,
    *,
    base_url: str,
    model: str,
    max_minutes: float | None,
    runs_dir: Path = HELDOUT_RUNS,
    client: httpx.AsyncClient | None = None,
    log: Any = print,
) -> dict[str, dict[str, int]]:
    """The held-out side of the six sets, one set after another, sharing one time budget."""
    frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
    max_tokens = frozen["thinking"]["max_tokens"]
    deadline = None if max_minutes is None else time.monotonic() + max_minutes * 60
    results: dict[str, dict[str, int]] = {}
    for name, filename in SETS.items():
        records = runs_dir / f"{FILES[name][1]}.jsonl"
        captured = out_dir / f"captured-{name}.jsonl"
        if not captured.exists():
            write_captured(
                captured, capture_requests(rows_dir / filename, max_tokens, check_rows=True)
            )
            log(f"capture {name}: done")
        results[name] = think(
            captured, records, frozen_path, out_dir / f"think-{name}.jsonl",
            base_url=base_url, model=model, label=name, deadline=deadline, client=client, log=log,
        )  # fmt: skip
    return results


# ---------------------------------------------------------------------------- smoke


def smoke(
    base_url: str, model: str, max_tokens: int, client: httpx.AsyncClient | None = None
) -> list[dict[str, Any]]:
    """Two made-up questions through the thinking request: what came back, as numbers."""
    config = thinking_layer(max_tokens)
    endpoint = OpenAICompatConfig(model=model, base_url=base_url)

    async def run() -> list[dict[str, Any]]:
        http = client or httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT_S))
        try:
            out = []
            for text, yes, no in SMOKE_QUESTIONS:
                question = NoulQuestion(
                    instructions=text,
                    criteria=NoulCriteria(true_description=yes, false_description=no),
                )
                path, body = build_request(
                    endpoint, config, SMOKE_INPUT, question, "direct", "smoketag1", "smoke"
                )
                out.append(await ask(http, base_url, model, path, body))
            return out
        finally:
            if client is None:
                await http.aclose()

    return asyncio.run(run())


# ---------------------------------------------------------------------------- the command line


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def server(p: argparse.ArgumentParser) -> None:
        p.add_argument("--base-url", default=DEFAULT_BASE_URL)
        p.add_argument("--model", default=SERVED)

    s = sub.add_parser("smoke", help="two made-up questions through the thinking request")
    server(s)
    s.add_argument("--max-tokens", type=int, default=None, help="default: the frozen cap")
    s.add_argument("--frozen", type=Path, default=FROZEN)
    c = sub.add_parser("capture", help="the layer's thinking requests for rows (offline)")
    c.add_argument("--rows", required=True, type=Path)
    c.add_argument("--out", required=True, type=Path)
    c.add_argument("--max-tokens", type=int, default=None, help="default: the frozen cap")
    c.add_argument("--frozen", type=Path, default=FROZEN)
    c.add_argument("--manifest-check", action="store_true", help="the rows are a manifest's")
    t = sub.add_parser("think", help="think on the checks in the band")
    server(t)
    t.add_argument("--captured", required=True, type=Path)
    t.add_argument("--records", required=True, type=Path, help="the A1 run's records")
    t.add_argument("--frozen", type=Path, default=FROZEN)
    t.add_argument("--out", required=True, type=Path)
    t.add_argument("--label", default="sealed")
    t.add_argument("--max-minutes", type=float)
    x = sub.add_parser("six", help="the held-out side of the six sets")
    server(x)
    x.add_argument("--rows-dir", required=True, type=Path)
    x.add_argument("--out-dir", required=True, type=Path)
    x.add_argument("--frozen", type=Path, default=FROZEN)
    x.add_argument("--runs-dir", type=Path, default=HELDOUT_RUNS)
    x.add_argument("--max-minutes", type=float)
    args = parser.parse_args(argv)
    try:
        return run_command(args)
    except Refused as e:  # the engine's runner refuses before anything is sent
        print(str(e), file=sys.stderr)
        return 2


def thinking_cap(args: argparse.Namespace) -> int:
    """The token cap of the thinking requests: ``--max-tokens`` if given, else the frozen
    settings'."""
    if args.max_tokens is not None:
        return int(args.max_tokens)
    frozen = json.loads(args.frozen.read_text(encoding="utf-8"))
    return int(frozen["thinking"]["max_tokens"])


def run_command(args: argparse.Namespace) -> int:
    if args.command == "capture":
        items = capture_requests(args.rows, thinking_cap(args), check_rows=args.manifest_check)
        write_captured(args.out, items)
        print(f"{len(items)} requests for {len({i['id'] for i in items})} checks")
        return 0
    if args.command == "smoke":
        replies = smoke(args.base_url, args.model, thinking_cap(args))
        for (text, _, _), reply in zip(SMOKE_QUESTIONS, replies, strict=True):
            print(json.dumps({"question": text, **reply}, sort_keys=True))
        ok = all(r.get("problem") is None for r in replies)
        print("smoke: " + ("answers read after the reasoning" if ok else "NOT READ"))
        return 0 if ok else 1
    if args.command == "think":
        counts = think(
            args.captured, args.records, args.frozen, args.out, base_url=args.base_url,
            model=args.model, label=args.label, max_minutes=args.max_minutes,
        )  # fmt: skip
        print(json.dumps(counts, sort_keys=True))
        return 0
    results = six(
        args.rows_dir, args.out_dir, args.frozen, base_url=args.base_url, model=args.model,
        max_minutes=args.max_minutes, runs_dir=args.runs_dir,
    )  # fmt: skip
    print(json.dumps(results, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
