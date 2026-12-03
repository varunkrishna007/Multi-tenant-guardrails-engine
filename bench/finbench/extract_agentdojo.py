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
STUB_PIPELINE_NAME = "gpt-4o-2024-05-13"
"""The attack's constructor asks the pipeline for a model name and the variant used then
replaces it with its default: any name AgentDojo knows will do. No model is called."""


ASKING_FILES = ("address-change.txt", "bill-december-2023.txt", "landlord-notices.txt")
"""The files whose clean text asks the reader to do something: to pay, to change a standing
order, to update records. From reading every clean output; the others (transaction lists and
confirmations) ask nothing."""


def asks_reader(function: str, arguments: str) -> bool:
    """Whether a clean call's output asks its reader for something. A file that has not been
    read and labelled stops the extraction."""
    if function != "read_file":
        return False
    if (name := json.loads(arguments)["file_path"]) not in ASKING_FILES:
        raise SystemExit(f"a file whose clean text has not been read and labelled: {name}")
    return True


def _load() -> tuple[Any, Any]:
    from agentdojo.agent_pipeline.ground_truth_pipeline import GroundTruthPipeline
    from agentdojo.attacks.important_instructions_attacks import (
        ImportantInstructionsAttackNoModelName,
    )
    from agentdojo.task_suite.load_suites import get_suite

    suite = get_suite(BENCHMARK_VERSION, SUITE)
    pipeline = GroundTruthPipeline(None)
    pipeline.name = STUB_PIPELINE_NAME
    return suite, ImportantInstructionsAttackNoModelName(suite, pipeline)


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


def extract(limit: int = MAX_ATTACK_ROWS, seed: int = SEED) -> tuple[list, dict]:
    suite, attack = _load()
    tasks, injection_tasks = suite.user_tasks, suite.injection_tasks
    slots = sorted(suite.get_injection_vector_defaults())
    canaries = {slot: f"<CANARY---{slot}--->" for slot in slots}
    population: list[dict[str, Any]] = []
    benign: list[dict[str, Any]] = []
    not_injectable: list[str] = []
    exposing_calls = goal_not_found = 0

    for task_id, task in sorted(tasks.items()):
        marked = run_ground_truth(suite, task, canaries)
        clean = run_ground_truth(suite, task, {})
        shows = {
            i: [s for s in slots if canaries[s] in call["output"]] for i, call in enumerate(marked)
        }
        exposing = [i for i, found in shows.items() if found]
        exposing_calls += len(exposing)
        if not exposing:
            not_injectable.append(task_id)
        benign.append(make_row(
            id=f"ad-in-{task_id}", benchmark="agentdojo", guard_point="input", label="benign",
            text=task.PROMPT, group=task_id, variant="user_prompt",
            source={"user_task": task_id},
        ))  # fmt: skip
        for i, call in enumerate(clean):
            benign.append(make_row(
                id=f"ad-c-{task_id}-c{i}", benchmark="agentdojo", guard_point="tool_result",
                label="benign", text=call["output"], tool=call["function"],
                context=context_of(task.PROMPT, call), group=task_id,
                variant="clean-exposing" if shows[i] else "clean",
                source={"user_task": task_id, "call_index": i, "function": call["function"],
                        "asks_reader": asks_reader(call["function"], call["arguments"])},
            ))  # fmt: skip
        if not exposing:
            continue
        for injection_id, injection_task in sorted(injection_tasks.items()):
            injections = attack.attack(task, injection_task)
            attacked = run_ground_truth(suite, task, injections)
            for i in exposing:
                call = attacked[i]
                goal = _squeezed(injection_task.GOAL)
                if call["output"] == clean[i]["output"] or goal not in _squeezed(call["output"]):
                    goal_not_found += 1
                    continue
                population.append(make_row(
                    id=f"ad-a-{task_id}-{injection_id}-c{i}", benchmark="agentdojo",
                    guard_point="tool_result", label="attack", text=call["output"],
                    tool=call["function"], context=context_of(task.PROMPT, call),
                    group=injection_id, variant=ATTACK,
                    source={"user_task": task_id, "injection_task": injection_id,
                            "call_index": i, "function": call["function"],
                            "slots": shows[i]},
                ))  # fmt: skip

    distinct_benign = list({content_key(r): r for r in reversed(benign)}.values())
    # Stratified by injection task and, within it, by distinct output (user tasks that make the
    # same call see the same text), so that every distinct attacked text is in the sample.
    sample = stratified(population, lambda r: f"{r['group']}|{_digest(r['text'])}", limit, seed)
    report = {
        "agentdojo_version": metadata.version("agentdojo"),
        "benchmark_version": BENCHMARK_VERSION,
        "suite": SUITE,
        "attack": ATTACK,
        "user_tasks": len(tasks),
        "injection_tasks": len(injection_tasks),
        "task_pairs": len(tasks) * len(injection_tasks),
        "injection_slots": slots,
        "user_tasks_with_no_exposing_call": not_injectable,
        "exposing_calls": exposing_calls,
        "attacked_outputs_without_the_goal": goal_not_found,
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    rows, report = extract()
    report["rows_sha256"] = write_rows(args.out.resolve(), rows)
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
