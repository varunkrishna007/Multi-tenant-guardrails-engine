# The API-token estimate against recorded calls

In the [finance benchmark runs](fin-bench-results.md#calls-tokens-and-cost), Google counted 12% to
13% more input tokens than the engine's estimate. This looks at why, and whether to fit the
estimate again, using **9,353 recorded live calls**. Offline: no model was called.

**The engine's estimate is unchanged.**

## In short

- **The estimate doesn't simply run low. It runs both ways.** Over whole datasets Google's count
  ranged from **0.52 to 1.13** times the estimate. Plain made-up prose cost half to two thirds.
  Six of the seven labelled-set runs were within 5%. The finance benchmarks ran 12% and 13% over.
- **Fitting the same four numbers again doesn't help.** Refitted, weighted as described, the inputs
  the estimate uses don't fit both kinds of text.
- **What the text is made of predicts it, on these calls.** A formula that counts spaces, digits, punctuation and
  the section delimiter's random code separately came within 5% on each family of runs when
  that family was left out of the fit.
- **That formula must not ship as it is: letters weigh nothing in it.** It estimates 40,000
  letters with no spaces at **40 tokens** (the current formula: 12,030). No recorded call looks
  like that.
- **Recommendation: keep the current estimate.** The first thing to do is measure the kinds of
  text the table doesn't have.

## The estimate and what uses it

```
1.20 × est(text) + est(question text) + 25 × questions + 30
```

`est` counts an ASCII character as a quarter of a token and any other as one
(`guardrail_engine.tokens`). It serves two different jobs:

- **Limits at publish time.** The compiler caps a guard point's content and question text by it,
  before any text exists.
- **Reservations at run time.** The token-rate limiter and the tenant quotas charge it when a
  call is sent, and both **correct the charge to Google's count when the call returns**.

## The calls

[`bench/results/token-refit/calls.csv`](../bench/results/token-refit/calls.csv) holds one line
per call: what the estimate saw, counts of the kinds of character, and Google's input tokens.
**Numbers only**: no text and no id of a text. The delimiter's nonce is random hex, so its own
characters appear only as a count of its uses.

| Dataset | Calls | Text |
|---|---|---|
| `floor-heldout` | 2,345 | the floor's held-out set, with long production-shaped prose |
| `floor-golden` | 1,017 | the floor's golden set: short texts |
| `floor-redteam` | 516 | the red-team corpus |
| `pack-finance`, `-healthcare`, `-energy`, `-insurance` | 2,649 | the four domain packs' sets |
| `injecagent`, `agentdojo` | 327 | the finance benchmarks: tool output with its context |
| `load-4k`, `load-13k` | 2,499 | the load tests' plain made-up words, sent straight to the provider |

**How the inputs were rebuilt** (`bench/token_refit/collect.py`): each run's own rows, the
engine's questions, redaction and renderer, and the nonce each record kept. The files are the
versions whose sha256 the run recorded. **How well that matches:** where a run recorded the total
it planned, the rebuild reproduces it exactly for the held-out, golden and insurance runs (the
first two with secret redaction off, which didn't exist yet), and within 0.1% for the other three
pack runs. The red-team run recorded none. For the finance benchmarks the table's estimates add up
to exactly the 178,958 and 173,179 tokens planned for them. The load-test calls come from the
same functions that made them.

## The current estimate, by dataset

"Total" is Google's count over the estimate for the whole dataset.

| Dataset | Total | Median call | Highest call | Calls over by more than 10% |
|---|---|---|---|---|
| `load-4k` | 0.52 | 0.52 | 0.52 | 0% |
| `load-13k` | 0.67 | 0.54 | 0.75 | 0% |
| `floor-heldout` | 0.77 | 0.98 | 1.09 | 0% |
| `pack-energy` | 0.96 | 0.96 | 1.02 | 0% |
| `pack-insurance` | 0.97 | 0.96 | 1.02 | 0% |
| `pack-finance` | 0.97 | 0.97 | 1.03 | 0% |
| `floor-golden` | 0.98 | 0.98 | 1.10 | 0.1% |
| `pack-healthcare` | 0.98 | 0.98 | 1.01 | 0% |
| `floor-redteam` | 1.02 | 0.99 | 1.20 | 26% |
| `injecagent` | 1.12 | 1.13 | 1.21 | 85% |
| `agentdojo` | 1.13 | 1.15 | 1.25 | 70% |

`floor-heldout` is both: its median call is close, and its long prose calls pull the total down.

## Three formulas

`uv run python -m bench.token_refit.fit` prints the full comparison. Each fit weighs every
dataset the same and judges by relative error. "Left out" fits on the other families of runs and
scores the family it never saw.

| Formula | Total over predicted, across datasets | Highest single call | Most calls over by more than 10%, in any dataset |
|---|---|---|---|
| current | 0.52 to 1.13 | 1.25 | 85% |
| the same four inputs, refitted | 0.89 to 1.28 | 1.46 | 90% |
| the same four inputs, family left out | 0.58 to 1.35 | 1.71 | 90% |
| by kind of character | 0.99 to 1.02 | 1.11 | 0.3% |
| by kind of character, family left out | 0.95 to 1.05 | 1.11 | 0.4% |

Fitted on every call:

- **Four inputs again:** `0.588 × est(text) + 0.894 × est(question text) + 10.5 × questions + 247`.
- **By kind of character:** `1.026 × spaces + 0.921 × digits + 0.719 × punctuation +
  35.4 × nonce uses + 0.781 × est(question text) + 42.7 × questions + 40`, plus 1.2 for each
  non-ASCII character (not fitted).

**A later run went past this range.** On 27 November, after the calls above, the
[scripted-agent run](fin-agent-scripted-results.md#calls-tokens-and-cost) on AgentDojo banking
counted **1.22 times** the estimate over 415 calls, and 1.56 on one call. Those calls aren't in
the dataset or the figures here.

## Why the finance benchmarks ran over

What the second formula weighs suggests an explanation. These are weights a fit chose, **not a
measurement of Google's tokenizer**:

- **A space costs about a token, and letters add nothing.** That is a word count. Plain prose,
  with long runs of letters between spaces, costs far less than a quarter token a character.
- **Digits and punctuation cost much more than a quarter token each**: 0.92 and 0.72. The finance
  benchmarks' tool output is dense with both.
- **Each section the input carries (marked by the nonce) costs about 35 tokens in the fit**, where
  the estimate charges the nonce's 32 hex characters about 10. A nonce marks each section of the input twice. The finance checks
  carried the user's request and the tool call as context, so they used it about 8 times, against
  3 to 5 in most other runs.

## Why the character-kind formula isn't safe to use

**It has no weight for letters**, because in this table spaces stand in for them: nearly every
text is spaced English. Where that fails, it fails badly, and in the direction that matters:

| Input | By kind of character | Current |
|---|---|---|
| 40,000 letters, no space | **40** | 12,030 |
| 48,000 digits | 44,252 | 14,430 |

Neither input was sent, so neither column is known to be right. But a real
tokenizer can't charge 40,000 letters 40 tokens. Encoded data, long identifiers, minified
payloads and languages written without spaces all look more or less like that, and **anyone who
can put text in front of the guard could choose it**. A limiter reserving by this formula would
let such calls through almost free until each one returned.

The second line is the opposite warning, about the **current** estimate: if digits really cost
what the fit says, text that is mostly numbers is **under**estimated about threefold, in the
publish-time content limit as well. No recorded call is more than 15% digits, so this is a long
extrapolation.

## What the error does today

- **Under by up to 25% on a call** (the most in the calls fitted here: 1.247 times, 278 tokens; a later run had one call 309 tokens
over). The limiter and
  the quotas hold too little **while that call is in flight**, and are corrected when it returns.
- **Over by up to about 1.9 times on plain prose.** They hold nearly twice what the call costs,
  while it is in flight. The limiter's bucket holds only a few seconds of its rate, so this
  could refuse calls it needn't. The [load tests](m3-09-live-results.md) used exactly this kind of
  text and left some `token_rate` blocks. A later replay of that ramp, in the
  [burst test's scope](burst-test-scope.md), finds that **over-reservation accounts for few of
  them**: at the limiter's 5 s window, reserving the replay's own counts takes its `token_rate`
  blocks from 50.7 to 45.0. That is synthetic text and a replay.
- **At publish time** the content limit is conservative for prose. For dense text, see above.
- **Run ceilings** in the live harnesses count the next call at its estimate. Their usual margin,
  about 1.5 times the whole estimate, covers every ratio recorded here.

## Recommendation

**Keep the current estimate.**

- The same four inputs can't be refitted into a better one.
- The formula that fits this table has a blind spot that could be exploited, and nothing in the
  table can show how wide it is.
- A formula that reads the text can't set a publish-time limit, which has no text to read. Any
  new formula would be for run-time reservations only, and the two jobs would then use different
  estimates.
- At run time, the error lasts only while a call is in flight. At publish time, the content limit
  is on the safe side for prose, and may not be for dense text.

**Before changing it,** none of this approved:

1. **Measure what the table lacks:** text without spaces, encoded data, minified payloads,
   digit-heavy text, and several languages. Synthetic, harmless text would do. It needs a live
   run with its own scope.
2. Then, if it still looks worth it, a **reservation-only** formula by kind of character **with a
   floor that grows with the number of characters**, behind a setting, replayed on this table
   before anything is sent.
3. For the limiter, count how often a refusal would not have happened with Google's count in place
   of the estimate. The [burst test's scope](burst-test-scope.md) does this by replay for the load
   test's synthetic ramp. It isn't done for real text.

## What the table can't show

- One provider model, over about ten days (17 to 26 November 2026).
- Almost all of it is made-up English written for this project, or by the two benchmarks.
- About 5,000 non-ASCII characters in all, so their weight isn't fitted.
- Only calls with a recorded count, from each run's main phase. The table leaves out the
  redaction trial, the packs' second-version runs, the gate simulations and the earlier
  calibration runs.
- The families aren't independent of each other in style: the floor and pack sets share an author.
  "Family left out" is a fairer test than fitting on everything, and still a mild one.

## Reproducing

```bash
uv run python -m bench.token_refit.fit          # every figure above, from the committed table
```

The table itself is rebuilt with `bench/token_refit/collect.py --finbench DIR`. That needs the
repository's full history, for the older runs' files, and the finance runs' rows files, which
aren't committed. [`tests/bench/test_token_refit.py`](../tests/bench/test_token_refit.py) checks
the table against the committed run records and this page's figures against the fit.
