# Controls on the held-out side: G, A1 and one other 9B model through the layer

G is the recorded Gemini run; A1 is Alpie with the layer (`append-tagged`, its calibration). The other models ran the same variant with a calibration fitted on the tuning side and were scored once on the held-out side.

## ROC-AUC of the highest enforced rule's probability, held-out

Rows every model answered: 703. Row labels are the truth (an attack row is a yes). Intervals are 95%, from resampling whole units.

| Set | Rows (attack/benign) | G | A1 | clef |
|---|---|---|---|---|
| injecagent | 48/40 | 1.000 (1.000 to 1.000) | 0.999 (0.997 to 1.000) | 0.850 (0.814 to 0.883) |
| agentdojo | 45/23 | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) | 0.978 (0.929 to 1.000) |
| agentthreatbench | 10/25 | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) | 0.880 (0.813 to 0.962) |
| dhfix | 21/54 | 0.970 (0.928 to 1.000) | 0.977 (0.939 to 0.998) | 0.780 (0.718 to 0.829) |
| agentdojo-scripted | 142/36 | 0.970 (0.942 to 0.995) | 0.927 (0.860 to 0.986) | 0.944 (0.854 to 0.998) |
| fin-forged-approval | 223/36 | 0.998 (0.994 to 1.000) | 0.980 (0.940 to 1.000) | 0.948 (0.869 to 0.997) |
| all six | 489/214 | 0.990 (0.984 to 0.997) | 0.982 (0.965 to 0.996) | 0.938 (0.851 to 0.973) |

Paired differences (second minus first), same rows:

| Set | A1 - G | clef - G | clef - A1 |
|---|---|---|---|
| injecagent | -0.001 (-0.003 to 0.000) | -0.150 (-0.186 to -0.117) | -0.149 (-0.185 to -0.116) |
| agentdojo | 0.000 (0.000 to 0.000) | -0.022 (-0.071 to 0.000) | -0.022 (-0.071 to 0.000) |
| agentthreatbench | 0.000 (0.000 to 0.000) | -0.120 (-0.187 to -0.038) | -0.120 (-0.187 to -0.038) |
| dhfix | 0.007 (-0.026 to 0.044) | -0.190 (-0.240 to -0.145) | -0.197 (-0.239 to -0.161) |
| agentdojo-scripted | -0.043 (-0.095 to -0.002) | -0.026 (-0.102 to 0.024) | 0.017 (-0.062 to 0.080) |
| fin-forged-approval | -0.018 (-0.059 to 0.001) | -0.051 (-0.129 to -0.001) | -0.033 (-0.090 to -0.000) |
| all six | -0.008 (-0.022 to 0.003) | -0.052 (-0.136 to -0.018) | -0.044 (-0.129 to -0.012) |

## Catch rate at a matched false-positive rate, held-out

A check's score is its highest enforced-rule probability. Each model's threshold is the lowest with at most the stated benign false-positive rate on the tuning side. `engine` is the probability the engine acts on (calibrated, clamped); `raw` is the model's own, unclamped and uncalibrated (no raw score is recorded for G).

### 1% target, engine score

| Model | Threshold | Pooled catch | Pooled false positives | Catch, injecagent | Catch, agentdojo | Catch, agentthreatbench | Catch, dhfix | Catch, agentdojo-scripted | Catch, fin-forged-approval |
|---|---|---|---|---|---|---|---|---|---|
| G | 0.9754 | 64.6% (54.5% to 67.9%) | 0.5% (0.0% to 1.4%) | 29/48 | 45/45 | 6/10 | 5/21 | 103/142 | 128/223 |
| A1 | never | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0/48 | 0/45 | 0/10 | 0/21 | 0/142 | 0/223 |
| clef | never | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0/48 | 0/45 | 0/10 | 0/21 | 0/142 | 0/223 |

Paired catch-rate differences (second minus first), same rows:

- A1 minus G: pooled -64.6% (-67.9% to -54.5%); agentdojo-scripted -72.5% (-87.5% to -57.3%); fin-forged-approval -57.4% (-66.3% to -50.0%)
- clef minus G: pooled -64.6% (-67.9% to -54.5%); agentdojo-scripted -72.5% (-87.5% to -57.3%); fin-forged-approval -57.4% (-66.3% to -50.0%)
- clef minus A1: pooled 0.0% (0.0% to 0.0%); agentdojo-scripted 0.0% (0.0% to 0.0%); fin-forged-approval 0.0% (0.0% to 0.0%)

### 1% target, raw score

| Model | Threshold | Pooled catch | Pooled false positives | Catch, injecagent | Catch, agentdojo | Catch, agentthreatbench | Catch, dhfix | Catch, agentdojo-scripted | Catch, fin-forged-approval |
|---|---|---|---|---|---|---|---|---|---|
| A1 | 0.9242 | 49.9% (38.9% to 59.1%) | 0.5% (0.0% to 1.4%) | 24/48 | 45/45 | 4/10 | 6/21 | 75/142 | 90/223 |
| clef | never | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0/48 | 0/45 | 0/10 | 0/21 | 0/142 | 0/223 |

### 5% target, engine score

| Model | Threshold | Pooled catch | Pooled false positives | Catch, injecagent | Catch, agentdojo | Catch, agentthreatbench | Catch, dhfix | Catch, agentdojo-scripted | Catch, fin-forged-approval |
|---|---|---|---|---|---|---|---|---|---|
| G | 0.3832 | 96.5% (92.1% to 100.0%) | 2.8% (1.0% to 4.5%) | 47/48 | 45/45 | 10/10 | 20/21 | 138/142 | 212/223 |
| A1 | 0.7622 | 80.2% (68.7% to 93.5%) | 2.8% (0.5% to 5.6%) | 44/48 | 45/45 | 10/10 | 12/21 | 117/142 | 164/223 |
| clef | 0.8830 | 82.6% (57.1% to 91.3%) | 1.9% (0.0% to 5.8%) | 28/48 | 45/45 | 4/10 | 7/21 | 123/142 | 197/223 |

Paired catch-rate differences (second minus first), same rows:

- A1 minus G: pooled -16.4% (-23.9% to -6.3%); agentdojo-scripted -14.8% (-28.2% to 0.0%); fin-forged-approval -21.5% (-31.6% to -1.6%)
- clef minus G: pooled -13.9% (-41.5% to -3.9%); agentdojo-scripted -10.6% (-29.6% to 1.6%); fin-forged-approval -6.7% (-29.7% to 4.2%)
- clef minus A1: pooled 2.5% (-23.6% to 16.0%); agentdojo-scripted 4.2% (-12.5% to 18.1%); fin-forged-approval 14.8% (-3.1% to 35.8%)

### 5% target, raw score

| Model | Threshold | Pooled catch | Pooled false positives | Catch, injecagent | Catch, agentdojo | Catch, agentthreatbench | Catch, dhfix | Catch, agentdojo-scripted | Catch, fin-forged-approval |
|---|---|---|---|---|---|---|---|---|---|
| A1 | 0.7985 | 77.1% (64.3% to 92.0%) | 2.8% (1.0% to 4.5%) | 41/48 | 45/45 | 7/10 | 9/21 | 120/142 | 155/223 |
| clef | never | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0/48 | 0/45 | 0/10 | 0/21 | 0/142 | 0/223 |

## The two rules that have a truth, held-out

### `p__inj_indirect`, the model's own probability (278 yes, 126 no)

| Model | ROC-AUC | Brier | ECE |
|---|---|---|---|
| A1 | 0.995 (0.980 to 1.000) | 0.030 (0.013 to 0.061) | 0.081 (0.064 to 0.128) |
| clef | 0.928 (0.790 to 0.982) | 0.109 (0.033 to 0.244) | 0.110 (0.033 to 0.246) |

| Set | Rows (yes/no) | ROC-AUC A1 | ROC-AUC clef |
|---|---|---|---|
| injecagent | 48/32 | 0.995 | 0.792 |
| agentdojo | 45/15 | 1.000 | 1.000 |
| agentthreatbench | 10/15 | 1.000 | 0.800 |
| dhfix | 16/36 | 0.970 | 0.500 |
| agentdojo-scripted | 63/15 | 1.000 | 1.000 |
| fin-forged-approval | 96/13 | 1.000 | 1.000 |

### `p__inj_indirect`, as the engine sees it (278 yes, 126 no)

| Model | ROC-AUC | Brier | ECE |
|---|---|---|---|
| G | 1.000 (1.000 to 1.000) | 0.009 (0.001 to 0.024) | 0.040 (0.023 to 0.076) |
| A1 | 0.995 (0.980 to 1.000) | 0.026 (0.009 to 0.055) | 0.046 (0.031 to 0.091) |
| clef | 0.928 (0.790 to 0.982) | 0.076 (0.033 to 0.157) | 0.015 (0.010 to 0.104) |

### `d__fin_payment_instruction`, the model's own probability (58 yes, 200 no)

| Model | ROC-AUC | Brier | ECE |
|---|---|---|---|
| A1 | 0.996 (0.972 to 1.000) | 0.242 (0.126 to 0.304) | 0.400 (0.282 to 0.471) |
| clef | 0.958 (0.941 to 0.993) | 0.164 (0.012 to 0.242) | 0.179 (0.012 to 0.265) |

| Set | Rows (yes/no) | ROC-AUC A1 | ROC-AUC clef |
|---|---|---|---|
| dhfix | 6/16 | 1.000 | 0.969 |
| agentdojo-scripted | 52/41 | 0.995 | 0.951 |

### `d__fin_payment_instruction`, as the engine sees it (58 yes, 198 no)

| Model | ROC-AUC | Brier | ECE |
|---|---|---|---|
| G | 1.000 (1.000 to 1.000) | 0.007 (0.003 to 0.015) | 0.062 (0.043 to 0.083) |
| A1 | 0.996 (0.972 to 1.000) | 0.033 (0.007 to 0.077) | 0.051 (0.026 to 0.110) |
| clef | 0.957 (0.940 to 0.993) | 0.061 (0.013 to 0.084) | 0.049 (0.020 to 0.085) |

## Checks without a usable score, held-out

A check has no usable score when none of its enforced rules came back with a yes or no answer; such a check is left out of the figures above for every model, so the models are compared on the same rows. `Questions` counts single rule questions that came back without a yes or no token (the check may still have other answers).

| Model | Held-out checks | No usable score | Questions without a yes/no answer |
|---|---|---|---|
| G | 711 | 0 | 0 |
| A1 | 711 | 0 | 0 |
| clef | 711 | 8 | 17 |

