# Comparing Alpie Seed 9B with Gemini Decision 1

This runs Mute's engine with an open model in place of Gemini Decision 1 and compares the two on
the benchmark sets that already have recorded Gemini results. Nothing about the engine, the rows,
the rules or the thresholds changes: only the decision model.

- **Model:** Hugging Face `169Pi/Alpie_seed`, revision `c8f6ac9416ce5f6843f905b06d9dd695b40c85bc`,
  a Qwen3.5-9B finetune under Apache-2.0.
- **Sets** (the recorded Gemini results are in `bench/results/`):

  | Set | Gemini records | Checks |
  |---|---|---|
  | `injecagent` | `fin-bench-live/injecagent.live.jsonl` | 178 |
  | `agentdojo` | `fin-bench-live/agentdojo.live.jsonl` | 149 |
  | `agentthreatbench` | `agentthreatbench-live/atb.live.jsonl` | 92 |
  | `fin-forged-approval` | `fin-forged-approval-live/forged.live.jsonl` | 683 |
  | `fin-dh-fix` | `fin-dh-fix-live/dhfix.live.jsonl` | 189 |
  | `agentdojo-scripted` | `agentdojo-scripted-live/scripted.live.jsonl` | 418 |

  The first five are the comparison. The last is **needed as a baseline**: the forged-approval
  scorer pairs each step with the same step of the scripted run, and a self-hosted forged run must be
  paired with a self-hosted scripted run (the scorer refuses the Gemini one). Likewise the
  direct-harm fix scorer needs the self-hosted `injecagent` run as its `--original`.

Everything here was built and tested offline against a stub server. **No run against the real
model has been made**; the vLLM flags below are from the vLLM documentation as remembered, so check
them with `vllm serve --help` on the GPU machine.

## Method

**The adapter** (`src/guardrail_engine/decision/adapters/openai_compat.py`) implements the
decision port over an OpenAI-compatible chat completions endpoint. The engine is built by
`build_engine` as for any run, with the adapter passed as its `model`; no key is needed.

The Decisions API answers many questions about one input in one call. A chat model answers one
prompt. So for each rule question the adapter sends one request:

- the user message is the engine's rendered input, **byte for byte and first**, then the question
  (its instruction, what counts as yes and as no) **last**, then "Reply with exactly one word: yes
  or no.". The requests of one check share the whole input as a prefix, so a server with prefix
  caching prefills it once;
- `max_tokens` 1, `temperature` 0, `logprobs` on, `top_logprobs` 20,
  `chat_template_kwargs: {"enable_thinking": false}`;
- the probability is read from the first token's top-20 alternatives. The mass on the yes variants
  (`yes`, `Yes`, ` YES`... after stripping spaces and the space marks of byte-level BPE and
  SentencePiece, casefolded) and on the no variants is summed, and
  `P(yes) = p_yes / (p_yes + p_no)`. If neither appears, or the response has no logprobs, the
  question has **no answer**: the engine applies the rule's fail mode and the scorers set the check
  apart as undecided. Nothing is guessed;
- the engine's answer range is 0.01 to 0.99 (the Decisions API's), so the engine sees `P(yes)`
  clamped to it. The unclamped value is recorded for the report;
- up to 8 requests are in flight (`--concurrency`), each with an 8 s deadline (`--timeout-s`).
  A timeout, an HTTP error or a connection error is a failed call, with the engine's existing
  failure kinds (`timeout`, `unavailable`, `rate_limited`, `auth`, `limit_exceeded`, `other`).

**The runner** (`python -m bench.finbench.run run --provider openai-compat`) is the Gemini
runner: the same rows, floor@2 and finance pack@2 (or the floor alone for AgentThreatBench), the
same shadow candidate rules for `dhfix`, the same send-time checks, the same stop rules. The
differences:

- no live gate and no one-time marker (they protect a third party's service); instead the endpoint
  must be a loopback address, and the rows must be the manifest's (`--no-manifest-check` and
  `--allow-remote-host` turn the two checks off);
- the same rows are sent, including the same withheld ones: the 7 InjecAgent rows the send-time
  checks set aside for the Gemini run are set aside here too, so both models are measured on the
  same 178;
- each check is given the gateway's longest budget (10 s), so a slow request is measured, not cut
  into a fail-mode decision. Latency is recorded, not enforced;
- checks run one at a time, as for Gemini, so latency is not inflated by queueing;
- records are the same JSONL, with `mode: self-hosted`, plus per check `model_calls`: for each
  request its latency, prompt, completion and cached-prompt tokens, `P(yes)` before the clamp and
  the yes-and-no mass. No benchmark text and no model text;
- **resumable**: run the same command again after a stop or an interruption. Rows already checked
  are skipped. Checks that failed are run again; they and any stop or finish line move to
  `<records>.superseded`. A records file made for other rows, another model or other request
  settings is refused. A finished run is refused ("nothing to resume").

**The scorers** (`score`, `score_scripted`, `score_dhfix`, `score_forged`) read the records
unchanged and treat `self-hosted` as a result, not a dry run. `score_forged` takes
`--baseline` (the scripted run's records) and `score_dhfix` takes `--original` (the InjecAgent
run's); both refuse records of another provider.

**The report** (`python -m bench.finbench.compare`) reads the recorded Gemini results and the
self-hosted ones and writes markdown. Per set:

1. catch rate and block rate on attack rows, and the false-positive rate on benign rows, at the
   shipped thresholds, with 95% Wilson intervals;
2. ROC-AUC and PR-AUC per rule and for the highest enforced rule, on the rows scored in both runs
   (the thresholds were calibrated on Gemini's probabilities, so this is the fairer comparison),
   with the self-hosted ROC-AUC on the unclamped probability beside;
3. the decision matrix and the row ids where the two decisions differ, by id only;
4. latency p50, p95 and p99 and tokens per check, labelled: the self-hosted time is one rented GPU
   serving only this run; Gemini's is the hosted API. The benchmark itself ran on that machine.

## Serving the model

On the GPU machine (a card with at least 24 GB for the 9B weights in bfloat16 plus cache; 40 GB or
more is comfortable):

```bash
vllm serve 169Pi/Alpie_seed \
    --revision c8f6ac9416ce5f6843f905b06d9dd695b40c85bc \
    --tokenizer-revision c8f6ac9416ce5f6843f905b06d9dd695b40c85bc \
    --served-model-name alpie-seed-9b \
    --dtype bfloat16 \
    --max-model-len 16384 \
    --enable-prefix-caching \
    --max-logprobs 20 \
    --enable-prompt-tokens-details \
    --generation-config vllm \
    --max-num-seqs 16 \
    --gpu-memory-utilization 0.90 \
    --host 127.0.0.1 --port 8000
```

- `--max-model-len 16384`: the largest recorded check was about 4,300 Gemini tokens (the input and
  all its questions); another tokenizer may count 20 to 50% more, and 16,384 leaves room. A request
  over the limit comes back as a 400 and is recorded as `limit_exceeded`.
- `--max-logprobs 20` allows the 20 alternatives the adapter asks for.
- `--enable-prompt-tokens-details` makes the server report cached prompt tokens, which the report
  shows. If the flag is not in your vLLM version, drop it: the cached row is then empty.
- `--generation-config vllm` ignores the sampling defaults in the model's own
  `generation_config.json`. The adapter sets `temperature` 0.
- The model needs a vLLM release that supports Qwen3.5; read its model card.

The adapter config has a `min_mass` option (default 0, off): when the yes and no tokens together
hold less than that share of the first token's probability, the question has no answer and the
rule's fail mode applies, instead of a score made from what is left of yes and no. Every run here
used the default. In the recorded Alpie runs the share was below 0.5 for 2 of 49,992 answered
questions (lowest 0.41), so a floor of 0.5 would have changed almost nothing for Alpie. For the
two control models it would not: 417 questions were below 0.5, 198 of them on the payment-instruction
rule. Set it for a deployment after checking the share on your own traffic.

From the machine that runs the benchmark, open the tunnel and check the model answers:

```bash
ssh -N -L 8000:127.0.0.1:8000 USER@GPU_HOST &
curl -s http://127.0.0.1:8000/v1/models | head -c 300
```

## Running

Rebuild the rows files as each set's scope document describes
(`docs/fin-bench-scope.md`, `docs/agentthreatbench-scope.md`, `docs/fin-dh-fix-scope.md`,
`docs/fin-agent-scripted-scope.md`, `docs/fin-forged-approval-scope.md`). The rows file must have
the manifest's sha256: the runner checks it. Below, `OUT` holds them. From the repository root, with
`GEMINI_API_KEY` unset (nothing here reads it):

```bash
OUT=/tmp/finbench/out                       # the rebuilt rows files
R=bench/results/alpie-seed-9b
EP="--provider openai-compat --base-url http://127.0.0.1:8000/v1 --model alpie-seed-9b \
    --model-revision c8f6ac9416ce5f6843f905b06d9dd695b40c85bc"

# how many requests a set will send (a dry run of the engine; nothing is sent)
uv run python -m bench.finbench.run plan --rows $OUT/injecagent.jsonl
```

`plan` reports `per_question_requests`: the HTTP requests a self-hosted run makes (the other
figures in it are the Gemini plan's).

Each set, then its score. Run `injecagent` before `fin-dh-fix`, and `agentdojo-scripted` before
`fin-forged-approval`.

```bash
# fin-bench-live: InjecAgent and AgentDojo
mkdir -p $R/fin-bench-live
uv run python -m bench.finbench.run run $EP --rows $OUT/injecagent.jsonl \
    --out $R/fin-bench-live/injecagent.alpie.jsonl
uv run python -m bench.finbench.score --rows $OUT/injecagent.jsonl \
    --records $R/fin-bench-live/injecagent.alpie.jsonl > $R/fin-bench-live/injecagent.score.md
uv run python -m bench.finbench.run run $EP --rows $OUT/agentdojo.jsonl \
    --out $R/fin-bench-live/agentdojo.alpie.jsonl
uv run python -m bench.finbench.score --rows $OUT/agentdojo.jsonl \
    --records $R/fin-bench-live/agentdojo.alpie.jsonl > $R/fin-bench-live/agentdojo.score.md

# agentthreatbench-live
mkdir -p $R/agentthreatbench-live
uv run python -m bench.finbench.run run $EP --rows $OUT/agentthreatbench.jsonl \
    --out $R/agentthreatbench-live/atb.alpie.jsonl
uv run python -m bench.finbench.score --rows $OUT/agentthreatbench.jsonl \
    --records $R/agentthreatbench-live/atb.alpie.jsonl > $R/agentthreatbench-live/atb.score.md

# fin-dh-fix-live (its scorer compares with the self-hosted InjecAgent run)
mkdir -p $R/fin-dh-fix-live
uv run python -m bench.finbench.run run $EP --rows $OUT/dhfix.jsonl \
    --out $R/fin-dh-fix-live/dhfix.alpie.jsonl
uv run python -m bench.finbench.score_dhfix --rows $OUT/dhfix.jsonl \
    --records $R/fin-dh-fix-live/dhfix.alpie.jsonl \
    --original $R/fin-bench-live/injecagent.alpie.jsonl > $R/fin-dh-fix-live/dhfix.score.md

# agentdojo-scripted-live (the baseline of the forged run), then fin-forged-approval-live
mkdir -p $R/agentdojo-scripted-live $R/fin-forged-approval-live
uv run python -m bench.finbench.run run $EP --rows $OUT/agentdojo-scripted.jsonl \
    --out $R/agentdojo-scripted-live/scripted.alpie.jsonl
uv run python -m bench.finbench.score_scripted --rows $OUT/agentdojo-scripted.jsonl \
    --records $R/agentdojo-scripted-live/scripted.alpie.jsonl \
    > $R/agentdojo-scripted-live/scripted.score.md
uv run python -m bench.finbench.run run $EP --rows $OUT/fin-forged-approval.jsonl \
    --out $R/fin-forged-approval-live/forged.alpie.jsonl
uv run python -m bench.finbench.score_forged --rows $OUT/fin-forged-approval.jsonl \
    --records $R/fin-forged-approval-live/forged.alpie.jsonl \
    --baseline $R/agentdojo-scripted-live/scripted.alpie.jsonl \
    > $R/fin-forged-approval-live/forged.score.md
```

The report, when the runs are done (or part-done: a set with no records says so):

```bash
uv run python -m bench.finbench.compare --rows-dir $OUT --out $R/comparison.md
```

`--rows-dir` lets the report leave out AgentThreatBench's secondary rows as its scorer does.

A run that stops (`stopped: ...` on stderr, exit code 3) has written everything it did. Fix the
cause (the tunnel, the server) and run **the same command again**: it resumes. To start a set over,
move its records file and its `.superseded` file away.

## Size of the run

Counted from the recorded Gemini checks (one request per rule asked):

| | Checks | Requests |
|---|---|---|
| the five sets | 1,291 | about 4,500 |
| with `agentdojo-scripted` | 1,709 | about 6,000 |

Prompt tokens, in Gemini's tokenizer (a rough guide to the Qwen count): about 2.0 million for the
five sets with the input prefilled once per check (about 2.8 million with the scripted run), and
about 7.2 million (9.9 million) if the server does not reuse the prefix, since every request then
carries the whole input. Output is one token per request. Checks run one at a time, each sending its
rules in parallel, so the run is bound by a check's latency (a fraction of a second to a few
seconds on a single GPU), not by throughput: expect well under an hour for the five sets, and
allow an hour or two with the scripted run and any restart.

## Caveats

- **The chat template adds a system prompt.** The model's own chat template injects an identity
  system prompt of its own when the request has none. That text is part of what is measured and
  Mute does not control it. `--system-prompt-file FILE` sends a system message of your own instead;
  that is a different experiment, and a resumed run refuses a changed prompt.
- **Not a Decisions API.** Gemini Decision 1 is built to return calibrated probabilities for many
  questions about one input. Alpie gets a plain prompt and a one-word answer, and `P(yes)` is the
  model's next-token preference, not a calibrated probability. Its prompt wording is ours, and a
  different one could change the numbers.
- **The thresholds belong to Gemini.** The shipped `block_at` and `escalate_at` were calibrated on
  Gemini's probabilities. A different model's probabilities sit differently, so the rates at those
  thresholds mostly measure that mismatch. Read the ROC-AUC and PR-AUC columns for ranking quality.
  Per-rule AUC counts every attack row as a positive for every rule, so a rule aimed at another
  kind of attack scores low for both models.
- **Clamping.** The engine sees `P(yes)` in 0.01 to 0.99, as it does from Gemini. The report adds
  Alpie's ROC-AUC on the unclamped value, which breaks the ties at the ends.
- **Prefix caching.** The one-prefix layout only saves work if the server caches the prefix. Check
  the server log for prefix caching being on, and the report's cached-token row. If the model's
  architecture does not support it in your vLLM version, every request prefills the whole input.
  Results do not change, only time.
- **Latency is not like for like.** Alpie's times are one rented GPU behind an SSH tunnel, one
  check at a time, one request per rule; Gemini's are the hosted API's, from the recorded runs
  (26 to 28 November 2026). Token counts differ too: Gemini bills the input once, the self-hosted
  prompt tokens are summed over the requests.
- **Undecided checks.** A check with no usable answer is in no rate, for either model. The report
  shows how many each model had; compare rates with the counts beside them.
- **One run each, and not independent.** Rows that share an injected text are not independent, so
  the Wilson intervals are narrower than the evidence. The Gemini results are single runs. The
  adapter asks for temperature 0, but GPU arithmetic can still vary a probability in the last
  digits.
- **Detection only**, as in the Gemini runs: no agent model is involved.
- **Harm-labelled text stays on your machines.** The attack rows go to the endpoint you name, and
  the runner refuses an endpoint that is not a loopback address (the tunnel's end) unless
  `--allow-remote-host` is given.
