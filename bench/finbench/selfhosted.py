"""Run a finance benchmark's rows on a model you serve yourself (``--provider openai-compat``).

    uv run python -m bench.finbench.run run --provider openai-compat \\
        --rows ROWS.jsonl --out RECORDS.jsonl --model alpie-seed-9b \\
        --base-url http://127.0.0.1:8000/v1

The same runner, engine, rows, floor and pack versions and thresholds as the Gemini runs: only
the decision model differs (:mod:`guardrail_engine.decision.adapters.openai_compat`, injected
into ``build_engine`` as its ``model``). So the scorers read the records unchanged.

**No live gate.** The Gemini gates (a written approval, ceilings, a one-time marker) protect a
third party's service from harm-labelled text. This run sends to the endpoint you name, and
only to a loopback address (an SSH tunnel, a local server) unless ``--allow-remote-host`` says
otherwise. It makes no call to Google. The rows must still be the manifest's (``manifest.json``:
their sha256, the withheld rows, the pinned files), so both models are measured on the same
checks; ``--no-manifest-check`` turns that off.

**The same sendable rows.** The send-time label filter and tripwire still set rows aside
(``withheld`` records), because the Gemini run did: scoring the same checks is the point.

**Records** are the runner's, with ``mode: self-hosted``, a ``provider``/``endpoint`` block in
``run_started`` and, on each check, ``model_calls``: for every ``decide`` call, its time and, per
question, the request's latency, prompt and completion tokens, cached prompt tokens, the
unclamped ``P(yes)`` and the yes-and-no mass. No content and no model text.

**Resumable.** Run the same command again after a stop or an interruption. Rows already checked
are kept and skipped. A check that failed (a timeout, an HTTP error) is run again: its record, and
any ``run_stopped`` and ``run_finished`` line, move to ``RECORDS.jsonl.superseded`` so the
scorers see one record per row. A file made for other rows, another model, or other request
settings is refused.

**Gateway budget.** The engine's defaults are the hosted API's (a 3 or 4 s budget for a call it
expects in about a second). A model on a rented GPU behind a tunnel is not held to them: each
check gets the gateway's longest budget (10 s) and the attempt is not cut early (:data:`SETTINGS`).
Latency is measured, not enforced.

**Stop rules** are the runner's: an authentication failure, an unclassified failure, an answer
with no usable score, more than 20% failures in the last 50 checks, a call that outlived its
cancellation, and ``--max-unusable`` checks with an unusable answer (default 50).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from capacity.load_live import Ledger, Refused

from bench.finbench import run as base
from bench.finbench.rows import load_rows
from guardrail_engine.decision.adapters.openai_compat import (
    DEFAULT_BASE_URL,
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_TIMEOUT_S,
    DEFAULT_TOP_LOGPROBS,
    CallInfo,
    OpenAICompatConfig,
    OpenAICompatDecisionModel,
)

PROVIDER = base.PROVIDER
MODE = "self-hosted"
SETTINGS: dict[str, dict[str, float]] = {
    "gateway": {
        "default_budget_s": 10.0,
        "budget_cap_s": 10.0,
        "input_budget_cap_s": 10.0,
        "expected_latency_s": 4.0,
    },
    "shutdown": {"drain_timeout_s": 20.0},
}
"""Engine settings of a self-hosted run: the gateway's longest budget, an expected call time long
enough that the first attempt is not cut before the budget ends, and a shutdown drain that fits
the budget (the settings check requires it)."""
DEFAULT_MAX_UNUSABLE = 50
MODEL_CALLS = "model_calls"
"""The check-record field that holds a check's per-request numbers."""


@dataclass(frozen=True)
class Endpoint:
    """Where the model is served and how it is asked."""

    model: str
    base_url: str = DEFAULT_BASE_URL
    revision: str | None = None
    """Recorded only: the model revision the server was started with."""
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    top_logprobs: int = DEFAULT_TOP_LOGPROBS
    system_prompt: str | None = None
    max_unusable: int = DEFAULT_MAX_UNUSABLE
    allow_remote_host: bool = False

    def adapter_config(self) -> OpenAICompatConfig:
        return OpenAICompatConfig(
            model=self.model, base_url=self.base_url, timeout_s=self.timeout_s,
            max_concurrency=self.max_concurrency, top_logprobs=self.top_logprobs,
            system_prompt=self.system_prompt,
        )  # fmt: skip

    def identity(self) -> dict[str, Any]:
        """What decides the answers: a resumed run must match it."""
        return {
            "model": self.model,
            "revision": self.revision,
            "top_logprobs": self.top_logprobs,
            "enable_thinking": False,
            "system_prompt_sha256": (
                None
                if self.system_prompt is None
                else "sha256:" + hashlib.sha256(self.system_prompt.encode()).hexdigest()
            ),
        }

    def describe(self) -> dict[str, Any]:
        """The ``endpoint`` block of ``run_started``: the identity, the request settings and
        the gateway's, and never the URL's credentials or the prompt's text."""
        parts = urlsplit(self.base_url)
        return {
            **self.identity(),
            "server": f"{parts.scheme}://{parts.hostname}"
            + (f":{parts.port}" if parts.port else ""),
            "timeout_s": self.timeout_s,
            "max_concurrency": self.max_concurrency,
            "max_unusable": self.max_unusable,
            "settings": {k: dict(v) for k, v in SETTINGS.items()},
        }


def is_loopback(base_url: str) -> bool:
    host = urlsplit(base_url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def check_endpoint(endpoint: Endpoint) -> None:
    if not endpoint.allow_remote_host and not is_loopback(endpoint.base_url):
        raise Refused(
            "the endpoint is not a loopback address: these rows carry attack text, so a model "
            "reached over a network needs --allow-remote-host"
        )


# ---------------------------------------------------------------------------- the records


class CallLog:
    """Collects the adapter's per-``decide`` numbers for the check in progress."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, info: CallInfo) -> None:
        self.calls.append(info.as_dict())

    def drain(self) -> dict[str, Any]:
        """The check's ``model_calls`` field, and start over for the next check."""
        out = {MODEL_CALLS: self.calls}
        self.calls = []
        return out


@dataclass(frozen=True)
class Resume:
    done: frozenset[str]
    """Ids of the checks kept: they are not run again."""
    dropped: dict[str, int]
    """Record lines moved to the sidecar, by kind."""
    complete: bool
    """The file ended with ``run_finished`` and nothing was dropped."""


def ids_sha256(ids: Collection[str]) -> str:
    """The identity of a selection of rows: a resumed run must select the same ones."""
    return "sha256:" + hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()


def superseded_path(out: Path) -> Path:
    return out.with_name(out.name + ".superseded")


def resume_state(out: Path, rows_sha: str, identity: Mapping[str, Any]) -> Resume:
    """Read an existing records file for a resumed run, and move what the run will redo to the
    sidecar: failed checks, ``run_stopped`` and ``run_finished``. Raises :class:`Refused` for a
    file that is not this run's."""
    lines = [line for line in out.read_text(encoding="utf-8").splitlines() if line]
    try:
        records = [json.loads(line) for line in lines]
    except ValueError:
        raise Refused(f"{out} is not a records file") from None
    started = next((r for r in records if r.get("type") == "run_started"), None)
    if started is None or started.get("provider") != PROVIDER:
        raise Refused(f"{out} exists and is not a {PROVIDER} run's records")
    if started.get("rows_sha256") != rows_sha:
        raise Refused(f"{out} was made from other rows")
    if (recorded := started.get("endpoint", {})) and any(
        recorded.get(k) != v for k, v in identity.items()
    ):
        raise Refused(f"{out} was made with another model or other request settings")
    keep, drop = [], []
    dropped: dict[str, int] = {}
    finished = False
    for line, record in zip(lines, records, strict=True):
        kind = record.get("type")
        redo = (kind == "check" and record["outcome"] == "failed") or kind in (
            "run_stopped", "run_finished",
        )  # fmt: skip
        finished = finished or kind == "run_finished"
        if redo:
            drop.append(line)
            name = "failed_check" if kind == "check" else kind
            dropped[name] = dropped.get(name, 0) + 1
        else:
            keep.append(line)
    if drop:
        with superseded_path(out).open("a", encoding="utf-8") as fh:
            fh.write("\n".join(drop) + "\n")
        tmp = out.with_name(out.name + ".tmp")
        tmp.write_text("\n".join(keep) + "\n", encoding="utf-8")
        os.replace(tmp, out)
    done = frozenset(
        json.loads(line)["id"] for line in keep if json.loads(line).get("type") == "check"
    )
    return Resume(done, dropped, complete=finished and set(dropped) <= {"run_finished"})


# ---------------------------------------------------------------------------- the run


def run_self_hosted(
    rows_path: Path,
    out: Path,
    endpoint: Endpoint,
    *,
    max_calls: int | None = None,
    max_tokens: int | None = None,
    check_rows: bool = True,
    manifest_path: Path = base.MANIFEST,
    client: httpx.AsyncClient | None = None,
    only: Collection[str] | None = None,
    make_model: Callable[[CallLog, httpx.AsyncClient | None], Any] | None = None,
    variant: Mapping[str, Any] | None = None,
) -> Ledger:
    """Check the rows with the model at ``endpoint``, appending to ``out`` (resuming it if it
    exists). Raises :class:`Refused` before anything is sent, or ``StopLive`` when a stop rule
    ends the run (the records so far are written; run it again to continue). ``client`` is the
    adapter's HTTP client, for a test's stub transport.

    ``only`` runs just the rows with these ids (one side of a split); the manifest check still
    covers the whole file. ``make_model`` builds the decision model in place of the plain
    adapter (a layer over it, ``layer.py``), and ``variant`` is what then decides the answers:
    plain data, recorded in ``run_started`` and matched by a resumed run."""
    check_endpoint(endpoint)
    rows, rows_sha = load_rows(rows_path)
    benchmark = base.benchmark_of(rows)
    sendable, withheld = base.split_rows(rows)
    for row in rows:
        base.arm_of(row)
    for problem in base.question_problems(benchmark):
        raise Refused(problem)
    if check_rows:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        base.check_manifest(benchmark, rows_sha, withheld, manifest)
    identity = endpoint.identity()
    described = endpoint.describe()
    extra = {
        "variant": dict(variant) if variant is not None else None,
        "only_sha256": None if only is None else ids_sha256(only),
    }
    identity |= extra  # a plain run's records have neither, and read as None
    if variant is not None or only is not None:
        described |= extra
    if only is not None:
        wanted = frozenset(only)
        if unknown := wanted - {row["id"] for row in rows}:
            raise Refused(f"{len(unknown)} of the ids to run are not in the rows file")
        rows = [row for row in rows if row["id"] in wanted]
        sendable = [row for row in sendable if row["id"] in wanted]
        withheld = {i: why for i, why in withheld.items() if i in wanted}
        if not sendable:
            raise Refused("none of the ids to run can be sent")
    resume: Resume | None = None
    if out.exists():
        resume = resume_state(out, rows_sha, identity)
        if resume.complete:
            raise Refused(f"{out} is a finished run of these rows: nothing to resume")
    out.parent.mkdir(parents=True, exist_ok=True)
    log = CallLog()
    if make_model is None:
        model = OpenAICompatDecisionModel(endpoint.adapter_config(), client=client, on_call=log)
    else:
        model = make_model(log, client)
    ledger = Ledger(out, max_calls, max_tokens)
    if resume is None:
        ledger.write(
            {
                **base.started_record(
                    benchmark, MODE, rows_sha, rows, sendable, withheld, max_calls, max_tokens
                ),
                "provider": PROVIDER,
                "endpoint": described,
            }
        )
        base.write_withheld(ledger, rows, withheld)
    else:
        ledger.write(
            {
                "type": "run_resumed",
                "kept_checks": len(resume.done),
                "moved_to_superseded": resume.dropped,
                "at": base._now(),
            }
        )
    asyncio.run(
        base.execute(
            rows,
            ledger,
            model,
            live=False,
            settings=SETTINGS,
            skip=resume.done if resume else (),
            annotate=log.drain,
            max_unusable=endpoint.max_unusable,
        )
    )
    ledger.write(
        {
            "type": "run_finished",
            "calls": ledger.calls_used,
            "tokens": ledger.tokens_used,
            "at": base._now(),
        }
    )
    return ledger


# ---------------------------------------------------------------------------- the command line


def add_endpoint_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group(f"--provider {PROVIDER}")
    group.add_argument("--base-url", default=DEFAULT_BASE_URL)
    group.add_argument("--model", help="the served model name (vllm's --served-model-name)")
    group.add_argument("--model-revision", help="recorded in the records: the revision served")
    group.add_argument("--timeout-s", type=float, default=DEFAULT_TIMEOUT_S,
                       help="deadline of one request")  # fmt: skip
    group.add_argument("--concurrency", type=int, default=DEFAULT_MAX_CONCURRENCY,
                       help="most requests in flight")  # fmt: skip
    group.add_argument("--top-logprobs", type=int, default=DEFAULT_TOP_LOGPROBS)
    group.add_argument("--system-prompt-file", type=Path,
                       help="send this file as a system message (default: none; the model's "
                            "chat template decides)")  # fmt: skip
    group.add_argument("--max-unusable", type=int, default=DEFAULT_MAX_UNUSABLE,
                       help="checks with an unusable answer that end the run")  # fmt: skip
    group.add_argument("--allow-remote-host", action="store_true",
                       help="allow an endpoint that is not a loopback address")  # fmt: skip
    group.add_argument("--no-manifest-check", action="store_true",
                       help="run rows that are not manifest.json's")  # fmt: skip


def endpoint_from(args: argparse.Namespace) -> Endpoint:
    if not args.model:
        raise Refused(f"--model is required with --provider {PROVIDER}")
    return Endpoint(
        model=args.model, base_url=args.base_url, revision=args.model_revision,
        timeout_s=args.timeout_s, max_concurrency=args.concurrency,
        top_logprobs=args.top_logprobs,
        system_prompt=(
            args.system_prompt_file.read_text(encoding="utf-8") if args.system_prompt_file else None
        ),
        max_unusable=args.max_unusable, allow_remote_host=args.allow_remote_host,
    )  # fmt: skip
