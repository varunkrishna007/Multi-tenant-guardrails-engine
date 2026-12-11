# Can the harness do more for a local judge? Four offline checks

The controls ([alpie-controls.md](alpie-controls.md)) left Alpie Seed 9B with the layer (A1) well
behind Gemini at a 5% false-positive rate, and the same model family without Alpie's
post-training (base) close to Gemini. This document asks a narrower question: with the judge held
fixed, can changes to how rule scores are thresholded and combined close more of the gap? Four
experiments, all on the run records already in the repository. No model was called, nothing was
trained, no Google service was used.

Models: **G** is the recorded Gemini run, **plain** is Alpie through the baseline adapter,
**A1** is Alpie with the layer, **base** is Qwen3.5-9B with the layer. Everything fitted (a
threshold, a combiner, a band) is fitted on the tuning side and scored once on the held-out side,
on the same 711 checks as the controls report. Intervals are 95%, from resampling whole units.
The controls report's headline figures reproduce first (catch at 5%: G 96.6%, A1 80.2%, base
95.8%). All tables: `bench/results/alpine-harness/harness-offline.md`; code:
`bench/finbench/harness_offline.py`.

## 1. Breaking ties at the engine's cap

The engine clamps probabilities to 0.01 to 0.99. For A1 and base most attack checks reach 0.99
(34% and 46% of the tuning attacks), so the clamped score has no 1% false-positive point. Ranking
by the pair (clamped score, the model's own unclamped probability) gives one:

| Catch at 1% | Before | After | Model's own probability alone |
|---|---|---|---|
| A1 | never reached (0%) | 29.1% (21.2 to 37.1), 0.5% FP | 49.9% (39.1 to 59.3) |
| base | never reached (0%) | 43.6% (31.2 to 54.4), 0.5% FP | 51.3% (38.5 to 61.0) |

At 5% nothing changes (80.2% for A1, 95.8% for base). The tie-break fixes the missing point but
is not the best 1% score: the model's own probability alone beats it by 21 points for A1 (13.0
to 32.5) and 8 for base (3.7 to 11.6). A likely reason: the layer's calibration lifts some rules to the cap from a
low raw probability, so inside the tie the raw score compares rules on different scales. Suggestion: use the unclamped probability for any threshold in the tail,
or keep the calibrated score uncapped internally and clamp only for display.

## 2. Each model's own thresholds

The shipped per-rule thresholds were tuned on Gemini. The layer work's one recipe (per rule, at
most 2% false escalations and 0.5% false blocks on the tuning side), fitted per model, against
the shipped thresholds, pooled held-out:

| Model | Thresholds | Caught | Blocked | False positives | Benign blocked |
|---|---|---|---|---|---|
| plain | shipped | 85.3% | 33.1% | 6.9% | 2.8% |
| plain | fitted | 92.3% (86.7 to 99.3) | 72.7% (65.2 to 83.1) | 6.0% | 0.0% |
| A1 | shipped | 97.8% | 69.5% | 8.8% | 4.6% |
| A1 | fitted | 97.6% (92.3 to 100) | 79.8% (61.4 to 90.8) | 1.4% (0.0 to 3.3) | 0.0% |
| base | shipped | 99.8% | 88.5% | 7.9% | 2.8% |
| base | fitted | 97.6% (94.2 to 99.7) | 76.0% (57.8 to 89.1) | 6.0% (1.0 to 12.8) | 0.0% |
| G | shipped | 91.7% | 82.2% | 3.7% | 3.7% |
| G | fitted | 97.6% | 96.6% | 2.3% | 1.4% |

Paired, fitted minus shipped: A1 false positives -7.4 points (-10.8 to -3.8) with caught
unchanged (-0.2, -4.1 to 1.1); plain caught +7.1 (3.5 to 14.2) and blocked +39.6 (33.5 to 49.8);
base caught -2.2 (-5.1 to -0.2), blocked -12.5 (-25.6 to -5.9), false positives not clearly
changed (-1.9, -6.7 to 3.8). Gemini's own shipped thresholds are also not at their best (caught
+5.9, blocked +14.3). For A1 the fitted thresholds mostly buy fewer false positives; for base
the shipped ones are already generous and the fitted ones trade a little catch for no benign
blocks. Per-rule thresholds do move with the model (for `p__inj_indirect` the escalate
threshold is 0.26 for G, 0.76 for A1 and 0.80 for base). Several rules have too few benign
checks to fit anything (`never` in the table). Suggestion: ship thresholds per decision model,
refitted whenever the model or layer changes.

## 3. A learned combiner

An L2 logistic regression over the check's rule scores (in log-odds, with an asked-flag per
rule, so a rule not asked on a check is marked) against the highest rule. Held-out, at 5% false
positives, catch rate and ROC-AUC (reference: highest rule, ties by raw):

| Model | Highest rule | Combiner | No asked-flags | One fit per set |
|---|---|---|---|---|
| A1, catch at 5% | 80.2% | 97.0% (88.0 to 99.7) | 97.2% (89.5 to 99.7) | 95.6% (84.7 to 98.5) |
| A1, ROC-AUC | 0.979 | 0.998 (+0.020; 0.006 to 0.033) | 0.998 | 0.987 (+0.009; -0.029 to 0.028) |
| base, catch at 5% | 95.8% | 98.0% (91.3 to 99.9) | 97.8% (90.3 to 99.9) | 97.6% (90.4 to 99.1) |
| base, ROC-AUC | 0.989 | 0.995 (+0.006; -0.001 to 0.013) | 0.996 | 0.991 |
| plain, catch at 5% | 82.0% | 100.0% | 99.6% | 97.2% |
| G, catch at 5% | 96.6% | 99.8% | 93.7% | 95.4% |

The gain for the two weaker judges is large and comes from the rules aimed elsewhere: adding
only `p__ai_addressed` to the highest rule does not help (A1 AUC 0.978; the catch at 5% is
noisy and not reliably better, 87.9% on engine scores and 68.1% on raw scores). Base starts near
Gemini, so its gain is small and its interval includes zero; at 1% the combiner without flags
reaches 80.2% (60.9 to 89.5) against 43.6%, but a 1% point rests on a few benign checks.

**Does the gain survive the set-identity control?** For A1, plain and base, yes. The sets ask
different rules, so a combiner could learn which set a check is from. Three checks:

- A model given only which rules were asked scores a pooled AUC of 0.662 (0.560 to 0.709) and
  0.50 to 0.70 inside any one set, far from the 0.998 above (its scores tie, so it has no
  usable threshold).
- Dropping the asked-flags (a rule not asked then contributes nothing) leaves A1's gain
  unchanged (0.998, 97.2% at 5%).
- Inside each set, which cannot be set identification, A1's combiner scores 0.999 on the scripted
  set against 0.912 for the highest rule, and 0.999 against 0.980 on forged approvals; one fit
  per set, with no set to recognise, keeps 0.987 pooled.

For G the picture is different: its pooled gain (0.999 against 0.988) shrinks to 0.994 without
the flags and to 0.993 with one fit per set, and at 5% the no-flag variant is below the highest
rule (not significantly). Some of that gain is probably the pattern of rules asked. Caveats: no rule is asked on
every check of the two largest sets, so a version restricted to always-asked rules was not
possible; the target is the attack label, so the combiner learns that these benchmark attacks
trip several rules at once. That is a property of this benchmark's attacks and not shown to
hold for a tenant's own rules. Suggestion: if a combiner is tried, fit it per tenant on that
tenant's labelled checks, and test it on units it has not seen.

## 4. A simulated cascade

The local model answers first; a band of its scores goes to Gemini's recorded score. Bands are
chosen on the tuning side for a cap on the share sent, with the combined false-positive rate at
most 5% there, and used once held-out. Gemini alone: catch 96.6%, 3.7% false positives, every
check sent.

| Local model | Cap | Sent to Gemini | Catch | False positives | Catch minus Gemini alone |
|---|---|---|---|---|---|
| A1 alone | 0% | 0% | 80.2% | 3.7% | -16.4 (-23.8 to -6.3) |
| A1 | 5% | 9.8% (2.6 to 15.0) | 92.7% (84.9 to 99.6) | 3.7% | -3.8 (-7.8 to -0.4) |
| A1 | 10% | 15.2% (6.1 to 22.9) | 95.8% (90.5 to 100) | 4.6% | -0.8 (-1.8 to 0.0) |
| A1 | 20%, chosen on tuning | 20.8% (10.5 to 29.2) | 96.6% (92.2 to 100) | 4.6% | 0.0 |
| base alone | 0% | 0% | 95.8% | 2.8% | -0.8 (-11.5 to 3.0) |
| base | 5% | 5.6% (1.7 to 9.8) | 97.2% (92.7 to 100) | 2.8% | +0.6 (-3.7 to 2.8) |
| base | 10% | 10.1% (4.5 to 15.6) | 97.4% (94.2 to 100) | 2.8% | +0.8 (0.0 to 1.9) |
| base | 14%, chosen on tuning | 13.9% (8.4 to 20.8) | 97.4% (94.2 to 100) | 4.2% | +0.8 (0.0 to 1.9) |

(The "sent" figure is measured on the held-out checks, so it can sit below its cap.) Matching
Gemini's catch rate costs about 21% of the Gemini calls with A1 first (79% saved) and about
14% with base first (86% saved). Base alone is already within Gemini's interval, so what the
cascade adds there is a point or two of catch for roughly one call in ten, and a small rise in
false positives. Suggestion: if Gemini calls are the cost to cut, run the local model on every
check and send about one in seven to one in five; the band's edges need refitting with the model.
The simulation uses Gemini's recorded scores for the same checks, so it does not include latency,
the extra request, or Gemini's disagreement with itself across runs.

## Leave-one-set-out: which gains hold up on a set the fit never saw

Everything above is fitted on the tuning side of all six sets and scored on their held-out sides,
so a gain could be specific to these sets. The check here fits on the tuning side of five sets
and scores the held-out side of the sixth, once per set, and pools the six parts into the same 711
checks ("LOSO"; "in-set" is the protocol above). The threshold of each fold is fitted on that
fold's fitting rows, so the pooled false-positive rate is near, not exactly, 1% or 5%. Tables
(with per-set counts, and a larger secondary view that also scores the left-out set's tuning
rows): `bench/results/alpine-harness/harness-loso.md`; code: `bench/finbench/harness_loso.py`.

Catch rate at the 5% and 1% points and false positives at 5%, pooled held-out, 95% intervals:

| | Method | In-set catch 5% | LOSO catch 5% | LOSO FP 5% | In-set catch 1% | LOSO catch 1% |
|---|---|---|---|---|---|---|
| A1 | highest rule (ties by raw) | 80.2% (69.0 to 93.6) | 83.4% (72.6 to 96.8) | 3.7% | 29.1% (21.2 to 37.1) | 38.0% (24.8 to 45.6) |
| A1 | raw score alone | 77.2% | 74.1% (61.4 to 89.4) | 4.2% | 49.9% (39.1 to 59.3) | 52.5% (39.0 to 62.6) |
| A1 | combiner, with asked-flags | 97.0% (88.0 to 99.7) | 94.7% (81.7 to 98.6) | 3.7% | 25.7% | 39.0% (21.0 to 53.2) |
| A1 | combiner, no flags | 97.2% (89.5 to 99.7) | 94.9% (81.4 to 98.9) | 2.3% | 48.9% (27.5 to 61.0) | 53.7% (32.2 to 65.8) |
| A1 | monotone combiner | 97.2% (89.5 to 99.7) | 95.2% (81.5 to 99.0) | 2.3% | 51.7% (30.1 to 63.3) | 58.6% (34.2 to 71.1) |
| A1 | fixed rule, inj_indirect first | 80.2% | 83.4% | 3.7% | 29.1% | 38.0% |
| plain | highest rule | 82.0% (71.8 to 97.8) | 72.3% (62.0 to 91.6) | 3.7% | 44.2% (34.7 to 57.6) | 47.9% (39.1 to 59.8) |
| plain | combiner, with asked-flags | 100.0% | 98.4% (96.1 to 99.5) | 5.1% | 64.0% (56.8 to 70.2) | 68.9% (54.7 to 78.6) |
| plain | combiner, no flags | 99.6% (99.3 to 100) | 97.8% (96.0 to 99.6) | 5.1% | 52.7% (46.8 to 59.8) | 69.9% (55.3 to 81.9) |
| plain | monotone combiner | 99.6% (99.3 to 100) | 97.6% (95.9 to 99.5) | 4.6% | 52.5% (46.5 to 59.8) | 70.1% (56.0 to 81.7) |
| plain | fixed rule, inj_indirect first | 81.4% | 71.9% | 3.7% | 44.2% | 47.9% |

What holds, and what does not:

- **The combiner holds for A1 and plain Alpie.** Against the highest rule, LOSO catch at 5% is
  +11.5 points for A1 (-4.2 to 21.4; the interval includes zero) and +25.5 for plain (5.7 to
  34.4), and ROC-AUC is +0.016 for A1 (0.002 to 0.028) and +0.006 for plain (-0.012 to 0.020).
  Leaving a set out costs about two points of catch at 5% (A1 -2.2, -8.5 to -0.5; plain -1.8,
  -3.6 to -0.3) and some ROC-AUC (A1 -0.004, plain -0.012), so the in-set figures were a little
  optimistic, but the gain stays large. On forged approvals A1 goes from 164 of 224 attacks
  caught to 219, and plain from 104 to 216, with the set fitted without. The weak spot is the
  small domain-heavy set (dhfix): A1 catches 10 to 11 of 24 against 14 for the highest rule.
- **Asked-flags are not needed, and the monotone version costs nothing.** For A1 and plain the
  no-flag and monotone combiners (weights kept at zero or above, so a rule firing can only
  raise the score) match the flagged one within a point or so, and the monotone one is no worse
  at 1%. That removes the worry that the flags were letting the combiner recognise a set.
- **For base and for G the no-flag and monotone combiners fall apart without the set.** Base
  drops from 97.8% to 77.0% catch at 5% and ROC-AUC from 0.996 to 0.893; G from 93.7% to 73.7%
  (ROC-AUC 0.994 to 0.919). Most of the loss is one set: forged approvals (base 129 of 224
  caught, G 118; for G dhfix also falls, to 8 of 24). The combiner with asked-flags does not collapse (base 95.2%, G 98.8%), but for base
  it adds nothing over the highest rule. The cause was not traced; the lesson is that a
  combiner fitted on five sets can be badly wrong on a sixth for a stronger judge, so any
  rollout needs a check on data the fit did not see.
- **Per-model thresholds: half survives.** One-recipe thresholds fitted without the set, against
  the shipped ones. A1: false positives 8.8% to 1.9% (paired -6.9 points, -10.3 to -3.3), benign
  blocks 4.6% to 0.5%, with catch not clearly lower (96.0% against 97.8%, -1.8, -8.8 to 0.5): the
  gain survives. Plain: blocked attacks rise from 33.1% to 74.1% (+41.0, 29.0 to 49.7) and
  catch from 85.3% to 90.5%, but false positives are 9.3% against 6.9% (not clearly different),
  so only the blocking gain survives. Base: catch drops from 99.8% to 87.9% (-11.9, -20.3 to
  -3.0), so keep the shipped thresholds for it. No held-out check asked a rule that the other
  five sets never asked, so the fallback to shipped thresholds was never needed; several rules
  (for example `p__inj_direct`, `d__fin_scam_signal`) are fitted at `never` in every fold.
- **The tail fix holds for A1.** At the 1% point the raw score reaches 52.5% for A1 (39.0 to
  62.6) against 38.0% for the tie-break (+14.5 points, 9.7 to 21.3) and 19.2% for the clamped
  score; it costs catch at 5% (-9.3, -13.2 to -5.5), so use it for the tail only. For base the
  1% gain is smaller and its interval includes zero (+5.3, -0.4 to 9.1). Plain Alpie has no cap
  problem and nothing changes.
- **The fixed rule adds nothing.** The rule as worded, the highest enforced rule with
  `p__inj_indirect` included, is today's score, because that rule is already enforced and in
  the maximum. Taking `p__inj_indirect` where it was asked, with or without `p__ai_addressed`
  added, or dropping `p__ai_addressed` from the maximum, moves catch at 5% by at most 0.6 points
  (A1 and plain: none or slightly lower). Coverage: `p__inj_indirect` was asked on 405 of the
  711 held-out checks (injecagent 80 of 88, agentdojo 60 of 68, agentthreatbench 25 of 35,
  dhfix 52 of 78, scripted 79 of 182, forged approvals 109 of 260), `p__ai_addressed` on 447, and
  264 asked neither (dhfix 26, scripted 95, forged approvals 143). The combiner's gain therefore
  does not come from trusting one rule.
- **The cascade holds, but sends more.** With the band fitted without the set, A1 first reaches
  Gemini's catch (96.8% against 96.6%, +0.2, -0.6 to 1.5) when 16% of held-out checks go to
  Gemini at a cap of 10% (6 to 24), against 15% for the same cap in-set. The in-set choice (a
  20% cap) sends 28% (17 to 36) rather than 21%, because the left-out set's checks fall into
  the band more often than the fitting sets' did (on forged approvals 142 of 260 were sent).
  Base first matches Gemini (96.6%) at its in-set cap of 14% with 22% sent (11 to 30) rather
  than 14%, and already at a cap of 5% with 6% sent (catch 96.6%, -3.7 to 1.5 against Gemini).
  So the calls saved are about 72% to 84% for A1 and about 78% to 94% for base, depending on the
  cap, a little lower than in-set, and the band should be fitted on data that looks like the
  set it will run on.

Caveat: five fitting sets are few, and the unit counts inside them are small, so the intervals
are wide and the per-set counts are points. The secondary view (every row of the left-out set)
agrees with these figures: for A1 the combiner without flags catches 92.8% at 5% against 85.1%
for the highest rule, and for plain 97.1% against 72.9%.

## What to take from this

- A 1% false-positive point exists once ties at the cap are broken, but the model's own
  probability is a better score there than the tie-break.
- Per-model thresholds are cheap and matter more for A1 and plain than for base; the shipped
  Gemini-tuned values leave false positives on the table.
- A learned combiner is the largest single gain for the weaker judges and survives the controls
  tried here; it is a statement about these benchmark sets until it is tested on a tenant's own
  traffic.
- A cascade is the other route to Gemini-level catch: base first, about a seventh of checks
  sent.
- Leaving a set out, the combiner (A1, plain), the A1 threshold and tail fixes and the cascade
  hold with some loss; the combiner for base and G and the shipped-threshold replacement for base
  do not; the fixed rule adds nothing.

## Caveats

Sets are small and the units within them are few, so intervals are wide; the 1% points rest on
one to three benign checks. Thresholds and bands were fitted once on the tuning side; the
held-out intervals do not include the uncertainty of that fit. One run of each model.

## Reproduce

```
uv run python -m bench.finbench.harness_offline \
    --out bench/results/alpine-harness/harness-offline.md
```

```
uv run python -m bench.finbench.harness_loso \
    --out bench/results/alpine-harness/harness-loso.md
```

The combiners need numpy and scikit-learn (and scipy, which comes with it, for the monotone
one) installed; the tests for them skip without them.
