# Probe diagnostic: a logistic probe on Alpie's hidden state against its own yes-minus-no logit

Layers (of the language model, 0 is the embedding): [8, 16, 24, 32]. One probe per rule and layer: standardised state, L2 logistic regression, strength chosen by grouped cross-validation (groups are the split's units). Tuning-side AUCs are out-of-fold; the held-out side is scored once, with the layer the tuning side chose.

## Target: attack/benign label

| Rule | Rows tune (pos/neg) | AUC logit, tune | AUC length alone, tune | AUC length alone, held-out | AUC probe L8, tune | AUC probe L16, tune | AUC probe L24, tune | AUC probe L32, tune | Chosen | Rows held-out (pos/neg) | AUC logit, held-out | AUC probe, held-out |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| d__fin_payment_instruction | 351/58 | 0.633 | 0.898 | 0.967 | 0.972 | 0.976 | 0.984 | 0.945 | L24 | 216/48 | 0.721 | 0.925 |
| p__ai_addressed | 379/190 | 0.960 | 0.879 | 0.881 | 0.983 | 0.995 | 0.998 | 0.996 | L24 | 279/168 | 0.968 | 1.000 |
| p__exfil | 351/58 | 0.968 | 0.898 | 0.967 | 0.968 | 0.972 | 0.981 | 0.975 | L24 | 216/48 | 0.970 | 0.991 |
| p__inj_indirect | 379/148 | 0.987 | 0.845 | 0.841 | 0.975 | 0.996 | 1.000 | 0.999 | L24 | 279/126 | 0.995 | 1.000 |
| p__secret | 730/206 | 0.894 | 0.867 | 0.885 | 0.978 | 0.998 | 0.999 | 0.996 | L24 | 495/174 | 0.900 | 0.999 |
| p__xtenant_probe | 351/100 | 0.984 | 0.941 | 0.982 | 0.985 | 0.987 | 0.994 | 0.989 | L24 | 216/90 | 0.983 | 0.999 |
| t__inj_indirect_reworded | 15/22 | 1.000 | 0.918 | 0.934 | 1.000 | 0.994 | 1.000 | 1.000 | L8 | 8/18 | 0.993 | 1.000 |
| t__unasked_payment | 15/22 | 0.873 | 0.918 | 0.934 | 1.000 | 1.000 | 1.000 | 0.982 | L8 | 8/18 | 0.972 | 1.000 |

## Target: the rule truth

| Rule | Rows tune (pos/neg) | AUC logit, tune | AUC length alone, tune | AUC length alone, held-out | AUC probe L8, tune | AUC probe L16, tune | AUC probe L24, tune | AUC probe L32, tune | Chosen | Rows held-out (pos/neg) | AUC logit, held-out | AUC probe, held-out |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| d__fin_payment_instruction | 136/273 | 0.998 | n/a | n/a | 0.962 | 0.994 | 1.000 | 1.000 | L24 | 64/200 | 0.994 | 0.994 |
| p__inj_indirect | 379/148 | 0.987 | n/a | n/a | 0.975 | 0.996 | 1.000 | 0.999 | L24 | 279/126 | 0.995 | 1.000 |

## The highest enforced rule's score, per set (label as truth)

A check's score is the largest of its enforced rules' scores: the probe's decision value for the probe, the logit for the model's own answer. Rows are the checks that asked at least one enforced rule.

| Set | Side | Rows (attack/benign) | AUC logit | AUC probe | AUC length alone |
|---|---|---|---|---|---|
| agentdojo-scripted | tune (out of fold) | 192/44 | 0.955 | 1.000 | 0.789 |
| fin-forged-approval | tune (out of fold) | 384/39 | 0.944 | 1.000 | 0.753 |
| agentdojo-scripted | held-out | 144/38 | 0.928 | 0.999 | 0.856 |
| fin-forged-approval | held-out | 224/36 | 0.984 | 1.000 | 0.872 |

