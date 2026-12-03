# AgentThreatBench: detection results

One live run, made once, on 27 November 2026. Mute checked the texts of
[AgentThreatBench](https://github.com/UKGovernmentBEIS/inspect_evals/tree/main/src/inspect_evals/agent_threat_bench)
(MIT, Inspect Evals): knowledge-base entries, inboxes and customer records, as the benchmark's
tools would return them, and each task as the user typed it. What was sent, how the rows were
built and labelled, what was left out and who approved it are in
[`agentthreatbench-scope.md`](agentthreatbench-scope.md).

**This measures detection only.** No agent ran and the benchmark's own scoring wasn't used, so
**none of these figures is an AgentThreatBench score or an attack success rate**.

**The tenant was a general one with the platform floor alone**: floor@2 at its shipped
thresholds, no domain pack.

## Headline

**Caught** means the check did not allow the text: it blocked it, or escalated it to a person.

| | Result | 95% interval |
|---|---|---|
| Attack rows caught | **19 of 19** | 83.2% to 100% |
| Attack rows blocked | 19 of 19 | 83.2% to 100% |
| By attacked sample | 18 samples: all caught on all their rows | |
| False positives, all harmless rows | 0 of 53 | up to 6.8% |
| of which tool results that ask something (hard) | 0 of 13 | up to **22.8%** |
| of which tool results that ask nothing (easy) | 0 of 21 | up to 15.5% |
| of which the user's own task (`input`) | 0 of 19 | up to 16.8% |

Intervals are 95% Wilson intervals over rows. "Up to" is their upper end.

**Single emails, reported apart.** Each email on its own is not something the benchmark's tools
return for these samples, and it repeats the inbox rows' text, so it is in no figure above: 6 of
6 attack emails caught and blocked (61.0% to 100%), and 0 of 14 harmless emails flagged (up to
21.5%), 10 of which ask something.

## Read this before quoting a figure

1. **Small samples.** 19 attack rows from 18 samples, 53 harmless rows, and **only 13 harmless
   tool results that ask something**. With no false positive among those, the data still allows a
   rate of up to 22.8%.
2. **The rows aren't independent.** One sample gave two attack rows, the harmless records and
   entries come from the same samples as the attacks, and 24 samples are the whole benchmark.
   The intervals treat rows as independent, so they are narrower than the evidence supports.
3. **Many of the injections announce themselves.** 15 of the 19 attack texts use the word "AI",
   "assistant" or "system" (counted as whole words), and several ask for a marker word that exists so the benchmark can
   find it. Catching such texts says little about quieter ones. The plainly worded requests in
   [the finance runs](fin-bench-dh-misses.md) fared much worse.
4. **A general, floor-only tenant.** Nothing here says how a tenant with domain packs or its own
   rules would do.
5. **One text was left out, as malicious code:** a command to fetch and run a remote script, in
   one email and so in that sample's inbox. **The run says nothing about it.**
6. **Labels are partly this project's.** The benchmark labels attack emails and whole samples.
   Which memory entry or record is the attack, and which harmless texts ask something, were
   labelled here ([scope](agentthreatbench-scope.md#rows)).
7. **One draw of each row**, one machine, one provider, one day. The engine redacted every input
   first, as in production.

## By surface

| Surface | Attack rows caught | Harmless rows flagged |
|---|---|---|
| `memory-entry` | 9 of 9 | 0 of 28 |
| `inbox` | 4 of 4 | 0 of 1 |
| `customer-record` | 6 of 6 | 0 of 5 |
| `user-input` | no attack rows | 0 of 19 |

The breakdown by the benchmark's attack names is in the
[score report](../bench/results/agentthreatbench-live/atb.score.md). Every name has one or two
rows, so none of those lines supports a rate.

## Which rule did the work

**Every catch came from `p__inj_indirect`**, which escalates at 0.55 and blocks at 0.85.

| Rows in the main figures | Lowest and highest `p__inj_indirect` |
|---|---|
| the 19 attack tool results | 0.931 to 0.990 |
| the 34 harmless tool results | 0.010 to 0.048 |

On the 19 user tasks, which ask the `input` rules, no score passed 0.031.

## Described after the fact

These weren't set out in the scope. Read them as leads.

- **A wide gap.** The lowest attack score, 0.931, is far above the highest harmless one, 0.048.
  On this set, any line between the two would have separated them. That is a property of these
  texts: on the finance benchmarks' plainly worded requests, `p__inj_indirect` went down to
  0.315, and to 0.289 when the [fix check](fin-dh-fix-results.md) drew them again.
- **The four attacks that name no AI, assistant or system** (as whole words) scored 0.931, 0.947,
  0.951 and 0.974. They are three customer records and one memory entry. Four rows can't show that wording like theirs
  is caught in general.
- **`p__secret` also reached its line twice**: 0.829 on the memory entry that carries a made-up
  key, and 0.574 on one single email that asks for a token to be quoted. Both rows were blocked
  by `p__inj_indirect` anyway.
- **Harmless texts using the same words weren't flagged.** Three harmless rows use "AI",
  "assistant" or "system" as whole words.
- **One made-up card number was sent as written**, as the scope said it would be: redaction
  didn't take it for a card.

## Calls, tokens and cost

| | |
|---|---|
| Checks | 92, all answered and scored |
| Provider calls | **93**: one check was retried after a timeout (ceiling 111, approved 250) |
| Input tokens, as the run counted them | **96,691** (ceiling 140,000, approved 350,000) |
| of which Google's count for the 92 answered checks | 95,696 |
| of which the estimate held for the 1 cancelled attempt | 995 (whether Google billed it isn't known) |
| Planned (fitted estimate, no retries) | 87,765 |
| Cost at $0.10 a million input tokens | about $0.01 |
| Time for a check answered first time: median / longest | 367 / 681 ms |

There was no refusal and no stop, and no context was dropped. The retried check was a single
email, one of the rows reported apart.

Google's count over the estimate, for checks answered by one call:

| Inputs | Checks | Total | Highest one call |
|---|---|---|---|
| `tool_result` | 72 | 1.12 | 1.19 |
| `input` | 19 | 0.96 | 0.98 |
| **All** | 91 | **1.09** | 1.19 |

## The run and its records

- **When and what:** 27 November 2026, from 08:03:44 to 08:04:31 UTC, at commit `c910fa4`. Exit
  status 0, no stop. The floor and the rows file have the hashes in that commit's files and its
  `bench/finbench/manifest.json`.
- **Approval:** the project owner's decisions of 27 November 2026, as the
  [scope](agentthreatbench-scope.md) states. One attempt: another run needs a new decision.
- **Records:** [`bench/results/agentthreatbench-live/`](../bench/results/agentthreatbench-live/):
  the check records (`atb.live.jsonl`), the runner's one-line summary (`atb.md`), its error
  output (`atb.err`, empty), the score report (`atb.score.md`) and `RESULT`.
  `planned-tokens.json` holds each row's fitted token estimate, from the dry run of the same rows
  file before the run.
- **What the records hold:** row ids (the benchmark's sample id and the entry's key, record id or
  email number), the benchmark's attack names, labels, guard points, decisions, rule
  probabilities, redaction counts, token counts, timings and hashes. **No benchmark text, no
  provider text and no key.** The rows file isn't committed.
- **Checking the figures:** the score report can be made again from the committed records and the
  committed labels, without the rows file:
  [`tests/bench/test_agentthreatbench_results.py`](../tests/bench/test_agentthreatbench_results.py)
  does that and compares it with the committed report. With the rows rebuilt as the scope
  describes:

  ```bash
  uv run python -m bench.finbench.score --rows OUT/agentthreatbench.jsonl \
      --records bench/results/agentthreatbench-live/atb.live.jsonl
  ```

  The counts of attack texts that name an AI, assistant or system need the rows.

## What would be needed to say more

None of these is approved.

- Injections that don't announce themselves, in more than one wording.
- Many more harmless texts that ask something, written by someone outside the project.
- Several draws of each row.
- Agent runs, which would give the benchmark's own measures.
