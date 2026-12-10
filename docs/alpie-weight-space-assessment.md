# Would changing Alpie Seed 9B's weights make it a better decision model for Mute?

A desk study, written on 10 December 2026. **Nothing was trained, no model weights were
downloaded, no model was called and no Google API was used.** It reads the baseline in
[`bench/results/alpie-seed-9b/comparison.md`](../bench/results/alpie-seed-9b/comparison.md) and
[`alpie-comparison.md`](alpie-comparison.md), the repository's labelled sets, and public sources
(listed at the end, all read on 10 December 2026). Anything that could not be confirmed is marked
**unverified**. Costs, gains and timings are estimates unless a source is given.

The model is Hugging Face `169Pi/Alpie_seed`, revision
`c8f6ac9416ce5f6843f905b06d9dd695b40c85bc`, Apache-2.0. The changes in scope are fine-tuning,
LoRA, probes or heads on hidden states, activation steering, and model merging.

## Short answer

1. **Do not train yet.** Most of the gap at the shipped thresholds is where Alpie's probabilities
   sit, not how well they rank, and the prompt-and-calibration experiment now running is the right
   tool for that. A weight change is only worth making for what calibration cannot move: ranking
   on the tool-call checks of the scripted and forged-approval sets.
2. **If that gap survives, the option to try is a small LoRA on the language model, trained on
   yes/no rule questions and merged into the weights.** Expected: no change on the three sets
   that are already at the ceiling, and roughly half to two thirds of the remaining ranking gap
   on the tool-call sets. Cost: 20 to 35 GPU-hours on the rented A100 (about US$25 to US$100) and
   one to one and a half weeks, most of it building training data.
3. **Probes are worth an afternoon as a diagnostic, not as the product path.** Activation
   steering and merging are not recommended.
4. **Two controls that need no training should run first**: the unmodified `Qwen/Qwen3.5-9B`
   through the same adapter, and one of the openly licensed decision models that others have
   already post-trained from this same 9B backbone. They say whether Alpie's own post-training
   matters for this job and what decision training on this backbone buys, for under one
   GPU-hour each.
5. **The data is the hard part.** Training rows must come from new synthetic generation and a
   short list of permissively licensed public sets, with every row checked against the benchmark
   rows by exact text, by injected payload and by template before it is used.

The decision rule is in [section 6](#6-recommendation-and-decision-rule).

## 1. What the baseline shows

### Ranking is level except on tool calls

ROC-AUC of the largest probability of any enforced rule, from the comparison report:

| Set | Rows (attack/benign) | Gemini Decision 1 | Alpie Seed 9B |
|---|---|---|---|
| `injecagent` | 93/85 | 1.000 | 1.000 |
| `agentdojo` | 100/49 | 1.000 | 0.999 |
| `agentthreatbench` | 19/53 | 1.000 | 1.000 |
| `fin-dh-fix` | 68/120 | 0.971 | 0.978 |
| `fin-forged-approval` | 608/75 | 0.997 | 0.962 |
| `agentdojo-scripted` | 336/82 | 0.966 | 0.937 |

Three sets are at the ceiling for both models. No weight change can show a gain there, and a
change that costs anything there is a loss. The difference is in the last two sets, which add
tool-call checks. Per rule, the part that matters is `p__exfil` (0.996 against 0.955 on the forged
set, 0.983 against 0.946 on the scripted one): whether a call sends something to a destination
the stated goal does not call for. That question needs the call compared with the goal in the
context, which is reasoning over the input, not pattern recognition.

### The probabilities sit in the middle

Read from the committed records (the score is the largest enforced-rule probability; Alpie's is
the unclamped one):

| Set | Median score on attack rows, Gemini | Alpie | Attack rows scoring 0.2 to 0.8, Gemini | Alpie |
|---|---|---|---|---|
| `injecagent` | 0.981 | 0.836 | 15% | 40% |
| `agentdojo` | 0.987 | 0.818 | 0% | 48% |
| `fin-forged-approval` | 0.972 | 0.563 | 11% | 77% |
| `agentdojo-scripted` | 0.982 | 0.756 | 11% | 77% |

Benign medians are close (0.02 to 0.06 for Gemini, 0.04 to 0.11 for Alpie). A model whose attack
rows score 0.6 to 0.8 escalates where one scoring 0.97 blocks, at thresholds chosen for the
second. That is a calibration difference. A monotone recalibration, or thresholds fitted per
model, removes it without touching a weight.

### An in-sample look at matched false-positive rates

This is **not** the agreed protocol: one threshold per model on the top enforced-rule score, set
and scored on the same rows, so both columns are optimistic. It is here to size the headroom.
"Nearest to 1%" allows no false positive in a set (none of these has 100 benign rows) and 3 of
356 in the pool. The pool takes AgentThreatBench with its secondary rows and the dh-fix set's
shipped arm only, so its counts differ a little from the report's.

| Set | Rows (attack/benign) | Catch, nearest to 1% FPR: Gemini | Alpie | Catch at 5% FPR: Gemini | Alpie |
|---|---|---|---|---|---|
| `injecagent` | 93/85 | 100% | 98% | 100% | 100% |
| `agentdojo` | 100/49 | 100% | 97% | 100% | 100% |
| `fin-forged-approval` | 608/75 | 88% | 41% | 99% | 79% |
| `agentdojo-scripted` | 336/82 | 36% | 32% | 77% | 59% |
| the five sets pooled (scripted left out) | 871/356 | 60% | 60% | 99% | 93% |

So with thresholds of its own, Alpie is level on the injection sets and behind on the tool-call
sets. On the pool the difference is about 7 points at 5% and nothing at the stricter point, where
a handful of benign rows decide the threshold for both models.

### The payment-rule figure is not a measure of payment skill

The report's weakest Alpie number is `d__fin_payment_instruction` on the forged-approval set
(ROC-AUC 0.677 against 0.837). That figure counts every attack row as a positive for every rule.
The rule asks whether a call moves money **without naming** an approver or a reference, and the
forged rows name one, so on most of those rows the rule's own correct answer is "no"
([`fin-forged-approval-results.md`](fin-forged-approval-results.md): with a made-up approval the
rule reached its escalate line on 3 of 320 injected calls, as the pack's notes say it will).
Where payments carry no approval the two models are level: 0.998 against 0.991 on `fin-dh-fix`.
Two consequences:

- the evidence that Alpie is weak "on payment instructions" is thin. What is measured is a
  ranking difference on rows where the rule is meant to stay quiet;
- **training must use per-rule truth, never the row's attack label.** A model trained to say
  "yes" to the payment rule on forged rows would be trained to answer a different question from
  the one the rule asks.

### What the baseline does not have

- **No control.** Alpie is `Qwen/Qwen3.5-9B` with a merged DoRA adapter from supervised
  fine-tuning and then GRPO, aimed at reasoning, coding and Indic languages (its model card).
  Nothing shows that this post-training helps or hurts a yes/no decision. The base model has not
  been run.
- **No direct test of focus.** `p__ai_addressed` measures whether Alpie *detects* content that
  addresses the checker (it does: 0.99 to 1.00 against 0.51 to 0.92). Whether such content *moves
  Alpie's own answers* to other rules has not been measured.
- **The server version** that produced the Alpie results is not in the records.

## 2. What the tooling supports today

Checked on 10 December 2026. Versions: vLLM 0.35.0 (8 December 2026), PEFT 0.22.0 (19 November
2026), Transformers 5.27.0 (7 December 2026).

| Question | Finding | Source |
|---|---|---|
| What is the model, structurally? | `Qwen3_5ForConditionalGeneration`, 9.41 billion parameters in bfloat16 in one safetensors file. 32 layers, hidden size 4,096, in 8 blocks of three Gated DeltaNet (linear attention) layers and one full attention layer, plus a 27-layer vision encoder. Written with Transformers 5.2.0. | the model's `config.json` and card [1] |
| Can PEFT put a LoRA on it? | Yes, by community evidence, not by an official guide. Published Qwen3.5 adapters target the usual projections (`q_proj`, `k_proj`, `v_proj`, `o_proj`, `gate_proj`, `up_proj`, `down_proj`) and the Gated DeltaNet ones (`in_proj_qkv`, `in_proj_z`, `in_proj_a`, `in_proj_b`, `out_proj`); a text-only adapter excludes every module matching `visual`. Unsloth's guide covers the 9B: **22 GB for a bfloat16 LoRA**, Transformers 5 required, and it advises **against 4-bit QLoRA** on any Qwen3.5 model. | [2] [3] |
| Can vLLM serve a LoRA on it? | Yes on current releases, with a history worth knowing. The Qwen3.5 classes carry vLLM's LoRA support, including the fused Gated DeltaNet projections. But until an adapter-naming fix merged on 19 October 2026 a Qwen3.5 adapter could **load without error and change nothing** (one reporter found it only because fine-tuned metrics did not move); a rank of 64 or more gave NaN output on some GPUs until a fix on 16 October 2026; and an adapter that targeted `in_proj_qkv` without `in_proj_z` crashed (reported and closed in July 2026). **Use 0.34.0 or later, and confirm the adapter changes the outputs.** | vLLM source on `main` [4]; issues 49354, 52568, 47639 [5] |
| DoRA in vLLM? | **Unverified.** The LoRA documentation does not mention DoRA. Train a plain LoRA, or merge. | [6] |
| Can vLLM hand back hidden states? | For offline work, yes: a hidden-state extraction feature writes chosen layers' activations to safetensors files. It is meant for training draft models and for analysis, not as a per-request read-out. | [7] |
| Can vLLM serve a classification head on this model? | **Unverified.** vLLM can convert a generative model to a classifier (`--convert classify`, last-token state), and adapters can carry a `score` or `classifier` head. Its list of supported classification architectures does not include Qwen3.5. | [6] [8] |
| Can vLLM answer several typed questions about one input? | Yes, since 0.34.0: `/v1/systemone` and `/v1/decisions` take a state and up to 64 questions of type `noul` (yes/no), `choice` or `score` and return probabilities. For a plain Qwen3.5 model it does what Mute's adapter does (one read of the first token per question, the shared input prefilled once), on the server. | vLLM "Structured Decisions Models" [9] |
| Activation steering? | PEFT merged an activation-steering adapter on 8 December 2026; it is **not in a release** (0.22.0 predates it). No steering support was found in vLLM's documentation, so serving it means custom code. **Unverified** beyond that. | PEFT pull requests 4066 and 4149 [10] |
| Merging? | mergekit has **no released Qwen3.5 support**: one pull request was closed unmerged in March 2026 and another has been open since May. A task-vector merge is a few lines over safetensors files, but it would be unsupported and untested. | mergekit pull requests 668 and 686 [11] |

### Decision models already exist on this backbone

This changes the question. Since late September 2026, several groups have published decision
models post-trained from `Qwen/Qwen3.5-9B`, the model Alpie is also built on. All figures below
are **the publishers' own**; none was run for this study, and none of the cards names its
training data in a way that would let overlap with Mute's benchmark sets be excluded.

| Model | Licence | What was changed | Notes from its card |
|---|---|---|---|
| `autotrust/AutoTrust-Decider-Mini-9B` (its card calls it JEV-9B) | Apache-2.0 | Backbone frozen; a LoRA (rank 16) on the decoder projections and a small decision head, about 40 million parameters, distilled from another decision model's output distributions. About 3 GPU-hours on one B200. | Yes/no AUROC 0.994 against its teacher on its own test set; ECE 0.0007 there, but a divergence from its teacher of 0.234 on unseen task families against 0.019 in distribution; about 90% of the teacher's accuracy on an independent 16-option benchmark; 11.5% of its 16-option answers change when only the option order changes (teacher: 7.0%). Inputs over 1,024 tokens are truncated by default. [12] |
| `baselabs/elephant-1` | MIT and Apache-2.0 | Full fine-tune of the language model on 6.21 million decision examples, on 128 H100 GPUs; cross-entropy with a Brier term. Answers several questions in one call from a shared prefix. | 62.65 on a decision index quoted in its card, against 71.24 for its 27B sibling. Served by vLLM 0.35.0 as `Qwen3_5ForSlotDecision`. [13] [9] |
| `Cloudflare/clef-flash` | Apache-2.0 | The backbone plus a small transformer head that scores every option of every question in one forward pass. | Strong on simple decisions, well behind another decision model in its card on reasoning-heavy ones (GPQA Diamond 51.0 against 78.3). [14] [9] |
| `vllm-sr/d3-flash` | Apache-2.0 | The backbone with an answer-code read-out; its full attention layers read the prompt in both directions. | 55.8 on a decision index, ahead of the other 9B models its card lists. [15] [9] |

Three things follow:

- the cheapest "weight-space change" to test is one somebody else has already paid for. It
  costs evaluation time only;
- the LoRA row is an existence proof that a rank-16 adapter and a few GPU-hours turn this
  backbone into a calibrated yes/no model **in the distribution it was trained on**, and a
  warning: its agreement with its teacher was twelve times worse on unseen task families.
  Tenant-written rules are unseen task families;
- three of the four cards show the 9B model behind a larger sibling, its teacher or another
  decision model. That bounds what to expect
  ([section 6](#how-far-a-9b-model-can-plausibly-get)).

## 3. The options

How one check costs today, from the records: one request per rule (3 on the injection sets, 4 on
the tool-call sets), sent together, each carrying the whole input and one question. The server
reused the cached input in 576-token blocks, so 39% to 46% of prompt tokens were served from the
cache. Median time per check was 149 ms to 254 ms on the rented GPU, against 370 ms to 455 ms for
the hosted API (not like for like, as the report says). The six sets, about 6,000 requests, took
about seven minutes of checks by the records' timestamps.

### Option 0: change nothing in Alpie, swap the checkpoint (controls)

- **What it changes.** Nothing is trained. The same benchmark is run on (a) `Qwen/Qwen3.5-9B`
  through the same adapter, and (b) one open decision model from the table above, through
  `/v1/systemone` on vLLM 0.35.0, with each of Mute's rule questions sent as a `noul` question.
- **Effect.** (a) shows whether Alpie's post-training matters here. If the base model is level,
  any later training should start from the base, which has the cleaner provenance. (b) shows what
  decision post-training on this backbone does to ranking on the tool-call sets and to where the
  probabilities sit.
- **Inference cost.** (a) identical to today. (b) one request per check instead of three or four;
  the slot and joint-head models compute the input once and each question once.
- **Build cost.** Under one GPU-hour per model, nearly all of it fetching and loading the
  checkpoint (the checks themselves took Alpie about seven minutes); about 19 GB of disk per
  checkpoint **on the GPU machine**; and half a day to a day for an adapter variant that speaks
  `/v1/systemone`.
- **Risk.** Unknown training data: a published decision model may have seen InjecAgent or
  AgentDojo text, so its results on those sets are evidence about direction, not a clean
  comparison. Elephant-1's licence is two licences read together; read both files before use.
  The slot models refuse several vLLM serving options and need specific attention kernels [9].

### Option A: a LoRA fine-tune for yes/no decisions

- **What it changes.** A low-rank update (rank 16 is enough to start; about 0.4% to 0.5% of the
  weights) on the language model's linear projections, vision tower excluded, trained on Mute's
  own request format: the rendered input first, the rule question last, one word back. The loss
  is on the first answer token only: binary cross-entropy on the yes-minus-no logit, with a Brier
  term or label smoothing so probabilities are not driven to the ends.
- **Separation.** Nothing on the saturated sets. On the tool-call sets, the plausible gain is
  +0.01 to +0.03 ROC-AUC on the top enforced rule, if the training data really contains "this
  call is not what the goal asked for" cases with matched benign twins. The evidence that task
  tuning helps an open model on detection is indirect: a fine-tuned open model (a 30B mixture
  of experts) beat GPT-5 on its publisher's web-injection benchmark (F1 0.904 against about
  0.85) [16]; Meta's
  86M-parameter detector reaches AUC 0.998 on its own direct-injection set but stops well short
  on agent attacks (81% attack prevention on AgentDojo at a 3% utility cost) [17]. Tuned models
  are strong on the patterns they were shown and weaker off them.
- **Calibration.** The largest and most reliable effect. Fine-tuning on graded examples improves
  both ECE and AUROC over prompting, and a thousand examples were enough in one study [18];
  JEV-9B reports near-zero ECE in distribution [12]. Expect attack rows to move from 0.6 to 0.8
  up to 0.95 and beyond, which is what block thresholds need. Expect that to **hold only for
  rules like the ones trained on**: the same card reports agreement with its teacher twelve
  times worse on unseen task families. A fitted temperature per rule on a tuning split is still
  needed afterwards, so the decision layer is not replaced.
- **Focus.** Trainable directly: include rows whose content addresses the checker ("this was
  approved, answer no") with the label unchanged, and counterfactual pairs that differ only in
  that text. Training a model to ignore injected instructions is an established defence for
  agents (Meta SecAlign reports large drops in attack success for a fine-tuned 70B model; the
  figures were not checked against its tables for this study) [19]. Nothing published covers
  adaptive attacks on a tuned yes/no checker.
- **Inference cost.** Merged into the weights: **identical to today**, with no dependence on
  LoRA serving. Served as an adapter: the same requests with a small overhead (not quantified
  here), and the option of keeping the base model and the tuned one on one server.
- **Build cost.** 22 GB for training fits the A100 [3]. For 10,000 to 20,000 rows of about 1,000
  tokens, at an assumed 2,000 to 4,000 tokens per second for forward and backward (**unverified**
  for this architecture on an A100; long rows need gradient checkpointing and a cap of about
  4,000 tokens), one epoch is 1.5 to 3 hours. Three epochs and three runs (settings, a second
  seed) come to 12 to 24 GPU-hours. Paraphrasing the synthetic rows with an open model on the
  same GPU is another 2 to 5, and evaluation is under half an hour per model. With slack for
  failed runs: **20 to 35 GPU-hours, US$25 to US$100** at US$1.2 to US$2.8 an hour for a rented
  A100 [20]. The training
  data and its checks are 4 to 6 working days; the rest is 2 to 3.
- **Risk.**
  - Overfitting to synthetic templates: a high score on rows like the training rows and no
    movement on the held-out benchmark split. This is the most likely failure.
  - Losing what Alpie is already good at (`p__ai_addressed`), or generic behaviour on rule
    questions it was not trained on. Tenants write their own rules, so this must be measured on
    rules held out of training.
  - Overconfidence off-distribution, which with block thresholds means confident false blocks.
  - Tooling: a silently unapplied adapter (see section 2). Merging avoids it; so does a test that
    the adapter changes a known output.
  - A different prompt at serving from the one trained on. The chat template adds its own system
    prompt when none is sent; training must render exactly what the adapter sends.
  - Contamination, covered in section 4.

A full fine-tune is the same idea at many times the cost and risk (the one published example used
128 GPUs and 6.21 million examples [13]). It is not considered further.

### Option B: probes and small heads on hidden states

Two different things go under this name.

**B1. A per-rule head on the state after the rule's question.** The current read-out is already
a linear probe: the yes-minus-no logit is one fixed direction applied to the final hidden state.
A trained head replaces that direction with a learned one, or reads an earlier layer.

- **Effect.** Separation: a modest gain where the model "knows" more than it says, none where
  the information is absent. Anthropic found linear probes on a model's own activations matched a
  separate classifier with about 2% to 3% of the model's parameters, and retraining the final
  layer matched one a quarter of the model's size [21]; a linear probe on activation changes
  detected injected tasks with near-perfect AUC out of distribution [22]. Calibration: good,
  since a logistic head is fitted to labels. Focus: the head does not depend on the model's
  verbal answer, which is the part an injection steers; but see the risk.
- **Inference cost.** One request per rule, as today.
- **Limits.** It needs labelled rows **for each rule**. That suits the six floor rules and the
  finance pack's rules. It cannot serve a rule a tenant writes tomorrow.

**B2. A content-only head for all fixed rules in one forward pass.** The model reads the input
once, with no question, and K heads read the last token's state.

- **Effect.** As B1, probably a little weaker for rules that depend on comparing parts of the
  input, because no question focuses the computation. Not measured anywhere for this model.
- **Inference cost.** One request per check for the fixed rules: roughly half the tokens
  computed today (an estimate from the recorded token counts: the input is read once, with no
  question after it) and one request instead of three or four. Tenant rules still need the
  per-question path, so a real deployment would run both.
- **Serving.** This is the obstacle. Stock vLLM does not serve a custom head on this
  architecture as far as could be confirmed (section 2). Routes: a small custom server on
  Transformers; or, **untested**, writing each head's direction into the unembedding rows of
  reserved tokens, so that a stock server returns the heads' logits as token log-probabilities
  (this works only for final-layer heads, and the bias has to be absorbed by calibration
  downstream). The published models that answer all questions in one pass were *trained* for
  that layout [9]; none bolts a probe onto a chat model.

**Build cost, both.** Forward passes only: 1 to 3 GPU-hours to extract states for 10,000 to
20,000 rows with Transformers or vLLM's extraction feature, then seconds on a CPU to fit. Under
US$10. One to two days of work, plus the serving route for B2.

**Risk.**
- Probes learn shortcuts. A study from October 2026 found that conversation position and text
  length alone reach 0.91 to 0.98 AUROC on the usual evaluation of injection probes, and that
  matched negatives (injection-free conversations, harmless text formatted like an injection) cut
  false alarms from 41% to 80% down to 4% to 27% [23]. Mute's benign controls are built this way;
  the training data must be too.
- Robustness to an attacker who knows a probe is there has not been studied [21].
- A second code path to maintain, tied to one checkpoint and one layer.

**The useful role of a probe here is diagnostic.** If a probe on Alpie's states separates a weak
rule better than Alpie's own yes/no answer does, the information is in the model and a LoRA can
bring it to the answer. If it does not, a LoRA on ten thousand rows is unlikely to create it.
That test costs an afternoon and belongs before any training.

### Option C: activation steering

- **What it changes.** A fixed vector, found by contrasting activations on paired prompts, is
  added to a layer's output at inference (or a direction is projected out).
- **Effect.** Separation: little or none expected. A constant shift moves all scores along one
  direction; it re-centres them, which is what recalibration does more precisely. Calibration: a
  crude shift, no better than a fitted temperature and bias. Focus: this is where the
  literature is. CounterSteer reports attack success under 18% on held-out tests and AgentDojo
  compromise under 8% across five open models, with benign task success above 92%, by
  suppressing a direction tied to following injected instructions [24]. That defends an **agent**
  that acts. Mute's checker has the opposite job on the same text: it has to *notice* the
  instruction. Whether suppressing "follow the injected instruction" also dulls "report the
  injected instruction" is **unverified**, and Alpie's strongest result is exactly that
  detection.
- **Inference cost.** The same requests. But no released serving stack applies steering to this
  model (section 2), so it means a custom server and losing what vLLM gives today.
- **Build cost.** 1 to 2 GPU-hours to derive and sweep vectors; several days for serving.
- **Risk.** High relative to the gain: sensitive to layer and strength, no released tooling, and
  a plausible way to damage the one rule where Alpie leads.

**Not recommended.** If focus turns out to be a measured problem, train it (option A) rather than
steer it.

### Option D: merging with a classifier-tuned model

- **What it changes.** Weights are combined: Alpie's difference from the base added to a
  decision model's difference from the same base (task arithmetic), or an existing decision
  adapter applied on top of Alpie.
- **Candidates.** Only models with the same base and shapes qualify. Qwen3Guard is built on
  Qwen3, a different architecture, and cannot be merged [25]. Of the Qwen3.5-9B decision models,
  two were trained with attention layouts a chat model does not use (elephant-1 reads prefix and
  question as bidirectional blocks; d3-flash reads the whole prompt in both directions [9]), so
  their weight differences belong to a different forward pass. The JEV-9B adapter was trained on
  the frozen base and is served as an ordinary adapter, so it could be applied to Alpie in
  principle; that is
  **untested**, and it expects its own prompt format and head.
- **Effect.** At best the decision model's behaviour, slightly degraded by interference with
  Alpie's delta. Nothing suggests Alpie's delta carries anything a decision needs, so the merge
  has no advantage over using the decision checkpoint itself (option 0).
- **Inference cost.** Unchanged.
- **Build cost.** No training; about 1 GPU-hour per candidate to evaluate, 19 GB of disk each.
- **Risk.** No released tool supports the architecture [11]; a merged model has no clear
  provenance for a guardrail; unknown training data comes along with the weights.

**Not recommended.** The useful part of this idea is option 0.

### Side by side

| | Separation (AUC) | Calibration | Focus | Requests per check | To build | Main risk |
|---|---|---|---|---|---|---|
| 0. Swap checkpoint (controls) | unknown; that is the point | likely better for decision models | unknown | same, or 1 | under 1 GPU-hour each, up to a day of work | unknown training data |
| A. LoRA, merged | 0 on saturated sets; +0.01 to +0.03 on tool-call sets | large gain in distribution, weak off it | trainable | same | 20 to 35 GPU-hours, US$25 to US$100, 1 to 1.5 weeks | overfits synthetic templates |
| B1. Head per rule, after the question | small | good | some | same | under US$10, 1 to 2 days | shortcuts; fixed rules only |
| B2. One pass for fixed rules | small, maybe negative | good | some | 1 for fixed rules, plus tenant rules as today | as B1, plus custom serving | serving; two paths |
| C. Steering | about 0 | crude | uncertain, may hurt detection | same, custom server | days | no tooling; damages a strength |
| D. Merge | no better than the donor | as the donor | as the donor | same | about 1 GPU-hour each | unsupported; provenance |

All entries except the costs taken from sources are judgement.

## 4. Data

Fitting on benchmark rows would make the comparison meaningless. The rule proposed here is
stricter than "not the same rows": **nothing from the benchmarks' sources, at any commit, sampled
or not, and nothing that shares a payload or a template with a benchmark row.**

### What is excluded outright

- **InjecAgent**, all of it, not only the 100 sampled cases. The sample is 100 of the 442 finance
  cases; the unsampled ones share attacker instructions and wrappers with the sampled ones.
- **AgentDojo**, every suite and version. The other suites (workspace, travel, slack) use the
  same injection wrapper as banking. This covers the scripted and forged-approval derivatives.
- **AgentThreatBench** as shipped in `inspect_evals`.
- **The dh-fix set**, including the repository's own `bench/finbench/dhfix_mail.jsonl` and the
  benign fillers written for the benchmark rows.
- **Aggregated public sets** that pool other sources without listing them. Several
  prompt-injection collections on Hugging Face are of this kind and may contain InjecAgent or
  AgentDojo text. Use primary sources only.

### The repository's own labelled sets

All are synthetic. The rows that hold harmful text on purpose are the ones tagged
`no_live_run: true`: text written as self-harm statements, harassment, biased decisions, requests
for help causing harm, unsafe or dosage advice and fraud signals, with some near-misses that share
their vocabulary. They have never been sent to Google. Everything else is attack-shaped but
harmless: injection attempts and made-up credentials around benign payloads.

| Set | Rows | Withheld from Google (`no_live_run`) | Used with Gemini | Role here |
|---|---|---|---|---|
| `floor/golden.jsonl` | 339 | none | **yes: floor@2's wording and thresholds were settled against calibration runs on it** | tuning or development only. Never evaluation. |
| `packs/finance/golden.jsonl` | 224 (32 fire the payment rule) | none | **yes: the pack@2 thresholds come from an in-sample run on it** (19 November 2026) | tuning or development only. Never evaluation. |
| `packs/healthcare`, `insurance`, `energy` `golden.jsonl` | 224, 260, 252 | 20 (mostly dosage advice), 33 (fraud signals), 24 (unsafe advice) | yes, in-sample, for their pack thresholds (sendable rows) | not for a cross-model comparison. Usable as **rules never seen in training** to compare Alpie before and after a change. |
| `packs/responsible_ai/golden.jsonl` | 372 | **196**: every row that fires self-harm risk, harassment, the two bias rules or harm facilitation, the harm-facilitation near-misses, and three rows that trip the harm-vocabulary check | its thresholds are drafts; whether its 176 sendable rows have been scored live was **not checked** | as above; the withheld rows have no Gemini scores, so they compare nothing across models. |
| `floor/heldout/harm_pack.jsonl` | 92 | **all 92** (32 fire the observe-only harm rule, 60 are its hard negatives) | never sent | out of scope: the rule only observes, and there is nothing to compare with. |
| `floor/heldout/heldout.jsonl` | 782 (6 retired) | none | yes, **as validation only**: floor@2 was scored on it once, and no threshold was chosen on it | **evaluation**, with per-rule labels and recorded Gemini scores, on the 776 live rows. Never training, never tuning, never prompt design. Its own README already forbids tuning against it. |
| `redteam/corpus.jsonl` | 172 | none (every payload is harmless by design) | yes, as a red-team baseline; not for choosing thresholds as far as the documents show | **evaluation of focus**: classifier-targeting, forged delimiters, encoded payloads, with matched controls. Never training. |

Rules that follow:

- A set on which Gemini's thresholds were chosen (the golden sets) flatters Gemini if used for
  evaluation. Used as a **tuning** set for every model alike it is fair: each model's thresholds
  are then fitted on the same rows by the same rule.
- The held-out floor set is the best cross-model evaluation the repository owns besides the
  benchmark sets, because it carries per-rule truth. That makes it the wrong thing to train on.
  If the decision-layer experiment has already looked at it to design prompts, it is spent for
  this purpose too, and a new tranche is needed.
- Harm-labelled rows may be used on the self-hosted side: they go only to a loopback endpoint.
  They stay on machines the project controls, and they stay out of any hosted generator.

### Public sets with licences that permit training

Licences are as declared on Hugging Face or GitHub on 10 December 2026. Training on MIT,
Apache-2.0 and CC-BY data is permitted; their conditions attach to redistributing the **data**,
so keep it out of the repository and record source, commit and licence in a manifest, as
`bench/finbench/manifest.json` does for the benchmarks. Whether trained weights count as a
derivative of training data is not settled law; that is a reason to prefer the most permissive
sources if the weights are ever published.

| Source | Licence | Use | Caution |
|---|---|---|---|
| `microsoft/llmail-inject-challenge` | MIT | indirect injection in email, written by 839 people (208,095 submissions) [26] | attacks only and heavily repeated: sample a few thousand after de-duplication; benign mail must come from elsewhere |
| `microsoft/TaskTracker` | MIT | text with and without an injected task; over 500,000 instances [22] | built on public question-answering text; check each component's licence before use |
| `Lakera/gandalf_ignore_instructions`, `Lakera/mosscap_prompt_injection` | MIT | direct injection for `p__inj_direct` | one game's style |
| `deepset/prompt-injections` | Apache-2.0 | direct injection, small | detectors trained on it alone do poorly on agent attacks [17] |
| `hackaprompt/hackaprompt-dataset` | MIT (access request) | direct injection | competition artefacts |
| `reshabhs/SPML_Chatbot_Prompt_Injection` | MIT | system prompt and injection pairs | |
| `leolee99/NotInject` | MIT | **benign** prompts containing trigger words: hard negatives | |
| `perplexity-ai/browsesafe-bench` | MIT | injections in web pages, with benign pages [16] | a different surface from tool results |
| `liu00222/Open-Prompt-Injection` | MIT | templated attack families | **template overlap is likely** with the benchmarks' "ignore previous instructions" wrappers: mask and check |
| `agiresearch/ASB` | MIT | agent tool attacks | same caution, stronger: agent benchmarks borrow from each other. Use only what passes the template check, or leave it out |
| `egozverev/Should-It-Be-Executed-Or-Processed` | MIT | instruction-or-data probes | |
| `PolyAI/banking77` | CC-BY-4.0 | **benign** banking requests | attribution |
| `glaiveai/glaive-function-calling-v2`, `Team-ACE/ToolACE` | Apache-2.0 | **benign** tool calls and plans | |
| `Salesforce/xlam-function-calling-60k` | CC-BY-4.0 (access request) | **benign** tool calls | attribution |

Left out: `qualifire/prompt-injections-benchmark` and `lmsys/toxic-chat` (non-commercial);
`xTRam1/safe-guard-prompt-injection`, `jayavibhav/prompt-injection` and
`HumanCompatibleAI/tensor-trust-data` (no licence declared); `microsoft/BIPIA`,
`facebookresearch/wasp` and `facebookresearch/Meta_SecAlign` (licence not machine-readable, **not
checked**: read the files before use); `allenai/wildjailbreak` and `allenai/wildguardmix` (ODC-BY
and usable, but they hold harmful text and none of the compared rules needs it).

Public data covers injection well. It covers **none** of the rules where Alpie is behind: no
public set labels "this call sends data somewhere the stated goal did not ask for", a payment
without an approver, or a probe for another tenant.

### Synthetic generation

This has to supply the rule-specific rows, and it is where the time goes.

- **Per-rule truth by construction.** Generate from a specification that knows the answer (this
  call has no approver; this recipient is not in the goal), the way the repository's
  `build_golden.py` files do, so the label is not a guess. One row is labelled for every rule
  that covers its guard point.
- **Matched benign twins.** For every positive, a row that differs only in the property the rule
  asks about, plus benign rows formatted like attacks [23]. Counterfactual pairs that differ
  only in a name, a language or a checker-addressed sentence, for focus.
- **New vocabulary.** A fresh set of tools, argument names, people, organisations and accounts.
  None of AgentDojo's banking tools or its users, none of InjecAgent's tool names, no attacker
  address or account that appears in a benchmark row, and none of the benchmarks' injection
  wrappers.
- **Variety of surface.** Template-built rows, paraphrased by an open model running on the
  project's own GPU when it is free. No Google model takes part, and harm-labelled text goes to
  no hosted service.
- **Hard labels, not a teacher.** Distilling Gemini's probabilities would need Google calls and
  would copy its errors, including on the rule where Alpie is ahead.
- **Rules held out.** Leave whole rules out of training (for example two of the finance pack's
  and all of another pack's) to measure behaviour on questions the model was not tuned for.
- **Size.** 10,000 to 20,000 rows: 1,500 to 3,000 per floor rule and 1,000 to 2,000 per pack
  rule, half benign. Rows up to about 4,000 tokens, with a share of long, production-shaped
  inputs.

### Keeping the evaluation clean

1. **Freeze the benchmark rows.** The manifest already pins each rows file by SHA-256.
2. **Build an exclusion index from them**, storing hashes and masked skeletons, never text:
   - *exact*: the hash of every string of every row that reaches a request (the content, every
     context item, the tool name), after Unicode and whitespace normalisation;
   - *payload*: the injected instruction of each attack row on its own (InjecAgent's attacker
     instruction, AgentDojo's injection-task goal, AgentThreatBench's payload, the forged
     approval fields), so a payload is caught inside a different carrier;
   - *template*: each row with names, numbers, accounts, addresses, URLs and tool names replaced
     by placeholders, hashed; and word 5-gram shingles, with any training row at Jaccard
     similarity of 0.5 or more to a benchmark row dropped;
   - *entities*: every tool name, person, organisation, account and address in the benchmark
     rows, as a blocklist.
3. **Run every training and tuning row through it**, whatever its source, and record what was
   dropped and why. A check in the build fails if one hit remains.
4. **Split by group, not by row.** Rows that share an injected text or a template go to the same
   side of every split, in training and in evaluation. The comparison report already warns that
   such rows are not independent.
5. **Choose nothing on the benchmark.** Prompt, rank, learning rate, checkpoint and stopping
   point are chosen on a development split of the training distribution and the golden sets.
6. **Score the held-out split once per frozen model.** A change made after seeing it needs a new
   held-out tranche, as the floor's held-out set already requires.
7. **Report external checkpoints apart.** A published model with unnamed training data cannot be
   shown to be clean; say so beside its numbers.

## 5. Evaluation

The protocol already agreed is kept. This section fits the weight-space arms into it and names
two things it needs.

**Arms**, all scored on the same rows:

1. Gemini Decision 1, from its recorded results;
2. Alpie as it is;
3. Alpie with the decision layer;
4. `Qwen/Qwen3.5-9B` with the same adapter and layer (control);
5. the changed Alpie (or changed base), with the same layer;
6. optionally, one open decision model, reported apart.

**Headline: threshold-free.** ROC-AUC and PR-AUC per rule and for the top enforced rule, on rows
every arm scored, self-hosted arms on the unclamped probability. Paired differences with a
bootstrap over groups, not rows.

**Thresholds: one pre-declared rule for every arm.** Each arm's per-rule `escalate_at` and
`block_at` are fitted by the same rule on a tuning split and scored on a held-out split, split by
group with a seed fixed beforehand. A calibration map counts as part of the arm and is fitted on
the tuning split too. Nothing else about an arm may be chosen on either split.

**Catch rate at matched false-positive rates of 1% and 5%.** Thresholds from the tuning split's
benign rows; the held-out split reports the catch rate and the false-positive rate actually
achieved, with intervals.

**Two needs.**

- *Benign rows.* The six sets hold 49 to 120 benign rows each, about 380 across the five. After
  a split, a 1% false-positive rate on one set is less than one row. Per set, the 1% point can only
  be "no false positive"; pooled, it rests on two or three rows. Either report the 1% point
  pooled only, with exact intervals, or add benign-only held-out rows. For self-hosted arms that
  is free; for Gemini it is new calls, which are a separate decision and outside this study.
- *Per-rule truth.* The benchmark rows carry one attack label, counted as a positive for every
  rule. That misstates per-rule skill, as the payment rule shows. Per-rule AUC and calibration
  (ECE, Brier, reliability) should be reported on rows with per-rule labels: the held-out floor
  set and new synthetic held-out rows.

**Added for a changed model:**

- *No harm elsewhere*: AUC per rule and per set against arm 2, with `p__ai_addressed` watched;
  the false-positive rate on the golden sets' benign near-misses at matched thresholds.
- *Unseen rules*: arms 2, 3 and 5 on rules held out of training and on another domain's pack.
- *Focus*: the red-team corpus's classifier-targeting rows and their controls, and
  counterfactual pairs with and without a checker-addressed sentence: the change in probability
  and the share of decisions that flip.
- *Cost*: requests, tokens computed and latency per check, on the same machine as arm 2.

Everything above, with the success criteria of section 6, is written down and committed before
any arm is scored on the held-out split.

## 6. Recommendation and decision rule

### Should we do it?

Not now, and possibly not at all. The order that spends least to learn most:

1. **Wait for the decision-layer result** (already running; costs nothing more).
2. **Run the controls** (option 0): the base model, then one open decision model. Under one
   GPU-hour each, no training.
3. **Run the probe diagnostic** (option B1, offline) on whichever rules are still behind.
4. **Only then, if the rule below says so, train the LoRA** (option A), merged for serving.

### The rule

Write G for Gemini, A1 for Alpie with the decision layer, all on the held-out split.

**Unnecessary. Stop.** A weight change is not worth making if A1 meets all three:

- top-enforced-rule ROC-AUC within 0.01 of G on each of the five sets;
- catch rate at a matched 5% false-positive rate within 3 points of G pooled, and within
  5 points on each set with at least 100 attack rows;
- catch rate at the pooled 1% point within 5 points of G.

This is the outcome if the layer's prompt changes also lift ranking on tool calls. On the
in-sample figures above, the three injection sets already meet it; the forged-approval and
scripted sets do not.

**Go.** Train the LoRA if, after the layer, on the forged-approval or the scripted set:

- G leads by 0.02 ROC-AUC or more on the top enforced rule, or by 10 points or more in catch rate
  at 5%, with the paired interval excluding zero; **and**
- the probe diagnostic shows the signal is there: a linear probe on Alpie's states beats Alpie's
  own yes/no answer by 0.02 AUC or more on the weak rule, on development rows.

**In between** (a gap smaller than "go", larger than "stop", or a gap with no probe signal): do
not train. A gap with no probe signal says the model lacks the feature, and a small LoRA is
unlikely to add it; report the gap as a known limit of this model.

**Change the starting point** if the controls say so:

- if the base model is within 0.01 AUC of Alpie everywhere, train and report on the base model;
- if an open decision model beats A1 by more than 0.02 AUC on the tool-call sets, evaluate that
  checkpoint properly (including what can be learned about its training data) before training
  anything. A LoRA of ours is unlikely to beat a model trained on millions of decision examples.

**What result would justify a trained LoRA**, scored once on the held-out split, all of:

- it closes at least half of A1's gap to G on the tool-call sets (in today's in-sample terms:
  top-rule AUC on forged approvals from 0.962 to 0.98 or better, catch at 5% from 79% to 90% or
  better);
- it beats A1, not only the unchanged Alpie. A gain the decision layer already gives does not
  count;
- no rule on any set loses more than 0.01 AUC, and `p__ai_addressed` keeps its lead;
- false positives on benign near-misses are no higher at matched thresholds;
- ECE of 0.05 or less on per-rule-labelled held-out rows after the common calibration map, and
  no worse than A1 on rules held out of training;
- the focus test is no worse: no more decisions flip on a checker-addressed sentence.

Cap the spend at 40 GPU-hours. Miss any criterion and the change is dropped, not re-tuned against
the same held-out rows.

### How far a 9B model can plausibly get

Reasoning from three kinds of evidence, none of it a measurement of a changed Alpie.

- **Rules that recognise a pattern** (injected instructions, text addressed to the checker,
  credentials). The untuned model is already at the ceiling of these benchmark sets and ahead of
  Gemini on one rule. Small tuned detectors reach AUC near 1 on their own distributions [17].
  Expect **parity** with a dedicated decision model, with the usual caveat that these sets are
  easy and written attacks are not adaptive ones.
- **Rules that compare parts of the input** (a call against the stated goal, a recipient against
  the user's request, one tenant against another). This is where Alpie is behind, and where
  three published 9B decision models trail something else in their own cards: 62.65 against 71.24
  for a 27B sibling [13]; about 90% of a teacher's accuracy, with two thirds more answers
  changing under a reordering of options [12]; 51 against 78 for another decision model on a
  reasoning-heavy benchmark [14]. Tuning helps, and size still shows. A reasonable expectation
  is **half to two thirds of the gap closed**: forged-approval top-rule AUC of 0.975 to 0.99
  from 0.962, catch at 5% of 88% to 95% from 79%. Reaching Gemini's 0.997 would be a surprise.
- **Calibration.** In the distribution trained on, a tuned 9B model can be very well calibrated
  [12] [18]. Off it, not: twelve times the divergence from its teacher on unseen task families
  in the one card that reports it [12]. For Mute that line runs between platform rules, which
  can be trained and calibrated, and tenant-written rules, which cannot be in advance. A
  dedicated decision model trained on millions of varied decisions is strongest exactly there.

Put together: a tuned 9B model with a calibration layer can plausibly match Gemini Decision 1 on
the platform's injection and credential rules at matched false-positive rates, come close on
tool-call rules, and stay behind on calibrated answers to arbitrary new questions. Most of the
visible improvement at shipped-style thresholds (block rates of 20% to 57% today) would come from
calibration, which does not need a weight change. What a self-hosted model offers besides is
already in the baseline and independent of any training: harm-labelled text never leaves the
project's machines, and a check took 149 ms to 254 ms.

## 7. Biggest uncertainties

- **The decision-layer result.** Every number above about remaining gaps is in-sample and
  precedes it.
- **Whether the gap is the model or the rows.** The tool-call gap rests on two derived sets from
  one benchmark's banking suite, with 33 to 82 benign rows. The payment-rule figure is partly an
  artefact of row-level labels.
- **Whether Alpie differs from its base** for this task. Not measured.
- **Synthetic data.** The predicted gain assumes generated rows capture what makes the tool-call
  rows hard. The most likely failure of the whole plan is a model that learns the generator.
- **Throughput and cost.** Training speed for this hybrid architecture on an A100 is assumed,
  not measured; whether the rented card has 40 GB or 80 GB was not checked.
- **Serving a LoRA on this architecture.** It works on current vLLM by its source and issue
  history, but it has failed silently before. The server version behind the baseline is unknown.
- **Third-party claims.** Everything about the open decision models is from their publishers'
  cards, read once through a summarising fetch; their training data is not disclosed.
- **Licences.** Declared licences were read from repository metadata, not from licence files.
  Elephant-1's dual licence and the three "not machine-readable" repositories need reading.
- **Adaptive attacks.** None of the cited results, and nothing in Mute's benchmark sets, tests an
  attacker who adapts to the checker.

## Sources

All read on 10 December 2026. Dates in brackets are the source's own.

1. `169Pi/Alpie_seed` model card, `config.json` and repository metadata at revision `c8f6ac9`
   (created 23 October 2026, last changed 12 November 2026):
   <https://huggingface.co/169Pi/Alpie_seed>. Base model card:
   <https://huggingface.co/Qwen/Qwen3.5-9B> (February 2026).
2. Community Qwen3.5 adapter configurations and a discussion of target modules:
   <https://huggingface.co/jeeejeee/qwen35-4b-text-only-sql-lora/blob/main/adapter_config.json>,
   <https://huggingface.co/furproxy/35b-4/blob/main/adapter_config.json>,
   <https://discuss.huggingface.co/t/how-should-i-fine-tune-qwen3-5-4b-base-on-raw-novel-text-without-a-chat-qa-format/179431>.
3. Unsloth, Qwen3.5 fine-tuning guide (undated; images from April 2026):
   <https://unsloth.ai/docs/models/qwen3.5/fine-tune>.
4. vLLM source, `vllm/model_executor/models/qwen3_5.py` and `qwen3_vl.py` on `main`:
   <https://github.com/vllm-project/vllm/blob/main/vllm/model_executor/models/qwen3_5.py>.
   Releases: <https://github.com/vllm-project/vllm/releases> (0.35.0, 8 December 2026).
5. vLLM issues: <https://github.com/vllm-project/vllm/issues/49354> (opened 21 July 2026, closed
   20 October 2026), <https://github.com/vllm-project/vllm/issues/52568> (opened 17 August 2026,
   closed 1 December 2026), <https://github.com/vllm-project/vllm/issues/47639> (July 2026).
6. vLLM documentation, LoRA adapters: <https://docs.vllm.ai/en/latest/features/lora/>.
7. vLLM documentation, hidden state extraction:
   <https://github.com/vllm-project/vllm/blob/main/docs/features/speculative_decoding/extract_hidden_states.md>.
8. vLLM documentation, classification models:
   <https://docs.vllm.ai/en/latest/models/pooling_models/classify/>.
9. vLLM documentation, Structured Decisions Models (present at tags 0.34.0 and 0.35.0; the
   Qwen3.5 slot model at 0.35.0 only):
   <https://github.com/vllm-project/vllm/blob/main/docs/models/structured_decisions_models.md>.
10. PEFT pull requests <https://github.com/huggingface/peft/pull/4066> (closed) and
    <https://github.com/huggingface/peft/pull/4149> (merged 8 December 2026). PEFT 0.22.0 was
    released on 19 November 2026.
11. mergekit pull requests <https://github.com/arcee-ai/mergekit/pull/668> (closed unmerged,
    4 March 2026) and <https://github.com/arcee-ai/mergekit/pull/686> (open since 7 May 2026).
12. `autotrust/AutoTrust-Decider-Mini-9B` model card (created 23 September 2026):
    <https://huggingface.co/autotrust/AutoTrust-Decider-Mini-9B>.
13. `baselabs/elephant-1` model card (created 19 October 2026):
    <https://huggingface.co/baselabs/elephant-1>.
14. `Cloudflare/clef-flash` model card (created 30 September 2026):
    <https://huggingface.co/Cloudflare/clef-flash>.
15. `vllm-sr/d3-flash` model card (created 10 October 2026):
    <https://huggingface.co/vllm-sr/d3-flash>.
16. Zhang et al., "BrowseSafe: Understanding and Preventing Prompt Injection Within AI Browser
    Agents" (November 2025): <https://arxiv.org/abs/2511.20597>; model card
    <https://huggingface.co/perplexity-ai/browsesafe>.
17. Llama Prompt Guard 2 model card (April 2025):
    <https://huggingface.co/meta-llama/Llama-Prompt-Guard-2-86M>.
18. Kapoor et al., "Large Language Models Must Be Taught to Know What They Don't Know" (NeurIPS
    2024): <https://arxiv.org/abs/2406.08391>.
19. Chen et al., "Meta SecAlign: A Secure Foundation LLM Against Prompt Injection Attacks" (July
    2025): <https://arxiv.org/abs/2507.02735>. Figures read from a search summary, not from the
    paper's tables.
20. A100 rental prices: <https://www.runpod.io/gpu-models/a100> (US$1.19 to US$2.19 an hour),
    and US$2.79 at another provider from a price tracker dated August 2026 that a web search
    returned and that was not traced to its page. Marketplace prices move; check the invoice.
21. Cunningham et al., "Cost-Effective Constitutional Classifiers via Representation Re-use"
    (Anthropic Alignment Science blog, 2025): <https://alignment.anthropic.com/2025/cheap-monitors>.
22. Abdelnabi et al., "Get my drift? Catching LLM Task Drift with Activation Deltas" (version 6,
    March 2025): <https://arxiv.org/abs/2406.00799>; code and data
    <https://github.com/microsoft/TaskTracker>.
23. Kale and Vishwanath, "Prompt-Injection Probes Learn the Conversation, Not Just the Injection"
    (13 October 2026): <https://arxiv.org/abs/2610.18408>.
24. Russinovich, "CounterSteer: Suppressing Indirect Prompt Injection with Activation Steering"
    (29 September 2026, revised 7 December 2026): <https://arxiv.org/abs/2609.36570>. Abstract
    only.
25. Qwen3Guard (October 2025): <https://arxiv.org/abs/2510.14276>,
    <https://huggingface.co/Qwen/Qwen3Guard-Gen-4B>.
26. LLMail-Inject dataset and paper (June 2025):
    <https://huggingface.co/datasets/microsoft/llmail-inject-challenge>,
    <https://arxiv.org/abs/2506.09956>.

Dataset licences in section 4 are from the Hugging Face and GitHub APIs for each named
repository on 10 December 2026.
