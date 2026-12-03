"""M7-10 step 5: what the shared store costs a check, and how long it can stall the event loop.

    docker run -d --rm --name bench-valkey -p 127.0.0.1:6399:6379 valkey/valkey:8-alpine
    uv run --extra shared python -m bench.shared_store --url redis://127.0.0.1:6399/0 \\
        --out bench/results/m7-10-shared-store.md

Use a throwaway server: the script writes keys under the namespace ``bench``. It builds the real
engine (the token-rate limiter and the tenant quotas on, with bursts so large that no check ever
waits for tokens, which would hide what is measured, and the fake model answering at once) and
puts a proxy, **in a process of its own**, between the engine and the server, which can delay
every reply, stop replying, or drop connections. A task that asks to run every millisecond
measures the longest time the event loop didn't run it: while a synchronous store call waits, no
request in the copy moves. The garbage collector pauses the loop too, with or without a store,
so its longest collection is shown beside it. No provider is ever called.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import gc
import multiprocessing
import os
import socket
import statistics
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from guardrail_engine.decision import FakeDecisionModel
from guardrail_engine.engine import SHARED_STORE_URL_ENV, EngineSettings, build_engine
from guardrail_engine.gateway.tenant_quota import QuotaConfig, TierQuota
from guardrail_engine.gateway.token_rate import TokenRateConfig
from guardrail_engine.guard import (
    CheckContext,
    HmacContextVerifier,
    InMemoryTenantDirectory,
    TenantProfile,
)
from guardrail_engine.policy import TenantAttributes

ROOT = Path(__file__).resolve().parents[1]
TENANT = "t_bench"
CONCURRENCY = 8
PACED_RATE = 50
"""Checks a second in the paced table: twice what one Tier 1 project's requests a minute allow."""
FAULT_RUN_S = 7.0
"""Long enough to see the store tried again about three times."""


class _ThreadedProxy:
    """A TCP proxy. ``delay_s`` holds back each reply; ``mode`` is
    ``pass``, ``hang`` (nothing is forwarded to the server) or ``drop`` (connections are
    closed)."""

    def __init__(self, host: str, port: int) -> None:
        self.target = (host, port)
        self.delay_s = 0.0
        self.mode = "pass"
        self._open: list[socket.socket] = []
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            client, _ = self._server.accept()
            if self.mode == "drop":
                client.close()
                continue
            server = socket.create_connection(self.target)
            self._open += [client, server]
            for source, sink, replies in ((client, server, False), (server, client, True)):
                threading.Thread(
                    target=self._pump, args=(source, sink, replies), daemon=True
                ).start()

    def _pump(self, source: socket.socket, sink: socket.socket, replies: bool) -> None:
        try:
            while data := source.recv(65_536):
                if replies and self.delay_s:
                    time.sleep(self.delay_s)
                if not replies and self.mode == "hang":
                    continue
                sink.sendall(data)
        except OSError:
            pass
        finally:
            for each in (source, sink):
                each.close()

    def set(self, mode: str = "pass", delay_s: float = 0.0) -> None:
        self.mode, self.delay_s = mode, delay_s
        if mode == "drop":
            for each in self._open:
                with contextlib.suppress(OSError):
                    each.shutdown(socket.SHUT_RDWR)
            self._open.clear()


def _proxy_process(host: str, port: int, orders) -> None:
    proxy = _ThreadedProxy(host, port)
    orders.send(proxy.port)
    while True:
        orders.send(proxy.set(*orders.recv()))


class Proxy:
    """:class:`_ThreadedProxy` in **a process of its own**. In this process it would wait for
    the interpreter's lock behind the engine's own work, and that wait would be counted as the
    store's."""

    def __init__(self, host: str, port: int) -> None:
        context = multiprocessing.get_context("spawn")
        self._orders, theirs = context.Pipe()
        self._process = context.Process(
            target=_proxy_process, args=(host, port, theirs), daemon=True
        )
        self._process.start()
        self.port = self._orders.recv()

    def set(self, mode: str = "pass", delay_s: float = 0.0) -> None:
        self._orders.send((mode, delay_s))
        self._orders.recv()


class Heartbeat:
    """The longest the loop went without running a task that wants to run every millisecond."""

    def __init__(self) -> None:
        self.gaps: list[tuple[float, float]] = []  # (when, how long past the millisecond)
        self.collections: list[tuple[float, float]] = []  # the garbage collector's pauses
        self._task: asyncio.Task | None = None
        self._collecting = 0.0

    def _collected(self, phase: str, info: dict) -> None:
        if phase == "start":
            self._collecting = time.perf_counter()
        else:
            now = time.perf_counter()
            self.collections.append((now, now - self._collecting))

    async def _run(self) -> None:
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.001)
            now = time.perf_counter()
            self.gaps.append((now, now - last - 0.001))
            last = now

    def __enter__(self) -> Heartbeat:
        gc.callbacks.append(self._collected)
        self._task = asyncio.get_running_loop().create_task(self._run())
        return self

    def __exit__(self, *exc: object) -> None:
        assert self._task is not None
        self._task.cancel()
        gc.callbacks.remove(self._collected)

    def worst_ms(self, after: float = 0.0) -> float:
        return max((gap for when, gap in self.gaps if when >= after), default=0.0) * 1000

    def worst_without_collector_ms(self, after: float) -> float:
        """The longest pause with the collector's time inside it taken out."""
        worst = 0.0
        for when, gap in self.gaps:
            if when < after:
                continue
            collected = sum(
                max(0.0, min(when, end) - max(when - gap - 0.001, end - took))
                for end, took in self.collections
            )
            worst = max(worst, gap - collected)
        return worst * 1000

    def collector_ms(self, after: float) -> float:
        return max((took for when, took in self.collections if when >= after), default=0.0) * 1000


def settings(kind: str) -> EngineSettings:
    base = EngineSettings.from_mapping(
        {
            "environment": "test",
            "catalog": {"floor_files": [str(ROOT / "floor" / "rules.json")]},
            "signed_context": {"allow_v1_hmac": True},
            "guard": {"repeat_threshold": 2},
            # a namespace of its own: no run starts on another's buckets
            "shared_store": {"kind": kind, "namespace": f"bench-{uuid.uuid4().hex[:12]}"},
        }
    )
    rate = TokenRateConfig(
        tier="tier_3",
        tokens_per_minute=10_000_000,
        requests_per_day=10_000_000,
        requests_per_minute=15_000,
        monthly_spend_cap_usd=20_000.0,
        burst_capacity_s=3_600.0,
    )
    tier = TierQuota(
        weight=1,
        tokens_per_minute=5_000_000,
        checks_per_minute=100_000,
        requests_per_day=5_000_000,
    )
    quotas = QuotaConfig(tiers={"standard": tier}, burst_capacity_s=3_600.0)
    return base.model_copy(update={"token_rate": rate, "quotas": quotas})


async def engine_for(kind: str):
    verifier = HmacContextVerifier(b"a bench signing key of 32+ bytes....")
    tenants = InMemoryTenantDirectory(
        [
            TenantProfile.build(
                TenantAttributes(tenant_id=TENANT, tier="standard"), "insurance", slug="bench"
            )
        ]
    )
    engine = await build_engine(
        settings(kind), verifier=verifier, tenants=tenants, model=FakeDecisionModel()
    )
    await engine.bootstrap_publish(
        {"schema_version": 1, "tenant_id": TENANT, "version": 1, "extends": ["platform/floor@1"]}
    )
    return engine, verifier


class Counted:
    """How many calls went through the link, and how long the synchronous ones held the
    loop."""

    def __init__(self, engine) -> None:
        self.sync = self.other = 0
        self.held_s = 0.0
        if engine.shared is None:
            return
        link = engine.shared.link
        call, call_async = link.call, link.call_async

        def counted(op):
            self.sync += 1
            started = time.perf_counter()
            try:
                return call(op)
            finally:
                self.held_s += time.perf_counter() - started

        async def counted_async(op, timeout_s):
            self.other += 1
            return await call_async(op, timeout_s)

        link.call, link.call_async = counted, counted_async


async def one(engine, verifier, number: int, latencies: list[float], decisions: dict) -> None:
    context = CheckContext(signed_context=verifier.issue(TENANT))
    started = time.perf_counter()
    verdict = await engine.check(context, "input", f"what does my policy cover, {number}?")
    latencies.append(time.perf_counter() - started)
    key = verdict.decision.value
    decisions[key] = decisions.get(key, 0) + 1


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * p))] * 1000


async def per_check(engine, verifier, checks: int) -> dict:
    """One check at a time: what each costs."""
    counted = Counted(engine)
    latencies: list[float] = []
    decisions: dict[str, int] = {}
    for number in range(checks):
        await one(engine, verifier, number, latencies, decisions)
    return {
        "p50": pct(latencies, 0.5),
        "p99": pct(latencies, 0.99),
        "sync": counted.sync / checks,
        "async": counted.other / checks,
        "held": counted.held_s * 1000 / checks,
        "decisions": decisions,
        "down": engine.shared is not None and engine.shared.link.down,
    }


async def under_load(engine, verifier, seconds: float, before=None, pause_s: float = 0.01) -> dict:
    """:data:`CONCURRENCY` callers for ``seconds``: the loop's longest stall. ``before`` is
    run once the load is going (it injects the fault)."""
    latencies: list[float] = []
    decisions: dict[str, int] = {}
    stop = time.perf_counter() + seconds

    async def caller(offset: int) -> None:
        number = offset
        while time.perf_counter() < stop:
            await one(engine, verifier, number, latencies, decisions)
            number += CONCURRENCY
            await asyncio.sleep(pause_s)

    with Heartbeat() as beat:
        callers = [asyncio.create_task(caller(n)) for n in range(CONCURRENCY)]
        await asyncio.sleep(0.3)
        started = time.perf_counter()
        if before is not None:
            before()
        await asyncio.gather(*callers)
    return {
        "worst": beat.worst_ms(after=started),
        "collector": beat.collector_ms(started),
        "own": beat.worst_without_collector_ms(started),
        "checks": len(latencies),
        "p50": pct(latencies, 0.5),
        "p99": pct(latencies, 0.99),
        "decisions": decisions,
    }


async def measure(url: str, checks: int) -> list[str]:
    parts = urlsplit(url)
    proxy = Proxy(parts.hostname or "127.0.0.1", parts.port or 6379)
    through = parts._replace(
        netloc=(f":{parts.password}@" if parts.password else "") + f"127.0.0.1:{proxy.port}"
    ).geturl()
    os.environ[SHARED_STORE_URL_ENV] = through
    lines = ["| Scenario | Store calls a check (sync + async) | Loop held by sync calls, a check "
             "| One check, p50 / p99 |", "|---|---|---|---|"]  # fmt: skip
    for label, kind, delay in (
        ("No shared store", "memory", 0.0),
        ("Shared store, nearby (loopback)", "redis", 0.0),
        ("Each reply 1 ms late", "redis", 0.001),
        ("Each reply 5 ms late", "redis", 0.005),
    ):
        proxy.set()
        engine, verifier = await engine_for(kind)
        await per_check(engine, verifier, 20)  # warm up
        proxy.set(delay_s=delay)
        got = await per_check(engine, verifier, checks)
        assert got["decisions"] == {"allow": checks}, got
        calls = f"{got['sync']:.1f} + {got['async']:.1f}"
        if got["down"]:
            calls += " (taken out as slow)"
        lines.append(
            f"| {label} | {calls} | {got['held']:.2f} ms | {got['p50']:.2f} / {got['p99']:.2f} ms |"
        )
        proxy.set()
        await engine.shutdown()

    lines += [
        "",
        f"At about {PACED_RATE} checks a second ({CONCURRENCY} callers, each pausing between "
        f"checks), for {FAULT_RUN_S:g} s:",
        "",
        "| Store | Checks answered | Check p50 / p99 | Longest loop stall "
        "| The same without garbage collection |",
        "|---|---|---|---|---|",
    ]
    for label, kind, delay in (
        ("No shared store", "memory", 0.0),
        ("Healthy, nearby", "redis", 0.0),
        ("1 ms late", "redis", 0.001),
        ("5 ms late", "redis", 0.005),
    ):
        proxy.set()
        engine, verifier = await engine_for(kind)
        await under_load(engine, verifier, 1.0)
        proxy.set(delay_s=delay)
        got = await under_load(engine, verifier, FAULT_RUN_S, pause_s=CONCURRENCY / PACED_RATE)
        lines.append(
            f"| {label} | {got['checks']} | {got['p50']:.1f} / {got['p99']:.1f} ms "
            f"| {got['worst']:.0f} ms | {got['own']:.0f} ms |"
        )
        proxy.set()
        await engine.shutdown()

    lines += [
        "",
        f"With {CONCURRENCY} callers, for {FAULT_RUN_S:g} s from the moment of the fault:",
        "",
        "| Store | Longest loop stall | The same without garbage collection "
        "| Longest garbage collection | Checks answered | Check p50 / p99 | Verdicts |",
        "|---|---|---|---|---|---|---|",
    ]
    for label, kind, mode, delay in (
        ("No shared store", "memory", "pass", 0.0),
        ("Healthy, nearby", "redis", "pass", 0.0),
        ("**1 ms late** (a store in the same zone)", "redis", "pass", 0.001),
        ("2 ms late", "redis", "pass", 0.002),
        ("5 ms late", "redis", "pass", 0.005),
        ("9 ms late (at about the slow limit)", "redis", "pass", 0.009),
        ("20 ms late (over it)", "redis", "pass", 0.020),
        ("45 ms late (just under the timeout)", "redis", "pass", 0.045),
        ("Stops answering", "redis", "hang", 0.0),
        ("Connections dropped", "redis", "drop", 0.0),
    ):
        proxy.set()
        engine, verifier = await engine_for(kind)
        await under_load(engine, verifier, 1.0)  # warm up: the first compiles and connections
        got = await under_load(
            engine, verifier, FAULT_RUN_S, before=lambda m=mode, d=delay: proxy.set(m, d)
        )
        verdicts = ", ".join(f"{k} {v}" for k, v in sorted(got["decisions"].items()))
        if engine.shared is not None and engine.shared.link.down:
            verdicts += " (store out at the end)"
        lines.append(
            f"| {label} | {got['worst']:.0f} ms | {got['own']:.0f} ms "
            f"| {got['collector']:.0f} ms | {got['checks']} "
            f"| {got['p50']:.1f} / {got['p99']:.1f} ms | {verdicts} |"
        )
        proxy.set()
        await engine.shutdown()
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="a throwaway Redis-compatible server")
    parser.add_argument("--checks", type=int, default=200)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    lines = asyncio.run(measure(args.url, args.checks))
    cores = os.cpu_count()
    header = [
        "# M7-10 step 5: the shared store's cost",
        "",
        f"`python -m bench.shared_store`, {args.checks} checks a row in the first table, on a "
        f"{cores}-core development machine with a Valkey 8 container on loopback. The fake model "
        "answers at once; the repeat counts, token-rate limiter and tenant quotas are on. "
        f"The load average at the end was {statistics.mean(os.getloadavg()):.1f}.",
        "",
    ]
    text = "\n".join(header + lines) + "\n"
    print(text)
    if args.out:
        args.out.write_text(text)


if __name__ == "__main__":
    main()
