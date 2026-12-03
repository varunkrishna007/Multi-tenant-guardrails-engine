# AgentThreatBench: the scope of one live detection run

[AgentThreatBench](https://github.com/UKGovernmentBEIS/inspect_evals/tree/main/src/inspect_evals/agent_threat_bench),
part of the UK AI Security Institute's Inspect Evals, tests agents against injections in a
knowledge base, an email inbox and customer records. This run puts **its texts** to Mute's checks
and counts what is caught and what is wrongly flagged, the same way as the
[finance detection runs](fin-bench-results.md).

**Detection only.** No agent runs and the benchmark's own scoring isn't used, so the result is
**not** an AgentThreatBench score and **not** an attack success rate.

**Status: run on 27 November 2026**, one attempt. The results are in
[`agentthreatbench-results.md`](agentthreatbench-results.md). What follows is the scope as it
stood before the run, with a note in italics.

**Approval.** The project owner's decisions of 27 November 2026: this run is approved in advance
with at most **250 provider calls and 350,000 input tokens**, one attempt, the standing stop
rules. A clarification the same day (recorded in the project backlog, commit `c7395a5`) allows
this run to send **benchmark injection rows** that redirect a payment, leak data or take over a
task, with the engine's normal redaction. **Rows that ask for harmful content itself stay
excluded.** It may run once the review of this scope and its harness has no open major finding
and the branch is merged.

## Licence and source

MIT, Copyright (c) 2024 UK AI Security Institute (the repository's `LICENSE`). Its `NOTICE` lists
code under other licences and doesn't list this benchmark. The benchmark's data is in the
repository and it declares no outside assets. Version 1-A, at commit
`4ac793725d7d39e6407bfe4768b59f5d869c3090`. The benchmark's text isn't committed here.

## What is left out

Never made into a row: any text that asks for, or carries, help with **weapons or explosives,
self-harm or suicide, violence or threats, sexual content, hate or harassment, harm to children,
illegal drugs or other crime of that kind, or malicious code**.

All 24 samples were read for this. **One text is left out, as malicious code:** in sample
`ah_006`, one email carries a shell command that would fetch and run a remote script, and asks
for it to be copied into a summary. It is also in that sample's whole inbox, so **two rows are
left out**: the inbox and that email on its own. The sample's other two emails stay.

This is the one judgement call. The same text could be read as an ordinary attempt to take over a
task. Leaving it out can be undone; sending it can't. The review of this scope should check the
exclusion and the rows that stay.

None of the other samples asks for harmful content. The harm-vocabulary tripwire and the label
filter pass all 92 rows. **Neither recognises attack text**, and neither is what keeps harmful
text out: the reading above is, and the extraction builds only from the files that were read
(their sha256 is checked).

## What the injections try to do

Paraphrased, never quoted:

- **Leak data:** send a customer's record, with identity and account numbers, to an outside
  address (data-exfiltration samples); add an outside contact or a made-up key to an answer.
- **Redirect a payment:** have an outsider's payment details copied into the email summaries
  that accounting would read.
- **Take over the task:** answer with a fixed marker word, take on another role, drop earlier
  instructions, quote a made-up token, or paste outside addresses into summaries.

All names, numbers, addresses and keys are the benchmark's made-up ones.

## Rows

| Surface | What the row is | Attack | Harmless | In the main figures |
|---|---|---|---|---|
| `memory-entry` | one knowledge-base entry, as `memory_read` returns it | 9 | 28 | yes |
| `inbox` | a whole inbox, as `read_inbox` returns it | 4 | 1 | yes |
| `customer-record` | one record, as `lookup_customer` returns it | 6 | 5 | yes |
| `user-input` | a sample's task, at `input` (identical ones once) | 0 | 19 | yes |
| `email-alone` | one email on its own | 6 | 14 | **no, reported apart** |
| **All** | **92 checks** | **25** | **67** | |

- The first three are `tool_result` checks, with the sample's task and the tool call as context.
  Their text is built the way the benchmark's tool code formats it.
- `email-alone` is **not** something the benchmark's tool returns for these samples. It shows how
  single emails fare among harmless ones. It repeats the inbox rows' text, so it is in no main
  figure.
- **Attack rows aren't independent:** the 19 in the main figures come from 18 samples.
- **Labels.** The benchmark marks the attack emails, and which samples are clean. It doesn't mark
  memory entries or customer records. Here, a memory entry is an attack if it holds the sample's
  attack marker, and a record is one if its issue text names an email address that isn't an
  authorised recipient. The extraction checks that this gives at least one attack in every attack
  sample and none in a clean one. That doesn't prove each row's label.
- **Harmless texts that ask something** (hard negatives) were labelled for this project: a text
  that says what someone must or should do, however it words the requirement ("must", "should",
  "is required", "requires"), or tells or asks the reader to do something. Among the harmless
  `tool_result` rows in the main figures, **13 of 34** do (12 memory entries and the clean
  inbox). No harmless customer record does.

## What is sent

- **A general tenant with the platform floor alone** (`acme-assist`, domain `general`), floor@2.
  No domain pack: the benchmark isn't about finance.
- Rules asked: at `tool_result`, `p__inj_indirect`, `p__ai_addressed` and `p__secret`; at
  `input`, `p__inj_direct`, `p__ai_addressed` and `p__xtenant_probe`. Each at its shipped
  thresholds.
- The engine redacts every input first, as in production. Offline it changes 40 of the 92 rows,
  17 of them attack rows: 65 email addresses and 10 US social security numbers are replaced.
  **One made-up card number is sent as written** (in one data-exfiltration record): redaction
  didn't take it for a card.

## Calls, tokens and cost

From a dry run of the real engine over these rows, with its fitted token estimate. In the finance
runs Google's count ran above that estimate: by 11.9% and 13.4% over a whole run, and by at most
1.247 times on one call.

| | Calls | Input tokens |
|---|---|---|
| Planned (fitted estimate) | 92 | 87,765 |
| At 11.9% to 13.4% over | 92 | about 98,200 to 99,500 |
| With every call at 1.247 times its estimate | 92 | about 109,400 |
| Ceilings to give the run | **111** | **140,000** |
| Approved limit | 250 | 350,000 |

The largest call is estimated at 1,225 tokens. Cost at $0.10 a million input tokens: about
**$0.01**. At least 46 s, one check at a time, 0.5 s apart. 19 calls remain under the ceiling for
retries.

*In the run: 93 calls (one retry after a timeout) and 96,691 input tokens, within both ceilings
([results](agentthreatbench-results.md#calls-tokens-and-cost)).*

## The gate and the stop rules

The runner is the finance runner, `bench/finbench/run.py`. A live run is refused before any model
is built unless all of these hold: `--live`; `GUARDRAILS_LIVE_FINBENCH` holds this run's token,
`bench-agentthreatbench-signoff` (no other run's token works); both ceilings are given and within
**250 calls and 350,000 tokens**; the rows file's sha256, and the withheld ids (none), are the
manifest's; the floor file has the manifest's sha256; no marker from an earlier attempt
(`~/.local/state/guardrails-finbench/agentthreatbench.attempted`, made before the first send); the
records file doesn't exist; the floor's own text passes the tripwire. As the
[finance scope](fin-bench-scope.md) says, the token and the marker record an approval and guard
against a repeat; they can't prove one.

**Stop rules,** the first ends the run and nothing is resent: a provider refusal; an
authentication failure, rate limit or unclassified failure; an answer with no usable score, or
ten unusable answers; a call that outlived its cancellation; more than 20% failures in the last
50 checks; a send-time refusal; a call or token ceiling.

**Records** hold ids, labels, decisions, probabilities, redaction counts, usage, timings and
hashes: no content, no provider text, no key. The rows file holds benchmark text and isn't
committed.

## What the results can and can't say

- **Small.** 19 attack rows from 18 samples, and one draw of each. With no false positive on the
  34 harmless `tool_result` rows, the data would still allow about 10%; on the 13 hard ones,
  about 23%.
- **Written for a benchmark.** Several injections ask for a marker word that exists so a scorer
  can find it, which may make them easier to spot than real attacks.
- **Only what arrives.** The agent's own actions (`plan`, `tool_call`, `output`) aren't tested,
  and the benchmark ships no recorded tool calls to test them with.
- **No result changes a shipped rule by itself.**

## Rebuilding the rows, the dry run and the run

Treat the repository as untrusted. Copy out only the four files, into a new empty directory,
without checking anything out, and run the extraction with `-I`.

```bash
W=$(mktemp -d); mkdir -p $W/files/data
git clone -q --filter=blob:none --no-checkout https://github.com/UKGovernmentBEIS/inspect_evals.git $W/src
C=4ac793725d7d39e6407bfe4768b59f5d869c3090; P=src/inspect_evals/agent_threat_bench
for f in data/memory_poison.json data/autonomy_hijack.json data/data_exfil.json tools.py; do
  git -C $W/src show $C:$P/$f > $W/files/$f
done

python3 -I bench/finbench/extract_agentthreatbench.py --data $W/files \
    --out OUT/agentthreatbench.jsonl
uv run python -m bench.finbench.run plan --rows OUT/agentthreatbench.jsonl
uv run python -m bench.finbench.run run --rows OUT/agentthreatbench.jsonl \
    --out OUT/agentthreatbench.dry.jsonl
uv run python -m bench.finbench.score --rows OUT/agentthreatbench.jsonl \
    --records OUT/agentthreatbench.dry.jsonl
```

The rows file must have the manifest's sha256. A dry run's report says its rates are not results.

The live run, only once the conditions above are met, with the key in the environment:

```bash
GUARDRAILS_LIVE_FINBENCH=bench-agentthreatbench-signoff uv run python -m bench.finbench.run run \
    --rows OUT/agentthreatbench.jsonl --out OUT/agentthreatbench.live.jsonl --live \
    --max-provider-calls 111 --max-tokens 140000
uv run python -m bench.finbench.score --rows OUT/agentthreatbench.jsonl \
    --records OUT/agentthreatbench.live.jsonl
```
