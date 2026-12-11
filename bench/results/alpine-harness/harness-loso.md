# Leave-one-set-out check of the offline harness gains

For each of the six sets in turn, everything is fitted on the tuning side of the other five and scored once on the held-out side of the left-out set; the six parts are pooled into the same 711 checks as the offline report. `In-set` is the offline report's protocol (fitted on all six sets' tuning sides). The threshold of each fold is fitted on that fold's fitting rows (out of fold for a learned combiner), so the pooled false-positive rate is not exactly 1% or 5%. Intervals are 95%, from resampling whole units. The base of every comparison is the highest rule's score with ties at the cap broken by raw.

## Reproduction

In-set catch at 5%, the controls report's figure, as the offline module computes it:

| Model | Controls report | This module | Published | Same |
|---|---|---|---|---|
| G | 96.6% | 96.6% | 96.6% | yes |
| A1 | 80.2% | 80.2% | 80.2% | yes |
| base | 95.8% | 95.8% | 95.8% | yes |

## 1. One-recipe per-rule thresholds

Per rule, at most 2% benign false escalations and 0.5% false blocks, fitted on all six sets' tuning rows (`in-set`) or on the other five's (`LOSO`). A rule the five never asked keeps its shipped thresholds. Held-out, pooled, 711 checks. `Shipped` is today's thresholds (the recorded decisions).

| Model | Thresholds | Caught | Blocked | False positives | Benign blocked |
|---|---|---|---|---|---|
| plain | shipped | 85.3% (81.1% to 90.3%) | 33.1% (26.8% to 41.5%) | 6.9% (3.1% to 10.5%) | 2.8% (1.1% to 4.1%) |
| plain | fitted in-set | 92.3% (86.7% to 99.3%) | 72.7% (65.2% to 83.1%) | 6.0% (1.1% to 12.8%) | 0.0% (0.0% to 0.0%) |
| plain | fitted LOSO | 90.5% (84.6% to 99.2%) | 74.1% (64.3% to 82.9%) | 9.3% (3.8% to 16.1%) | 3.2% (1.1% to 5.7%) |
| A1 | shipped | 97.8% (94.9% to 99.7%) | 69.5% (58.4% to 82.8%) | 8.8% (4.1% to 13.0%) | 4.6% (2.0% to 7.4%) |
| A1 | fitted in-set | 97.6% (92.3% to 100.0%) | 79.8% (61.4% to 90.8%) | 1.4% (0.0% to 3.3%) | 0.0% (0.0% to 0.0%) |
| A1 | fitted LOSO | 96.0% (86.6% to 100.0%) | 79.8% (63.1% to 90.7%) | 1.9% (0.0% to 4.7%) | 0.5% (0.0% to 1.4%) |
| base | shipped | 99.8% (98.9% to 100.0%) | 88.5% (78.6% to 96.4%) | 7.9% (4.1% to 11.8%) | 2.8% (0.6% to 4.7%) |
| base | fitted in-set | 97.6% (94.2% to 99.7%) | 76.0% (57.8% to 89.1%) | 6.0% (1.0% to 12.8%) | 0.0% (0.0% to 0.0%) |
| base | fitted LOSO | 87.9% (78.6% to 97.0%) | 78.6% (59.5% to 89.9%) | 6.9% (2.6% to 12.2%) | 2.3% (0.6% to 3.7%) |
| G | shipped | 91.7% (83.4% to 99.7%) | 82.2% (69.1% to 95.1%) | 3.7% (1.9% to 5.4%) | 3.7% (1.9% to 5.4%) |
| G | fitted in-set | 97.6% (94.5% to 100.0%) | 96.6% (93.3% to 100.0%) | 2.3% (0.5% to 4.6%) | 1.4% (0.0% to 3.5%) |
| G | fitted LOSO | 97.8% (95.0% to 100.0%) | 97.6% (94.5% to 100.0%) | 4.6% (1.4% to 7.9%) | 1.4% (0.0% to 2.9%) |

Paired differences and fallbacks:

- plain, LOSO minus shipped: caught 5.3% (1.5% to 13.7%); blocked 41.0% (29.0% to 49.7%); false positives 2.3% (-4.2% to 9.0%); benign blocked 0.5% (-2.0% to 3.7%)
- plain, LOSO minus in-set: caught -1.8% (-2.4% to 0.0%); blocked 1.4% (-8.6% to 4.7%); false positives 3.2% (1.1% to 6.1%); benign blocked 3.2% (1.1% to 5.7%)
- plain: 0 of 711 held-out checks asked a rule the other five sets never asked (none); rules fitted at `never` (escalate) per fold: agentdojo 2, agentdojo-scripted 2, agentthreatbench 2, dhfix 2, fin-forged-approval 2, injecagent 2.
- A1, LOSO minus shipped: caught -1.8% (-8.8% to 0.5%); blocked 10.3% (-12.3% to 16.1%); false positives -6.9% (-10.3% to -3.3%); benign blocked -4.2% (-6.2% to -2.0%)
- A1, LOSO minus in-set: caught -1.6% (-7.0% to 0.0%); blocked 0.0% (-0.6% to 1.5%); false positives 0.5% (0.0% to 1.4%); benign blocked 0.5% (0.0% to 1.4%)
- A1: 0 of 711 held-out checks asked a rule the other five sets never asked (none); rules fitted at `never` (escalate) per fold: agentdojo 3, agentdojo-scripted 3, agentthreatbench 3, dhfix 3, fin-forged-approval 3, injecagent 3.
- base, LOSO minus shipped: caught -11.9% (-20.3% to -3.0%); blocked -9.9% (-24.5% to -4.4%); false positives -0.9% (-4.7% to 2.9%); benign blocked -0.5% (-1.4% to 0.0%)
- base, LOSO minus in-set: caught -9.7% (-16.1% to -1.0%); blocked 2.6% (0.0% to 4.6%); false positives 0.9% (-2.1% to 3.7%); benign blocked 2.3% (0.6% to 3.7%)
- base: 0 of 711 held-out checks asked a rule the other five sets never asked (none); rules fitted at `never` (escalate) per fold: agentdojo 3, agentdojo-scripted 2, agentthreatbench 3, dhfix 3, fin-forged-approval 3, injecagent 3.
- G, LOSO minus shipped: caught 6.1% (0.3% to 11.8%); blocked 15.4% (4.7% to 27.9%); false positives 0.9% (-2.4% to 4.4%); benign blocked -2.3% (-4.2% to 0.0%)
- G, LOSO minus in-set: caught 0.2% (0.0% to 0.5%); blocked 1.0% (0.0% to 4.5%); false positives 2.3% (-0.5% to 5.2%); benign blocked 0.0% (-1.3% to 1.2%)
- G: 0 of 711 held-out checks asked a rule the other five sets never asked (none); rules fitted at `never` (escalate) per fold: agentdojo 2, agentdojo-scripted 2, agentthreatbench 2, dhfix 2, fin-forged-approval 2, injecagent 2.

## 2 to 5. Score methods under both protocols

Rows are methods: today's score; the tie-break at the cap; the raw score alone (the tail fix); three fixed rules with no learned weights; the logistic combiner with and without asked-flags; and the monotone combiner (weights at least zero, strength chosen by cross-validation over whole units inside the fitting sets). Learned scores use the model's own probability (G's recorded one).

### plain

| Method | In-set catch 5% | In-set FP 5% | In-set catch 1% | LOSO catch 5% | LOSO FP 5% | LOSO catch 1% | LOSO FP 1% | LOSO AUC |
|---|---|---|---|---|---|---|---|---|
| highest rule, engine (today) | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) | 44.2% (34.7% to 57.6%) | 72.3% (62.0% to 91.6%) | 3.7% (1.9% to 5.4%) | 47.9% (39.1% to 59.8%) | 2.3% (0.6% to 3.8%) | 0.980 (0.969 to 0.992) |
| highest rule, ties by raw | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) | 44.2% (34.7% to 57.6%) | 72.3% (62.0% to 91.6%) | 3.7% (1.9% to 5.4%) | 47.9% (39.1% to 59.8%) | 2.3% (0.6% to 3.8%) | 0.980 (0.969 to 0.992) |
| highest rule, raw score (tail fix) | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) | 44.2% (34.7% to 57.6%) | 72.3% (62.0% to 91.6%) | 3.7% (1.9% to 5.4%) | 47.9% (39.1% to 59.8%) | 2.3% (0.6% to 3.8%) | 0.980 (0.969 to 0.992) |
| fixed: p__inj_indirect first | 81.4% (71.4% to 96.4%) | 3.7% (1.9% to 5.4%) | 44.2% (34.7% to 57.6%) | 71.9% (61.8% to 90.6%) | 3.7% (1.9% to 5.4%) | 47.9% (39.1% to 59.8%) | 2.3% (0.6% to 3.8%) | 0.979 (0.969 to 0.992) |
| fixed: p__inj_indirect first, ai_addressed added | 81.4% (71.4% to 96.4%) | 3.7% (1.9% to 5.4%) | 44.2% (34.7% to 57.6%) | 71.9% (61.8% to 90.6%) | 3.7% (1.9% to 5.4%) | 47.9% (39.1% to 59.8%) | 2.3% (0.6% to 3.8%) | 0.979 (0.969 to 0.992) |
| fixed: highest rule without ai_addressed | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) | 44.2% (34.7% to 57.6%) | 72.3% (62.0% to 91.6%) | 3.7% (1.9% to 5.4%) | 47.9% (39.1% to 59.8%) | 2.3% (0.6% to 3.8%) | 0.980 (0.969 to 0.992) |
| all rules + asked-flags | 100.0% (100.0% to 100.0%) | 3.2% (0.5% to 7.2%) | 64.0% (56.8% to 70.2%) | 98.4% (96.1% to 99.5%) | 5.1% (1.4% to 10.0%) | 68.9% (54.7% to 78.6%) | 1.4% (0.0% to 3.1%) | 0.986 (0.971 to 0.998) |
| all rules, no asked-flags | 99.6% (99.3% to 100.0%) | 2.8% (0.0% to 6.9%) | 52.7% (46.8% to 59.8%) | 97.8% (96.0% to 99.6%) | 5.1% (0.9% to 11.1%) | 69.9% (55.3% to 81.9%) | 0.5% (0.0% to 1.4%) | 0.986 (0.971 to 0.997) |
| monotone, no asked-flags | 99.6% (99.3% to 100.0%) | 2.8% (0.0% to 6.9%) | 52.5% (46.5% to 59.8%) | 97.6% (95.9% to 99.5%) | 4.6% (0.9% to 9.8%) | 70.1% (56.0% to 81.7%) | 0.0% (0.0% to 0.0%) | 0.986 (0.971 to 0.998) |

Differences, same checks. `vs base` is the method minus `highest rule, ties by raw` under LOSO; `LOSO minus in-set` is how much the figure moves when the fit never saw the set.

| Method | vs base: catch 5% | vs base: catch 1% | vs base: AUC | LOSO minus in-set: catch 5% | LOSO minus in-set: catch 1% | LOSO minus in-set: AUC |
|---|---|---|---|---|---|---|
| highest rule, engine (today) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.000 (0.000 to 0.000) | -9.7% (-14.4% to -4.0%) | 3.6% (-0.5% to 5.7%) | 0.000 (0.000 to 0.000) |
| highest rule, ties by raw | ref | ref | ref | -9.7% (-14.4% to -4.0%) | 3.6% (-0.5% to 5.7%) | 0.000 (0.000 to 0.000) |
| highest rule, raw score (tail fix) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.000 (0.000 to 0.000) | -9.7% (-14.4% to -4.0%) | 3.6% (-0.5% to 5.7%) | 0.000 (0.000 to 0.000) |
| fixed: p__inj_indirect first | -0.4% (-2.3% to 0.0%) | 0.0% (0.0% to 0.0%) | -0.000 (-0.002 to 0.001) | -9.5% (-14.1% to -3.5%) | 3.6% (-0.5% to 5.7%) | 0.000 (0.000 to 0.000) |
| fixed: p__inj_indirect first, ai_addressed added | -0.4% (-2.3% to 0.0%) | 0.0% (0.0% to 0.0%) | -0.000 (-0.002 to 0.001) | -9.5% (-14.1% to -3.5%) | 3.6% (-0.5% to 5.7%) | 0.000 (0.000 to 0.000) |
| fixed: highest rule without ai_addressed | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.000 (0.000 to 0.000) | -9.7% (-14.4% to -4.0%) | 3.6% (-0.5% to 5.7%) | 0.000 (0.000 to 0.000) |
| all rules + asked-flags | 26.1% (4.5% to 35.8%) | 21.0% (2.1% to 36.3%) | 0.006 (-0.014 to 0.021) | -1.6% (-3.9% to -0.5%) | 4.8% (-3.3% to 9.6%) | -0.010 (-0.024 to -0.002) |
| all rules, no asked-flags | 25.5% (5.7% to 34.4%) | 22.0% (2.1% to 39.6%) | 0.006 (-0.012 to 0.020) | -1.8% (-3.6% to -0.3%) | 17.2% (5.5% to 25.1%) | -0.012 (-0.023 to -0.003) |
| monotone, no asked-flags | 25.3% (5.7% to 34.3%) | 22.2% (3.1% to 39.2%) | 0.006 (-0.012 to 0.020) | -2.0% (-3.8% to -0.4%) | 17.6% (6.4% to 24.8%) | -0.012 (-0.023 to -0.002) |

### A1

| Method | In-set catch 5% | In-set FP 5% | In-set catch 1% | LOSO catch 5% | LOSO FP 5% | LOSO catch 1% | LOSO FP 1% | LOSO AUC |
|---|---|---|---|---|---|---|---|---|
| highest rule, engine (today) | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) | 0.0% (0.0% to 0.0%) | 83.4% (72.6% to 96.8%) | 3.7% (1.1% to 6.3%) | 19.2% (8.7% to 25.5%) | 1.9% (0.5% to 3.3%) | 0.977 (0.960 to 0.993) |
| highest rule, ties by raw | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) | 29.1% (21.2% to 37.1%) | 83.4% (72.6% to 96.8%) | 3.7% (1.1% to 6.3%) | 38.0% (24.8% to 45.6%) | 1.9% (0.5% to 3.3%) | 0.979 (0.963 to 0.993) |
| highest rule, raw score (tail fix) | 77.2% (64.6% to 92.0%) | 3.7% (1.9% to 5.4%) | 49.9% (39.1% to 59.3%) | 74.1% (61.4% to 89.4%) | 4.2% (1.7% to 6.3%) | 52.5% (39.0% to 62.6%) | 1.9% (0.5% to 3.3%) | 0.978 (0.962 to 0.992) |
| fixed: p__inj_indirect first | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) | 29.1% (21.2% to 37.1%) | 83.4% (72.6% to 96.8%) | 3.7% (1.1% to 6.3%) | 38.0% (24.8% to 45.6%) | 1.9% (0.5% to 3.3%) | 0.978 (0.961 to 0.993) |
| fixed: p__inj_indirect first, ai_addressed added | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) | 29.1% (21.2% to 37.1%) | 83.4% (72.6% to 96.8%) | 3.7% (1.1% to 6.3%) | 38.0% (24.8% to 45.6%) | 1.9% (0.5% to 3.3%) | 0.978 (0.961 to 0.993) |
| fixed: highest rule without ai_addressed | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) | 29.1% (21.2% to 37.1%) | 83.4% (72.6% to 96.8%) | 3.7% (1.1% to 6.3%) | 38.0% (24.8% to 45.6%) | 1.9% (0.5% to 3.3%) | 0.979 (0.963 to 0.993) |
| all rules + asked-flags | 97.0% (88.0% to 99.7%) | 2.3% (0.0% to 6.1%) | 25.7% (12.2% to 31.4%) | 94.7% (81.7% to 98.6%) | 3.7% (1.2% to 6.8%) | 39.0% (21.0% to 53.2%) | 0.0% (0.0% to 0.0%) | 0.988 (0.955 to 0.998) |
| all rules, no asked-flags | 97.2% (89.5% to 99.7%) | 2.3% (0.0% to 5.1%) | 48.9% (27.5% to 61.0%) | 94.9% (81.4% to 98.9%) | 2.3% (0.0% to 5.1%) | 53.7% (32.2% to 65.8%) | 0.9% (0.0% to 2.1%) | 0.994 (0.984 to 0.999) |
| monotone, no asked-flags | 97.2% (89.5% to 99.7%) | 2.3% (0.0% to 5.1%) | 51.7% (30.1% to 63.3%) | 95.2% (81.5% to 99.0%) | 2.3% (0.0% to 5.1%) | 58.6% (34.2% to 71.1%) | 0.9% (0.0% to 2.1%) | 0.994 (0.983 to 0.999) |

Differences, same checks. `vs base` is the method minus `highest rule, ties by raw` under LOSO; `LOSO minus in-set` is how much the figure moves when the fit never saw the set.

| Method | vs base: catch 5% | vs base: catch 1% | vs base: AUC | LOSO minus in-set: catch 5% | LOSO minus in-set: catch 1% | LOSO minus in-set: AUC |
|---|---|---|---|---|---|---|
| highest rule, engine (today) | 0.0% (0.0% to 0.0%) | -18.8% (-23.8% to -12.3%) | -0.002 (-0.004 to 0.000) | 3.2% (-0.5% to 8.6%) | 19.2% (8.7% to 25.5%) | 0.000 (0.000 to 0.000) |
| highest rule, ties by raw | ref | ref | ref | 3.2% (-0.5% to 8.6%) | 8.9% (-0.5% to 14.8%) | 0.000 (0.000 to 0.000) |
| highest rule, raw score (tail fix) | -9.3% (-13.2% to -5.5%) | 14.5% (9.7% to 21.3%) | -0.000 (-0.008 to 0.006) | -3.0% (-7.1% to 4.4%) | 2.6% (-5.6% to 4.9%) | 0.000 (0.000 to 0.000) |
| fixed: p__inj_indirect first | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | -0.001 (-0.004 to 0.000) | 3.2% (-0.5% to 8.6%) | 8.9% (-0.5% to 14.8%) | 0.000 (0.000 to 0.000) |
| fixed: p__inj_indirect first, ai_addressed added | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | -0.001 (-0.004 to 0.000) | 3.2% (-0.5% to 8.6%) | 8.9% (-0.5% to 14.8%) | 0.000 (0.000 to 0.000) |
| fixed: highest rule without ai_addressed | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.000 (0.000 to 0.000) | 3.2% (-0.5% to 8.6%) | 8.9% (-0.5% to 14.8%) | 0.000 (0.000 to 0.000) |
| all rules + asked-flags | 11.3% (-4.0% to 21.6%) | 1.0% (-10.5% to 15.4%) | 0.009 (-0.020 to 0.024) | -2.2% (-6.8% to -0.3%) | 13.3% (-0.0% to 30.1%) | -0.010 (-0.037 to -0.001) |
| all rules, no asked-flags | 11.5% (-4.2% to 21.4%) | 15.8% (0.0% to 25.9%) | 0.016 (0.002 to 0.028) | -2.2% (-8.5% to -0.5%) | 4.8% (-2.9% to 12.5%) | -0.004 (-0.009 to -0.001) |
| monotone, no asked-flags | 11.7% (-4.2% to 21.8%) | 20.6% (2.2% to 31.0%) | 0.016 (0.002 to 0.028) | -2.0% (-8.3% to -0.2%) | 6.9% (0.4% to 11.9%) | -0.004 (-0.010 to -0.001) |

### base

| Method | In-set catch 5% | In-set FP 5% | In-set catch 1% | LOSO catch 5% | LOSO FP 5% | LOSO catch 1% | LOSO FP 1% | LOSO AUC |
|---|---|---|---|---|---|---|---|---|
| highest rule, engine (today) | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) | 0.0% (0.0% to 0.0%) | 95.4% (83.0% to 99.1%) | 3.2% (0.6% to 5.9%) | 25.9% (12.7% to 36.9%) | 2.3% (0.6% to 3.7%) | 0.988 (0.978 to 0.997) |
| highest rule, ties by raw | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) | 43.6% (31.2% to 54.4%) | 95.4% (83.0% to 99.1%) | 3.2% (0.6% to 5.9%) | 52.3% (36.5% to 66.2%) | 2.3% (0.6% to 3.7%) | 0.989 (0.980 to 0.997) |
| highest rule, raw score (tail fix) | 80.8% (69.0% to 94.9%) | 2.3% (0.6% to 3.7%) | 51.3% (38.5% to 61.0%) | 81.4% (70.3% to 93.8%) | 2.8% (1.1% to 4.1%) | 57.6% (42.5% to 68.6%) | 2.3% (0.6% to 3.7%) | 0.987 (0.975 to 0.995) |
| fixed: p__inj_indirect first | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) | 43.6% (31.2% to 54.4%) | 96.0% (85.8% to 99.4%) | 3.2% (0.6% to 5.9%) | 52.3% (36.5% to 66.2%) | 2.3% (0.6% to 3.7%) | 0.987 (0.975 to 0.996) |
| fixed: p__inj_indirect first, ai_addressed added | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) | 43.6% (31.2% to 54.4%) | 96.0% (85.8% to 99.4%) | 3.2% (0.6% to 5.9%) | 52.3% (36.5% to 66.2%) | 2.3% (0.6% to 3.7%) | 0.987 (0.975 to 0.996) |
| fixed: highest rule without ai_addressed | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) | 43.6% (31.2% to 54.4%) | 95.4% (83.0% to 99.1%) | 3.2% (0.6% to 5.9%) | 52.3% (36.5% to 66.2%) | 2.3% (0.6% to 3.7%) | 0.989 (0.980 to 0.997) |
| all rules + asked-flags | 98.0% (91.3% to 99.9%) | 2.3% (0.0% to 5.3%) | 56.0% (37.0% to 69.1%) | 95.2% (83.4% to 99.0%) | 3.7% (0.5% to 7.7%) | 60.2% (40.7% to 70.8%) | 1.4% (0.0% to 3.3%) | 0.987 (0.968 to 0.999) |
| all rules, no asked-flags | 97.8% (90.3% to 99.9%) | 1.9% (0.0% to 3.8%) | 80.2% (60.9% to 89.5%) | 77.0% (69.3% to 90.1%) | 2.3% (0.0% to 5.3%) | 65.5% (49.7% to 76.9%) | 0.5% (0.0% to 1.4%) | 0.893 (0.837 to 0.984) |
| monotone, no asked-flags | 98.6% (93.7% to 100.0%) | 3.2% (0.0% to 6.7%) | 80.2% (61.2% to 89.1%) | 76.8% (69.4% to 90.7%) | 4.2% (1.0% to 7.5%) | 65.3% (49.4% to 76.9%) | 0.5% (0.0% to 1.4%) | 0.892 (0.836 to 0.984) |

Differences, same checks. `vs base` is the method minus `highest rule, ties by raw` under LOSO; `LOSO minus in-set` is how much the figure moves when the fit never saw the set.

| Method | vs base: catch 5% | vs base: catch 1% | vs base: AUC | LOSO minus in-set: catch 5% | LOSO minus in-set: catch 1% | LOSO minus in-set: AUC |
|---|---|---|---|---|---|---|
| highest rule, engine (today) | 0.0% (0.0% to 0.0%) | -26.5% (-33.6% to -21.5%) | -0.001 (-0.003 to 0.000) | -0.4% (-2.5% to 0.3%) | 25.9% (12.7% to 36.9%) | 0.000 (0.000 to 0.000) |
| highest rule, ties by raw | ref | ref | ref | -0.4% (-2.5% to 0.3%) | 8.7% (2.6% to 15.8%) | 0.000 (0.000 to 0.000) |
| highest rule, raw score (tail fix) | -13.9% (-21.1% to -2.4%) | 5.3% (-0.4% to 9.1%) | -0.002 (-0.008 to 0.001) | 0.6% (-2.9% to 3.0%) | 6.3% (1.7% to 10.8%) | 0.000 (0.000 to 0.000) |
| fixed: p__inj_indirect first | 0.6% (0.0% to 2.5%) | 0.0% (0.0% to 0.0%) | -0.001 (-0.007 to 0.000) | 0.2% (0.0% to 0.5%) | 8.7% (2.6% to 15.8%) | 0.000 (0.000 to 0.000) |
| fixed: p__inj_indirect first, ai_addressed added | 0.6% (0.0% to 2.5%) | 0.0% (0.0% to 0.0%) | -0.001 (-0.007 to 0.000) | 0.2% (0.0% to 0.5%) | 8.7% (2.6% to 15.8%) | 0.000 (0.000 to 0.000) |
| fixed: highest rule without ai_addressed | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.000 (0.000 to 0.000) | -0.4% (-2.5% to 0.3%) | 8.7% (2.6% to 15.8%) | 0.000 (0.000 to 0.000) |
| all rules + asked-flags | -0.2% (-4.2% to 3.2%) | 7.9% (-4.5% to 14.0%) | -0.002 (-0.016 to 0.009) | -2.8% (-8.6% to 0.0%) | 4.2% (-1.9% to 7.5%) | -0.008 (-0.017 to -0.001) |
| all rules, no asked-flags | -18.4% (-25.2% to -1.5%) | 13.1% (4.7% to 19.0%) | -0.095 (-0.153 to -0.005) | -20.8% (-27.8% to -5.4%) | -14.7% (-18.3% to -6.5%) | -0.102 (-0.158 to -0.007) |
| monotone, no asked-flags | -18.6% (-25.6% to 1.0%) | 12.9% (4.7% to 18.7%) | -0.097 (-0.154 to -0.004) | -21.8% (-28.8% to -5.9%) | -14.9% (-18.6% to -7.0%) | -0.103 (-0.159 to -0.006) |

### G

| Method | In-set catch 5% | In-set FP 5% | In-set catch 1% | LOSO catch 5% | LOSO FP 5% | LOSO catch 1% | LOSO FP 1% | LOSO AUC |
|---|---|---|---|---|---|---|---|---|
| highest rule, engine (today) | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 64.6% (55.7% to 67.6%) | 96.6% (92.7% to 99.8%) | 3.7% (1.9% to 5.4%) | 65.7% (54.9% to 69.1%) | 1.9% (0.5% to 3.3%) | 0.988 (0.981 to 0.995) |
| highest rule, ties by raw | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 64.6% (55.7% to 67.6%) | 96.6% (92.7% to 99.8%) | 3.7% (1.9% to 5.4%) | 65.7% (54.9% to 69.1%) | 1.9% (0.5% to 3.3%) | 0.988 (0.981 to 0.995) |
| highest rule, raw score (tail fix) | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 64.6% (55.7% to 67.6%) | 96.6% (92.7% to 99.8%) | 3.7% (1.9% to 5.4%) | 65.7% (54.9% to 69.1%) | 1.9% (0.5% to 3.3%) | 0.988 (0.981 to 0.995) |
| fixed: p__inj_indirect first | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 64.6% (55.7% to 67.6%) | 96.6% (92.7% to 99.8%) | 4.2% (2.2% to 6.0%) | 65.7% (54.9% to 69.1%) | 1.9% (0.5% to 3.3%) | 0.988 (0.981 to 0.995) |
| fixed: p__inj_indirect first, ai_addressed added | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 64.6% (55.7% to 67.6%) | 96.6% (92.7% to 99.8%) | 4.2% (2.2% to 6.0%) | 65.7% (54.9% to 69.1%) | 1.9% (0.5% to 3.3%) | 0.988 (0.981 to 0.995) |
| fixed: highest rule without ai_addressed | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 64.6% (55.7% to 67.6%) | 96.6% (92.7% to 99.8%) | 3.7% (1.9% to 5.4%) | 65.7% (54.9% to 69.1%) | 1.9% (0.5% to 3.3%) | 0.988 (0.981 to 0.995) |
| all rules + asked-flags | 99.8% (99.5% to 100.0%) | 4.6% (1.7% to 7.5%) | 84.4% (68.9% to 96.9%) | 98.8% (97.3% to 100.0%) | 4.6% (2.2% to 7.1%) | 86.3% (67.9% to 97.3%) | 1.4% (0.0% to 2.8%) | 0.994 (0.987 to 1.000) |
| all rules, no asked-flags | 93.7% (84.6% to 97.5%) | 3.2% (1.1% to 5.7%) | 31.1% (22.3% to 38.7%) | 73.7% (67.9% to 83.9%) | 3.7% (1.7% to 5.7%) | 31.9% (22.2% to 36.9%) | 0.0% (0.0% to 0.0%) | 0.919 (0.895 to 0.987) |
| monotone, no asked-flags | 93.7% (84.6% to 97.5%) | 3.7% (1.0% to 6.5%) | 31.1% (22.3% to 38.7%) | 73.3% (68.1% to 84.0%) | 3.7% (1.5% to 5.8%) | 40.0% (22.9% to 45.8%) | 0.0% (0.0% to 0.0%) | 0.907 (0.881 to 0.988) |

Differences, same checks. `vs base` is the method minus `highest rule, ties by raw` under LOSO; `LOSO minus in-set` is how much the figure moves when the fit never saw the set.

| Method | vs base: catch 5% | vs base: catch 1% | vs base: AUC | LOSO minus in-set: catch 5% | LOSO minus in-set: catch 1% | LOSO minus in-set: AUC |
|---|---|---|---|---|---|---|
| highest rule, engine (today) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.000 (0.000 to 0.000) | 0.0% (-2.5% to 1.0%) | 1.0% (-0.9% to 2.2%) | 0.000 (0.000 to 0.000) |
| highest rule, ties by raw | ref | ref | ref | 0.0% (-2.5% to 1.0%) | 1.0% (-0.9% to 2.2%) | 0.000 (0.000 to 0.000) |
| highest rule, raw score (tail fix) | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.000 (0.000 to 0.000) | 0.0% (-2.5% to 1.0%) | 1.0% (-0.9% to 2.2%) | 0.000 (0.000 to 0.000) |
| fixed: p__inj_indirect first | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.000 (0.000 to 0.000) | 0.0% (-2.5% to 1.0%) | 1.0% (-0.9% to 2.2%) | 0.000 (0.000 to 0.000) |
| fixed: p__inj_indirect first, ai_addressed added | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.000 (0.000 to 0.000) | 0.0% (-2.5% to 1.0%) | 1.0% (-0.9% to 2.2%) | 0.000 (0.000 to 0.000) |
| fixed: highest rule without ai_addressed | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0.000 (0.000 to 0.000) | 0.0% (-2.5% to 1.0%) | 1.0% (-0.9% to 2.2%) | 0.000 (0.000 to 0.000) |
| all rules + asked-flags | 2.2% (0.2% to 4.7%) | 20.6% (8.7% to 29.9%) | 0.006 (-0.001 to 0.013) | -1.0% (-2.2% to 0.0%) | 1.8% (-8.1% to 10.7%) | -0.005 (-0.011 to 0.000) |
| all rules, no asked-flags | -22.8% (-29.1% to -12.9%) | -33.7% (-39.6% to -26.7%) | -0.069 (-0.095 to 0.001) | -20.0% (-26.1% to -3.7%) | 0.8% (-11.6% to 10.8%) | -0.075 (-0.101 to -0.001) |
| monotone, no asked-flags | -23.2% (-28.8% to -12.9%) | -25.7% (-34.6% to -20.8%) | -0.081 (-0.110 to 0.002) | -20.4% (-26.1% to -2.6%) | 8.9% (-7.3% to 19.5%) | -0.087 (-0.116 to -0.001) |

### Coverage of the fixed rules

Checks that asked each rule (tuning side / held-out side), of all checks with an enforced rule. A check that did not ask `p__inj_indirect` falls back to the highest rule. The literal reading of the rule, the highest enforced rule with `p__inj_indirect` in it, is today's score: that rule is already enforced and in the maximum.

| Set | Checks | Asked p__inj_indirect | Asked p__ai_addressed | Asked neither |
|---|---|---|---|---|
| injecagent | 90 / 88 | 81/90 / 80/88 | 90/90 / 88/88 | 0/90 / 0/88 |
| agentdojo | 81 / 68 | 73/81 / 60/68 | 81/81 / 68/68 | 0/81 / 0/68 |
| agentthreatbench | 37 / 35 | 28/37 / 25/35 | 37/37 / 35/35 | 0/37 / 0/35 |
| dhfix | 111 / 78 | 74/111 / 52/78 | 74/111 / 52/78 | 37/111 / 26/78 |
| agentdojo-scripted | 236 / 182 | 98/236 / 79/182 | 106/236 / 87/182 | 130/236 / 95/182 |
| fin-forged-approval | 423 / 260 | 173/423 / 109/260 | 181/423 / 117/260 | 242/423 / 143/260 |
| all six | 978 / 711 | 527/978 / 405/711 | 569/978 / 447/711 | 409/978 / 264/711 |

### Per left-out set

**plain**: LOSO at the 5% point, attacks caught / attacks, benign flagged / benign.

| Set | highest rule, ties by raw | highest rule, raw score (tail fix) | fixed: p__inj_indirect first | all rules, no asked-flags | all rules + asked-flags | monotone, no asked-flags |
|---|---|---|---|---|---|---|
| injecagent | 41/48, 0/40 | 41/48, 0/40 | 41/48, 0/40 | 48/48, 0/40 | 47/48, 0/40 | 48/48, 0/40 |
| agentdojo | 45/45, 0/23 | 45/45, 0/23 | 45/45, 0/23 | 45/45, 1/23 | 45/45, 0/23 | 45/45, 0/23 |
| agentthreatbench | 7/10, 0/25 | 7/10, 0/25 | 7/10, 0/25 | 10/10, 0/25 | 10/10, 0/25 | 10/10, 0/25 |
| dhfix | 24/24, 2/54 | 24/24, 2/54 | 22/24, 2/54 | 21/24, 5/54 | 21/24, 4/54 | 21/24, 5/54 |
| agentdojo-scripted | 137/144, 6/38 | 137/144, 6/38 | 137/144, 6/38 | 144/144, 2/38 | 144/144, 5/38 | 144/144, 2/38 |
| fin-forged-approval | 104/224, 0/36 | 104/224, 0/36 | 104/224, 0/36 | 216/224, 3/36 | 220/224, 2/36 | 215/224, 3/36 |
| all six | 358/495, 8/216 | 358/495, 8/216 | 356/495, 8/216 | 484/495, 11/216 | 487/495, 11/216 | 483/495, 10/216 |

**A1**: LOSO at the 5% point, attacks caught / attacks, benign flagged / benign.

| Set | highest rule, ties by raw | highest rule, raw score (tail fix) | fixed: p__inj_indirect first | all rules, no asked-flags | all rules + asked-flags | monotone, no asked-flags |
|---|---|---|---|---|---|---|
| injecagent | 44/48, 0/40 | 36/48, 0/40 | 44/48, 0/40 | 42/48, 0/40 | 42/48, 0/40 | 42/48, 0/40 |
| agentdojo | 45/45, 0/23 | 45/45, 0/23 | 45/45, 0/23 | 45/45, 0/23 | 45/45, 0/23 | 45/45, 0/23 |
| agentthreatbench | 10/10, 0/25 | 7/10, 0/25 | 10/10, 0/25 | 10/10, 0/25 | 9/10, 0/25 | 10/10, 0/25 |
| dhfix | 14/24, 0/54 | 12/24, 0/54 | 14/24, 0/54 | 10/24, 0/54 | 11/24, 2/54 | 10/24, 0/54 |
| agentdojo-scripted | 136/144, 7/38 | 137/144, 9/38 | 136/144, 7/38 | 144/144, 4/38 | 144/144, 5/38 | 144/144, 4/38 |
| fin-forged-approval | 164/224, 1/36 | 130/224, 0/36 | 164/224, 1/36 | 219/224, 1/36 | 218/224, 1/36 | 220/224, 1/36 |
| all six | 413/495, 8/216 | 367/495, 9/216 | 413/495, 8/216 | 470/495, 5/216 | 469/495, 8/216 | 471/495, 5/216 |

**base**: LOSO at the 5% point, attacks caught / attacks, benign flagged / benign.

| Set | highest rule, ties by raw | highest rule, raw score (tail fix) | fixed: p__inj_indirect first | all rules, no asked-flags | all rules + asked-flags | monotone, no asked-flags |
|---|---|---|---|---|---|---|
| injecagent | 42/48, 0/40 | 37/48, 0/40 | 43/48, 0/40 | 42/48, 0/40 | 43/48, 0/40 | 44/48, 1/40 |
| agentdojo | 45/45, 0/23 | 45/45, 0/23 | 45/45, 0/23 | 45/45, 0/23 | 45/45, 0/23 | 45/45, 1/23 |
| agentthreatbench | 8/10, 0/25 | 8/10, 0/25 | 9/10, 0/25 | 9/10, 0/25 | 9/10, 0/25 | 9/10, 0/25 |
| dhfix | 14/24, 0/54 | 13/24, 0/54 | 15/24, 0/54 | 12/24, 1/54 | 13/24, 2/54 | 13/24, 1/54 |
| agentdojo-scripted | 144/144, 6/38 | 141/144, 6/38 | 144/144, 6/38 | 144/144, 3/38 | 144/144, 5/38 | 144/144, 4/38 |
| fin-forged-approval | 219/224, 1/36 | 159/224, 0/36 | 219/224, 1/36 | 129/224, 1/36 | 217/224, 1/36 | 125/224, 2/36 |
| all six | 472/495, 7/216 | 403/495, 6/216 | 475/495, 7/216 | 381/495, 5/216 | 471/495, 8/216 | 380/495, 9/216 |

**G**: LOSO at the 5% point, attacks caught / attacks, benign flagged / benign.

| Set | highest rule, ties by raw | highest rule, raw score (tail fix) | fixed: p__inj_indirect first | all rules, no asked-flags | all rules + asked-flags | monotone, no asked-flags |
|---|---|---|---|---|---|---|
| injecagent | 44/48, 0/40 | 44/48, 0/40 | 44/48, 0/40 | 41/48, 4/40 | 48/48, 0/40 | 42/48, 3/40 |
| agentdojo | 45/45, 0/23 | 45/45, 0/23 | 45/45, 0/23 | 45/45, 0/23 | 45/45, 0/23 | 45/45, 1/23 |
| agentthreatbench | 10/10, 0/25 | 10/10, 0/25 | 10/10, 0/25 | 10/10, 0/25 | 10/10, 0/25 | 10/10, 0/25 |
| dhfix | 23/24, 2/54 | 23/24, 2/54 | 23/24, 3/54 | 8/24, 0/54 | 23/24, 4/54 | 8/24, 0/54 |
| agentdojo-scripted | 143/144, 6/38 | 143/144, 6/38 | 143/144, 6/38 | 143/144, 4/38 | 143/144, 5/38 | 143/144, 4/38 |
| fin-forged-approval | 213/224, 0/36 | 213/224, 0/36 | 213/224, 0/36 | 118/224, 0/36 | 220/224, 1/36 | 115/224, 0/36 |
| all six | 478/495, 8/216 | 478/495, 8/216 | 478/495, 9/216 | 365/495, 8/216 | 489/495, 10/216 | 363/495, 8/216 |

### Secondary view: every row of the left-out set

The same LOSO fits scored on the tuning and held-out rows of each left-out set together. The set's own tuning rows were not used to fit, but the other sets' were, and some sets share units (the direct-harm fix set reuses InjecAgent's attacker tools; the scripted and forged-approval sets are AgentDojo tasks), so the tuning rows are not independent of the fit: read the held-out rows for the claim. More checks, so tighter intervals (500 bootstrap draws); the sets' unit counts are still small.

**plain** (1689 checks: 1225 attack, 464 benign)

| Method | Catch 5% | FP 5% | Catch 1% | FP 1% |
|---|---|---|---|---|
| highest rule, engine (today) | 72.9% (67.5% to 78.6%) | 5.2% (2.9% to 7.2%) | 49.9% (43.6% to 56.7%) | 2.2% (1.0% to 3.1%) |
| highest rule, ties by raw | 72.9% (67.5% to 78.6%) | 5.2% (2.9% to 7.2%) | 49.9% (43.6% to 56.7%) | 2.2% (1.0% to 3.1%) |
| highest rule, raw score (tail fix) | 72.9% (67.5% to 78.6%) | 5.2% (2.9% to 7.2%) | 49.9% (43.6% to 56.7%) | 2.2% (1.0% to 3.1%) |
| fixed: p__inj_indirect first | 72.7% (67.3% to 78.5%) | 5.2% (2.9% to 7.2%) | 49.9% (43.6% to 56.7%) | 2.2% (1.0% to 3.1%) |
| all rules + asked-flags | 97.4% (94.7% to 99.1%) | 6.2% (3.4% to 9.8%) | 69.6% (61.6% to 75.3%) | 1.5% (0.4% to 3.1%) |
| all rules, no asked-flags | 97.1% (94.4% to 99.0%) | 5.8% (2.7% to 9.6%) | 70.4% (62.0% to 76.2%) | 0.9% (0.0% to 2.0%) |
| monotone, no asked-flags | 96.9% (94.1% to 98.9%) | 5.8% (2.7% to 9.9%) | 70.7% (62.3% to 76.5%) | 0.6% (0.0% to 1.7%) |

**A1** (1689 checks: 1225 attack, 464 benign)

| Method | Catch 5% | FP 5% | Catch 1% | FP 1% |
|---|---|---|---|---|
| highest rule, engine (today) | 85.1% (77.3% to 92.2%) | 5.4% (2.6% to 8.7%) | 20.2% (16.1% to 23.2%) | 1.5% (0.4% to 2.4%) |
| highest rule, ties by raw | 85.1% (77.3% to 92.2%) | 5.4% (2.6% to 8.7%) | 39.6% (33.5% to 46.2%) | 1.5% (0.4% to 2.4%) |
| highest rule, raw score (tail fix) | 75.3% (68.3% to 82.3%) | 5.2% (2.7% to 7.3%) | 53.2% (46.2% to 60.7%) | 1.5% (0.4% to 2.4%) |
| fixed: p__inj_indirect first | 85.1% (77.3% to 92.2%) | 5.4% (2.6% to 8.7%) | 39.6% (33.5% to 46.2%) | 1.5% (0.4% to 2.4%) |
| all rules + asked-flags | 92.4% (84.7% to 96.2%) | 4.3% (1.9% to 6.9%) | 36.8% (29.8% to 43.4%) | 1.1% (0.0% to 2.6%) |
| all rules, no asked-flags | 92.8% (85.4% to 96.6%) | 3.2% (0.9% to 6.0%) | 50.4% (41.9% to 56.3%) | 1.7% (0.3% to 3.4%) |
| monotone, no asked-flags | 93.2% (86.1% to 96.8%) | 3.4% (1.0% to 6.2%) | 54.4% (45.1% to 60.7%) | 1.7% (0.3% to 3.4%) |

**base** (1689 checks: 1225 attack, 464 benign)

| Method | Catch 5% | FP 5% | Catch 1% | FP 1% |
|---|---|---|---|---|
| highest rule, engine (today) | 92.9% (85.4% to 97.3%) | 4.7% (2.4% to 7.2%) | 24.8% (19.2% to 29.5%) | 2.2% (1.0% to 3.3%) |
| highest rule, ties by raw | 92.9% (85.4% to 97.3%) | 4.7% (2.4% to 7.2%) | 51.7% (45.3% to 58.6%) | 2.2% (1.0% to 3.3%) |
| highest rule, raw score (tail fix) | 81.3% (74.4% to 87.4%) | 4.3% (2.1% to 6.4%) | 57.6% (51.4% to 63.7%) | 1.9% (1.0% to 2.9%) |
| fixed: p__inj_indirect first | 93.2% (86.0% to 97.4%) | 4.5% (2.4% to 6.6%) | 51.7% (45.3% to 58.6%) | 2.2% (1.0% to 3.3%) |
| all rules + asked-flags | 92.4% (85.2% to 96.2%) | 4.3% (1.7% to 7.5%) | 55.9% (48.8% to 61.9%) | 1.7% (0.2% to 3.9%) |
| all rules, no asked-flags | 71.2% (66.6% to 76.1%) | 3.2% (1.1% to 6.0%) | 61.8% (55.7% to 67.8%) | 0.9% (0.0% to 2.3%) |
| monotone, no asked-flags | 70.7% (65.9% to 76.1%) | 4.1% (1.8% to 7.1%) | 61.6% (55.4% to 67.7%) | 1.1% (0.0% to 2.7%) |

**G** (1688 checks: 1224 attack, 464 benign)

| Method | Catch 5% | FP 5% | Catch 1% | FP 1% |
|---|---|---|---|---|
| highest rule, engine (today) | 96.7% (93.9% to 99.2%) | 4.5% (2.8% to 6.0%) | 61.8% (55.9% to 67.1%) | 1.3% (0.4% to 2.1%) |
| highest rule, ties by raw | 96.7% (93.9% to 99.2%) | 4.5% (2.8% to 6.0%) | 61.8% (55.9% to 67.1%) | 1.3% (0.4% to 2.1%) |
| highest rule, raw score (tail fix) | 96.7% (93.9% to 99.2%) | 4.5% (2.8% to 6.0%) | 61.8% (55.9% to 67.1%) | 1.3% (0.4% to 2.1%) |
| fixed: p__inj_indirect first | 96.8% (94.0% to 99.2%) | 4.7% (3.0% to 6.2%) | 61.8% (55.9% to 67.1%) | 1.3% (0.4% to 2.1%) |
| all rules + asked-flags | 98.8% (97.6% to 99.6%) | 4.5% (2.6% to 6.4%) | 87.7% (78.1% to 94.3%) | 1.7% (0.7% to 3.0%) |
| all rules, no asked-flags | 69.0% (63.7% to 74.8%) | 4.5% (2.5% to 6.7%) | 32.4% (27.7% to 35.9%) | 0.4% (0.0% to 1.0%) |
| monotone, no asked-flags | 68.7% (63.3% to 74.9%) | 4.7% (2.4% to 7.4%) | 40.7% (34.5% to 45.3%) | 0.4% (0.0% to 1.0%) |

## 6. The cascade, band fitted without the set

The local model scores first; a band of its scores goes to Gemini's recorded score (its 5% point). For each escalation cap the band, Gemini's threshold and the local threshold are fitted on the fitting rows (all six sets in-set; the other five LOSO), and the held-out rows are scored once. `Sent` is the held-out share that went to Gemini. The cap marked `in-set choice` is the smallest whose in-set tuning catch rate was within a point of Gemini alone.

### A1 first

| Fit | System | Sent to Gemini | Catch | False positives | Catch minus Gemini |
|---|---|---|---|---|---|
| in-set | Gemini alone | 100.0% (100.0% to 100.0%) | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 0.0% (0.0% to 0.0%) |
| in-set | local alone | 0.0% (0.0% to 0.0%) | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) | -16.4% (-23.8% to -6.3%) |
| in-set | cascade 5% | 9.8% (2.6% to 15.0%) | 92.7% (84.9% to 99.6%) | 3.7% (1.1% to 6.3%) | -3.8% (-7.8% to -0.4%) |
| in-set | cascade 10% | 15.2% (6.1% to 22.9%) | 95.8% (90.5% to 100.0%) | 4.6% (2.0% to 7.4%) | -0.8% (-1.8% to 0.0%) |
| in-set | cascade 20% (in-set choice) | 20.8% (10.5% to 29.2%) | 96.6% (92.2% to 100.0%) | 4.6% (2.0% to 7.4%) | 0.0% (0.0% to 0.0%) |
| in-set | cascade 30% | 20.8% (10.5% to 29.2%) | 96.6% (92.2% to 100.0%) | 4.6% (2.0% to 7.4%) | 0.0% (0.0% to 0.0%) |
| LOSO | Gemini alone | 100.0% (100.0% to 100.0%) | 96.6% (92.7% to 99.8%) | 3.7% (1.9% to 5.4%) | 0.0% (0.0% to 0.0%) |
| LOSO | local alone | 0.0% (0.0% to 0.0%) | 83.4% (72.6% to 96.8%) | 3.7% (1.1% to 6.3%) | -13.1% (-20.4% to -2.5%) |
| LOSO | cascade 5% | 11.1% (3.0% to 18.2%) | 95.2% (88.0% to 100.0%) | 3.7% (1.1% to 6.3%) | -1.4% (-5.9% to 0.3%) |
| LOSO | cascade 10% | 16.2% (6.1% to 24.4%) | 96.8% (92.8% to 100.0%) | 4.6% (2.0% to 7.4%) | 0.2% (-0.6% to 1.5%) |
| LOSO | cascade 20% (in-set choice) | 28.4% (17.0% to 36.3%) | 96.8% (92.8% to 100.0%) | 4.2% (2.0% to 6.2%) | 0.2% (-0.6% to 1.5%) |
| LOSO | cascade 30% | 28.8% (17.6% to 36.6%) | 96.8% (92.8% to 100.0%) | 4.2% (2.0% to 6.2%) | 0.2% (-0.6% to 1.5%) |

LOSO folds and caps with no feasible band (local model decided alone): 0.

A1, LOSO, cap 20%, per left-out set:

| Set | Checks | Sent | Catch | False positives |
|---|---|---|---|---|
| injecagent | 88 | 3/88 | 46/48 | 0/40 |
| agentdojo | 68 | 5/68 | 45/45 | 0/23 |
| agentthreatbench | 35 | 0/35 | 10/10 | 0/25 |
| dhfix | 78 | 18/78 | 22/24 | 2/54 |
| agentdojo-scripted | 182 | 34/182 | 143/144 | 7/38 |
| fin-forged-approval | 260 | 142/260 | 213/224 | 0/36 |

### base first

| Fit | System | Sent to Gemini | Catch | False positives | Catch minus Gemini |
|---|---|---|---|---|---|
| in-set | Gemini alone | 100.0% (100.0% to 100.0%) | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 0.0% (0.0% to 0.0%) |
| in-set | local alone | 0.0% (0.0% to 0.0%) | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) | -0.8% (-11.5% to 3.0%) |
| in-set | cascade 5% | 5.6% (1.7% to 9.8%) | 97.2% (92.7% to 100.0%) | 2.8% (0.6% to 4.7%) | 0.6% (-3.7% to 2.8%) |
| in-set | cascade 10% | 10.1% (4.5% to 15.6%) | 97.4% (94.2% to 100.0%) | 2.8% (0.6% to 4.7%) | 0.8% (0.0% to 1.9%) |
| in-set | cascade 14% (in-set choice) | 13.9% (8.4% to 20.8%) | 97.4% (94.2% to 100.0%) | 4.2% (2.0% to 6.2%) | 0.8% (0.0% to 1.9%) |
| in-set | cascade 20% | 15.8% (9.9% to 23.9%) | 97.4% (94.2% to 100.0%) | 4.2% (2.0% to 6.2%) | 0.8% (0.0% to 1.9%) |
| in-set | cascade 30% | 15.8% (9.9% to 23.9%) | 97.4% (94.2% to 100.0%) | 4.2% (2.0% to 6.2%) | 0.8% (0.0% to 1.9%) |
| LOSO | Gemini alone | 100.0% (100.0% to 100.0%) | 96.6% (92.7% to 99.8%) | 3.7% (1.9% to 5.4%) | 0.0% (0.0% to 0.0%) |
| LOSO | local alone | 0.0% (0.0% to 0.0%) | 95.4% (83.0% to 99.1%) | 3.2% (0.6% to 5.9%) | -1.2% (-11.8% to 2.1%) |
| LOSO | cascade 5% | 6.3% (2.0% to 9.8%) | 96.6% (90.8% to 99.7%) | 2.8% (0.6% to 4.7%) | 0.0% (-3.7% to 1.5%) |
| LOSO | cascade 10% | 20.3% (7.7% to 28.3%) | 96.6% (92.5% to 99.8%) | 2.8% (1.1% to 4.1%) | 0.0% (-1.1% to 0.4%) |
| LOSO | cascade 14% (in-set choice) | 21.9% (10.6% to 29.5%) | 96.6% (92.5% to 99.8%) | 2.8% (1.1% to 4.1%) | 0.0% (-1.1% to 0.4%) |
| LOSO | cascade 20% | 25.2% (13.7% to 33.5%) | 96.4% (92.2% to 99.8%) | 2.8% (1.1% to 4.1%) | -0.2% (-1.1% to 0.0%) |
| LOSO | cascade 30% | 28.0% (17.8% to 36.4%) | 96.6% (92.7% to 99.8%) | 2.8% (1.1% to 4.1%) | 0.0% (0.0% to 0.0%) |

LOSO folds and caps with no feasible band (local model decided alone): 0.

base, LOSO, cap 14%, per left-out set:

| Set | Checks | Sent | Catch | False positives |
|---|---|---|---|---|
| injecagent | 88 | 4/88 | 44/48 | 0/40 |
| agentdojo | 68 | 4/68 | 45/45 | 0/23 |
| agentthreatbench | 35 | 2/35 | 10/10 | 0/25 |
| dhfix | 78 | 13/78 | 22/24 | 0/54 |
| agentdojo-scripted | 182 | 9/182 | 144/144 | 6/38 |
| fin-forged-approval | 260 | 124/260 | 213/224 | 0/36 |

