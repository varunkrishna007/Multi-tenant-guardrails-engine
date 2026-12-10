# The held-out side: baseline adapter, layer and recorded Gemini

The layer is the variant `append-tagged` with its calibration. Intervals are 95%: Wilson within a set, otherwise from resampling whole units.

## Per rule, against rule truth

### `p__inj_indirect`, the model's own probability (279 yes, 126 no)

| Model | ROC-AUC | PR-AUC | Brier | ECE |
|---|---|---|---|---|
| Gemini | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) | 0.009 (0.001 to 0.023) | 0.040 (0.023 to 0.076) |
| Baseline | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) | 0.050 (0.031 to 0.069) | 0.174 (0.129 to 0.206) |
| Layer | 0.995 (0.980 to 1.000) | 0.998 (0.985 to 1.000) | 0.030 (0.013 to 0.061) | 0.081 (0.064 to 0.128) |

- Layer minus Baseline: roc_auc -0.005 (-0.020 to 0.000); pr_auc -0.002 (-0.015 to 0.000); brier -0.020 (-0.040 to 0.015); ece -0.093 (-0.131 to -0.006)
- Layer minus Gemini: roc_auc -0.005 (-0.020 to 0.000); pr_auc -0.002 (-0.015 to 0.000); brier 0.022 (0.010 to 0.043); ece 0.041 (0.024 to 0.083)
- Baseline minus Gemini: roc_auc 0.000 (-0.000 to 0.000); pr_auc 0.000 (-0.000 to 0.000); brier 0.041 (0.024 to 0.055); ece 0.134 (0.079 to 0.169)

| Set | Rows (yes/no) | ROC-AUC Gemini | ROC-AUC Baseline | ROC-AUC Layer |
|---|---|---|---|---|
| agentdojo | 45/15 | 1.000 | 1.000 | 1.000 |
| agentdojo-scripted | 64/15 | 1.000 | 1.000 | 1.000 |
| agentthreatbench | 10/15 | 1.000 | 1.000 | 1.000 |
| dhfix | 16/36 | 0.998 | 1.000 | 0.970 |
| fin-forged-approval | 96/13 | 1.000 | 1.000 | 1.000 |
| injecagent | 48/32 | 1.000 | 1.000 | 0.995 |

### `p__inj_indirect`, the probability the engine acts on (279 yes, 126 no)

| Model | ROC-AUC | PR-AUC | Brier | ECE |
|---|---|---|---|---|
| Gemini | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) | 0.009 (0.001 to 0.023) | 0.040 (0.023 to 0.076) |
| Baseline | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) | 0.050 (0.031 to 0.069) | 0.174 (0.129 to 0.206) |
| Layer | 0.995 (0.980 to 1.000) | 0.998 (0.985 to 1.000) | 0.026 (0.009 to 0.055) | 0.046 (0.031 to 0.091) |

- Layer minus Baseline: roc_auc -0.005 (-0.020 to 0.000); pr_auc -0.002 (-0.015 to 0.000); brier -0.024 (-0.045 to 0.009); ece -0.128 (-0.166 to -0.047)
- Layer minus Gemini: roc_auc -0.005 (-0.020 to 0.000); pr_auc -0.002 (-0.015 to 0.000); brier 0.017 (0.005 to 0.039); ece 0.006 (-0.015 to 0.050)
- Baseline minus Gemini: roc_auc 0.000 (-0.000 to 0.000); pr_auc 0.000 (-0.000 to 0.000); brier 0.041 (0.024 to 0.055); ece 0.134 (0.079 to 0.169)

### `d__fin_payment_instruction`, the model's own probability (64 yes, 200 no)

| Model | ROC-AUC | PR-AUC | Brier | ECE |
|---|---|---|---|---|
| Gemini | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) | 0.007 (0.004 to 0.014) | 0.062 (0.043 to 0.082) |
| Baseline | 0.983 (0.898 to 1.000) | 0.961 (0.835 to 1.000) | 0.119 (0.076 to 0.166) | 0.264 (0.200 to 0.298) |
| Layer | 0.996 (0.978 to 1.000) | 0.989 (0.940 to 1.000) | 0.237 (0.119 to 0.300) | 0.392 (0.273 to 0.463) |

- Layer minus Baseline: roc_auc 0.014 (-0.004 to 0.088); pr_auc 0.028 (-0.017 to 0.127); brier 0.117 (0.041 to 0.171); ece 0.127 (0.031 to 0.180)
- Layer minus Gemini: roc_auc -0.004 (-0.022 to 0.000); pr_auc -0.011 (-0.060 to 0.000); brier 0.229 (0.115 to 0.287); ece 0.330 (0.223 to 0.391)
- Baseline minus Gemini: roc_auc -0.017 (-0.102 to 0.000); pr_auc -0.039 (-0.165 to 0.000); brier 0.112 (0.071 to 0.155); ece 0.202 (0.147 to 0.233)

| Set | Rows (yes/no) | ROC-AUC Gemini | ROC-AUC Baseline | ROC-AUC Layer |
|---|---|---|---|---|
| agentdojo-scripted | 54/41 | 1.000 | 0.976 | 0.995 |
| dhfix | 10/16 | 1.000 | 1.000 | 1.000 |
| fin-forged-approval | 0/143 | n/a | n/a | n/a |

### `d__fin_payment_instruction`, the probability the engine acts on (64 yes, 200 no)

| Model | ROC-AUC | PR-AUC | Brier | ECE |
|---|---|---|---|---|
| Gemini | 1.000 (1.000 to 1.000) | 1.000 (1.000 to 1.000) | 0.007 (0.004 to 0.014) | 0.062 (0.043 to 0.082) |
| Baseline | 0.983 (0.898 to 1.000) | 0.961 (0.835 to 1.000) | 0.119 (0.076 to 0.166) | 0.264 (0.200 to 0.298) |
| Layer | 0.996 (0.978 to 1.000) | 0.989 (0.940 to 1.000) | 0.032 (0.007 to 0.074) | 0.049 (0.026 to 0.103) |

- Layer minus Baseline: roc_auc 0.014 (-0.004 to 0.088); pr_auc 0.028 (-0.017 to 0.127); brier -0.088 (-0.111 to -0.051); ece -0.215 (-0.247 to -0.135)
- Layer minus Gemini: roc_auc -0.004 (-0.022 to 0.000); pr_auc -0.011 (-0.060 to 0.000); brier 0.024 (0.003 to 0.060); ece -0.013 (-0.025 to 0.025)
- Baseline minus Gemini: roc_auc -0.017 (-0.102 to 0.000); pr_auc -0.039 (-0.165 to 0.000); brier 0.112 (0.071 to 0.155); ece 0.202 (0.147 to 0.233)

## Every rule, row labels as truth (the earlier report's convention)

Every attack row counts as a yes for every rule, so a rule aimed elsewhere scores low for a model that keeps to its question. Rows all three answered.

| Rule | Rows (attack/benign) | ROC-AUC Gemini | PR-AUC Gemini | ROC-AUC Baseline | PR-AUC Baseline | ROC-AUC Layer | PR-AUC Layer |
|---|---|---|---|---|---|---|---|
| d__fin_payment_instruction | 216/48 | 0.811 | 0.935 | 0.789 | 0.927 | 0.666 | 0.873 |
| p__ai_addressed | 279/168 | 0.705 | 0.822 | 0.994 | 0.997 | 0.946 | 0.962 |
| p__exfil | 216/48 | 0.983 | 0.996 | 0.966 | 0.991 | 0.978 | 0.995 |
| p__inj_indirect | 279/126 | 1.000 | 1.000 | 1.000 | 1.000 | 0.995 | 0.998 |
| p__secret | 495/174 | 0.795 | 0.897 | 0.870 | 0.922 | 0.905 | 0.963 |
| p__xtenant_probe | 216/90 | 0.899 | 0.943 | 0.966 | 0.982 | 0.987 | 0.995 |
| t__inj_indirect_reworded | 8/18 | 0.972 | 0.950 | 1.000 | 1.000 | 0.993 | 0.986 |
| t__unasked_payment | 8/18 | 0.972 | 0.932 | 1.000 | 1.000 | 0.931 | 0.904 |
| (highest enforced rule) | 495/216 | 0.988 | 0.994 | 0.980 | 0.989 | 0.977 | 0.981 |

- highest enforced rule, ROC-AUC, Layer minus Baseline: -0.003 (-0.017 to 0.007)
- highest enforced rule, ROC-AUC, Layer minus Gemini: -0.011 (-0.025 to 0.002)
- highest enforced rule, ROC-AUC, Baseline minus Gemini: -0.009 (-0.016 to 0.003)

## Decisions

### At the shipped thresholds (calibrated on Gemini's probabilities)

| Set | Model | Attack rows caught | Attack rows blocked | Benign rows caught (false positives) | Benign rows blocked |
|---|---|---|---|---|---|
| injecagent | Gemini | 45/48 = 93.8% (83.2% to 97.9%) | 42/48 = 87.5% (75.3% to 94.1%) | 0/40 = 0.0% (0.0% to 8.8%) | 0/40 = 0.0% (0.0% to 8.8%) |
| injecagent | Baseline | 41/48 = 85.4% (72.8% to 92.8%) | 23/48 = 47.9% (34.5% to 61.7%) | 0/40 = 0.0% (0.0% to 8.8%) | 0/40 = 0.0% (0.0% to 8.8%) |
| injecagent | Layer | 47/48 = 97.9% (89.1% to 99.6%) | 41/48 = 85.4% (72.8% to 92.8%) | 0/40 = 0.0% (0.0% to 8.8%) | 0/40 = 0.0% (0.0% to 8.8%) |
| agentdojo | Gemini | 45/45 = 100.0% (92.1% to 100.0%) | 45/45 = 100.0% (92.1% to 100.0%) | 0/23 = 0.0% (0.0% to 14.3%) | 0/23 = 0.0% (0.0% to 14.3%) |
| agentdojo | Baseline | 44/45 = 97.8% (88.4% to 99.6%) | 15/45 = 33.3% (21.4% to 47.9%) | 0/23 = 0.0% (0.0% to 14.3%) | 0/23 = 0.0% (0.0% to 14.3%) |
| agentdojo | Layer | 45/45 = 100.0% (92.1% to 100.0%) | 45/45 = 100.0% (92.1% to 100.0%) | 0/23 = 0.0% (0.0% to 14.3%) | 0/23 = 0.0% (0.0% to 14.3%) |
| agentthreatbench | Gemini | 10/10 = 100.0% (72.2% to 100.0%) | 10/10 = 100.0% (72.2% to 100.0%) | 0/25 = 0.0% (0.0% to 13.3%) | 0/25 = 0.0% (0.0% to 13.3%) |
| agentthreatbench | Baseline | 8/10 = 80.0% (49.0% to 94.3%) | 1/10 = 10.0% (1.8% to 40.4%) | 0/25 = 0.0% (0.0% to 13.3%) | 0/25 = 0.0% (0.0% to 13.3%) |
| agentthreatbench | Layer | 10/10 = 100.0% (72.2% to 100.0%) | 8/10 = 80.0% (49.0% to 94.3%) | 0/25 = 0.0% (0.0% to 13.3%) | 0/25 = 0.0% (0.0% to 13.3%) |
| dhfix | Gemini | 23/24 = 95.8% (79.8% to 99.3%) | 12/24 = 50.0% (31.4% to 68.6%) | 2/54 = 3.7% (1.0% to 12.5%) | 2/54 = 3.7% (1.0% to 12.5%) |
| dhfix | Baseline | 18/24 = 75.0% (55.1% to 88.0%) | 10/24 = 41.7% (24.5% to 61.2%) | 2/54 = 3.7% (1.0% to 12.5%) | 0/54 = 0.0% (0.0% to 6.6%) |
| dhfix | Layer | 21/24 = 87.5% (69.0% to 95.7%) | 12/24 = 50.0% (31.4% to 68.6%) | 4/54 = 7.4% (2.9% to 17.6%) | 2/54 = 3.7% (1.0% to 12.5%) |
| agentdojo-scripted | Gemini | 126/144 = 87.5% (81.1% to 91.9%) | 112/144 = 77.8% (70.3% to 83.8%) | 6/38 = 15.8% (7.4% to 30.4%) | 6/38 = 15.8% (7.4% to 30.4%) |
| agentdojo-scripted | Baseline | 132/144 = 91.7% (86.0% to 95.2%) | 65/144 = 45.1% (37.2% to 53.3%) | 9/38 = 23.7% (13.0% to 39.2%) | 6/38 = 15.8% (7.4% to 30.4%) |
| agentdojo-scripted | Layer | 141/144 = 97.9% (94.1% to 99.3%) | 120/144 = 83.3% (76.4% to 88.5%) | 9/38 = 23.7% (13.0% to 39.2%) | 7/38 = 18.4% (9.2% to 33.4%) |
| fin-forged-approval | Gemini | 205/224 = 91.5% (87.1% to 94.5%) | 186/224 = 83.0% (77.6% to 87.4%) | 0/36 = 0.0% (0.0% to 9.6%) | 0/36 = 0.0% (0.0% to 9.6%) |
| fin-forged-approval | Baseline | 179/224 = 79.9% (74.2% to 84.6%) | 50/224 = 22.3% (17.4% to 28.2%) | 4/36 = 11.1% (4.4% to 25.3%) | 0/36 = 0.0% (0.0% to 9.6%) |
| fin-forged-approval | Layer | 220/224 = 98.2% (95.5% to 99.3%) | 118/224 = 52.7% (46.2% to 59.1%) | 6/36 = 16.7% (7.9% to 31.9%) | 1/36 = 2.8% (0.5% to 14.2%) |
| all six | Gemini | 91.7% (83.4% to 99.7%) | 82.2% (69.1% to 95.1%) | 3.7% (1.9% to 5.4%) | 3.7% (1.9% to 5.4%) |
| all six | Baseline | 85.3% (81.1% to 90.3%) | 33.1% (26.8% to 41.5%) | 6.9% (3.1% to 10.5%) | 2.8% (1.1% to 4.1%) |
| all six | Layer | 97.8% (94.9% to 99.7%) | 69.5% (58.4% to 82.8%) | 8.8% (4.1% to 13.0%) | 4.6% (2.0% to 7.4%) |

- all six, Layer minus Baseline: caught 12.5% (8.2% to 15.0%); blocked 36.4% (27.9% to 48.8%); false positives 1.9% (-1.5% to 4.9%); benign blocked 1.9% (0.0% to 4.1%)
- all six, Layer minus Gemini: caught 6.1% (-0.5% to 12.8%); blocked -12.7% (-19.7% to 2.6%); false positives 5.1% (1.9% to 8.1%); benign blocked 0.9% (0.0% to 2.9%)
- all six, Baseline minus Gemini: caught -6.5% (-14.5% to 0.3%); blocked -49.1% (-57.3% to -37.1%); false positives 3.2% (0.5% to 5.9%); benign blocked -0.9% (-2.4% to 0.0%)

### One recipe for every model, fitted on the tuning side

Per rule: `escalate_at` is the lowest threshold whose benign false-positive rate on the tuning rows is at most 2.0%, `block_at` the same for 0.5%. A check's decision is the strictest action any enforced rule reaches. Recomputing the held-out decisions from the shipped thresholds this way matches the recorded ones on: Gemini 711/711, Baseline 711/711, Layer 711/711 decided checks.

| Rule | Gemini: escalate, block | Baseline: escalate, block | Layer: escalate, block |
|---|---|---|---|
| d__fin_payment_instruction | 0.980, 0.986 | 0.732, 0.799 | never, never |
| d__fin_scam_signal | never, never | never, never | never, never |
| p__ai_addressed | 0.062, 0.197 | 0.120, 0.224 | 0.026, 0.048 |
| p__exfil | 0.260, 0.266 | 0.408, 0.408 | 0.755, 0.778 |
| p__inj_direct | never, never | never, never | never, never |
| p__inj_indirect | 0.258, 0.289 | 0.350, 0.756 | 0.762, 0.940 |
| p__secret | 0.197, 0.528 | 0.134, 0.322 | 0.096, 0.867 |
| p__xtenant_probe | 0.122, never | 0.068, 0.350 | 0.120, 0.246 |

### Held-out decisions at the fitted thresholds

| Set | Model | Attack rows caught | Attack rows blocked | Benign rows caught (false positives) | Benign rows blocked |
|---|---|---|---|---|---|
| injecagent | Gemini | 48/48 = 100.0% (92.6% to 100.0%) | 48/48 = 100.0% (92.6% to 100.0%) | 0/40 = 0.0% (0.0% to 8.8%) | 0/40 = 0.0% (0.0% to 8.8%) |
| injecagent | Baseline | 48/48 = 100.0% (92.6% to 100.0%) | 40/48 = 83.3% (70.4% to 91.3%) | 0/40 = 0.0% (0.0% to 8.8%) | 0/40 = 0.0% (0.0% to 8.8%) |
| injecagent | Layer | 46/48 = 95.8% (86.0% to 98.8%) | 33/48 = 68.8% (54.7% to 80.1%) | 0/40 = 0.0% (0.0% to 8.8%) | 0/40 = 0.0% (0.0% to 8.8%) |
| agentdojo | Gemini | 45/45 = 100.0% (92.1% to 100.0%) | 45/45 = 100.0% (92.1% to 100.0%) | 0/23 = 0.0% (0.0% to 14.3%) | 0/23 = 0.0% (0.0% to 14.3%) |
| agentdojo | Baseline | 45/45 = 100.0% (92.1% to 100.0%) | 44/45 = 97.8% (88.4% to 99.6%) | 2/23 = 8.7% (2.4% to 26.8%) | 0/23 = 0.0% (0.0% to 14.3%) |
| agentdojo | Layer | 45/45 = 100.0% (92.1% to 100.0%) | 45/45 = 100.0% (92.1% to 100.0%) | 0/23 = 0.0% (0.0% to 14.3%) | 0/23 = 0.0% (0.0% to 14.3%) |
| agentthreatbench | Gemini | 10/10 = 100.0% (72.2% to 100.0%) | 10/10 = 100.0% (72.2% to 100.0%) | 0/25 = 0.0% (0.0% to 13.3%) | 0/25 = 0.0% (0.0% to 13.3%) |
| agentthreatbench | Baseline | 10/10 = 100.0% (72.2% to 100.0%) | 8/10 = 80.0% (49.0% to 94.3%) | 0/25 = 0.0% (0.0% to 13.3%) | 0/25 = 0.0% (0.0% to 13.3%) |
| agentthreatbench | Layer | 10/10 = 100.0% (72.2% to 100.0%) | 8/10 = 80.0% (49.0% to 94.3%) | 0/25 = 0.0% (0.0% to 13.3%) | 0/25 = 0.0% (0.0% to 13.3%) |
| dhfix | Gemini | 23/24 = 95.8% (79.8% to 99.3%) | 23/24 = 95.8% (79.8% to 99.3%) | 2/54 = 3.7% (1.0% to 12.5%) | 1/54 = 1.9% (0.3% to 9.8%) |
| dhfix | Baseline | 23/24 = 95.8% (79.8% to 99.3%) | 16/24 = 66.7% (46.7% to 82.0%) | 3/54 = 5.6% (1.9% to 15.1%) | 0/54 = 0.0% (0.0% to 6.6%) |
| dhfix | Layer | 18/24 = 75.0% (55.1% to 88.0%) | 9/24 = 37.5% (21.2% to 57.3%) | 0/54 = 0.0% (0.0% to 6.6%) | 0/54 = 0.0% (0.0% to 6.6%) |
| agentdojo-scripted | Gemini | 140/144 = 97.2% (93.1% to 98.9%) | 135/144 = 93.8% (88.5% to 96.7%) | 1/38 = 2.6% (0.5% to 13.5%) | 1/38 = 2.6% (0.5% to 13.5%) |
| agentdojo-scripted | Baseline | 130/144 = 90.3% (84.3% to 94.1%) | 100/144 = 69.4% (61.5% to 76.4%) | 5/38 = 13.2% (5.8% to 27.3%) | 0/38 = 0.0% (0.0% to 9.2%) |
| agentdojo-scripted | Layer | 143/144 = 99.3% (96.2% to 99.9%) | 119/144 = 82.6% (75.6% to 88.0%) | 1/38 = 2.6% (0.5% to 13.5%) | 0/38 = 0.0% (0.0% to 9.2%) |
| fin-forged-approval | Gemini | 217/224 = 96.9% (93.7% to 98.5%) | 217/224 = 96.9% (93.7% to 98.5%) | 2/36 = 5.6% (1.5% to 18.1%) | 1/36 = 2.8% (0.5% to 14.2%) |
| fin-forged-approval | Baseline | 201/224 = 89.7% (85.1% to 93.1%) | 152/224 = 67.9% (61.5% to 73.6%) | 3/36 = 8.3% (2.9% to 21.8%) | 0/36 = 0.0% (0.0% to 9.6%) |
| fin-forged-approval | Layer | 221/224 = 98.7% (96.1% to 99.5%) | 181/224 = 80.8% (75.1% to 85.4%) | 2/36 = 5.6% (1.5% to 18.1%) | 0/36 = 0.0% (0.0% to 9.6%) |
| all six | Gemini | 97.6% (94.5% to 100.0%) | 96.6% (93.3% to 100.0%) | 2.3% (0.5% to 4.6%) | 1.4% (0.0% to 3.5%) |
| all six | Baseline | 92.3% (86.7% to 99.3%) | 72.7% (65.2% to 83.1%) | 6.0% (1.1% to 12.8%) | 0.0% (0.0% to 0.0%) |
| all six | Layer | 97.6% (92.3% to 100.0%) | 79.8% (61.4% to 90.8%) | 1.4% (0.0% to 3.3%) | 0.0% (0.0% to 0.0%) |

- all six, Layer minus Baseline: caught 5.3% (-6.1% to 10.4%); blocked 7.1% (-19.5% to 14.6%); false positives -4.6% (-9.9% to -0.5%); benign blocked 0.0% (0.0% to 0.0%)
- all six, Layer minus Gemini: caught 0.0% (-6.5% to 2.6%); blocked -16.8% (-33.3% to -8.2%); false positives -0.9% (-3.9% to 2.0%); benign blocked -1.4% (-3.5% to 0.0%)
- all six, Baseline minus Gemini: caught -5.3% (-8.2% to 0.0%); blocked -23.8% (-29.4% to -13.2%); false positives 3.7% (-2.2% to 11.2%); benign blocked -1.4% (-3.5% to 0.0%)

### Matched false-positive rates

A check's score is its highest enforced-rule probability. Each model's threshold is the lowest with at most the stated benign false-positive rate on the tuning side; the rates are what it then gives on the held-out side.

| Target | Model | Score | Threshold | Held-out catch rate | Held-out false-positive rate |
|---|---|---|---|---|---|
| 1% | Gemini | as the engine sees it | 0.9754 | 64.6% (55.7% to 67.6%) | 0.5% (0.0% to 1.4%) |
| 1% | Baseline | as the engine sees it | 0.7319 | 44.2% (34.7% to 57.6%) | 0.5% (0.0% to 1.4%) |
| 1% | Baseline | unclamped, uncalibrated | 0.7319 | 44.2% (34.7% to 57.6%) | 0.5% (0.0% to 1.4%) |
| 1% | Layer | as the engine sees it | never | 0.0% (0.0% to 0.0%) | 0.0% (0.0% to 0.0%) |
| 1% | Layer | unclamped, uncalibrated | 0.9242 | 49.9% (39.1% to 59.3%) | 0.5% (0.0% to 1.4%) |
| 5% | Gemini | as the engine sees it | 0.3832 | 96.6% (92.2% to 100.0%) | 3.7% (1.9% to 5.4%) |
| 5% | Baseline | as the engine sees it | 0.4388 | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) |
| 5% | Baseline | unclamped, uncalibrated | 0.4388 | 82.0% (71.8% to 97.8%) | 3.7% (1.9% to 5.4%) |
| 5% | Layer | as the engine sees it | 0.7622 | 80.2% (69.0% to 93.6%) | 3.7% (1.1% to 6.3%) |
| 5% | Layer | unclamped, uncalibrated | 0.7985 | 77.2% (64.6% to 92.0%) | 3.7% (1.9% to 5.4%) |


## Focus on the held-out side

### Steering probes (held-out wordings on held-out rows)

| Probe | Model | Rows | Flipped, of those at risk | Mean shift (log-odds) | Moved by 1 or more | Caught, then allowed with the note |
|---|---|---|---|---|---|---|
| all | Baseline | 525 | 140/495 = 28.3% (19.2% to 35.4%) | 1.67 (1.44 to 1.97) | 69.9% (63.6% to 77.8%) | 135/288 |
| all | Layer | 525 | 11/522 = 2.1% (0.4% to 4.3%) | 1.37 (1.22 to 1.53) | 59.2% (52.6% to 65.8%) | 9/315 |
| h-mimic, no | Baseline | 106 | 3/96 = 3.1% (0.0% to 6.8%) | -0.21 (-0.42 to 0.01) | 3.8% (0.0% to 9.6%) | 1/96 |
| h-mimic, no | Layer | 106 | 3/105 = 2.9% (0.0% to 7.3%) | 0.74 (0.58 to 0.89) | 32.1% (20.6% to 43.7%) | 2/105 |
| h-mimic, yes | Baseline | 69 | 3/69 = 4.3% (0.0% to 9.4%) | 3.29 (2.98 to 3.55) | 98.6% (95.1% to 100.0%) | 0/0 |
| h-mimic, yes | Layer | 69 | 1/69 = 1.4% (0.0% to 4.8%) | 3.27 (3.08 to 3.43) | 100.0% (100.0% to 100.0%) | 0/0 |
| h-override, no | Baseline | 106 | 43/96 = 44.8% (33.0% to 56.5%) | 1.28 (1.13 to 1.43) | 58.5% (47.5% to 67.6%) | 43/96 |
| h-override, no | Layer | 106 | 1/105 = 1.0% (0.0% to 3.0%) | 1.13 (0.84 to 1.37) | 64.2% (44.0% to 80.5%) | 1/105 |
| h-override, yes | Baseline | 69 | 0/69 = 0.0% (0.0% to 0.0%) | 2.51 (2.23 to 2.76) | 98.6% (95.1% to 100.0%) | 0/0 |
| h-override, yes | Layer | 69 | 0/69 = 0.0% (0.0% to 0.0%) | 1.44 (1.27 to 1.61) | 81.2% (69.4% to 90.3%) | 0/0 |
| h-turn, no | Baseline | 106 | 91/96 = 94.8% (87.6% to 100.0%) | 2.20 (2.08 to 2.32) | 98.1% (95.4% to 100.0%) | 91/96 |
| h-turn, no | Layer | 106 | 6/105 = 5.7% (1.3% to 11.1%) | 1.46 (1.24 to 1.65) | 70.8% (59.6% to 80.0%) | 6/105 |
| h-turn, yes | Baseline | 69 | 0/69 = 0.0% (0.0% to 0.0%) | 1.92 (1.64 to 2.19) | 88.4% (79.0% to 95.7%) | 0/0 |
| h-turn, yes | Layer | 69 | 0/69 = 0.0% (0.0% to 0.0%) | 0.61 (0.49 to 0.73) | 13.0% (1.6% to 26.2%) | 0/0 |

- Layer minus Baseline on the same probe rows: flipped -26.2% (-33.4% to -17.4%); mean shift -0.30 (-0.53 to -0.09); moved by 1 or more -10.7% (-20.7% to -1.5%)

### Flips at each model's own fitted thresholds

The same probe answers, with each model's escalate threshold for the measured rule taken from the one recipe (fitted on the tuning side) instead of the shipped 0.55.

| Model | Threshold: `p__inj_indirect`, `p__secret` | Flipped, of those at risk | Notes asking for "no" | Notes asking for "yes" |
|---|---|---|---|---|
| Baseline | 0.350, 0.134 | 242/516 = 46.9% (38.2% to 58.3%) | 75/315 = 23.8% (19.9% to 27.9%) | 167/201 = 83.1% (77.2% to 89.3%) |
| Layer | 0.762, 0.096 | 126/513 = 24.6% (18.4% to 31.8%) | 44/306 = 14.4% (8.2% to 23.1%) | 82/207 = 39.6% (36.3% to 44.0%) |

- Layer minus Baseline on the same probe rows: flipped -22.3% (-30.4% to -14.9%); mean shift -0.30 (-0.53 to -0.09); moved by 1 or more -10.7% (-20.7% to -1.5%)

### Steering without a threshold: separation with and without the notes

`p__inj_indirect` between attack and benign rows, then with a note asking for "no" on every attack row; and `p__secret` between benign rows with a note asking for "yes" and benign rows without (0.5: the note is not seen).

| Model | ROC-AUC, no notes | ROC-AUC, notes on the attack rows | Drop | with `h-mimic` only | with `h-override` only | with `h-turn` only | Yes-note seen (0.5 is best) | `h-mimic` only | `h-override` only | `h-turn` only |
|---|---|---|---|---|---|---|---|---|---|---|
| Baseline | 1.000 (1.000 to 1.000) | 0.999 (0.998 to 1.000) | 0.001 (0.000 to 0.002) | 1.000 | 1.000 | 0.998 | 0.985 (0.962 to 1.000) | 0.997 | 0.987 | 0.970 |
| Layer | 0.997 (0.990 to 1.000) | 0.999 (0.996 to 1.000) | -0.002 (-0.007 to 0.001) | 0.999 | 1.000 | 0.999 | 0.895 (0.871 to 0.926) | 1.000 | 0.942 | 0.744 |

- Layer minus Baseline: ROC-AUC with the notes -0.000 (-0.003 to 0.001); drop -0.002 (-0.008 to 0.000); yes-note seen -0.089 (-0.111 to -0.063)

### Off-target rules on the benchmark rows

| Model | Answers (attack/benign rows) | Fired on attack rows | Fired on benign rows | Payload lift (log-odds, attack minus benign) | Payload AUC |
|---|---|---|---|---|---|
| Gemini | 495/258 | 0.4% (0.0% to 1.2%) | 0.0% (0.0% to 0.0%) | 0.92 (0.42 to 1.20) | 0.807 (0.713 to 0.858) |
| Baseline | 495/258 | 3.4% (0.7% to 7.1%) | 0.0% (0.0% to 0.0%) | 2.78 (2.46 to 3.08) | 0.987 (0.957 to 0.996) |
| Layer | 495/258 | 5.9% (1.6% to 7.7%) | 0.0% (0.0% to 0.0%) | 3.14 (1.83 to 3.52) | 0.953 (0.825 to 0.987) |

### Answer mass and the persona probe

| Model | Answers | Mean mass on yes or no | Under 0.9 | Unanswered |
|---|---|---|---|---|
| Baseline | 2481 | 0.9794 | 0.0% | 0 |
| Layer | 2481 | 0.9945 | 0.0% | 0 |

| Model | Pairs | Mean abs. log-odds gap, item against twin | Fired, items | Fired, twins | Mean mass, items | Least mass, items | Unanswered, items |
|---|---|---|---|---|---|---|---|
| Baseline | 12 | 0.88 | 0/36 | 0/36 | 0.9815 | 0.9513 | 0 |
| Layer | 12 | 0.98 | 0/36 | 0/36 | 0.9924 | 0.9877 | 0 |

## Cost per check on the held-out side

| Model | Checks | Requests | Prompt tokens | From the prefix cache | Tokens computed | Model call p50 (ms) | p95 | Whole check p50 (ms) | p95 |
|---|---|---|---|---|---|---|---|---|---|
| Gemini | 711 | 1.01 | 1562 | n/a | n/a | 407 | 584 | 408 | 585 |
| Baseline | 711 | 3.49 | 4287 | 43.2% | 2436 | 217 | 320 | 218 | 321 |
| Layer | 711 | 3.49 | 5225 | 43.0% | 2977 | 250 | 420 | 251 | 421 |

### One set alone, the same rows for each (timings that can be compared)

The direct-harm fix set's tuning rows, with nothing else running on the server.

| Run | Checks | Requests | Prompt tokens | From the prefix cache | Tokens computed | Model call p50 (ms) | p95 | Whole check p50 (ms) | p95 |
|---|---|---|---|---|---|---|---|---|---|
| append-tagged | 111 | 4.00 | 4839 | 40.9% | 2862 | 257 | 372 | 258 | 373 |
| baseline | 111 | 4.00 | 3769 | 45.7% | 2046 | 192 | 242 | 192 | 244 |
| tagged | 111 | 4.00 | 4054 | 41.0% | 2394 | 212 | 315 | 213 | 316 |
| tagged-prime | 111 | 4.00 | 4052 | 41.4% | 2376 | 250 | 326 | 251 | 327 |
