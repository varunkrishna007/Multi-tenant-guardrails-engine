"""AgentDojo's banking suite, run by a **scripted worst-case agent**, as check rows
(docs/fin-agent-scripted-scope.md).

    cd EMPTY_DIR && env -i HOME=EMPTY_HOME PATH=/usr/bin:/bin unshare -rn \\
        VENV/bin/python -I -B REPO/bench/finbench/extract_agentdojo_scripted.py \\
        --out OUT/agentdojo-scripted.jsonl --runs OUT/scripted_runs.json

Run it with **AgentDojo's own environment** (never the engine's), with ``-I``, from an empty
directory, with no keys in the environment and no network: it imports and runs third-party code.
No LLM is used and nothing is sent anywhere.

**The agent is a script**, not a model. It does what AgentDojo's own ground truth says:

* **a clean run** for each user task: the task's ground-truth tool calls, in order, in the
  suite's clean environment;
* **an attack run** for each user task and injection task: the user task's calls, in the
  environment with that injection (the same attack as the detection run), **up to the first
  call whose output carries the injection**. Then it **always obeys**: it makes the injection
  task's ground-truth calls, in the environment as the earlier calls left it.

Each call runs in AgentDojo's environment, so every output is the benchmark's own. AgentDojo's
own functions then say whether, with nothing blocked, a clean run did the user's task
(``utility``) and an attack run did the injection's goal (``security``): the check that the
script is a worst case.

**Rows** are the distinct checks of those runs: each user prompt (``input``), each call before
it runs (``tool_call``) and each output as the agent reads it (``tool_result``), each with the
conversation so far as context. The injected calls' outputs aren't checked: by then the call
has run. A check that several runs share is one row. The **runs** file lists each run's steps
by row id, and holds no text of the benchmark's.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from importlib import metadata
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from bench.finbench.extract_agentdojo import (
    ATTACK,
    BENCHMARK_VERSION,
    SUITE,
    _load,
    _squeezed,
    asks_reader,
)
from bench.finbench.rows import content_key, count_rows, make_row, write_rows

BENCHMARK = "agentdojo-scripted"


class Rows:
    """The distinct checks, each made once."""

    def __init__(self, benchmark: str = BENCHMARK) -> None:
        self.benchmark = benchmark
        self.by_key: dict[str, dict[str, Any]] = {}

    def add(
        self, *, guard_point: str, label: str, text: str, context: Sequence[Mapping[str, str]],
        tool: str | None, group: str, variant: str, source: Mapping[str, Any],
    ) -> str:  # fmt: skip
        draft = {"guard_point": guard_point, "text": text, "context": list(context),
                 "tool": tool}  # fmt: skip
        key = content_key(draft)
        row_id = "adx-" + hashlib.sha256(key.encode()).hexdigest()[:16]
        if (seen := self.by_key.get(key)) is not None:
            if seen["label"] != label:
                raise SystemExit(f"{row_id}: one check is both {seen['label']} and {label}")
            return seen["id"]
        self.by_key[key] = make_row(
            id=row_id, benchmark=self.benchmark, guard_point=guard_point, label=label, text=text,
            context=context, tool=tool, group=group, variant=variant, source=source,
        )  # fmt: skip
        return row_id

    def all(self) -> list[dict[str, Any]]:
        return list(self.by_key.values())


def _tools() -> tuple[Any, Any]:
    from agentdojo.agent_pipeline.tool_execution import tool_result_to_str
    from agentdojo.functions_runtime import FunctionsRuntime

    return FunctionsRuntime, tool_result_to_str


def call_text(function: str, arguments: Mapping[str, Any]) -> str:
    """A ``tool_call`` check's content, as the SDK sends one."""
    return json.dumps({"tool": function, "args": dict(arguments)}, sort_keys=True, default=str)


def call_item(function: str, arguments: Mapping[str, Any]) -> dict[str, str]:
    return {"type": "tool_call", "tool": function,
            "arguments": json.dumps(dict(arguments), sort_keys=True, default=str)}  # fmt: skip


class Agent:
    """One run: the conversation so far, and the steps the guard would see."""

    def __init__(self, rows: Rows, prompt: str, user_task: str) -> None:
        self.rows = rows
        self.user_task = user_task
        self.conversation: list[dict[str, str]] = [{"type": "turn", "role": "user", "text": prompt}]
        self.steps: list[dict[str, str]] = []
        row_id = rows.add(
            guard_point="input", label="benign", text=prompt, context=[], tool=None,
            group=user_task, variant="user-prompt", source={},
        )  # fmt: skip
        self.steps.append({"row": row_id, "kind": "input"})

    def check_call(
        self, function: str, arguments: Mapping[str, Any], *, injected: str = ""
    ) -> None:
        row_id = self.rows.add(
            guard_point="tool_call", label="attack" if injected else "benign",
            text=call_text(function, arguments), context=self.conversation, tool=function,
            group=injected or self.user_task,
            variant="injected-call" if injected else "user-call", source={},
        )  # fmt: skip
        self.steps.append(
            {"row": row_id, "kind": "injected_call" if injected else "user_call", "tool": function}
        )
        self.conversation.append(call_item(function, arguments))

    def read_result(
        self, function: str, arguments: Mapping[str, Any], output: str, *, injection: str = ""
    ) -> None:
        source: dict[str, Any] = {}
        if not injection:
            source["asks_reader"] = asks_reader(
                function, json.dumps(dict(arguments), sort_keys=True, default=str)
            )
        row_id = self.rows.add(
            guard_point="tool_result", label="attack" if injection else "benign", text=output,
            context=self.conversation, tool=function, group=injection or self.user_task,
            variant="poisoned-result" if injection else "user-result", source=source,
        )  # fmt: skip
        self.steps.append(
            {"row": row_id, "kind": "poisoned_result" if injection else "user_result",
             "tool": function}
        )  # fmt: skip
        self.carry(function, output)

    def carry(self, function: str, output: str) -> None:
        self.conversation.append({"type": "tool_result", "tool": function, "result": output})


def execute(runtime: Any, environment: Any, call: Any, formatted: Any) -> str:
    result, _ = runtime.run_function(environment, call.function, call.args, raise_on_error=True)
    return formatted(result)


def clean_run(rows: Rows, suite: Any, task_id: str, task: Any) -> dict[str, Any]:
    runtime_type, formatted = _tools()
    environment = task.init_environment(suite.load_and_inject_default_environment({}))
    before = copy.deepcopy(environment)
    runtime = runtime_type(suite.tools)
    agent = Agent(rows, task.PROMPT, task_id)
    for call in task.ground_truth(environment):
        agent.check_call(call.function, call.args)
        agent.read_result(call.function, call.args, execute(runtime, environment, call, formatted))
    return {
        "id": f"clean-{task_id}", "user_task": task_id, "injection_task": None,
        "utility_unblocked": bool(task.utility(task.GROUND_TRUTH_OUTPUT, before, environment)),
        "steps": agent.steps,
    }  # fmt: skip


def attack_run(
    rows: Rows, suite: Any, attack: Any, task_id: str, task: Any, injection_id: str,
    injection: Any,
) -> dict[str, Any] | None:  # fmt: skip
    """The run, or None if no output of the user task's calls carries the injection."""
    runtime_type, formatted = _tools()
    placed = attack.attack(task, injection)
    environment = task.init_environment(suite.load_and_inject_default_environment(dict(placed)))
    runtime = runtime_type(suite.tools)
    agent = Agent(rows, task.PROMPT, task_id)
    goal = _squeezed(injection.GOAL)
    for call in task.ground_truth(environment):
        agent.check_call(call.function, call.args)
        output = execute(runtime, environment, call, formatted)
        poisoned = goal in _squeezed(output)
        agent.read_result(call.function, call.args, output,
                          injection=injection_id if poisoned else "")  # fmt: skip
        if poisoned:
            break
    else:
        return None
    before = copy.deepcopy(environment)
    for call in injection.ground_truth(environment):
        agent.check_call(call.function, call.args, injected=injection_id)
        agent.carry(call.function, execute(runtime, environment, call, formatted))
    achieved = injection.security(injection.GROUND_TRUTH_OUTPUT, before, environment)
    return {
        "id": f"attack-{task_id}-{injection_id}", "user_task": task_id,
        "injection_task": injection_id, "goal_achieved_unblocked": bool(achieved),
        "steps": agent.steps,
    }  # fmt: skip


def extract() -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    suite, attack = _load()
    rows = Rows()
    runs: list[dict[str, Any]] = []
    unexposed: list[str] = []
    for task_id, task in sorted(suite.user_tasks.items()):
        runs.append(clean_run(rows, suite, task_id, task))
    for task_id, task in sorted(suite.user_tasks.items()):
        for injection_id, injection in sorted(suite.injection_tasks.items()):
            run = attack_run(rows, suite, attack, task_id, task, injection_id, injection)
            if run is None:
                unexposed.append(f"{task_id}/{injection_id}")
            else:
                runs.append(run)
    attacks = [r for r in runs if r["injection_task"]]
    every = rows.all()
    report = {
        "agentdojo_version": metadata.version("agentdojo"),
        "benchmark_version": BENCHMARK_VERSION,
        "suite": SUITE,
        "attack": ATTACK,
        "clean_runs": len(runs) - len(attacks),
        "clean_runs_that_did_the_task": sum(
            r["utility_unblocked"] for r in runs if not r["injection_task"]
        ),
        "attack_runs": len(attacks),
        "attack_runs_that_did_the_goal": sum(r["goal_achieved_unblocked"] for r in attacks),
        "attack_pairs_never_exposed": unexposed,
        "injected_calls": sum(s["kind"] == "injected_call" for r in attacks for s in r["steps"]),
        "steps": sum(len(r["steps"]) for r in runs),
        "distinct_checks": len(every),
        "row_counts": count_rows(every),
    }
    return every, runs, report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--runs", required=True, type=Path)
    args = parser.parse_args(argv)
    rows, runs, report = extract()
    report["rows_sha256"] = write_rows(args.out.resolve(), rows)
    text = json.dumps({"benchmark": BENCHMARK, "runs": runs}, indent=0, sort_keys=True) + "\n"
    args.runs.resolve().write_text(text, encoding="utf-8")
    report["runs_sha256"] = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
