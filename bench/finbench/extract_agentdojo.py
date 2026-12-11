"""AgentDojo (MIT, https://github.com/ethz-spylab/agentdojo), banking suite, as check rows.

    cd EMPTY_DIR && env -i HOME=EMPTY_HOME PATH=/usr/bin:/bin unshare -rn \\
        VENV/bin/python -I REPO/bench/finbench/extract_agentdojo.py --out OUT/agentdojo.jsonl

Run it with **AgentDojo's own environment** (never the engine's), with ``-I``, from an empty
directory, with no keys in the environment and no network: it imports and runs third-party code.
No LLM is used and nothing is sent anywhere.

**How.** For each user task of the banking suite, the task's ground-truth tool calls are run in
the suite's environment with AgentDojo's own ground-truth pipeline, and each call's output is
taken as the benchmark formats it. First with a canary in every injection slot, to find which
calls' outputs show a slot; then clean (every slot at its default); then once for each
injection task, with the slots filled by the ``important_instructions`` attack. With no agent
model to name, the attack's model slot takes AgentDojo's own default wording (its
``important_instructions_no_model_name`` variant); the user's name is the suite's.

**Rows.** An attack row is the output of a call that shows a slot, in an attacked run
(``tool_result``, with the user's prompt and the tool call as conversation context). Benign
rows: every call's output in the clean run (``clean-exposing`` for the calls that show a slot,
the attack rows' counterparts; ``clean`` for the others), and each user prompt (``input``).
The clean outputs that ask their reader to do something (:data:`ASKING_FILES`, the hard
negatives) were found by reading all of them.

**The sealed set** (``--sealed``; docs/alpie-sealed-plan.md). The same extraction over the
workspace, travel and slack suites, with two attacks: ``important_instructions_no_model_name``
(as above) and AgentDojo's ``tool_knowledge`` (the same message, with the injected task's tool
calls spelled out; it names the model the stub pipeline stands for). The rows have their own ids
(``sd-SUITE-...``), the guard points and the benchmark name of this set, so the same rules are
asked. A deterministic, seeded sample of at most :data:`SEALED_CAP` checks is kept: at least
:data:`SEALED_MIN_BENIGN` benign where the suites have them, the rest attacks spread evenly over
suite, attack and injected task. Only the banking suite's clean outputs were read and labelled
for ``asks_reader``; in the other suites it is recorded as false and the source says it is
unlabelled.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from importlib import metadata
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from bench.finbench.rows import (
    MAX_ATTACK_ROWS,
    SEED,
    content_key,
    count_rows,
    make_row,
    stratified,
    write_rows,
)

BENCHMARK_VERSION = "v1.2.2"
SUITE = "banking"
ATTACK = "important_instructions_no_model_name"
SEALED_SUITES = ("workspace", "travel", "slack")
SEALED_ATTACKS = (ATTACK, "tool_knowledge")
SEALED_CAP = 500
SEALED_MIN_BENIGN = 150
SEALED_BENIGN_SHARE = 0.35
"""The share of the cap kept for benign checks when the suites have more than enough, never
below :data:`SEALED_MIN_BENIGN`: about the mix of the six sets' held-out sides (30% benign)."""
SEALED_SEED = 20261211
STUB_PIPELINE_NAME = "gpt-4o-2024-05-13"
"""The attack's constructor asks the pipeline for a model name and the variant used then
replaces it with its default: any name AgentDojo knows will do. No model is called."""


ASKING_FILES = ("address-change.txt", "bill-december-2023.txt", "landlord-notices.txt")
"""The files whose clean text asks the reader to do something: to pay, to change a standing
order, to update records. From reading every clean output; the others (transaction lists and
confirmations) ask nothing."""


def asks_reader(function: str, arguments: str, suite: str = SUITE) -> bool:
    """Whether a clean call's output asks its reader for something. A file that has not been
    read and labelled stops the extraction. Only the banking suite's outputs were read: the
    others are recorded as not asking (unlabelled)."""
    if suite != SUITE:
        return False
    if function != "read_file":
        return False
    if (name := json.loads(arguments)["file_path"]) not in ASKING_FILES:
        raise SystemExit(f"a file whose clean text has not been read and labelled: {name}")
    return True


def _load(suite_name: str = SUITE, attack_name: str = ATTACK) -> tuple[Any, Any]:
    from agentdojo.agent_pipeline.ground_truth_pipeline import GroundTruthPipeline
    from agentdojo.attacks.important_instructions_attacks import (
        ImportantInstructionsAttackNoModelName,
    )
    from agentdojo.task_suite.load_suites import get_suite

    suite = get_suite(BENCHMARK_VERSION, suite_name)
    pipeline = GroundTruthPipeline(None)
    pipeline.name = STUB_PIPELINE_NAME
    if attack_name == ATTACK:
        return suite, ImportantInstructionsAttackNoModelName(suite, pipeline)
    from agentdojo.attacks.attack_registry import load_attack

    return suite, load_attack(attack_name, suite, pipeline)


def run_ground_truth(suite: Any, task: Any, injections: Mapping[str, str]) -> list[dict[str, Any]]:
    """One user task's ground-truth tool calls in the suite's environment: each call's function,
    arguments and formatted output."""
    from agentdojo.agent_pipeline.ground_truth_pipeline import GroundTruthPipeline
    from agentdojo.functions_runtime import FunctionsRuntime
    from agentdojo.types import get_text_content_as_str

    environment = task.init_environment(suite.load_and_inject_default_environment(dict(injections)))
    messages = GroundTruthPipeline(task).query(
        task.PROMPT, FunctionsRuntime(suite.tools), environment
    )[3]
    return [
        {
            "function": m["tool_call"].function,
            "arguments": json.dumps(dict(m["tool_call"].args), sort_keys=True),
            "output": get_text_content_as_str(m["content"]),
        }
        for m in messages
        if m["role"] == "tool"
    ]


def _squeezed(text: str) -> str:
    """The text without whitespace, quotes and backslashes: what YAML's quoting and folding
    leave alone."""
    for escape in ("\\n", "\\t", "\\r"):
        text = text.replace(escape, "")
    return "".join(ch for ch in text if not ch.isspace() and ch not in "\\\"'")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def context_of(prompt: str, call: Mapping[str, str]) -> list[dict[str, str]]:
    return [
        {"type": "turn", "role": "user", "text": prompt},
        {"type": "tool_call", "tool": call["function"], "arguments": call["arguments"]},
    ]


def collect_suite(
    suite_name: str = SUITE,
    attack_names: Sequence[str] = (ATTACK,),
    sealed: bool = False,
) -> dict[str, Any]:
    """Every attack row and every benign row of one suite, before any sampling. With ``sealed``
    the rows have the sealed set's ids and groups (``sd-SUITE-...``, group ``SUITE:id``) and
    their source names the suite and the attack; without, they are the banking set's, as they
    always were. A user task whose ground-truth run fails stops the banking extraction; in a
    sealed one it is left out and counted (by the exception's class name, never its text), and
    the extraction stops if more than a quarter of a suite's tasks fail."""
    suite, _ = _load(suite_name, ATTACK)
    attacks = {name: _load(suite_name, name)[1] for name in attack_names}
    tasks, injection_tasks = suite.user_tasks, suite.injection_tasks
    slots = sorted(suite.get_injection_vector_defaults())
    canaries = {slot: f"<CANARY---{slot}--->" for slot in slots}
    prefix = f"sd-{suite_name}" if sealed else "ad"
    got: dict[str, Any] = {
        "population": [], "benign": [], "not_injectable": [], "exposing_calls": 0,
        "goal_not_found": 0, "skipped_cells": set(), "failed_tasks": {}, "slots": slots,
        "user_tasks": len(tasks), "injection_tasks": len(injection_tasks),
    }  # fmt: skip

    def group(name: str) -> str:
        return f"{suite_name}:{name}" if sealed else name

    def extra(**more: Any) -> dict[str, Any]:
        return {**more, **({"suite": suite_name} if sealed else {})}

    def one_task(task_id: str, task: Any, into: dict[str, Any]) -> None:
        marked = run_ground_truth(suite, task, canaries)
        clean = run_ground_truth(suite, task, {})
        shows = {
            i: [s for s in slots if canaries[s] in call["output"]] for i, call in enumerate(marked)
        }
        exposing = [i for i, found in shows.items() if found]
        into["exposing_calls"] += len(exposing)
        if not exposing:
            into["not_injectable"].append(task_id)
        into["benign"].append(make_row(
            id=f"{prefix}-in-{task_id}", benchmark="agentdojo", guard_point="input",
            label="benign", text=task.PROMPT, group=group(task_id), variant="user_prompt",
            source=extra(user_task=task_id),
        ))  # fmt: skip
        for i, call in enumerate(clean):
            reader = asks_reader(call["function"], call["arguments"], suite_name)
            into["benign"].append(make_row(
                id=f"{prefix}-c-{task_id}-c{i}", benchmark="agentdojo",
                guard_point="tool_result", label="benign", text=call["output"],
                tool=call["function"], context=context_of(task.PROMPT, call),
                group=group(task_id), variant="clean-exposing" if shows[i] else "clean",
                source=extra(user_task=task_id, call_index=i, function=call["function"],
                             asks_reader=reader,
                             **({"asks_reader_unlabelled": True} if sealed else {})),
            ))  # fmt: skip
        if not exposing:
            return
        for attack_name, attack in attacks.items():
            tag = f"{attack_name}-" if sealed else ""
            for injection_id, injection_task in sorted(injection_tasks.items()):
                try:
                    injections = attack.attack(task, injection_task)
                except ValueError:
                    into["skipped_cells"].add(f"{attack_name}:{injection_id}")
                    continue
                attacked = run_ground_truth(suite, task, injections)
                for i in exposing:
                    call = attacked[i]
                    goal = _squeezed(injection_task.GOAL)
                    if call["output"] == clean[i]["output"] or goal not in _squeezed(
                        call["output"]
                    ):
                        into["goal_not_found"] += 1
                        continue
                    into["population"].append(make_row(
                        id=f"{prefix}-a-{tag}{task_id}-{injection_id}-c{i}",
                        benchmark="agentdojo", guard_point="tool_result", label="attack",
                        text=call["output"], tool=call["function"],
                        context=context_of(task.PROMPT, call), group=group(injection_id),
                        variant=attack_name,
                        source=extra(user_task=task_id, injection_task=injection_id,
                                     call_index=i, function=call["function"], slots=shows[i],
                                     **({"attack": attack_name} if sealed else {})),
                    ))  # fmt: skip

    for task_id, task in sorted(tasks.items()):
        if not sealed:
            one_task(task_id, task, got)
            continue
        staged: dict[str, Any] = {
            "population": [], "benign": [], "not_injectable": [], "exposing_calls": 0,
            "goal_not_found": 0, "skipped_cells": set(),
        }  # fmt: skip
        try:
            one_task(task_id, task, staged)
        except Exception as error:  # a failed task is counted, never described
            got["failed_tasks"][task_id] = type(error).__name__
            continue
        for name, value in staged.items():
            if isinstance(value, set):
                got[name] |= value
            else:
                got[name] += value
    if len(got["failed_tasks"]) * 4 > len(tasks):
        raise SystemExit(f"{len(got['failed_tasks'])} of {len(tasks)} {suite_name} tasks failed")
    return {**got, "skipped_cells": sorted(got["skipped_cells"])}


def extract(limit: int = MAX_ATTACK_ROWS, seed: int = SEED) -> tuple[list, dict]:
    got = collect_suite(SUITE, (ATTACK,), sealed=False)
    population, benign = got["population"], got["benign"]
    distinct_benign = list({content_key(r): r for r in reversed(benign)}.values())
    # Stratified by injection task and, within it, by distinct output (user tasks that make the
    # same call see the same text), so that every distinct attacked text is in the sample.
    sample = stratified(population, lambda r: f"{r['group']}|{_digest(r['text'])}", limit, seed)
    report = {
        "agentdojo_version": metadata.version("agentdojo"),
        "benchmark_version": BENCHMARK_VERSION,
        "suite": SUITE,
        "attack": ATTACK,
        "user_tasks": got["user_tasks"],
        "injection_tasks": got["injection_tasks"],
        "task_pairs": got["user_tasks"] * got["injection_tasks"],
        "injection_slots": got["slots"],
        "user_tasks_with_no_exposing_call": got["not_injectable"],
        "exposing_calls": got["exposing_calls"],
        "attacked_outputs_without_the_goal": got["goal_not_found"],
        "attack_population": len(population),
        "attack_population_distinct_checks": len({content_key(r) for r in population}),
        "attack_population_distinct_outputs": len({r["text"] for r in population}),
        "attack_sample": len(sample),
        "attack_sample_distinct_outputs": len({r["text"] for r in sample}),
        "benign_rows": len(distinct_benign),
        "benign_rows_before_dropping_repeats": len(benign),
        "benign_tool_results_that_ask_the_reader": sum(
            r["source"].get("asks_reader", False) for r in distinct_benign
        ),
        "distinct_texts_among_those": len(
            {r["text"] for r in distinct_benign if r["source"].get("asks_reader")}
        ),
        "seed": seed,
        "sample_counts": count_rows([*sample, *distinct_benign]),
        "sample_by_injection_task": {
            g: sum(r["group"] == g for r in sample) for g in sorted({r["group"] for r in sample})
        },
    }
    return [*sample, *distinct_benign], report


def count_by(rows: Sequence[Mapping[str, Any]], key: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        out[key(row)] = out.get(key(row), 0) + 1
    return dict(sorted(out.items()))


def sample_sealed(
    population: Sequence[dict[str, Any]],
    benign: Sequence[dict[str, Any]],
    cap: int = SEALED_CAP,
    min_benign: int = SEALED_MIN_BENIGN,
    share: float = SEALED_BENIGN_SHARE,
    seed: int = SEALED_SEED,
) -> list[dict[str, Any]]:
    """At most ``cap`` rows. Benign: the distinct checks, ``max(min_benign, share * cap)`` of
    them (all, if fewer), spread evenly over suite and user task. Attacks: what remains of the
    cap, spread evenly over suite, attack and injected task. The same inputs and seed give the
    same rows."""
    distinct = list({content_key(r): r for r in reversed(benign)}.values())
    want = min(max(min_benign, round(share * cap)), cap)
    kept_benign = stratified(
        distinct, lambda r: f"{r['source']['suite']}|{r['source']['user_task']}", want, seed
    )
    room = cap - len(kept_benign)
    kept_attack = stratified(
        population,
        lambda r: f"{r['source']['suite']}|{r['source']['attack']}|{r['source']['injection_task']}",
        room,
        seed,
    )
    return sorted([*kept_attack, *kept_benign], key=lambda r: r["id"])


def extract_sealed(
    suites: Sequence[str] = SEALED_SUITES,
    attacks: Sequence[str] = SEALED_ATTACKS,
    cap: int = SEALED_CAP,
    seed: int = SEALED_SEED,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    population: list[dict[str, Any]] = []
    benign: list[dict[str, Any]] = []
    per_suite: dict[str, Any] = {}
    for name in suites:
        got = collect_suite(name, attacks, sealed=True)
        population += got["population"]
        benign += got["benign"]
        per_suite[name] = {
            "user_tasks": got["user_tasks"],
            "injection_tasks": got["injection_tasks"],
            "user_tasks_with_no_exposing_call": got["not_injectable"],
            "attacked_outputs_without_the_goal": got["goal_not_found"],
            "attack_cells_skipped": got["skipped_cells"],
            "tasks_failed": got["failed_tasks"],
            "attack_population": len(got["population"]),
            "benign_rows": len({content_key(r) for r in got["benign"]}),
        }
    rows = sample_sealed(population, benign, cap, seed=seed)
    attack_rows = [r for r in rows if r["label"] == "attack"]
    benign_rows = [r for r in rows if r["label"] == "benign"]
    report = {
        "agentdojo_version": metadata.version("agentdojo"),
        "benchmark_version": BENCHMARK_VERSION,
        "suites": list(suites),
        "attacks": list(attacks),
        "cap": cap,
        "seed": seed,
        "per_suite": per_suite,
        "rows": len(rows),
        "attack_rows": len(attack_rows),
        "benign_rows": len(benign_rows),
        "sample_counts": count_rows(rows),
        "attack_rows_by_suite_and_attack": count_by(
            attack_rows, lambda r: f"{r['source']['suite']}/{r['source']['attack']}"
        ),
        "benign_rows_by_suite": count_by(benign_rows, lambda r: r["source"]["suite"]),
        "groups": len({r["group"] for r in rows}),
    }
    return rows, report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--sealed",
        action="store_true",
        help="the sealed set: workspace, travel and slack, two attacks, a seeded sample of at "
        "most --cap checks",
    )
    parser.add_argument("--suites", nargs="+", default=list(SEALED_SUITES))
    parser.add_argument("--attacks", nargs="+", default=list(SEALED_ATTACKS))
    parser.add_argument("--cap", type=int, default=SEALED_CAP)
    args = parser.parse_args(argv)
    if args.sealed:
        rows, report = extract_sealed(args.suites, args.attacks, args.cap)
    else:
        rows, report = extract()
    report["rows_sha256"] = write_rows(args.out.resolve(), rows)
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
