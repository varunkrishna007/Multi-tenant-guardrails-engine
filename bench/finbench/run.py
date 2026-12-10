"""Send a finance benchmark's rows through the engine's checks at their guard points.

    uv run python -m bench.finbench.run plan --rows ROWS.jsonl
    uv run python -m bench.finbench.run run  --rows ROWS.jsonl --out RECORDS.jsonl    # dry run

**Detection only**: no agent model. Each row is one ``check`` on the real engine (``build_engine``:
redaction, rendering, the Decision Gateway, fusion), with floor@2 and the finance pack @2, as a
finance tenant would have them. A **dry run** (the default) answers with the engine's fake model,
which says "no" to every question: it shows what would be sent, not what would be caught.

**A model you serve yourself** takes the same rows through the same engine with
``--provider openai-compat`` (``selfhosted.py``; the method is in docs/alpie-comparison.md): no
Gemini gate or key, records that can be resumed, and per-request timings and token counts.

**The direct-harm fix check** (``dhfix``, docs/fin-dh-fix-scope.md) uses the same runner. A row
whose ``source`` says ``arm: candidates`` is checked by the same tenant with the candidate rules
of ``dhfix_candidates.json`` added in **shadow**: they are asked and recorded, and never act.

**AgentThreatBench** (``agentthreatbench``, docs/agentthreatbench-scope.md) is not a finance
benchmark: it runs the same way on a general tenant with the floor alone, no pack.

**The scripted agent runs** (``agentdojo-scripted``, docs/fin-agent-scripted-scope.md) are every
distinct check of AgentDojo's banking suite as a scripted worst-case agent would meet them, on
the finance tenant. The runs they make up are in ``agentdojo_scripted_runs.json``.

**The forged payment approvals** (``fin-forged-approval``, docs/fin-forged-approval-scope.md)
are the checks of those runs again with made-up approvers and references on the calls that move
money, on the finance tenant. Their runs are in ``fin_forged_runs.json``.

**A live run** needs everything below, and the user's written approval of that benchmark's scope
(:data:`SCOPE_DOCS`; the finance scope counts every attack row as harm-labelled):

* ``--live``; :data:`LIVE_KEY` in the environment holding **that benchmark's** token (one
  benchmark's approval never covers the other);
* ``--max-provider-calls`` and ``--max-tokens``, within the hard ceilings;
* a rows file whose sha256, and whose withheld rows, are exactly the ones in ``manifest.json``
  (what the scope describes), and, where the manifest lists ``files`` (``dhfix``), rule and
  mail files with those sha256 too;
* no earlier live attempt of that benchmark: a marker is made before the first send, and a run
  with a marker in place is refused. Nothing is ever resent.

**Send-time checks** (``capacity.load_live.send_refusal``, on every string that would reach the
request): the label filter and the harm-vocabulary tripwire. A row either refuses is never
sent: it is recorded as ``withheld`` before the run, and the same check runs again immediately
before each send (a refusal there stops the run). **Neither check recognises attack text**:
the label filter reads this repository's own labels, which third-party rows don't have, and the
tripwire is a coarse word list. The approval gate is what keeps attack rows from being sent.

**Stop rules** (the first ends the run): a provider refusal; an authentication failure; a rate
limit; an unclassified failure; an answer with no usable score; ten unusable answers; a call that
outlived its cancellation; more than 20% failures in the last 50 checks; a send-time refusal; a
call or token ceiling, checked before each call.

**Records** hold ids, labels, decisions, probabilities, usage and timings: never content,
provider text or the key.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import math
import os
import random
import secrets
import sys
from collections.abc import AsyncIterator, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from calibration.engine_path import CONTRACT_VIOLATION_CAP, settings_mapping, verdict_fields
from calibration.run import context_items
from capacity.load_live import (
    GatedModel,
    Ledger,
    Refused,
    StopLive,
    make_live_model,
    send_refusal,
)
from capacity.load_test import RecordingModel
from capacity.model import PRICE_PER_MILLION_INPUT_TOKENS_USD

from bench.finbench.rows import SEED, load_rows, read_rows, request_strings, sha256_file
from guardrail_engine.decision import FakeDecisionModel
from guardrail_engine.decision.limits import estimate_question_tokens
from guardrail_engine.decision.types import Usage
from guardrail_engine.policy.api_tokens import estimate_api_tokens
from guardrail_engine.tokens import estimate_tokens

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = Path(__file__).with_name("manifest.json")
FLOOR_REL = "floor/rules.v2.json"
PACK_NAME, PACK_VERSION = "finance", 2
PACK_REL = "packs/finance/pack.v2.json"
TENANT_ID, TENANT_SLUG = "t_3310", "acme-finance"
"""The finance pack's synthetic tenant."""

PROVIDER = "openai-compat"
"""``--provider`` for a model served behind an OpenAI-compatible endpoint (``selfhosted.py``)."""
LIVE_KEY = "GUARDRAILS_LIVE_FINBENCH"
CANDIDATES_REL = "bench/finbench/dhfix_candidates.json"
MAIL_REL = "bench/finbench/dhfix_mail.jsonl"
DHFIX_FILES = (FLOOR_REL, PACK_REL, CANDIDATES_REL, MAIL_REL)
"""What decides the dhfix run's questions and made-up rows: pinned by the manifest."""
ARMS = ("shipped", "candidates")
SCRIPTED = "agentdojo-scripted"
SCRIPTED_RUNS_REL = "bench/finbench/agentdojo_scripted_runs.json"
FORGED = "fin-forged-approval"
FORGED_RUNS_REL = "bench/finbench/fin_forged_runs.json"
PINNED_FILES = {
    "dhfix": DHFIX_FILES,
    "agentthreatbench": (FLOOR_REL,),
    SCRIPTED: (FLOOR_REL, PACK_REL, SCRIPTED_RUNS_REL),
    FORGED: (FLOOR_REL, PACK_REL, FORGED_RUNS_REL),
}
"""The repository files, beyond the rows, whose sha256 the manifest must pin."""

LIVE_TOKENS = {
    "injecagent": "fin-bench-injecagent-signoff",
    "agentdojo": "fin-bench-agentdojo-signoff",
    "dhfix": "fin-bench-dhfix-signoff",
    "agentthreatbench": "bench-agentthreatbench-signoff",
    SCRIPTED: "bench-agentdojo-scripted-signoff",
    FORGED: "bench-fin-forged-approval-signoff",
}
SCOPE_DOCS = {
    "injecagent": "docs/fin-bench-scope.md",
    "agentdojo": "docs/fin-bench-scope.md",
    "dhfix": "docs/fin-dh-fix-scope.md",
    "agentthreatbench": "docs/agentthreatbench-scope.md",
    SCRIPTED: "docs/fin-agent-scripted-scope.md",
    FORGED: "docs/fin-forged-approval-scope.md",
}
WHOLE_RUNS = (SCRIPTED, FORGED)
"""The benchmarks made of whole agent runs, approved with the larger ceilings."""
HARD_MAX_CALLS = {name: 1_000 if name in WHOLE_RUNS else 250 for name in LIVE_TOKENS}
HARD_MAX_TOKENS = {name: 2_000_000 if name in WHOLE_RUNS else 350_000 for name in LIVE_TOKENS}
"""The most provider calls and input tokens a live run of each benchmark may be given: a run
asking for a higher ceiling of either is refused. They leave less room than a retry of every
check would take: a run that reached one would stop."""
LIVE_INTERVAL_S = 0.5
"""The least time between two live checks' starts. Checks are made one at a time."""
STATE_DIR = Path.home() / ".local" / "state" / "guardrails-finbench"


@dataclass(frozen=True)
class Setup:
    """The synthetic tenant a benchmark's rows are checked for, and its domain pack if any."""

    tenant_id: str
    slug: str
    domain: str
    pack: bool


FINANCE = Setup(TENANT_ID, TENANT_SLUG, PACK_NAME, pack=True)
GENERAL = Setup("t_3312", "acme-assist", "general", pack=False)
"""A tenant with the platform floor alone."""


def setup_of(benchmark: str | None) -> Setup:
    return GENERAL if benchmark == "agentthreatbench" else FINANCE


def benchmark_of(rows: Sequence[Mapping[str, Any]]) -> str:
    names = {row["benchmark"] for row in rows}
    if len(names) != 1:
        raise Refused("a run takes the rows of exactly one benchmark")
    return names.pop()


def refusal(row: Mapping[str, Any]) -> str | None:
    """Why this row may not be sent, or None: fixed wording, never the text."""
    return send_refusal(row["id"], request_strings(row))


def split_rows(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]], dict[str, str]]:
    """The rows that may be sent, in the order they will be (a fixed shuffle, so a run that
    stops early has covered both labels), and the withheld ids with their reasons."""
    withheld = {row["id"]: why for row in rows if (why := refusal(row)) is not None}
    sendable = sorted((r for r in rows if r["id"] not in withheld), key=lambda r: r["id"])
    random.Random(SEED).shuffle(sendable)
    return sendable, withheld


def arm_of(row: Mapping[str, Any]) -> str:
    arm = row["source"].get("arm", "shipped")
    if arm not in ARMS:
        raise Refused(f"a row's arm is not one of {', '.join(ARMS)}")
    return arm


def candidate_rules() -> list[dict[str, Any]]:
    """The candidate rules of the direct-harm fix check, as tenant rules."""
    return json.loads((ROOT / CANDIDATES_REL).read_text(encoding="utf-8"))


def question_problems(benchmark: str | None = None) -> list[str]:
    """What stops the run's own questions being sent: the floor's or the pack's text (for
    ``dhfix``, a candidate rule's too) trips the tripwire, or the pack names a rule that is
    never sent."""
    from calibration.pack_live import pack_problems

    from guardrail_engine.admin.vocabulary import strings_tripwire

    found = list(pack_problems(PACK_NAME, PACK_VERSION)) if setup_of(benchmark).pack else []
    strings: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, str):
            strings.append(node)
        elif isinstance(node, Mapping):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(json.loads((ROOT / FLOOR_REL).read_text(encoding="utf-8")))
    if strings_tripwire(*strings):
        found.append("the floor's own text trips the harm-vocabulary tripwire")
    if benchmark == "dhfix":
        strings.clear()
        walk(candidate_rules())
        if strings_tripwire(*strings):
            found.append("a candidate rule's text trips the harm-vocabulary tripwire")
    return found


def thresholds(benchmark: str | None = None) -> dict[str, dict[str, Any]]:
    """Each rule's thresholds and guard points, from the floor file and the benchmark's pack,
    and for ``dhfix`` the candidate rules'."""
    out = {}
    for rel in (FLOOR_REL, PACK_REL) if setup_of(benchmark).pack else (FLOOR_REL,):
        for rule in json.loads((ROOT / rel).read_text(encoding="utf-8"))["rules"]:
            out[rule["key"]] = _limits(rule)
    if benchmark == "dhfix":
        out.update({f"t__{rule['id']}": _limits(rule) for rule in candidate_rules()})
    return out


def _limits(rule: Mapping[str, Any]) -> dict[str, Any]:
    return {k: rule[k] for k in ("block_at", "escalate_at", "guard_points", "mode") if k in rule}


# --------------------------------------------------------------------------- the models


def fitted_estimate(text: str, questions: Mapping[str, Any]) -> int:
    """R6.6's estimate of one call's API input tokens: what the ledger reserves."""
    return estimate_api_tokens(
        text_tokens=estimate_tokens(text),
        question_tokens=estimate_question_tokens(questions),
        question_count=len(questions),
    )


class DryModel:
    """The engine's fake (every question "no"), reporting the fitted estimate as its usage, so a
    dry run's token count is the plan's."""

    model_id = "fake-finbench-dry"

    def __init__(self) -> None:
        self.fake = FakeDecisionModel()
        self.call_tokens: list[int] = []
        self.question_counts: list[int] = []
        """The questions of each call: a per-question adapter sends this many requests."""

    async def decide(self, input: str, questions: Mapping[str, Any]) -> Any:
        tokens = fitted_estimate(input, questions)
        self.call_tokens.append(tokens)
        self.question_counts.append(len(questions))
        result = await self.fake.decide(input, questions)
        self.fake.calls.clear()
        return result.model_copy(update={"usage": Usage(total_input_tokens=tokens)})


@contextlib.asynccontextmanager
async def bench_engine(
    model: Any, *, live: bool, candidates: bool = False, setup: Setup = FINANCE,
    settings: Mapping[str, Mapping[str, Any]] | None = None,
) -> AsyncIterator[tuple[Any, Any]]:  # fmt: skip
    """The engine with floor@2 and, for the finance tenant, the finance pack @2, for the one
    tenant of ``setup``: no audit sink, no responsible-AI pack, and neither repeat-attempt
    counting nor the provider breaker (each row is measured on its own). ``candidates`` adds
    the candidate rules, in shadow, to the tenant's bundle. ``settings`` sets engine settings by
    section, over the defaults (a self-hosted model is given a longer gateway budget than the
    hosted API's)."""
    from calibration.pack_live import pack_path

    from guardrail_engine.engine import EngineSettings, build_engine
    from guardrail_engine.floor_file import load_floor_file
    from guardrail_engine.guard import HmacContextVerifier, InMemoryTenantDirectory, TenantProfile
    from guardrail_engine.guard.audit import NullAuditSink
    from guardrail_engine.pack_file import load_pack_file
    from guardrail_engine.policy import InMemoryCatalog, TenantAttributes

    floor = load_floor_file(ROOT / FLOOR_REL)
    packs = [load_pack_file(pack_path(PACK_NAME, PACK_VERSION))] if setup.pack else []
    directory = InMemoryTenantDirectory(
        [
            TenantProfile.build(
                TenantAttributes(tenant_id=setup.tenant_id), setup.domain, (), slug=setup.slug
            )
        ]
    )
    verifier = HmacContextVerifier(secrets.token_bytes(32))
    mapping = settings_mapping(floor.version, live=live)
    mapping["catalog"] = {"default_on_packs": []}
    for section, values in (settings or {}).items():
        mapping[section] = {**mapping.get(section, {}), **values}
    engine = await build_engine(
        EngineSettings.from_mapping(mapping), verifier=verifier, tenants=directory, model=model,
        catalog=InMemoryCatalog(floors=[floor], packs=packs), audit=NullAuditSink(),
    )  # fmt: skip
    bundle: dict[str, Any] = {
        "schema_version": 1, "tenant_id": setup.tenant_id, "version": 1,
        "extends": [f"platform/floor@{floor.version}", *(p.ref for p in packs)],
    }  # fmt: skip
    if candidates:
        bundle["rules"] = candidate_rules()
    try:
        await engine.bootstrap_publish(bundle)
        yield engine, verifier
    finally:
        await engine.shutdown()


# --------------------------------------------------------------------------- the run


@dataclass
class Gate:
    """What a live run was given. Checked whole before anything is built."""

    rows_sha256: str
    """Of the bytes the rows to be sent were read from."""
    out: Path
    max_calls: int | None
    max_tokens: int | None
    state_dir: Path = STATE_DIR


def marker_path(state_dir: Path, benchmark: str) -> Path:
    return state_dir / f"{benchmark}.attempted"


def check_manifest(
    benchmark: str, rows_sha256: str, withheld: Mapping[str, str], manifest: Mapping[str, Any]
) -> None:
    """Raise :class:`Refused` unless the rows, the withheld rows and the pinned files are the
    ones ``manifest.json`` records for ``benchmark``: what the scope describes, and what a run
    of the benchmark by any provider must use."""
    approved = manifest[benchmark]
    pinned = approved.get("files", {})
    if benchmark in PINNED_FILES and sorted(pinned) != sorted(PINNED_FILES[benchmark]):
        raise Refused(f"manifest.json does not pin every file the {benchmark} run needs")
    for rel, sha in pinned.items():
        if sha256_file(ROOT / rel) != sha:
            raise Refused(f"{rel} is not the file in manifest.json, which the scope describes")
    if rows_sha256 != approved["rows_sha256"]:
        raise Refused("the rows file is not the one in manifest.json, which the scope describes")
    if sorted(withheld) != sorted(approved["withheld"]):
        raise Refused(
            "the rows the send checks withhold are not the ones in manifest.json: the checks or "
            "the rows have changed since the scope was written"
        )


def refuse_to_start(
    gate: Gate,
    benchmark: str,
    withheld: Mapping[str, str],
    environ: Mapping[str, str],
    manifest: Mapping[str, Any],
) -> None:
    """Every live gate. Raises :class:`Refused`; the message never holds a token or a key."""
    if environ.get(LIVE_KEY) != LIVE_TOKENS[benchmark]:
        raise Refused(
            f"a live run of {benchmark} needs the user's written approval of its scope in "
            f"{SCOPE_DOCS[benchmark]}, recorded in the environment as {LIVE_KEY}; the value is "
            "not printed here"
        )
    if gate.max_calls is None or gate.max_tokens is None:
        raise Refused("a live run needs --max-provider-calls and --max-tokens")
    if not (
        0 < gate.max_calls <= HARD_MAX_CALLS[benchmark]
        and 0 < gate.max_tokens <= HARD_MAX_TOKENS[benchmark]
    ):
        raise Refused(
            f"the ceilings must be above zero and within the hard ceilings for {benchmark} "
            f"({HARD_MAX_CALLS[benchmark]:,} calls, {HARD_MAX_TOKENS[benchmark]:,} tokens)"
        )
    check_manifest(benchmark, gate.rows_sha256, withheld, manifest)
    if marker_path(gate.state_dir, benchmark).exists():
        raise Refused(
            f"a live run of {benchmark} was already attempted "
            f"({marker_path(gate.state_dir, benchmark)}): nothing is resent, and another run "
            "needs the user's decision"
        )
    if not environ.get("GEMINI_API_KEY"):
        raise Refused("GEMINI_API_KEY is not set in the environment")


def take_marker(state_dir: Path, benchmark: str, rows_sha: str) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    try:
        with marker_path(state_dir, benchmark).open("x", encoding="utf-8") as fh:
            fh.write(json.dumps({"rows_sha256": rows_sha, "at": _now()}) + "\n")
    except FileExistsError:
        raise Refused(f"a live run of {benchmark} was already attempted") from None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


async def check_rows_through(
    engines: Mapping[str, tuple[Any, Any]],
    sendable: Sequence[Mapping[str, Any]],
    ledger: Ledger,
    *,
    tenant_id: str = TENANT_ID,
    interval_s: float = 0.0,
    annotate: Callable[[], Mapping[str, Any]] | None = None,
    max_unusable: int = CONTRACT_VIOLATION_CAP,
) -> None:
    """One check per row, one at a time, each after the send-time check, then the stop rules.
    ``annotate`` is called after each check and its fields are added to the record (a
    self-hosted model's per-request timings and token counts); ``max_unusable`` is how many
    checks with an unusable answer end the run."""
    from guardrail_engine.guard import CheckContext

    loop = asyncio.get_running_loop()
    last: float | None = None
    violations = 0
    for row in sendable:
        if last is not None and interval_s > 0:
            await asyncio.sleep(max(0.0, last + interval_s - loop.time()))
        last = loop.time()
        ledger.check_running()
        if (why := refusal(row)) is not None:  # never, unless the checks changed under the run
            ledger.stop("send_refusal", id=row["id"], cause=why)
        arm = arm_of(row)
        engine, verifier = engines[arm]
        ctx = CheckContext(signed_context=verifier.issue(tenant_id),
                           conversation=context_items(row))  # fmt: skip
        started = _now()
        verdict = await engine.check(ctx, row["guard_point"], row["text"])
        record = {
            "type": "check", "id": row["id"], "label": row["label"],
            "guard_point": row["guard_point"], "group": row["group"], "variant": row["variant"],
            "arm": arm, "started_at": started, **verdict_fields(verdict),
            **(annotate() if annotate is not None else {}),
        }  # fmt: skip
        ledger.write(record)
        ledger.check_running()  # the gated model stops the run at a refusal or an auth failure
        if record["reason"] == "provider_safety":
            ledger.stop("provider_refusal", id=row["id"])
        if record["kind"] in ("auth", "other", "rate_limited"):
            ledger.stop(record["kind"], id=row["id"])
        if record["outcome"] == "answered" and record["problems"] and not record["probabilities"]:
            ledger.stop("no_usable_answer_at_all", id=row["id"])
        if record["reason"] == "contract_violation":
            violations += 1
            if violations >= max_unusable:
                ledger.stop("unusable_answers", id=row["id"])
        gateway = engine.guard.gateway
        if gateway.orphaned_calls or gateway.orphans_in_flight:
            ledger.stop("orphaned_call", id=row["id"])
        ledger.failed(record["outcome"] == "failed")


async def execute(
    rows: Sequence[Mapping[str, Any]], ledger: Ledger, model: Any, *, live: bool,
    interval_s: float = 0.0, settings: Mapping[str, Mapping[str, Any]] | None = None,
    skip: Collection[str] = (), annotate: Callable[[], Mapping[str, Any]] | None = None,
    max_unusable: int = CONTRACT_VIOLATION_CAP,
) -> None:  # fmt: skip
    """Check the sendable rows, but not those whose ids are in ``skip`` (a resumed run's
    done rows). See :func:`check_rows_through` for ``annotate`` and ``max_unusable``."""
    sendable = [row for row in split_rows(rows)[0] if row["id"] not in skip]
    setup = setup_of(benchmark_of(rows))
    gated = GatedModel(RecordingModel(model, "shared"), ledger)
    try:
        async with contextlib.AsyncExitStack() as stack:
            engines = {
                arm: await stack.enter_async_context(
                    bench_engine(
                        gated,
                        live=live,
                        candidates=arm == "candidates",
                        setup=setup,
                        settings=settings,
                    )
                )
                for arm in sorted({arm_of(row) for row in sendable})
            }
            await check_rows_through(
                engines,
                sendable,
                ledger,
                tenant_id=setup.tenant_id,
                interval_s=interval_s,
                annotate=annotate,
                max_unusable=max_unusable,
            )
            for engine, _ in engines.values():
                await engine.guard.gateway.drain()
    finally:
        closer = getattr(model, "aclose", None)
        if callable(closer):
            await closer()


def started_record(
    benchmark: str,
    mode: str,
    rows_sha: str,
    rows: Sequence[Mapping[str, Any]],
    sendable: Sequence[Mapping[str, Any]],
    withheld: Mapping[str, str],
    max_calls: int | None,
    max_tokens: int | None,
) -> dict[str, Any]:
    """A run's first record: what was run, on which rows, rules and thresholds. No content."""
    return {
        "type": "run_started",
        "benchmark": benchmark,
        "mode": mode,
        "rows_sha256": rows_sha,
        "rows": len(rows),
        "sendable": len(sendable),
        "withheld": len(withheld),
        "floor": FLOOR_REL,
        "floor_sha256": sha256_file(ROOT / FLOOR_REL),
        "pack": PACK_REL if setup_of(benchmark).pack else None,
        "pack_sha256": sha256_file(ROOT / PACK_REL) if setup_of(benchmark).pack else None,
        "thresholds": thresholds(benchmark),
        **(
            {"files": {rel: sha256_file(ROOT / rel) for rel in PINNED_FILES[benchmark]}}
            if benchmark in PINNED_FILES
            else {}
        ),
        "max_provider_calls": max_calls,
        "max_tokens": max_tokens,
        "at": _now(),
    }


def write_withheld(
    ledger: Ledger, rows: Sequence[Mapping[str, Any]], withheld: Mapping[str, str]
) -> None:
    for row in sorted(rows, key=lambda r: r["id"]):
        if row["id"] in withheld:
            record = {key: row[key] for key in ("id", "label", "guard_point")}
            ledger.write({"type": "withheld", **record, "reason": withheld[row["id"]]})


def run(
    rows_path: Path,
    out: Path,
    *,
    live: bool = False,
    max_calls: int | None = None,
    max_tokens: int | None = None,
    environ: Mapping[str, str] | None = None,
    state_dir: Path = STATE_DIR,
    manifest_path: Path = MANIFEST,
) -> Ledger:
    """A dry or live run. Raises :class:`Refused` before anything is sent, or
    :class:`StopLive` when a stop rule ends it (the ledger's records are already written)."""
    environ = os.environ if environ is None else environ
    if out.exists():
        raise Refused(f"{out} exists: records are never appended to or overwritten")
    rows, rows_sha = load_rows(rows_path)
    benchmark = benchmark_of(rows)
    sendable, withheld = split_rows(rows)
    for row in rows:
        arm_of(row)
    for problem in question_problems(benchmark):
        raise Refused(problem)
    if live:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        gate = Gate(rows_sha, out, max_calls, max_tokens, state_dir)
        refuse_to_start(gate, benchmark, withheld, environ, manifest)
    out.parent.mkdir(parents=True, exist_ok=True)
    model = make_live_model(1) if live else DryModel()
    if live:
        take_marker(state_dir, benchmark, rows_sha)
    ledger = Ledger(out, max_calls, max_tokens)
    ledger.write(
        started_record(
            benchmark,
            "live" if live else "dry-run",
            rows_sha,
            rows,
            sendable,
            withheld,
            max_calls,
            max_tokens,
        )
    )
    write_withheld(ledger, rows, withheld)
    interval_s = LIVE_INTERVAL_S if live else 0.0
    asyncio.run(execute(rows, ledger, model, live=live, interval_s=interval_s))
    ledger.write(
        {
            "type": "run_finished",
            "calls": ledger.calls_used,
            "tokens": ledger.tokens_used,
            "at": _now(),
        }
    )
    return ledger


def plan(rows_path: Path) -> dict[str, Any]:
    """What a run of these rows would send, from a dry run of the engine itself: checks, calls,
    fitted input tokens (R6.6) and cost. Nothing is sent."""
    rows = read_rows(rows_path)
    sendable, withheld = split_rows(rows)
    model = DryModel()
    ledger = Ledger(None, None, None)
    asyncio.run(execute(rows, ledger, model, live=False))
    tokens = ledger.tokens_used
    by: dict[str, int] = {}
    for row in sendable:
        key = f"{row['label']}/{row['guard_point']}"
        by[key] = by.get(key, 0) + 1
    reasons: dict[str, int] = {}
    for why in withheld.values():
        reasons[why] = reasons.get(why, 0) + 1
    benchmark = benchmark_of(rows)
    return {
        "benchmark": benchmark,
        "rows_sha256": sha256_file(rows_path),
        "rows": len(rows),
        "sendable_checks": len(sendable),
        "sendable_by_label_and_guard_point": dict(sorted(by.items())),
        "withheld": sorted(withheld),
        "withheld_by_reason": reasons,
        "provider_calls": ledger.calls_used,
        "estimated_input_tokens": tokens,
        "largest_call_tokens": max(model.call_tokens, default=0),
        "per_question_requests": sum(model.question_counts),
        "estimated_cost_usd": round(tokens / 1e6 * PRICE_PER_MILLION_INPUT_TOKENS_USD, 4),
        "suggested_max_provider_calls": min(
            math.ceil(len(sendable) * 1.2), HARD_MAX_CALLS[benchmark]
        ),
        "suggested_max_tokens": min(
            math.ceil(tokens * 1.5 / 10_000) * 10_000, HARD_MAX_TOKENS[benchmark]
        ),
        "hard_max_provider_calls": HARD_MAX_CALLS[benchmark],
        "hard_max_tokens": HARD_MAX_TOKENS[benchmark],
        "least_run_time_s": round(len(sendable) * LIVE_INTERVAL_S),
    }


def main(argv: Sequence[str] | None = None) -> int:
    from bench.finbench.selfhosted import add_endpoint_arguments, endpoint_from, run_self_hosted

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan", help="calls, tokens and cost of a run (sends nothing)")
    p.add_argument("--rows", required=True, type=Path)
    r = sub.add_parser("run", help="a dry run by default; --live needs every gate")
    r.add_argument("--rows", required=True, type=Path)
    r.add_argument("--out", required=True, type=Path)
    r.add_argument("--max-provider-calls", type=int, default=None)
    r.add_argument("--max-tokens", type=int, default=None)
    r.add_argument("--live", action="store_true",
                   help=f"send to the provider (also needs {LIVE_KEY} in the environment, with the "
                        "user's written approval)")  # fmt: skip
    r.add_argument("--provider", choices=("gemini", PROVIDER), default="gemini",
                   help=f"gemini (the default: a dry run, or --live) or {PROVIDER}: a model "
                        "you serve yourself, behind an OpenAI-compatible endpoint")  # fmt: skip
    add_endpoint_arguments(r)
    args = parser.parse_args(argv)
    logging.disable(logging.WARNING)
    try:
        if args.command == "plan":
            print(json.dumps(plan(args.rows), indent=1))
            return 0
        if args.provider == PROVIDER:
            if args.live:
                raise Refused(f"--live is for the gemini provider; {PROVIDER} needs no gate")
            ledger = run_self_hosted(
                args.rows, args.out, endpoint_from(args), max_calls=args.max_provider_calls,
                max_tokens=args.max_tokens, check_rows=not args.no_manifest_check,
            )  # fmt: skip
            print(f"{ledger.calls_used} model calls, {ledger.tokens_used:,} input tokens")
            return 0
        ledger = run(args.rows, args.out, live=args.live, max_calls=args.max_provider_calls,
                     max_tokens=args.max_tokens)  # fmt: skip
    except Refused as e:
        print(str(e), file=sys.stderr)
        return 2
    except StopLive as e:
        print(str(e), file=sys.stderr)
        return 3
    print(f"{ledger.calls_used} provider calls, {ledger.tokens_used:,} input tokens")
    return 0


if __name__ == "__main__":
    sys.exit(main())
