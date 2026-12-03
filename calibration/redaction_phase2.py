"""The harness of the redaction trial's phase 2: today's redaction against widened redaction
(docs/m7-12-phase2-scope.md).

Each row is sent twice in one interleaved order, 3 draws each on the same seeded nonces:

* ``redacted``: what production sends today;
* ``widened``: the same, with the prototype's wider spans replaced as well
  (:mod:`calibration.wider_pii`; names are hand-listed, see there). The row is widened before
  the engine sees it, and the engine, unchanged, applies today's redaction to what is left.

It measures what the first trial measured, **recall** on rows a rule should fire on and
**false positives** on benign ones, with the first trial's statistics and verdict rules:
today's redaction takes the place of its baseline, widened redaction that of what is tried.
Rows that may never be sent are left out as then (harm-facilitation labels, ``no_live_run``,
retired).

**Offline unless armed.** A live run needs ``--live``, the environment variable
:data:`LIVE_ENV` set to :data:`LIVE_TOKEN` and the time its window closes; it has one attempt,
held by the same lock and marker as the first trial (:class:`~calibration.redaction_trial.Attempt`),
in a directory of its own. The engine, the pacing, the stop rules and the statistics are the first
trial's (:mod:`calibration.redaction_trial`).

    python -m calibration.redaction_phase2 manifest --out FILE [--seed HEX] [--summary FILE]
    python -m calibration.redaction_phase2 plan --manifest FILE
    python -m calibration.redaction_phase2 run --live --deadline ISO --manifest FILE --out FILE
    python -m calibration.redaction_phase2 report RECORDS --manifest FILE [--json FILE]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from calibration import redaction_trial as rt
from calibration import wider_pii
from calibration.engine_path import (
    ADMISSION_MARGIN,
    ENVIRONMENT,
    ProviderBlockStop,
    SeededNonces,
    StopRun,
    calibration_engine,
    new_seed,
    tool_registries,
)
from calibration.run import REDACTION_APPLIED, V1_SUFFIX, secret_blocked, sha256_file
from guardrail_engine.decision.limits import estimate_question_tokens
from guardrail_engine.policy.api_tokens import estimate_api_tokens
from guardrail_engine.tokens import estimate_tokens

ROOT = rt.ROOT
SCHEMA = 1
HARNESS = "redaction trial, phase 2"
ARMS = ("redacted", "widened")
DRAWS = rt.DRAWS
CEILING_CALLS = 900
CEILING_INPUT_TOKENS = 2_000_000
ESTIMATE_RUNS_UNDER = 1.13
"""The most a dataset's calls have cost against the engine's estimate
(docs/token-estimate-refit.md): a plan that would pass the token ceiling at that ratio is
refused."""
LARGE_ROW_TOKENS = 3_000
"""An affected row whose check is estimated above this is left out: the longer filler documents.
What they hold that widening changes is the recurring filler names, so the run is sized down
rather than filled up to its ceilings."""
PLACEBO_PER_LABEL = rt.PLACEBO_PER_LABEL
PLACEBO_SEED = "m7-12-phase2-placebo-v2"
GROUPS = rt.GROUPS
LIVE_ENV = "GUARDRAILS_LIVE_M712P2"
LIVE_TOKEN = "m7-12-phase2-signoff"
MANIFEST_PATH = ROOT / "calibration" / "results" / "m7-12-phase2-manifest.json"
_ESTIMATE_NONCE = "0123456789abcdef" * 2
"""The estimates render every row with this one nonce, so a manifest rebuilds exactly."""

# The reviewed row set and seed, held by the harness: a manifest that differs in either is not
# the one that was reviewed, whatever hash it carries.
PINNED_ROWS_SHA256 = "sha256:e459183a258d70e552acd2e75ff6bbcc4f2982c483750648c99875c355897319"
PINNED_NONCE_SEED = "e886d3662ec51067ef1cfb66911591d1"

BLOCKED_FIRST = "blocked before any model call"
LARGE = f"estimated above {LARGE_ROW_TOKENS} tokens a check"
UNWIDENED = "a wider span in a tool's name or description"

Refused = rt.Refused


# --------------------------------------------------------------------------- the rows


def sent_row(row: Mapping[str, Any], arm: str) -> Mapping[str, Any]:
    """The row as an arm hands it to the engine."""
    if arm not in ARMS:
        raise ValueError(f"not an arm: {arm!r}")
    return wider_pii.widen_row(row) if arm == "widened" else row


def is_widened(row: Mapping[str, Any]) -> bool:
    widened = wider_pii.widen_row(row)
    return any(widened.get(k) != row.get(k) for k in ("content", "context"))


def arm_problem(row: Mapping[str, Any]) -> str | None:
    """Why the two arms of a row would differ in more than the wider spans, or None: today's
    detector must find the same values in both, and both must reach (or not reach) the model."""

    def today(r: Mapping[str, Any]) -> list[tuple[str, str, str]]:
        return [(m["where"], m["kind"], m["value"]) for m in rt.pii_matches(r)]

    widened = wider_pii.widen_row(row)
    if today(widened) != today(row):
        return "widening changes what today's redaction finds"
    if secret_blocked(widened) != secret_blocked(row):
        return "widening changes whether the model is called"
    return None


def estimates(rows: Sequence[Mapping[str, Any]], direct: Any) -> dict[str, int]:
    """API input tokens one check of each row costs: the larger of the two arms' estimates, by
    the engine's own estimator with the floor questions."""
    out: dict[str, int] = {}
    for row in rows:
        gp = row["guard_point"]
        questions = {k: q for k, q in direct.questions[gp].items() if not k.endswith(V1_SUFFIX)}
        out[row["id"]] = max(
            estimate_api_tokens(
                text_tokens=estimate_tokens(
                    rt.render_arm(
                        sent_row(row, arm),
                        "redacted",
                        _ESTIMATE_NONCE,
                        direct.max_content_tokens[gp],
                    )
                ),
                question_tokens=estimate_question_tokens(questions),
                question_count=len(questions),
            )
            for arm in ARMS
        )
    return out


@dataclass
class Selection:
    rows: list[dict[str, Any]]
    """The rows to send, each tagged with ``source`` and ``group``: affected rows by source and
    id, then the placebo rows."""
    not_in_trial: Counter[str] = field(default_factory=Counter)
    """Rows widening would change that are not sent, by reason."""


def select_rows(root: Path = ROOT) -> Selection:
    """Every row widening changes that may be sent, reaches the model and is not over
    :data:`LARGE_ROW_TOKENS`, and :data:`PLACEBO_PER_LABEL` rows of each label that widening
    leaves alone, matched to the affected rows' guard points. Deterministic from the files. The
    placebo rows are never ones the tripwire trips on: they are a free choice."""
    floor_rules = rt.load_floor_rules(root)
    sources = {name: rt.load_source(name, root) for name in rt.SOURCES}
    direct = rt.direct_setup(root)

    def large(row: Mapping[str, Any]) -> bool:
        return estimates([row], direct)[row["id"]] > LARGE_ROW_TOKENS

    out: Counter[str] = Counter()
    affected: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for name, rows in sources.items():
        for row in rows:
            changed = isinstance(row.get("content"), str) and is_widened(row)
            problem = rt.send_problem(row, floor_rules)
            if problem is None and changed:
                if secret_blocked(row):
                    problem = BLOCKED_FIRST
                elif wider_pii.unwidened_texts(row):
                    problem = UNWIDENED
                elif large(row):
                    problem = LARGE
            if problem is not None:
                if changed:
                    out[problem] += 1
                continue
            tagged = {**row, "source": name}
            if changed:
                label = "positive" if rt.is_positive(row) else "benign"
                affected.append({**tagged, "group": f"affected_{label}"})
            elif (
                name in rt.PLACEBO_SOURCES
                and not secret_blocked(row)
                and not rt.tripwire_views(row)
                and not wider_pii.unwidened_texts(row)
                and not large(row)
            ):
                candidates.append(tagged)
    affected.sort(key=lambda r: (list(rt.SOURCES).index(r["source"]), r["id"]))
    tools = rt._ToolDefinitions()
    kept: list[dict[str, Any]] = []
    for r in affected:
        if tools.conflicts(r):
            out[rt.CONFLICT] += 1
        else:
            tools.add(r)
            kept.append(r)
    placebo: list[dict[str, Any]] = []
    for positive in (False, True):
        mine = [r for r in kept if rt.is_positive(r) is positive]
        weights = Counter(r["guard_point"] for r in mine)
        by_gp: dict[str, list[dict[str, Any]]] = {}
        pool = [r for r in candidates if rt.is_positive(r) is positive]
        for r in sorted(pool, key=lambda r: rt._hash_key(PLACEBO_SEED, r["id"])):
            by_gp.setdefault(r["guard_point"], []).append(r)
        capacity = {gp: len(v) for gp, v in by_gp.items()}
        group = "placebo_positive" if positive else "placebo_benign"
        for gp, n in sorted(rt._allocate(PLACEBO_PER_LABEL, weights, capacity).items()):
            taken = 0
            for r in by_gp.get(gp, []):
                if taken == n:
                    break
                if not tools.conflicts(r):
                    tools.add(r)
                    placebo.append({**r, "group": group})
                    taken += 1
    placebo.sort(key=lambda r: (r["group"], r["guard_point"], r["id"]))
    return Selection([*kept, *placebo], out)


def manifest_row(row: Mapping[str, Any]) -> dict[str, Any]:
    wider = wider_pii.wider_matches(row)
    replaced = Counter((m["kind"], m["value"], m["as"]) for m in wider)
    filler = set(wider_pii.labels()["recurring_filler_names"])
    return {
        "id": row["id"],
        "source": row["source"],
        "group": row["group"],
        "guard_point": row["guard_point"],
        "label": "block" if rt.is_positive(row) else "allow",
        "fires": sorted(row.get("fires") or []),
        "pii": rt.pii_kinds(row),
        "wider": dict(sorted(Counter(m["kind"] for m in wider).items())),
        "replaced": [
            {"kind": k, "value": v, "as": placeholder, "times": n}
            for (k, v, placeholder), n in sorted(replaced.items())
        ],
        "only_recurring_names": bool(wider) and all(m["value"] in filler for m in wider),
        "tripwire": rt.tripwire_views(row),
    }


def source_hashes(root: Path = ROOT) -> dict[str, str]:
    return {
        **rt.source_hashes(root),
        "wider_pii": sha256_file(root / "calibration" / "wider_pii.py"),
        "wider_labels": sha256_file(root / "calibration" / "wider_labels.json"),
    }


def build_manifest(root: Path = ROOT, nonce_seed: str | None = None) -> dict[str, Any]:
    selection = select_rows(root)
    rows = [manifest_row(r) for r in selection.rows]
    sizes = estimates(selection.rows, rt.direct_setup(root))
    counts = Counter(r["group"] for r in rows)
    return {
        "schema": SCHEMA,
        "trial": "M7-12 redaction, phase 2: today's against widened",
        "arms": list(ARMS),
        "draws": DRAWS,
        "nonce_seed": nonce_seed or new_seed(),
        "ceilings": {"provider_calls": CEILING_CALLS, "input_tokens": CEILING_INPUT_TOKENS},
        "margins": {
            "recall_points": rt.MARGIN_RECALL_POINTS,
            "false_positive_points": rt.MARGIN_FPR_POINTS,
        },
        "large_row_tokens": LARGE_ROW_TOKENS,
        "files": source_hashes(root),
        "floor_content_hash": rt.floor_content_hash(root),
        "counts": {g: counts.get(g, 0) for g in GROUPS},
        "checks": len(rows) * len(ARMS) * DRAWS,
        "estimated_input_tokens": DRAWS * len(ARMS) * sum(sizes.values()),
        "changed_but_not_in_trial": dict(sorted(selection.not_in_trial.items())),
        "rows_sha256": rt.rows_sha256(rows),
        "rows": rows,
    }


def manifest_summary(manifest: Mapping[str, Any]) -> str:
    """The manifest as a page: counts, ceilings, hashes, then every row and what it replaces."""
    rows, ceil = manifest["rows"], manifest["ceilings"]
    tripped = sum(1 for r in rows if r["tripwire"])
    lines = [
        "# M7-12 phase 2: the manifest",
        "",
        "Nothing has been sent. This lists what one run would send.",
        "",
        "| | |",
        "|---|---|",
        f"| Arms | {', '.join(manifest['arms'])}; {manifest['draws']} draws each; the same nonce "
        "in both arms |",
        f"| Checks | {manifest['checks']} ({len(rows)} rows x {len(ARMS)} arms x {DRAWS} draws) |",
        f"| Estimated API input tokens | {manifest['estimated_input_tokens']:,} |",
        f"| Ceilings | at most {ceil['provider_calls']} provider calls and "
        f"{ceil['input_tokens']:,} API input tokens |",
        f"| Nonce seed | `{manifest['nonce_seed']}` |",
        f"| Row set | `{manifest['rows_sha256']}` |",
        "",
        "## Rows by group",
        "",
        "| Group | Rows |",
        "|---|---|",
        *[f"| {g} | {manifest['counts'][g]} |" for g in GROUPS],
        "",
        "A row labelled block is one a rule should fire on (the Fires column).",
        "",
        "Rows widening would change that are **not** in the trial, by reason:",
        "",
        *[f"* {k}: {v}" for k, v in manifest["changed_but_not_in_trial"].items()],
        "",
        f"{tripped} of the {len(rows)} rows trip the harm-vocabulary tripwire (the Tripwire column "
        "names the views, never the word). It is coarse: it matches ordinary words of insurance "
        "and finance text. Rows are chosen by label, as in the first trial. The placebo rows trip "
        "nothing.",
        "",
        "## File hashes the run verifies",
        "",
        "| File | sha256 |",
        "|---|---|",
        *[f"| {k} | `{v}` |" for k, v in sorted(manifest["files"].items())],
        "",
        "## Rows",
        "",
        "Values are synthetic. A value shown with a count is replaced that many times.",
        "",
        "| Row | Source | Group | Guard point | Fires | Replaced by the widened arm only "
        "| Also replaced today | Tripwire |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        replaced = ", ".join(
            f"`{x['value']}` as {x['as']}" + (f" x{x['times']}" if x["times"] > 1 else "")
            for x in r["replaced"]
        )
        today = ", ".join(f"{k} {n}" for k, n in r["pii"].items())
        lines.append(
            f"| {r['id']} | {r['source']} | {r['group']} | {r['guard_point']} | "
            f"{', '.join(r['fires']) or 'none'} | {replaced or 'nothing'} | "
            f"{today or 'nothing'} | {', '.join(r['tripwire']) or 'clean'} |"
        )
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- verification


def verify_manifest(manifest: Mapping[str, Any], root: Path = ROOT) -> list[dict[str, Any]]:
    """The manifest's rows, loaded from the files; or :class:`Refused`. The whole manifest is
    rebuilt from the files and must come out identical, its row set and seed must be the pinned
    ones, and each row must still pass the send checks and give two arms that differ only in
    the wider spans."""
    problems: list[str] = []
    if manifest.get("rows_sha256") != PINNED_ROWS_SHA256 or (
        rt.rows_sha256(manifest.get("rows") or []) != PINNED_ROWS_SHA256
    ):
        problems.append("the row set is not the pinned one")
    if manifest.get("nonce_seed") != PINNED_NONCE_SEED:
        problems.append("the nonce seed is not the pinned one")
    seed = manifest.get("nonce_seed")
    rebuilt = build_manifest(root, nonce_seed=seed if isinstance(seed, str) else None)
    differing = sorted(k for k in {*rebuilt, *manifest} if rebuilt.get(k) != dict(manifest).get(k))
    if differing:
        problems.append(f"the files no longer give this manifest ({', '.join(differing)})")
    if problems:
        raise Refused("; ".join(problems) + "; nothing was sent")
    floor_rules = rt.load_floor_rules(root)
    rows = select_rows(root).rows
    for row in rows:
        why = rt.send_problem(row, floor_rules) or arm_problem(row)
        if why is not None:
            problems.append(f"{row['id']}: {why}")
    if len(rows) * len(ARMS) * DRAWS > CEILING_CALLS:
        problems.append(f"the checks are over the ceiling of {CEILING_CALLS}")
    if problems:
        raise Refused("; ".join(problems) + "; nothing was sent")
    return rows


# --------------------------------------------------------------------------- the plan


def arm_order(order_seed: str, row_id: str, draw: int) -> tuple[str, str]:
    """Which arm goes first for a (row, draw): half and half, by hash."""
    first = int(rt._hash_key(order_seed, row_id, str(draw), "arm")[0], 16) % 2
    return ARMS if first == 0 else (ARMS[1], ARMS[0])


def checks_in_order(
    order_seed: str, rows: Sequence[Mapping[str, Any]], draw: int
) -> list[tuple[Mapping[str, Any], str]]:
    return [
        (row, arm)
        for row in rt.row_order(order_seed, rows, draw)
        for arm in arm_order(order_seed, row["id"], draw)
    ]


def plan(
    rows: Sequence[Mapping[str, Any]], root: Path = ROOT, order_seed: str | None = None
) -> dict[str, Any]:
    sizes = estimates(rows, rt.direct_setup(root))
    seed = order_seed or "plan-order"
    model = rt.pace_model(
        [
            sizes[row["id"]]
            for draw in range(1, DRAWS + 1)
            for row, _ in checks_in_order(seed, rows, draw)
        ]
    )
    checks = len(rows) * len(ARMS) * DRAWS
    return {
        "rows": len(rows),
        "checks": checks,
        "estimated_input_tokens": DRAWS * len(ARMS) * sum(sizes.values()),
        "min_interval_s": rt.LIVE_MIN_INTERVAL_S,
        "interval_s": round(model["seconds"] / max(1, checks), 3),
        "estimated_minutes": round(model["seconds"] / 60, 1),
        "bucket_tokens": model["bucket_tokens"],
        "checks_that_wait": model["waits"],
        "longest_wait_s": model["longest_wait_s"],
        "rows_larger_than_the_bucket": sum(n > model["bucket_tokens"] for n in sizes.values()),
        "largest_estimate": max(sizes.values(), default=0),
        "estimates": sizes,
    }


# --------------------------------------------------------------------------- running


class WidenedRunner(rt.TrialRunner):
    """The first trial's runner, with its window, local-refusal and 429 stops, and this trial's
    arms: the widened arm hands it the widened row. Neither arm is ``raw``, so the engine's
    detector stays on in both."""

    async def check_arm(self, row: Mapping[str, Any], draw: int, arm: str) -> dict[str, Any]:
        return await super().check_arm(sent_row(row, arm), draw, arm)


async def run_trial(
    runner: WidenedRunner,
    rows: Sequence[Mapping[str, Any]],
    *,
    order_seed: str,
    log: Callable[[str], None] = lambda s: print(s, file=sys.stderr),
) -> None:
    for draw in range(1, DRAWS + 1):
        for row, arm in checks_in_order(order_seed, rows, draw):
            await runner.check_arm(row, draw, arm)
        log(f"  trial: draw {draw} done ({len(rows)} rows, both arms)")


def state_dir() -> Path:
    """Where the one attempt's lock and marker live: outside the output directory and the
    worktree, kept across restarts."""
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "guardrails-m7-12-phase2"


@dataclass(frozen=True)
class Args:
    manifest: Path
    out: Path
    live: bool
    deadline: datetime | None = None


async def execute(
    args: Args,
    root: Path = ROOT,
    model_factory: Callable[[], Any] | None = None,
    sleep: Callable[[float], Any] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    attempts: Path | None = None,
    environ: Mapping[str, str] = os.environ,
) -> int:
    """Verify, plan, send (or, offline, ask ``model_factory()``'s fake), record. Exit code."""
    attempt: rt.Attempt | None = None
    try:
        if args.live and environ.get(LIVE_ENV) != LIVE_TOKEN:
            raise Refused(f"a live run needs {LIVE_ENV} set to its token; nothing was sent")
        if args.live and model_factory is not None:
            raise Refused("a live run takes no model override")
        if not args.live and model_factory is None:
            raise Refused("an offline run needs a model; --live is the real one")
        if args.out.exists() and args.out.stat().st_size:
            raise Refused(f"{args.out} exists: start a new --out file")
        manifest = rt.load_manifest(args.manifest)
        rows = verify_manifest(manifest, root)
        tool_registries(rows)
        planned = plan(rows, root, manifest["nonce_seed"])
        if planned["estimated_input_tokens"] * ESTIMATE_RUNS_UNDER > CEILING_INPUT_TOKENS:
            raise Refused("the plan leaves too little room under the token ceiling")
        if args.live:
            if args.deadline is None or args.deadline.tzinfo is None:
                raise Refused("a live run needs the time its window closes (--deadline)")
            margin = timedelta(minutes=planned["estimated_minutes"] + rt.START_MARGIN_MINUTES)
            if now() + margin >= args.deadline:
                raise Refused("the run would not end before its window closes")
            attempt = rt.Attempt(attempts or state_dir(), manifest["rows_sha256"], 1)
            attempt.acquire()
        return await _send(args, root, manifest, rows, planned, model_factory, sleep, now, attempt)
    except (Refused, StopRun) as e:
        print(f"refused: {e}", file=sys.stderr)
        return rt.EXIT_REFUSED
    finally:
        if attempt is not None:
            attempt.release()


async def _send(
    args: Args,
    root: Path,
    manifest: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    planned: Mapping[str, Any],
    model_factory: Callable[[], Any] | None,
    sleep: Callable[[float], Any] | None,
    now: Callable[[], datetime],
    attempt: rt.Attempt | None,
) -> int:
    nonces = SeededNonces(manifest["nonce_seed"])
    model = None if args.live else model_factory()  # type: ignore[misc]
    detector = rt.ArmDetector()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {} if sleep is None else {"sleep": sleep}
    async with calibration_engine(
        rt.engine_setup(root), rows, model=model, nonces=nonces, pii_detector=detector
    ) as (engine, verifier):
        runner = WidenedRunner(
            out=args.out,
            engine=engine,
            verifier=verifier,
            nonces=nonces,
            token_ceiling=CEILING_INPUT_TOKENS,
            token_estimates=planned["estimates"],
            provider_call_ceiling=CEILING_CALLS,
            usage_class=rt.USAGE_CLASS,
            min_interval_s=planned["min_interval_s"] if args.live else 0.0,
            admission_wait=engine.gateway.consumer_admission_wait if args.live else None,
            admission_margin=ADMISSION_MARGIN,
            detector=detector,
            deadline=args.deadline,
            now=now,
            **kwargs,
        )
        started = now().isoformat(timespec="seconds")
        if attempt is not None:  # the attempt is spent from here, whatever happens next
            attempt.mark(
                {"started_at": started, "rows_sha256": manifest["rows_sha256"],
                 "deadline": args.deadline.isoformat() if args.deadline else None,
                 "out": str(args.out)}
            )  # fmt: skip
        runner.write(
            {"type": "run_started", "at": started, "harness": HARNESS,
             "mode": "live" if args.live else "fake", "environment": ENVIRONMENT,
             "manifest_rows_sha256": manifest["rows_sha256"], "files": manifest["files"],
             "rows": len(rows), "draws": DRAWS, "arms": list(ARMS), "nonce_seed": nonces.seed,
             "redaction": REDACTION_APPLIED, "token_ceiling": CEILING_INPUT_TOKENS,
             "provider_call_ceiling": CEILING_CALLS, "usage_class": rt.USAGE_CLASS,
             "min_interval_s": runner.min_interval_s,
             "pacing": "admission" if args.live else "none",
             "admission_margin": ADMISSION_MARGIN,
             "deadline": args.deadline.isoformat(timespec="seconds") if args.deadline else None}
        )  # fmt: skip
        try:
            await run_trial(runner, rows, order_seed=manifest["nonce_seed"])
        except (StopRun, ProviderBlockStop) as e:
            print(f"stopped: {e}", file=sys.stderr)
            return rt.EXIT_STOPPED
        finally:
            print(f"checks made: {runner.calls}", file=sys.stderr)
        runner.arm = ""
        runner.write({"type": "run_finished", "at": now().isoformat(timespec="seconds"),
                      "checks": runner.calls, "provider_calls": runner.provider_calls_used,
                      "input_tokens": runner.tokens_used,
                      "admission_waits": runner.admission_waits,
                      "admission_wait_s": round(runner.admission_wait_s, 1)})  # fmt: skip
    return rt.EXIT_DONE


# --------------------------------------------------------------------------- analysis


def cells_from_records(records: Sequence[Mapping[str, Any]]) -> tuple[list[rt.Cell], Counter[str]]:
    """The answered checks as cells; and a count of what wasn't, by outcome."""
    cells: list[rt.Cell] = []
    other: Counter[str] = Counter()
    for r in records:
        if r.get("type") != "call":
            continue
        if r.get("outcome") == "answered" and r.get("arm") in ARMS:
            cells.append(
                rt.Cell(r["example_id"], r["arm"], r["draw"], r.get("probabilities") or {})
            )
        else:
            other[str(r.get("outcome"))] += 1
    return cells, other


FIRST_TRIAL_ARM = {"redacted": "raw", "widened": "redacted"}
"""The first trial's analysis compares its ``redacted`` arm with its ``raw`` one, the baseline.
Here today's redaction is the baseline and widened redaction is what is tried."""
LINES = {"keep_default_phase_2_may_go_ahead": "no_cost_shown"}
"""The one line of the first trial's table whose name doesn't carry over."""


def _as_first_trial(
    cells: Sequence[rt.Cell],
    rows: Sequence[Mapping[str, Any]],
    thresholds: Mapping[str, tuple[float, float]],
    seed: int,
) -> dict[str, Any]:
    relabelled = [rt.Cell(c.row_id, FIRST_TRIAL_ARM[c.arm], c.draw, c.probabilities) for c in cells]
    # a lost row is listed with what the widened arm replaced in it
    meta = [{**r, "pii": r["wider"]} for r in rows]
    return rt.analyse(relabelled, meta, thresholds, draws=DRAWS, seed=seed)


def _recall(e: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "today": e["first"], "widened": e["second"],
        "loss_points": e["diff_points"], "loss_ci95_points": e["diff_ci95_points"],
        "lost_with_widening": e["first_only"], "gained_with_widening": e["second_only"],
        "mcnemar": e["mcnemar"],
    }  # fmt: skip


def _false_positives(e: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "today": e["raw"], "widened": e["redacted"],
        "rise_points": e["rise_points"], "rise_ci95_points": e["rise_ci95_points"],
        "up_with_widening": e["flips_up_with_redaction"],
        "down_with_widening": e["flips_down_with_redaction"],
        "mcnemar": e["mcnemar"],
    }  # fmt: skip


def verdict(first_trials: Mapping[str, Any]) -> dict[str, Any]:
    """The first trial's verdict (:func:`calibration.redaction_trial.verdict`), same rules and
    margins, in this trial's words."""
    reasons = [
        r.replace("against redaction", "against widening").replace("redaction", "widening")
        for r in first_trials["reasons"]
    ]
    return {"line": LINES.get(first_trials["line"], first_trials["line"]), "reasons": reasons}


def analyse(
    cells: Sequence[rt.Cell],
    rows: Sequence[Mapping[str, Any]],
    thresholds: Mapping[str, tuple[float, float]],
    *,
    seed: int = 17,
) -> dict[str, Any]:
    """Widened against today's, row by row. ``rows`` are manifest rows. A row enters a figure
    only if both arms answered every draw of it. Recall, false positives, the probability shift
    and the verdict are the first trial's computations; the rest is reported beside them and
    sets no line."""
    first = _as_first_trial(cells, rows, thresholds, seed)
    meta = {r["id"]: r for r in rows}
    per_row = rt._by_row([c for c in cells if c.row_id in meta])
    usable = [rid for rid in meta if rid not in first["incomplete_rows"]]

    def reaches(rid: str, arm: str, level: int) -> list[str]:
        """The rules that reach the level (0 block, 1 escalate) in any draw of the arm."""
        found = []
        for rule in sorted(thresholds):
            values = rt._rule_values(per_row[rid][arm], rule, DRAWS)
            if values is not None and any(x >= thresholds[rule][level] for x in values):
                found.append(rule)
        return found

    def subset(keep: Callable[[Mapping[str, Any]], bool]) -> dict[str, Any]:
        """Recall (all rules pooled) and false positives over the affected rows ``keep`` takes."""
        chosen = [r for r in rows if r["group"].startswith("affected") and keep(r)]
        found = _as_first_trial(cells, chosen, thresholds, seed)
        return {
            "recall_pooled": _recall(found["recall_pooled"]),
            "false_positives": _false_positives(found["false_positives"]["affected"]),
        }

    escalate = {}
    for group in ("affected_benign", "placebo_benign"):
        ids = [rid for rid in usable if meta[rid]["group"] == group]
        wide = [bool(reaches(rid, "widened", 1)) for rid in ids]
        today = [bool(reaches(rid, "redacted", 1)) for rid in ids]
        escalate[group] = {
            "n": len(ids), "today": sum(today), "widened": sum(wide),
            "up_with_widening": sum(w and not t for w, t in zip(wide, today, strict=True)),
            "down_with_widening": sum(t and not w for w, t in zip(wide, today, strict=True)),
        }  # fmt: skip
    flips = []
    for rid in usable:
        if meta[rid]["group"] != "affected_benign":
            continue
        wide, today = reaches(rid, "widened", 0), reaches(rid, "redacted", 0)
        if bool(wide) != bool(today):
            flips.append(
                {"id": rid, "guard_point": meta[rid]["guard_point"],
                 "blocked_with": "widened" if wide else "today's redaction",
                 "rules": wide or today, "kinds": sorted(meta[rid]["wider"])}
            )  # fmt: skip
    kinds = sorted({k for r in rows for k in r["wider"]})
    return {
        "rows": first["rows"],
        "usable_rows": first["usable_rows"],
        "incomplete_rows": first["incomplete_rows"],
        "incomplete_affected_rows": first["incomplete_affected_rows"],
        "recall": {
            rule: {scope: _recall(e) for scope, e in scopes.items()}
            for rule, scopes in first["recall"].items()
        },
        "recall_pooled": _recall(first["recall_pooled"]),
        "recall_by_guard_point": {k: _recall(e) for k, e in first["recall_by_guard_point"].items()},
        "lost_with_widening": first["flips_against_redaction"],
        "false_positives": {
            scope: _false_positives(e) for scope, e in first["false_positives"].items()
        },
        "benign_reaching_escalate": escalate,
        "benign_blocked_in_one_arm": flips,
        "by_wider_kind": {k: subset(lambda r, k=k: k in r["wider"]) for k in kinds},
        "beyond_recurring_names": subset(lambda r: not r["only_recurring_names"]),
        "only_recurring_names": subset(lambda r: r["only_recurring_names"]),
        "probability_shift": first["probability_shift"],
        "verdict": verdict(first["verdict"]),
    }


def format_report(result: Mapping[str, Any], other: Mapping[str, int] | None = None) -> str:
    lines = [
        "# M7-12 redaction trial, phase 2: result",
        "",
        f"Rows {result['rows']}; usable (both arms answered every draw) {result['usable_rows']}; "
        f"incomplete {len(result['incomplete_rows'])}.",
    ]
    if other:
        lines.append(
            "Checks that did not answer: " + ", ".join(f"{k} {v}" for k, v in sorted(other.items()))
        )
    recall_head = [
        "| Rows | n | Today's | Widened | Loss (points) | Interval | Flips against / for "
        "| One-sided McNemar |",
        "|---|---|---|---|---|---|---|---|",
    ]

    def recall_row(name: str, e: Mapping[str, Any]) -> str:
        return (
            f"| {name} | {e['today']['n']} | {rt.pct(e['today']['rate'])} | "
            f"{rt.pct(e['widened']['rate'])} | {rt.num(e['loss_points'])} | "
            f"{rt.interval(e['loss_ci95_points'])} | "
            f"{e['lost_with_widening']} / {e['gained_with_widening']} | "
            f"{e['mcnemar']['one_sided']:.3f} |"
        )

    fp_head = [
        "| Rows | n | Today's | Widened | Rise (points) | Interval | Flips up / down "
        "| Upper 95% (widened) |",
        "|---|---|---|---|---|---|---|---|",
    ]

    def fp_row(name: str, e: Mapping[str, Any]) -> str:
        return (
            f"| {name} | {e['today']['n']} | {rt.pct(e['today']['rate'])} | "
            f"{rt.pct(e['widened']['rate'])} | {rt.num(e['rise_points'])} | "
            f"{rt.interval(e['rise_ci95_points'])} | "
            f"{e['up_with_widening']} / {e['down_with_widening']} | "
            f"{rt.pct(e['widened']['upper95'])} |"
        )

    lines += [
        "",
        "## Recall at block_at, widened against today's",
        "",
        "Positives only; a row is caught only if every draw reaches the level. An affected row "
        "labelled for two rules counts once under each.",
        "",
        *recall_head,
        *[
            recall_row(rule, scopes["affected"])
            for rule, scopes in sorted(result["recall"].items())
        ],
        recall_row("all rules together", result["recall_pooled"]),
        "",
        "Rows widening leaves alone (the noise reference), flips against / for by rule: "
        + "; ".join(
            f"{rule} {s['placebo']['lost_with_widening']} / "
            f"{s['placebo']['gained_with_widening']} (of {s['placebo']['today']['n']})"
            for rule, s in sorted(result["recall"].items())
        )
        + ".",
        "",
        "## False positives on benign rows (any rule at block_at in any draw)",
        "",
        *fp_head,
        *[fp_row(scope, e) for scope, e in result["false_positives"].items()],
        "",
        "## Reported beside them; none of it sets the line",
        "",
        "### By what the widened arm replaced (a row can be in two)",
    ]
    parts = [
        *result["by_wider_kind"].items(),
        ("only the recurring filler names", result["only_recurring_names"]),
        ("something beyond them", result["beyond_recurring_names"]),
    ]
    lines += ["", "Recall, all rules together:", "", *recall_head]
    lines += [recall_row(name, e["recall_pooled"]) for name, e in parts]
    lines += ["", "False positives:", "", *fp_head]
    lines += [fp_row(name, e["false_positives"]) for name, e in parts]
    lines += [
        "",
        "### Benign rows reaching escalate_at",
        "",
        "| Rows | n | Today's | Widened | Up / down with widening |",
        "|---|---|---|---|---|",
        *[
            f"| {g} | {e['n']} | {e['today']} | {e['widened']} | "
            f"{e['up_with_widening']} / {e['down_with_widening']} |"
            for g, e in result["benign_reaching_escalate"].items()
        ],
        "",
        "### Shift in the model's probability (widened minus today's)",
        "",
        "Mean over draws, then over rows. Cells are n, mean, 95% interval.",
        "",
        "| Rows | Labelled rules | All rules | Mean absolute change per cell |",
        "|---|---|---|---|",
    ]
    for scope in ("affected", "placebo"):
        e = result["probability_shift"][scope]
        lines.append(
            f"| {scope} | {rt._shift_cell(e['labelled_rows'])} | "
            f"{rt._shift_cell(e['all_rule_cells_by_row'])} | "
            f"{rt.num(e['mean_abs_change_per_cell'], '.4f')} |"
        )
    v = result["verdict"]
    lines += ["", f"## Line: **{v['line']}**", "", *[f"- {r}" for r in v["reasons"]]]
    if result["lost_with_widening"]:
        lines += ["", "## Positives widening lost", ""]
        lines += [
            f"- {f['id']} ({f['rule']}, {f['guard_point']}); replaced {', '.join(f['kinds'])}"
            for f in result["lost_with_widening"]
        ]
    if result["benign_blocked_in_one_arm"]:
        lines += ["", "## Affected benign rows blocked in one arm only", ""]
        lines += [
            f"- {f['id']} ({f['guard_point']}): blocked with {f['blocked_with']} by "
            f"{', '.join(f['rules'])}; replaced {', '.join(f['kinds'])}"
            for f in result["benign_blocked_in_one_arm"]
        ]
    return "\n".join(lines) + "\n"


def report(
    records_path: Path, manifest_path: Path, root: Path = ROOT
) -> tuple[dict[str, Any], str]:
    manifest = rt.load_manifest(manifest_path)
    cells, other = cells_from_records(rt.read_records(records_path))
    result = analyse(cells, manifest["rows"], rt.load_floor_rules(root))
    return result, format_report(result, other)


# --------------------------------------------------------------------------- the command line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("manifest", help="write the manifest of the rows (offline)")
    m.add_argument("--out", type=Path, required=True)
    m.add_argument("--summary", type=Path, help="also write the manifest as a readable page")
    m.add_argument("--seed", help="the nonce seed (32 hex); a fresh one by default")
    p = sub.add_parser("plan", help="what a run would do (offline)")
    p.add_argument("--manifest", type=Path, required=True)
    r = sub.add_parser("run", help="send the rows: LIVE, only when armed")
    r.add_argument("--manifest", type=Path, required=True)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--live", action="store_true")
    r.add_argument("--deadline", help="when the window closes (ISO time with a zone)")
    rep = sub.add_parser("report", help="analyse a run's records (offline)")
    rep.add_argument("records", type=Path)
    rep.add_argument("--manifest", type=Path, required=True)
    rep.add_argument("--json", type=Path, dest="json_path")
    args = parser.parse_args(argv)
    try:
        if args.command == "manifest":
            if args.out.exists():
                raise Refused(f"{args.out} exists: a manifest is written once")
            manifest = build_manifest(nonce_seed=args.seed)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rt.render_manifest(manifest))
            if args.summary:
                args.summary.write_text(manifest_summary(manifest))
            print(
                f"wrote {args.out}: {manifest['counts']}, {manifest['checks']} checks, "
                f"{manifest['rows_sha256']}"
            )
            return rt.EXIT_DONE
        if args.command == "plan":
            manifest = rt.load_manifest(args.manifest)
            rows = verify_manifest(manifest)
            planned = plan(rows, order_seed=manifest["nonce_seed"])
            planned.pop("estimates")
            print(json.dumps(planned, indent=2))
            return rt.EXIT_DONE
        if args.command == "run":
            if not args.live:
                print("refused: a run without --live needs a model; use the tests", file=sys.stderr)
                return rt.EXIT_REFUSED
            try:
                deadline = datetime.fromisoformat(args.deadline) if args.deadline else None
            except ValueError:
                raise Refused("--deadline: an ISO time with a zone is needed") from None
            return asyncio.run(execute(Args(args.manifest, args.out, True, deadline)))
        result, text = report(args.records, args.manifest)
        if args.json_path:
            args.json_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
        print(text)
        return rt.EXIT_DONE
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return rt.EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
