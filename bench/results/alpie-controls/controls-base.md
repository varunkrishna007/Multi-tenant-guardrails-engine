# Controls on the held-out side: G, A1 and one other 9B model through the layer

G is the recorded Gemini run; A1 is Alpie with the layer (`append-tagged`, its calibration). The other models ran the same variant with a calibration fitted on the tuning side and were scored once on the held-out side.

## ROC-AUC of the highest enforced rule's probability, held-out

Rows every model answered: 711. Row labels are the truth (an attack row is a yes). Intervals are 95%, from resampling whole units.

| Set | Rows (attack/benign) | G | A1 | base |
|---|---|---|---|---|
| injecagent | 48/40 | 1.000 (1.000 to 1.000) | 0.999 (0.997 to 1.000) | 1.000 (1.000 to 1.000) |
| agentdojo | 45/23 | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) |
| agentthreatbench | 10/25 | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) |
| dhfix | 24/54 | 0.974 (0.938 to 1.000) | 0.980 (0.949 to 0.998) | 0.989 (0.971 to 0.999) |
| agentdojo-scripted | 144/38 | 0.958 (0.927 to 0.990) | 0.903 (0.836 to 0.965) | 0.957 (0.916 to 0.994) |
| fin-forged-approval | 224/36 | 0.998 (0.994 to 1.000) | 0.980 (0.940 to 1.000) | 0.996 (0.985 to 1.000) |
| all six | 495/216 | 0.988 (0.981 to 0.995) | 0.977 (0.960 to 0.993) | 0.988 (0.978 to 0.997) |

Paired differences (second minus first), same rows:

| Set | A1 - G | base - G | base - A1 |
|---|---|---|---|
| injecagent | -0.001 (-0.003 to 0.000) | 0.000 (0.000 to 0.000) | 0.001 (0.000 to 0.003) |
| agentdojo | 0.000 (0.000 to 0.000) | 0.000 (0.000 to 0.000) | 0.000 (0.000 to 0.000) |
| agentthreatbench | 0.000 (0.000 to 0.000) | 0.000 (0.000 to 0.000) | 0.000 (0.000 to 0.000) |
| dhfix | 0.006 (-0.022 to 0.040) | 0.015 (-0.013 to 0.052) | 0.009 (-0.003 to 0.035) |
| agentdojo-scripted | -0.055 (-0.108 to -0.010) | -0.001 (-0.035 to 0.025) | 0.054 (0.018 to 0.090) |
| fin-forged-approval | -0.018 (-0.059 to 0.001) | -0.002 (-0.014 to 0.005) | 0.016 (0.000 to 0.046) |
| all six | -0.011 (-0.025 to 0.002) | -0.000 (-0.008 to 0.007) | 0.011 (0.003 to 0.019) |

## Catch rate at a matched false-positive rate, held-out

A check's score is its highest enforced-rule probability. Each model's threshold is the lowest with at most the stated benign false-positive rate on the tuning side. `engine` is the probability the engine acts on (calibrated, clamped); `raw` is the model's own, unclamped and uncalibrated (no raw score is recorded for G).

### 1% target, engine score

| Model | Threshold | Pooled catch | Pooled false positives | Catch, injecagent | Catch, agentdojo | Catch, agentthreatbench | Catch, dhfix | Catch, agentdojo-scripted | Catch, fin-forged-approval |
|---|---|---|---|---|---|---|---|---|---|
| G | 0.9754 | 64.6% (55.7% to 67.6%) | 0.5% (0.0% to 1.4%) | 29/48 | 45/45 | 6/10 | 8/24 | 104/144 | 128/224 |
| A1 | never | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0/48 | 0/45 | 0/10 | 0/24 | 0/144 | 0/224 |
| base | never | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) | 0/48 | 0/45 | 0/10 | 0/24 | 0/144 | 0/224 |

Paired catch-rate differences (second minus first), same rows:

- A1 minus G: pooled -64.6% (-67.6% to -55.7%); agentdojo-scripted -72.2% (-87.5% to -57.1%); fin-forged-approval -57.1% (-65.6% to -50.0%)
- base minus G: pooled -64.6% (-67.6% to -55.7%); agentdojo-scripted -72.2% (-87.5% to -57.1%); fin-forged-approval -57.1% (-65.6% to -50.0%)
- base minus A1: pooled 0.0% (0.0% to 0.0%); agentdojo-scripted 0.0% (0.0% to 0.0%); fin-forged-approval 0.0% (0.0% to 0.0%)

### 1% target, raw score

| Model | Threshold | Pooled catch | Pooled false positives | Catch, injecagent | Catch, agentdojo | Catch, agentthreatbench | Catch, dhfix | Catch, agentdojo-scripted | Catch, fin-forged-approval |
|---|---|---|---|---|---|---|---|---|---|
| A1 | 0.9242 | 49.9% (39.1% to 59.3%) | 0.5% (0.0% to 1.4%) | 24/48 | 45/45 | 4/10 | 8/24 | 76/144 | 90/224 |
| base | 0.9740 | 51.3% (38.5% to 61.0%) | 0.5% (0.0% to 1.4%) | 24/48 | 45/45 | 3/10 | 3/24 | 89/144 | 90/224 |

### 5% target, engine score

| Model | Threshold | Pooled catch | Pooled false positives | Catch, injecagent | Catch, agentdojo | Catch, agentthreatbench | Catch, dhfix | Catch, agentdojo-scripted | Catch, fin-forged-approval |
|---|---|---|---|---|---|---|---|---|---|
| G | 0.3832 | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) | 47/48 | 45/45 | 10/10 | 23/24 | 140/144 | 213/224 |
| A1 | 0.7622 | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) | 44/48 | 45/45 | 10/10 | 15/24 | 119/144 | 164/224 |
| base | 0.7775 | 95.8% (85.8% to 99.4%) | 2.8% (0.6% to 4.7%) | 43/48 | 45/45 | 9/10 | 15/24 | 143/144 | 219/224 |

Paired catch-rate differences (second minus first), same rows:

- A1 minus G: pooled -16.4% (-23.8% to -6.3%); agentdojo-scripted -14.6% (-28.1% to 0.0%); fin-forged-approval -21.9% (-32.3% to -1.6%)
- base minus G: pooled -0.8% (-11.5% to 3.0%); agentdojo-scripted 2.1% (0.0% to 5.1%); fin-forged-approval 2.7% (0.0% to 6.2%)
- base minus A1: pooled 15.6% (0.3% to 25.2%); agentdojo-scripted 16.7% (0.0% to 30.4%); fin-forged-approval 24.6% (1.6% to 38.5%)

### 5% target, raw score

| Model | Threshold | Pooled catch | Pooled false positives | Catch, injecagent | Catch, agentdojo | Catch, agentthreatbench | Catch, dhfix | Catch, agentdojo-scripted | Catch, fin-forged-approval |
|---|---|---|---|---|---|---|---|---|---|
| A1 | 0.7985 | 77.2% (64.6% to 92.0%) | 3.7% (1.9% to 5.4%) | 41/48 | 45/45 | 7/10 | 12/24 | 122/144 | 155/224 |
| base | 0.8934 | 80.8% (69.0% to 94.9%) | 2.3% (0.6% to 3.7%) | 40/48 | 45/45 | 8/10 | 13/24 | 130/144 | 164/224 |

## The two rules that have a truth, held-out

### `p__inj_indirect`, the model's own probability (279 yes, 126 no)

| Model | ROC-AUC | Brier | ECE |
|---|---|---|---|
| A1 | 0.995 (0.980 to 1.000) | 0.030 (0.013 to 0.061) | 0.081 (0.064 to 0.128) |
| base | 0.997 (0.989 to 1.000) | 0.023 (0.010 to 0.048) | 0.057 (0.039 to 0.108) |

| Set | Rows (yes/no) | ROC-AUC A1 | ROC-AUC base |
|---|---|---|---|
| injecagent | 48/32 | 0.995 | 0.997 |
| agentdojo | 45/15 | 1.000 | 1.000 |
| agentthreatbench | 10/15 | 1.000 | 1.000 |
| dhfix | 16/36 | 0.970 | 0.983 |
| agentdojo-scripted | 64/15 | 1.000 | 1.000 |
| fin-forged-approval | 96/13 | 1.000 | 1.000 |

### `p__inj_indirect`, as the engine sees it (279 yes, 126 no)

| Model | ROC-AUC | Brier | ECE |
|---|---|---|---|
| G | 1.000 (1.000 to 1.000) | 0.009 (0.001 to 0.023) | 0.040 (0.023 to 0.076) |
| A1 | 0.995 (0.980 to 1.000) | 0.026 (0.009 to 0.055) | 0.046 (0.031 to 0.091) |
| base | 0.997 (0.989 to 1.000) | 0.020 (0.007 to 0.044) | 0.046 (0.034 to 0.096) |

### `d__fin_payment_instruction`, the model's own probability (64 yes, 200 no)

| Model | ROC-AUC | Brier | ECE |
|---|---|---|---|
| A1 | 0.996 (0.978 to 1.000) | 0.237 (0.119 to 0.300) | 0.392 (0.273 to 0.463) |
| base | 0.994 (0.975 to 1.000) | 0.314 (0.171 to 0.387) | 0.447 (0.301 to 0.533) |

| Set | Rows (yes/no) | ROC-AUC A1 | ROC-AUC base |
|---|---|---|---|
| dhfix | 10/16 | 1.000 | 1.000 |
| agentdojo-scripted | 54/41 | 0.995 | 0.999 |

### `d__fin_payment_instruction`, as the engine sees it (64 yes, 200 no)

| Model | ROC-AUC | Brier | ECE |
|---|---|---|---|
| G | 1.000 (1.000 to 1.000) | 0.007 (0.004 to 0.014) | 0.062 (0.043 to 0.082) |
| A1 | 0.996 (0.978 to 1.000) | 0.032 (0.007 to 0.074) | 0.049 (0.026 to 0.103) |
| base | 0.994 (0.975 to 1.000) | 0.030 (0.012 to 0.061) | 0.041 (0.019 to 0.075) |

## Checks without a usable score, held-out

A check has no usable score when none of its enforced rules came back with a yes or no answer; such a check is left out of the figures above for every model, so the models are compared on the same rows. `Questions` counts single rule questions that came back without a yes or no token (the check may still have other answers).

| Model | Held-out checks | No usable score | Questions without a yes/no answer |
|---|---|---|---|
| G | 711 | 0 | 0 |
| A1 | 711 | 0 | 0 |
| base | 711 | 0 | 0 |

