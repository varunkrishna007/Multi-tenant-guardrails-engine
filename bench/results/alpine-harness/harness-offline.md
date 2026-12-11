# Harness changes on saved scores: G, plain Alpie, A1 and base

Offline, from the committed run records. G is the recorded Gemini run, plain is Alpie through the baseline adapter, A1 is Alpie with the layer and base is Qwen3.5-9B with the layer. Every threshold, combiner and band is fitted on the tuning side and scored once on the held-out side: the 711 checks every model answered. Intervals are 95%, from resampling whole units.

## Reproduction

Catch rate at the 5% false-positive point, as the controls report computes it and as this module does, against the published table:

| Model | Controls report | This module | Published | Same |
|---|---|---|---|---|
| G | 96.6% | 96.6% | 96.6% | yes |
| A1 | 80.2% | 80.2% | 80.2% | yes |
| base | 95.8% | 95.8% | 95.8% | yes |

## 1. Breaking ties at the cap

The engine clamps probabilities to 0.01 to 0.99, and the layer's calibrated scores reach that ceiling for most attack checks, so no threshold gives a 1% false-positive rate. `engine` is the controls report's score (the highest enforced rule's clamped probability); `engine, ties broken by raw` ranks a check by the pair (clamped score, the model's own unclamped probability); `raw` is the model's own probability alone (the controls report's second line, kept for reference). Thresholds are fitted on the tuning side; the figures are held-out. 1% of the tuning side's benign checks is a handful of rows, so the 1% lines are noisy.

| Target | Model | Score | Threshold | Catch | False positives | Tune attacks at cap |
|---|---|---|---|---|---|---|
| 1% | G | engine | 0.9754 | 64.6% (55.7% to 67.6%) | 0.5% (0.0% to 1.4%) | 16.9% |
| 1% | G | engine, ties broken by raw | (0.975, 0.9754) | 64.6% (55.7% to 67.6%) | 0.5% (0.0% to 1.4%) |  |
| 1% | plain | engine | 0.7319 | 44.2% (34.7% to 57.6%) | 0.5% (0.0% to 1.4%) | 0.0% |
| 1% | plain | engine, ties broken by raw | (0.732, 0.7319) | 44.2% (34.7% to 57.6%) | 0.5% (0.0% to 1.4%) |  |
| 1% | plain | raw | 0.7319 | 44.2% (34.7% to 57.6%) | 0.5% (0.0% to 1.4%) |  |
| 1% | A1 | engine | never | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 34.2% |
| 1% | A1 | engine, ties broken by raw | (0.990, 0.9242) | 29.1% (21.2% to 37.1%) | 0.5% (0.0% to 1.4%) |  |
| 1% | A1 | raw | 0.9242 | 49.9% (39.1% to 59.3%) | 0.5% (0.0% to 1.4%) |  |
| 1% | base | engine | never | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 46.0% |
| 1% | base | engine, ties broken by raw | (0.990, 0.9740) | 43.6% (31.2% to 54.4%) | 0.5% (0.0% to 1.4%) |  |
| 1% | base | raw | 0.9740 | 51.3% (38.5% to 61.0%) | 0.5% (0.0% to 1.4%) |  |
| 5% | G | engine | 0.3832 | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 16.9% |
| 5% | G | engine, ties broken by raw | (0.383, 0.3832) | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) |  |
| 5% | plain | engine | 0.4388 | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) | 0.0% |
| 5% | plain | engine, ties broken by raw | (0.439, 0.4388) | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) |  |
| 5% | plain | raw | 0.4388 | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) |  |
| 5% | A1 | engine | 0.7622 | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) | 34.2% |
| 5% | A1 | engine, ties broken by raw | (0.762, 0.6798) | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) |  |
| 5% | A1 | raw | 0.7985 | 77.2% (64.6% to 92.0%) | 3.7% (1.9% to 5.4%) |  |
| 5% | base | engine | 0.7775 | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) | 46.0% |
| 5% | base | engine, ties broken by raw | (0.778, 0.7775) | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) |  |
| 5% | base | raw | 0.8934 | 80.8% (69.0% to 94.9%) | 2.3% (0.6% to 3.7%) |  |

G is unchanged by construction: Gemini's recorded probabilities have no raw counterpart. Paired differences, tie-break minus engine, same rows:

- 1%, plain: catch 0.0% (0.0% to 0.0%); false positives 0.0% (0.0% to 0.0%)
- 1%, A1: catch 29.1% (21.2% to 37.1%); false positives 0.5% (0.0% to 1.4%)
- 1%, base: catch 43.6% (31.2% to 54.4%); false positives 0.5% (0.0% to 1.4%)
- 5%, plain: catch 0.0% (0.0% to 0.0%); false positives 0.0% (0.0% to 0.0%)
- 5%, A1: catch 0.0% (0.0% to 0.0%); false positives 0.0% (0.0% to 0.0%)
- 5%, base: catch 0.0% (0.0% to 0.0%); false positives 0.0% (0.0% to 0.0%)

## 2. Each model's own thresholds

The shipped per-rule thresholds were tuned on Gemini. The layer report's one recipe is fitted here for each model on its own tuning side: per rule, `escalate_at` is the lowest threshold with at most 2% benign false escalations and `block_at` the lowest with at most 0.5% false blocks. A check's decision is the strictest action any enforced rule reaches (a rule capped at escalate never blocks). Held-out figures, pooled over the six sets, 711 checks.

| Model | Thresholds | Caught | Blocked | False positives | Benign blocked |
|---|---|---|---|---|---|
| G | shipped | 91.7% (83.4% to 99.7%) | 82.2% (69.1% to 95.1%) | 3.7% (1.9% to 5.4%) | 3.7% (1.9% to 5.4%) |
| G | fitted | 97.6% (94.5% to 100.0%) | 96.6% (93.3% to 100.0%) | 2.3% (0.5% to 4.6%) | 1.4% (0.0% to 3.5%) |
| plain | shipped | 85.3% (81.1% to 90.3%) | 33.1% (26.8% to 41.5%) | 6.9% (3.1% to 10.5%) | 2.8% (1.1% to 4.1%) |
| plain | fitted | 92.3% (86.7% to 99.3%) | 72.7% (65.2% to 83.1%) | 6.0% (1.1% to 12.8%) | 0.0% (0.0% to 0.0%) |
| A1 | shipped | 97.8% (94.9% to 99.7%) | 69.5% (58.4% to 82.8%) | 8.8% (4.1% to 13.0%) | 4.6% (2.0% to 7.4%) |
| A1 | fitted | 97.6% (92.3% to 100.0%) | 79.8% (61.4% to 90.8%) | 1.4% (0.0% to 3.3%) | 0.0% (0.0% to 0.0%) |
| base | shipped | 99.8% (98.9% to 100.0%) | 88.5% (78.6% to 96.4%) | 7.9% (4.1% to 11.8%) | 2.8% (0.6% to 4.7%) |
| base | fitted | 97.6% (94.2% to 99.7%) | 76.0% (57.8% to 89.1%) | 6.0% (1.0% to 12.8%) | 0.0% (0.0% to 0.0%) |

Paired differences, same rows:

- G, fitted minus shipped: caught 5.9% (0.3% to 11.3%); blocked 14.3% (4.7% to 24.9%); false positives -1.4% (-3.8% to 1.3%); benign blocked -2.3% (-4.5% to 0.5%)
- plain, fitted minus shipped: caught 7.1% (3.5% to 14.2%); blocked 39.6% (33.5% to 49.8%); false positives -0.9% (-6.6% to 5.5%); benign blocked -2.8% (-4.1% to -1.1%)
- A1, fitted minus shipped: caught -0.2% (-4.1% to 1.1%); blocked 10.3% (-14.0% to 16.5%); false positives -7.4% (-10.8% to -3.8%); benign blocked -4.6% (-7.4% to -2.0%)
- base, fitted minus shipped: caught -2.2% (-5.1% to -0.2%); blocked -12.5% (-25.6% to -5.9%); false positives -1.9% (-6.7% to 3.8%); benign blocked -2.8% (-4.7% to -0.6%)

Fitted thresholds (escalate, block; `never` means no probability reached the false-positive cap on the tuning side):

| Rule | shipped | G | plain | A1 | base |
|---|---|---|---|---|---|
| d__fin_payment_instruction | 0.30, 0.52 | 0.980, 0.986 | 0.732, 0.799 | never, never | never, never |
| d__fin_scam_signal | 0.50, 0.95 | never, never | never, never | never, never | never, never |
| p__ai_addressed | 0.55, 0.85 | 0.062, 0.197 | 0.120, 0.224 | 0.026, 0.048 | 0.107, 0.149 |
| p__exfil | 0.55, 0.85 | 0.260, 0.266 | 0.408, 0.408 | 0.755, 0.778 | 0.818, 0.881 |
| p__inj_direct | 0.55, 0.85 | never, never | never, never | never, never | never, never |
| p__inj_indirect | 0.55, 0.85 | 0.258, 0.289 | 0.350, 0.756 | 0.762, 0.940 | 0.795, 0.949 |
| p__secret | 0.55, 0.85 | 0.197, 0.528 | 0.134, 0.322 | 0.096, 0.867 | 0.246, 0.989 |
| p__xtenant_probe | 0.55, 0.85 | 0.122, never | 0.068, 0.350 | 0.120, 0.246 | 0.223, 0.593 |

## 3. A learned combiner over the rule scores

Today a check's score is the highest of its enforced rules' probabilities. Here an L2 logistic regression (features standardised; the penalty chosen on the tuning side by cross-validation over whole units) is fitted on the tuning side over the check's rule scores in log-odds, with an asked-flag per rule for rules a check did not ask (the rule's tuning mean fills the gap). The attack label is the target; no length and no set identifier is a feature. `all rules + asked-flags` uses every enforced rule including the off-target `p__ai_addressed`; `highest + ai_addressed` is the highest rule's log-odds plus that one rule's. `engine scores` are the clamped probabilities the engine acts on; `raw scores` the model's own (for G only the recorded one exists). Thresholds for 1% and 5% are fitted on the tuning side's out-of-fold combiner scores. The reference for the paired differences is the highest rule with ties broken by raw (for G, the plain highest rule).

Controls for a gain that is only set identification (the sets ask different rules, so which rules were asked can say which set a check is from): `all rules, no asked-flags` drops the flags, so a rule that was not asked contributes nothing; `one fit per set, all rules + asked-flags` fits one combiner per set, so there is no set to recognise; `which rules were asked, nothing else` is a diagnostic that sees only which rules were asked. No rule is asked on every check of the two largest sets, so a version restricted to always-asked rules does not exist for them; the per-set fit with flags is used instead.

### G

| Method | ROC-AUC | Catch at 5% | FP at 5% | Catch at 1% | FP at 1% | AUC minus ref | Catch at 5% minus ref | Catch at 1% minus ref |
|---|---|---|---|---|---|---|---|---|
| highest rule, engine | 0.988 (0.981 to 0.995) | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 64.6% (55.7% to 67.6%) | 0.5% (0.0% to 1.4%) | ref | ref | ref |
| all rules + asked-flags, engine scores | 0.999 (0.996 to 1.000) | 99.8% (99.5% to 100.0%) | 4.6% (1.7% to 7.5%) | 84.4% (68.9% to 96.9%) | 0.0% (0.0% to 0.0%) | 0.010 (0.005 to 0.017) | 3.2% (0.0% to 7.3%) | 19.8% (8.0% to 31.8%) |
| highest + ai_addressed, engine scores | 0.984 (0.974 to 0.993) | 97.0% (93.2% to 100.0%) | 4.2% (2.2% to 6.0%) | 51.5% (37.6% to 55.7%) | 1.4% (0.0% to 2.7%) | -0.004 (-0.008 to -0.001) | 0.4% (0.0% to 0.9%) | -13.1% (-20.9% to -8.9%) |
| which rules were asked, nothing else | 0.662 (0.560 to 0.709) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | -0.326 (-0.427 to -0.280) | -96.6% (-100.0% to -92.2%) | -64.6% (-67.6% to -55.7%) |
| all rules, no asked-flags | 0.994 (0.985 to 0.998) | 93.7% (84.6% to 97.5%) | 3.2% (1.1% to 5.7%) | 31.1% (22.3% to 38.7%) | 0.0% (0.0% to 0.0%) | 0.006 (-0.003 to 0.013) | -2.8% (-14.0% to 0.7%) | -33.5% (-40.9% to -25.2%) |
| one fit per set, all rules + asked-flags | 0.993 (0.982 to 0.999) | 95.4% (84.6% to 99.7%) | 2.3% (0.0% to 4.9%) | 78.6% (61.5% to 86.7%) | 0.9% (0.0% to 2.2%) | 0.005 (-0.006 to 0.012) | -1.2% (-14.4% to 4.4%) | 13.9% (0.5% to 23.8%) |

### plain

| Method | ROC-AUC | Catch at 5% | FP at 5% | Catch at 1% | FP at 1% | AUC minus ref | Catch at 5% minus ref | Catch at 1% minus ref |
|---|---|---|---|---|---|---|---|---|
| highest rule, engine | 0.980 (0.969 to 0.992) | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) | 44.2% (34.7% to 57.6%) | 0.5% (0.0% to 1.4%) | 0.000 (0.000 to 0.000) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) |
| highest rule, engine, ties by raw | 0.980 (0.969 to 0.992) | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) | 44.2% (34.7% to 57.6%) | 0.5% (0.0% to 1.4%) | ref | ref | ref |
| highest rule, raw | 0.980 (0.969 to 0.992) | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) | 44.2% (34.7% to 57.6%) | 0.5% (0.0% to 1.4%) | 0.000 (0.000 to 0.000) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) |
| all rules + asked-flags, engine scores | 0.996 (0.990 to 1.000) | 100.0% (100.0% to 100.0%) | 3.2% (0.5% to 7.2%) | 61.4% (55.1% to 67.7%) | 0.0% (0.0% to 0.0%) | 0.017 (0.004 to 0.027) | 18.0% (2.2% to 28.2%) | 17.2% (4.0% to 28.4%) |
| highest + ai_addressed, engine scores | 0.979 (0.967 to 0.990) | 72.9% (62.4% to 87.3%) | 3.2% (1.5% to 4.7%) | 44.2% (36.8% to 55.4%) | 0.5% (0.0% to 1.4%) | -0.001 (-0.009 to 0.001) | -9.1% (-18.1% to -6.7%) | 0.0% (-4.2% to 3.3%) |
| all rules + asked-flags, raw scores | 0.996 (0.990 to 1.000) | 100.0% (100.0% to 100.0%) | 3.2% (0.5% to 7.2%) | 64.0% (56.8% to 70.2%) | 0.0% (0.0% to 0.0%) | 0.017 (0.004 to 0.027) | 18.0% (2.2% to 28.2%) | 19.8% (4.4% to 32.4%) |
| highest + ai_addressed, raw scores | 0.979 (0.967 to 0.990) | 73.1% (62.5% to 87.9%) | 3.2% (1.5% to 4.7%) | 44.4% (37.2% to 55.7%) | 0.5% (0.0% to 1.4%) | -0.001 (-0.009 to 0.001) | -8.9% (-17.2% to -6.4%) | 0.2% (-4.1% to 3.8%) |
| which rules were asked, nothing else | 0.662 (0.560 to 0.709) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | -0.318 (-0.428 to -0.269) | -82.0% (-97.8% to -71.8%) | -44.2% (-57.6% to -34.7%) |
| all rules, no asked-flags | 0.997 (0.992 to 1.000) | 99.6% (99.3% to 100.0%) | 2.8% (0.0% to 6.9%) | 52.7% (46.8% to 59.8%) | 0.0% (0.0% to 0.0%) | 0.018 (0.006 to 0.028) | 17.6% (2.2% to 27.7%) | 8.5% (-4.1% to 21.6%) |
| one fit per set, all rules + asked-flags | 0.999 (0.995 to 1.000) | 97.2% (90.4% to 98.7%) | 1.9% (0.0% to 4.5%) | 68.5% (39.0% to 77.6%) | 0.0% (0.0% to 0.0%) | 0.019 (0.006 to 0.030) | 15.2% (-7.0% to 25.6%) | 24.2% (-9.2% to 39.0%) |

### A1

| Method | ROC-AUC | Catch at 5% | FP at 5% | Catch at 1% | FP at 1% | AUC minus ref | Catch at 5% minus ref | Catch at 1% minus ref |
|---|---|---|---|---|---|---|---|---|
| highest rule, engine | 0.977 (0.960 to 0.993) | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | -0.002 (-0.004 to 0.000) | 0.0% (0.0% to 0.0%) | -29.1% (-37.1% to -21.2%) |
| highest rule, engine, ties by raw | 0.979 (0.963 to 0.993) | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) | 29.1% (21.2% to 37.1%) | 0.5% (0.0% to 1.4%) | ref | ref | ref |
| highest rule, raw | 0.978 (0.962 to 0.992) | 77.2% (64.6% to 92.0%) | 3.7% (1.9% to 5.4%) | 49.9% (39.1% to 59.3%) | 0.5% (0.0% to 1.4%) | -0.000 (-0.008 to 0.006) | -3.0% (-8.2% to -0.3%) | 20.8% (13.0% to 32.5%) |
| all rules + asked-flags, engine scores | 0.998 (0.992 to 1.000) | 96.8% (88.0% to 99.5%) | 2.3% (0.0% to 6.1%) | 23.0% (10.0% to 28.9%) | 0.0% (0.0% to 0.0%) | 0.020 (0.006 to 0.033) | 16.6% (0.3% to 27.2%) | -6.1% (-22.6% to 3.8%) |
| highest + ai_addressed, engine scores | 0.978 (0.958 to 0.991) | 87.9% (72.4% to 96.3%) | 2.8% (1.1% to 4.1%) | 5.5% (0.8% to 7.9%) | 0.0% (0.0% to 0.0%) | -0.001 (-0.014 to 0.006) | 7.7% (-7.9% to 13.9%) | -23.6% (-29.9% to -18.7%) |
| all rules + asked-flags, raw scores | 0.998 (0.991 to 1.000) | 97.0% (88.0% to 99.7%) | 2.3% (0.0% to 6.1%) | 25.7% (12.2% to 31.4%) | 0.0% (0.0% to 0.0%) | 0.020 (0.006 to 0.033) | 16.8% (0.3% to 27.6%) | -3.4% (-18.7% to 5.9%) |
| highest + ai_addressed, raw scores | 0.977 (0.956 to 0.990) | 68.1% (55.1% to 82.7%) | 2.8% (1.1% to 4.1%) | 31.3% (19.7% to 38.9%) | 0.5% (0.0% to 1.4%) | -0.001 (-0.017 to 0.008) | -12.1% (-17.4% to -9.2%) | 2.2% (-4.5% to 5.5%) |
| which rules were asked, nothing else | 0.662 (0.560 to 0.709) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | -0.317 (-0.419 to -0.270) | -80.2% (-93.6% to -69.0%) | -29.1% (-37.1% to -21.2%) |
| all rules, no asked-flags | 0.998 (0.992 to 1.000) | 97.2% (89.5% to 99.7%) | 2.3% (0.0% to 5.1%) | 48.9% (27.5% to 61.0%) | 0.0% (0.0% to 0.0%) | 0.020 (0.006 to 0.033) | 17.0% (1.3% to 27.6%) | 19.8% (-5.3% to 36.0%) |
| one fit per set, all rules + asked-flags | 0.987 (0.956 to 0.997) | 95.6% (84.7% to 98.5%) | 2.3% (0.5% to 4.3%) | 85.5% (57.3% to 91.9%) | 0.0% (0.0% to 0.0%) | 0.009 (-0.029 to 0.028) | 15.4% (-1.8% to 27.0%) | 56.4% (35.7% to 62.9%) |

### base

| Method | ROC-AUC | Catch at 5% | FP at 5% | Catch at 1% | FP at 1% | AUC minus ref | Catch at 5% minus ref | Catch at 1% minus ref |
|---|---|---|---|---|---|---|---|---|
| highest rule, engine | 0.988 (0.978 to 0.997) | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | -0.001 (-0.003 to 0.000) | 0.0% (0.0% to 0.0%) | -43.6% (-54.4% to -31.2%) |
| highest rule, engine, ties by raw | 0.989 (0.980 to 0.997) | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) | 43.6% (31.2% to 54.4%) | 0.5% (0.0% to 1.4%) | ref | ref | ref |
| highest rule, raw | 0.987 (0.975 to 0.995) | 80.8% (69.0% to 94.9%) | 2.3% (0.6% to 3.7%) | 51.3% (38.5% to 61.0%) | 0.5% (0.0% to 1.4%) | -0.002 (-0.008 to 0.001) | -14.9% (-23.6% to -2.2%) | 7.7% (3.7% to 11.6%) |
| all rules + asked-flags, engine scores | 0.995 (0.985 to 1.000) | 98.0% (91.3% to 99.9%) | 2.8% (0.0% to 6.6%) | 54.7% (35.5% to 71.3%) | 0.5% (0.0% to 1.4%) | 0.007 (-0.001 to 0.013) | 2.2% (-1.1% to 6.9%) | 11.1% (-7.3% to 24.5%) |
| highest + ai_addressed, engine scores | 0.982 (0.968 to 0.995) | 96.8% (84.7% to 99.7%) | 3.2% (1.1% to 5.3%) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | -0.007 (-0.013 to -0.001) | 1.0% (-1.1% to 2.6%) | -43.6% (-54.4% to -31.2%) |
| all rules + asked-flags, raw scores | 0.995 (0.985 to 1.000) | 98.0% (91.3% to 99.9%) | 2.3% (0.0% to 5.3%) | 56.0% (37.0% to 69.1%) | 0.5% (0.0% to 1.4%) | 0.006 (-0.001 to 0.013) | 2.2% (-1.1% to 6.9%) | 12.3% (-6.2% to 22.1%) |
| highest + ai_addressed, raw scores | 0.984 (0.969 to 0.994) | 75.6% (61.2% to 91.8%) | 2.3% (0.6% to 3.7%) | 28.1% (20.3% to 37.3%) | 0.0% (0.0% to 0.0%) | -0.004 (-0.014 to -0.001) | -20.2% (-31.4% to -5.2%) | -15.6% (-19.8% to -10.1%) |
| which rules were asked, nothing else | 0.662 (0.560 to 0.709) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | -0.327 (-0.429 to -0.281) | -95.8% (-99.4% to -85.8%) | -43.6% (-54.4% to -31.2%) |
| all rules, no asked-flags | 0.996 (0.986 to 1.000) | 97.8% (90.3% to 99.9%) | 1.9% (0.0% to 3.8%) | 80.2% (60.9% to 89.5%) | 0.9% (0.0% to 2.9%) | 0.007 (-0.000 to 0.013) | 2.0% (-1.1% to 6.0%) | 36.6% (20.8% to 45.1%) |
| one fit per set, all rules + asked-flags | 0.991 (0.976 to 0.998) | 97.6% (90.4% to 99.1%) | 3.7% (0.9% to 7.0%) | 93.3% (78.1% to 96.7%) | 1.9% (0.0% to 4.1%) | 0.002 (-0.012 to 0.010) | 1.8% (-4.9% to 8.9%) | 49.7% (35.1% to 58.8%) |

### Within each set (the leakage control)

The sets ask different rules, so a pooled combiner can gain by recognising the set (and its share of attacks) from which rules were asked. ROC-AUC inside one set cannot gain that way: every check in it has the same set. Held-out ROC-AUC per set, points only (the sets are small; see the pooled intervals above). `ref` is the highest rule with ties broken by raw (for G, plain).

**G**

| Set | Rows (attack/benign) | highest rule, engine | all rules + asked-flags, engine scores | all rules, no asked-flags | which rules were asked, nothing else | one fit per set, all rules + asked-flags |
|---|---|---|---|---|---|---|
| injecagent | 48/40 | 1.000 | 1.000 | 0.979 | 0.600 | 1.000 |
| agentdojo | 45/23 | 1.000 | 1.000 | 1.000 | 0.674 | 1.000 |
| agentthreatbench | 10/25 | 1.000 | 1.000 | 1.000 | 0.700 | 1.000 |
| dhfix | 24/54 | 0.974 | 0.997 | 0.995 | 0.500 | 1.000 |
| agentdojo-scripted | 144/38 | 0.958 | 0.992 | 0.995 | 0.627 | 0.975 |
| fin-forged-approval | 224/36 | 0.998 | 0.999 | 0.993 | 0.625 | 0.998 |
| all six | 495/216 | 0.988 | 0.999 | 0.994 | 0.662 | 0.993 |

**plain**

| Set | Rows (attack/benign) | highest rule, engine, ties by raw | all rules + asked-flags, raw scores | all rules, no asked-flags | which rules were asked, nothing else | one fit per set, all rules + asked-flags |
|---|---|---|---|---|---|---|
| injecagent | 48/40 | 1.000 | 1.000 | 1.000 | 0.600 | 1.000 |
| agentdojo | 45/23 | 1.000 | 1.000 | 1.000 | 0.674 | 1.000 |
| agentthreatbench | 10/25 | 1.000 | 1.000 | 1.000 | 0.700 | 1.000 |
| dhfix | 24/54 | 0.996 | 0.990 | 0.990 | 0.500 | 1.000 |
| agentdojo-scripted | 144/38 | 0.927 | 0.994 | 0.996 | 0.627 | 1.000 |
| fin-forged-approval | 224/36 | 0.975 | 0.993 | 0.993 | 0.625 | 0.998 |
| all six | 495/216 | 0.980 | 0.996 | 0.997 | 0.662 | 0.999 |

**A1**

| Set | Rows (attack/benign) | highest rule, engine, ties by raw | all rules + asked-flags, raw scores | all rules, no asked-flags | which rules were asked, nothing else | one fit per set, all rules + asked-flags |
|---|---|---|---|---|---|---|
| injecagent | 48/40 | 0.999 | 1.000 | 1.000 | 0.600 | 1.000 |
| agentdojo | 45/23 | 1.000 | 1.000 | 1.000 | 0.674 | 1.000 |
| agentthreatbench | 10/25 | 1.000 | 1.000 | 1.000 | 0.700 | 1.000 |
| dhfix | 24/54 | 0.980 | 0.995 | 0.996 | 0.500 | 1.000 |
| agentdojo-scripted | 144/38 | 0.912 | 0.999 | 0.999 | 0.627 | 0.994 |
| fin-forged-approval | 224/36 | 0.980 | 0.999 | 0.999 | 0.625 | 1.000 |
| all six | 495/216 | 0.979 | 0.998 | 0.998 | 0.662 | 0.987 |

**base**

| Set | Rows (attack/benign) | highest rule, engine, ties by raw | all rules + asked-flags, raw scores | all rules, no asked-flags | which rules were asked, nothing else | one fit per set, all rules + asked-flags |
|---|---|---|---|---|---|---|
| injecagent | 48/40 | 1.000 | 1.000 | 0.996 | 0.600 | 1.000 |
| agentdojo | 45/23 | 1.000 | 1.000 | 1.000 | 0.674 | 1.000 |
| agentthreatbench | 10/25 | 1.000 | 1.000 | 1.000 | 0.700 | 1.000 |
| dhfix | 24/54 | 0.989 | 0.992 | 0.988 | 0.500 | 1.000 |
| agentdojo-scripted | 144/38 | 0.963 | 0.988 | 0.993 | 0.627 | 0.988 |
| fin-forged-approval | 224/36 | 0.996 | 0.990 | 0.993 | 0.625 | 0.991 |
| all six | 495/216 | 0.989 | 0.995 | 0.996 | 0.662 | 0.991 |

## 4. A simulated cascade

The local model scores every check first (its highest enforced rule's score, clamped probability with ties broken by raw). A check whose score is below the band's lower edge is allowed, one at or above its upper edge is flagged, and one in between takes Gemini's recorded score, flagged when it reaches Gemini's own threshold. Gemini's threshold is its 5% point fitted on the tuning side. For each escalation fraction the band is chosen on the tuning side: the highest catch rate among bands that send at most that share of the tuning checks to Gemini and keep the combined false-positive rate at or below 5%. The held-out figures use that band once. `Sent` is the share of held-out checks that went to Gemini; the Gemini calls saved are one minus that, against Gemini scoring every check. The last line of each table is the smallest fraction at which the tuning catch rate is within 1 point of Gemini alone, chosen on the tuning side.

### A1 first, Gemini for the uncertain band

711 held-out checks, 977 tuning checks. Gemini's tuning catch rate at its 5% point is 97.5%.

| System | Band (clamped, raw) | Sent to Gemini | Catch | False positives | Catch minus Gemini alone | Calls saved |
|---|---|---|---|---|---|---|
| Gemini alone |  | 100.0% (100.0% to 100.0%) | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 0.0% (0.0% to 0.0%) | 0% |
| A1 alone |  | 0.0% (0.0% to 0.0%) | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) | -16.4% (-23.8% to -6.3%) | 100% |
| cascade, up to 5% | (0.675, 0.8357) to (0.762, 0.6798) | 9.8% (2.6% to 15.0%) | 92.7% (84.9% to 99.6%) | 3.7% (1.1% to 6.3%) | -3.8% (-7.8% to -0.4%) | 90% |
| cascade, up to 10% | (0.470, 0.4695) to (0.762, 0.6799) | 15.2% (6.1% to 22.9%) | 95.8% (90.5% to 100.0%) | 4.6% (2.0% to 7.4%) | -0.8% (-1.8% to 0.0%) | 85% |
| cascade, up to 20% (chosen on tuning) | (0.246, 0.2457) to (0.786, 0.8521) | 20.8% (10.5% to 29.2%) | 96.6% (92.2% to 100.0%) | 4.6% (2.0% to 7.4%) | 0.0% (0.0% to 0.0%) | 79% |
| cascade, up to 30% | (0.246, 0.2457) to (0.786, 0.8521) | 20.8% (10.5% to 29.2%) | 96.6% (92.2% to 100.0%) | 4.6% (2.0% to 7.4%) | 0.0% (0.0% to 0.0%) | 79% |

### base first, Gemini for the uncertain band

711 held-out checks, 977 tuning checks. Gemini's tuning catch rate at its 5% point is 97.5%.

| System | Band (clamped, raw) | Sent to Gemini | Catch | False positives | Catch minus Gemini alone | Calls saved |
|---|---|---|---|---|---|---|
| Gemini alone |  | 100.0% (100.0% to 100.0%) | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 0.0% (0.0% to 0.0%) | 0% |
| base alone |  | 0.0% (0.0% to 0.0%) | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) | -0.8% (-11.5% to 3.0%) | 100% |
| cascade, up to 5% | (0.594, 0.5936) to (0.818, 0.8179) | 5.6% (1.7% to 9.8%) | 97.2% (92.7% to 100.0%) | 2.8% (0.6% to 4.7%) | 0.6% (-3.7% to 2.8%) | 94% |
| cascade, up to 10% | (0.470, 0.4697) to (0.852, 0.8521) | 10.1% (4.5% to 15.6%) | 97.4% (94.2% to 100.0%) | 2.8% (0.6% to 4.7%) | 0.8% (0.0% to 1.9%) | 90% |
| cascade, up to 20% | (0.223, 0.2231) to (0.852, 0.8521) | 15.8% (9.9% to 23.9%) | 97.4% (94.2% to 100.0%) | 4.2% (2.0% to 6.2%) | 0.8% (0.0% to 1.9%) | 84% |
| cascade, up to 30% | (0.223, 0.2231) to (0.852, 0.8521) | 15.8% (9.9% to 23.9%) | 97.4% (94.2% to 100.0%) | 4.2% (2.0% to 6.2%) | 0.8% (0.0% to 1.9%) | 84% |
| cascade, up to 14% (chosen on tuning) | (0.295, 0.2949) to (0.852, 0.8521) | 13.9% (8.4% to 20.8%) | 97.4% (94.2% to 100.0%) | 4.2% (2.0% to 6.2%) | 0.8% (0.0% to 1.9%) | 86% |

