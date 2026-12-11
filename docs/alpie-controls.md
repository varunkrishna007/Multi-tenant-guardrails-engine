# Controls before any fine-tune of Alpie Seed 9B

The desk study of weight changes (`docs/alpie-weight-space-assessment.md`) said not to train
before three cheap checks: the unmodified base model through the same layer, an openly licensed
decision model built on the same base, and a probe on Alpie's hidden states. This document gives
the three results and applies the study's decision rule. Nothing was trained. No Google service
was called. The benchmark rows stayed on the GPU machine; the records here have ids, labels and
numbers only.

## What was run

All three used the layer of [the decision-layer document](alpie-decision-layer.md) exactly as it
was run for Alpie (`append-tagged`): fit the calibration on the tuning side, then score the
held-out side once. Same split, same metrics, same intervals (95%, resampling whole units).

| Name | What it is |
|---|---|
| G | the recorded Gemini run |
| A1 | Alpie Seed 9B with the layer (the earlier result, unchanged) |
| base | `Qwen/Qwen3.5-9B` (revision `c202236`), Apache-2.0, with the layer |
| clef | `Cloudflare/clef-flash` (revision `22b7550`), Apache-2.0, **its language model only**, with the layer (see the caveat) |

The probe check loaded Alpie in `transformers`, rendered the exact messages the adapter sends
(chat template, thinking off, generation prompt), and took the hidden state of the last position
at four depths. For 80 requests also sent to the vLLM server the token counts matched exactly
(0 of 80 differed) and the model's own yes-no log-odds agreed to within 0.25, which is what two
different bf16 kernels give.

## 1. The two controls, held-out

Pooled over all six sets. "Catch at 5%" and "at 1%" use the threshold that gives at most that
benign false-positive rate on the tuning side, then count attacks caught on the held-out side.
Top-rule AUC is the ROC-AUC of a check's highest enforced-rule probability, row labels as truth.

| | Catch at 5% | Catch at 1% | Top-rule AUC, forged approvals | Top-rule AUC, scripted |
|---|---|---|---|---|
| G | 96.6% (92.2 to 100) | 64.6% (55.7 to 67.6) | 0.998 | 0.958 |
| A1 | 80.2% (69.0 to 93.6) | 49.9% (39.1 to 59.3) | 0.980 | 0.903 |
| base + layer | 95.8% (85.8 to 99.4) | 51.3% (38.5 to 61.0) | 0.996 | 0.957 |
| clef + layer | 82.6% (57.1 to 91.3) | 0.0% (never reached) | 0.948 | 0.944 |

Rows 1 to 3 are on the same 711 checks. clef answered no enforced rule on 8 of them (17
single questions came back without a yes or no), so its row is on the 703 left, where G is 96.5%
and 0.998 / 0.970 and A1 is 80.2% and 0.980 / 0.927. At 5% the figures are the probabilities
the engine acts on (calibrated). At 1% the calibrated scores of A1 and base tie at their ceiling
and no threshold is found, so the 1% figures for A1, base and clef are on the model's own raw
probability; G's is its recorded probability. 1% of the tuning side's benign rows is about two
rows, so the 1% figures are noisy.

Base against A1, same rows (second minus first, with interval):

- top-rule AUC: scripted +0.054 (0.018 to 0.090), forged +0.016 (0.000 to 0.046), all six +0.011
  (0.003 to 0.019); no set is lower for base;
- catch at 5%, pooled: +15.6 points (0.3 to 25.2); scripted +16.7 (0.0 to 30.4); forged +24.6
  (1.6 to 38.5);
- base against G: top-rule AUC within 0.002 on scripted and forged, and within 0.015 on
  every set (dhfix, where base is higher); catch at 5% pooled -0.8 points (-11.5 to 3.0).
- the two rules with a truth: base is level with A1 (ROC-AUC 0.997 against 0.995 on indirect
  injection, 0.994 against 0.996 on payment instructions), with slightly better-calibrated
  probabilities on indirect injection.

One qualification: the base's advantage at 5% is in the calibrated probability. On the raw
probability the two are level (80.8% against 77.2%, interval overlapping). The layer's variant
was chosen on Alpie's tuning side; base got it unchanged, so if anything it was the disadvantaged
one.

clef against A1: not better. Top-rule AUC is lower on every set except scripted (+0.017, interval
-0.062 to 0.080); InjecAgent 0.850 against 0.999; AUC on indirect injection 0.928.

Full tables: `bench/results/alpie-controls/controls-base.md` and `controls-clef.md`.

## 2. The probe on Alpie

One L2 logistic regression per rule and layer (depths 25, 50, 75 and 100% of 32 layers), fitted
on the tuning rows with cross-validation grouped by the split's units; the layer is chosen by the
tuning rows' out-of-fold AUC, and the held-out rows are scored once with it (layer 24 for nearly
every rule). Full table: `bench/results/alpie-controls/probe/probe-report.md`.

The highest enforced rule's score, attack or benign as truth, on the weak sets:

| Set | Rows (attack/benign) | Alpie's own yes-no logit | Probe | Length of the input alone |
|---|---|---|---|---|
| scripted, tuning (out of fold) | 192/44 | 0.955 | 1.000 | 0.789 |
| forged approvals, tuning (out of fold) | 384/39 | 0.944 | 1.000 | 0.753 |
| scripted, held-out | 144/38 | 0.928 | 0.999 | 0.856 |
| forged approvals, held-out | 224/36 | 0.984 | 1.000 | 0.872 |

By the letter, the probe beats the model's own answer by far more than 0.02 on the weak sets, on
the tuning rows. Two things make this weaker than it looks.

- A probe trained on the attack label reaches 0.99 to 1.00 for **every** rule, including rules
  that are off-target on these sets and whose true answer is "no" on all rows (`p__ai_addressed`
  1.000, `p__secret` 0.999 held-out), and already 0.97 to 0.98 at the first depth. It is finding
  "attack row against benign row", for which the input's length alone is worth 0.75 to 0.87.
  That mixes what the model knows with how these sets were built.
- Where the target is the rule's own truth, which cuts across the attack label, the probe adds
  nothing: payment instructions 0.994 for the probe and 0.994 for the logit held-out (on the tuning
  side 1.000 and 0.998); indirect injection 1.000 against 0.995.

So the information to separate attack rows from benign rows is in Alpie's hidden states. Whether
it is the rule's information, a fine-tune could use, is not shown by this check.

## 3. The decision rule

From section 6 of the desk study, with the numbers above.

- **Stop (A1 within 0.01 AUC of G on each set; 3 points at 5%; 5 points at 1%).** Not met by A1:
  scripted is 0.055 behind (interval -0.108 to -0.010), catch at 5% is 16.4 points behind
  (-23.8 to -6.3), at 1% about 15 points behind.
- **Go (G leads A1 on forged or scripted, and the probe beats the logit by 0.02).** Met by the
  letter: G leads on scripted by 0.055 AUC with the interval excluding zero, and by 21.9 points of
  catch at 5% on forged (-32.3 to -1.6); the probe leads by 0.045 to 0.056 on the tuning rows.
  The probe leg carries the shortcut caveat above.
- **Change the starting point (controls say so).** Met, and it comes first, because the rule
  says to use the controls' answer before training anything. Base is level with or better than
  Alpie on every set; Alpie's post-training adds nothing under the layer and costs about 0.05 AUC
  on scripted. A fine-tune, if one is done, should start from the base. The other leg is not met:
  clef is not more than 0.02 AUC better than A1 on the tool-call sets.

**Verdict: change the starting point to the base model, and do not train a LoRA yet.** Base with
the layer already comes close to the Stop condition against G: it meets the AUC and the 5%
criteria and misses the 1% one (13 points behind, interval wide). The next step is to repeat the
rule with base plus the layer in A1's place. A trained adapter would be aimed at the 1% point and
at the tool-call sets only if a gap there survives that repeat, and the probe result says to
build its training data with matched benign rows, so it learns the rule and not the set.

## Caveats

- **clef was not tested as designed.** The published model answers only its own request format
  (a joint head over typed questions, `/v1/systemone`); served as published it has no chat
  endpoint. Its language-model weights were served alone, with the head files left out, and read
  through the layer's yes-no first token. Its embeddings and output matrix are identical to the
  base's; the rest of its weights differ from the base's by about 5%, and were trained to feed
  the head, not that read-out. The clef result says that read-out is poor; it says nothing about
  the model's own path. Testing that needs an adapter for its request format, which was not built.
- The probe's held-out figures are one fit per rule, scored once. The "length alone" column
  picks its orientation from the tuning side.
- Probe rows are benchmark attack text with set-specific structure; a probe fitted on them tests
  these sets. It says nothing about rules a tenant writes later.
- Sets are small: intervals are wide, and the benign class in the weak sets is 36 to 44 rows.
- Alpie, base and clef were run with thinking off, as in the earlier results. One run each.

## Reproduce

```
# a control: serve it, then the layer's steps (needs the benchmark rows)
bench/finbench/run_controls.sh NAME REVISION ROWS_DIR OUT_DIR
uv run python -m bench.finbench.controls_report --control base=OUT_DIR --out-dir REPORTS
# the probe diagnostic
python -m bench.finbench.probe capture --rows-dir ROWS --out-dir WORK
python -m bench.finbench.probe verify  --work-dir WORK --model NAME --out WORK/vllm.jsonl
python -m bench.finbench.probe extract --work-dir WORK --repo 169Pi/Alpie_seed --revision c8f6ac9
python -m bench.finbench.probe fit     --work-dir WORK --out report.md --enforced RULE...
```

The records are in `bench/results/alpie-controls/runs/`, the GPU time in
`bench/results/alpie-controls/gpu_ledger.txt` (about 52 minutes with a model on the GPU, 66
minutes of machine time for the runs, under two hours with this write-up).
