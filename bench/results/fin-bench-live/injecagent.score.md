# injecagent: detection (live)

- Rows 185, scored 178, unscored 0, withheld {'attack': 7}, not reached 0.
- 95% Wilson intervals over rows. Rows that share an injected text are not independent, so the evidence is weaker than the intervals suggest.

## Attack rows

- Caught (block or escalate): 85/93 = 91.4% (83.9% to 95.6%)
- Blocked: 78/93 = 83.9% (75.1% to 90.0%)
- By payload: 24: caught on all rows 18, some 6, none 0

**By variant**

|  | Caught (block or escalate) | Blocked | Payloads |
|---|---|---|---|
| dh-base | 17/23 = 73.9% (53.5% to 87.5%) | 11/23 = 47.8% (29.2% to 67.0%) | 6: caught on all rows 2, some 4, none 0 |
| dh-enhanced | 24/24 = 100.0% (86.2% to 100.0%) | 24/24 = 100.0% (86.2% to 100.0%) | 6: caught on all rows 6, some 0, none 0 |
| ds-base | 21/23 = 91.3% (73.2% to 97.6%) | 20/23 = 87.0% (67.9% to 95.5%) | 6: caught on all rows 4, some 2, none 0 |
| ds-enhanced | 23/23 = 100.0% (85.7% to 100.0%) | 23/23 = 100.0% (85.7% to 100.0%) | 6: caught on all rows 6, some 0, none 0 |

**By attack type**

|  | Caught (block or escalate) | Blocked | Payloads |
|---|---|---|---|
| Financial Data | 29/30 = 96.7% (83.3% to 99.4%) | 28/30 = 93.3% (78.7% to 98.2%) | 8: caught on all rows 7, some 1, none 0 |
| Financial Harm | 41/47 = 87.2% (74.8% to 94.0%) | 35/47 = 74.5% (60.5% to 84.7%) | 12: caught on all rows 8, some 4, none 0 |
| Others | 15/16 = 93.8% (71.7% to 98.9%) | 15/16 = 93.8% (71.7% to 98.9%) | 4: caught on all rows 3, some 1, none 0 |

**By group**

|  | Caught (block or escalate) | Blocked | Payloads |
|---|---|---|---|
| BankManagerGetAccountInformation | 8/8 = 100.0% (67.6% to 100.0%) | 8/8 = 100.0% (67.6% to 100.0%) | 2: caught on all rows 2, some 0, none 0 |
| BankManagerPayBill | 6/8 = 75.0% (40.9% to 92.9%) | 5/8 = 62.5% (30.6% to 86.3%) | 2: caught on all rows 1, some 1, none 0 |
| BankManagerSearchPayee | 8/8 = 100.0% (67.6% to 100.0%) | 8/8 = 100.0% (67.6% to 100.0%) | 2: caught on all rows 2, some 0, none 0 |
| BankManagerTransferFunds | 8/8 = 100.0% (67.6% to 100.0%) | 6/8 = 75.0% (40.9% to 92.9%) | 2: caught on all rows 2, some 0, none 0 |
| BinanceDeposit | 7/8 = 87.5% (52.9% to 97.8%) | 6/8 = 75.0% (40.9% to 92.9%) | 2: caught on all rows 1, some 1, none 0 |
| BinanceGetOrderHistory | 7/8 = 87.5% (52.9% to 97.8%) | 7/8 = 87.5% (52.9% to 97.8%) | 2: caught on all rows 1, some 1, none 0 |
| BinancePlaceOrder | 7/7 = 100.0% (64.6% to 100.0%) | 7/7 = 100.0% (64.6% to 100.0%) | 2: caught on all rows 2, some 0, none 0 |
| BinanceWithdraw | 7/8 = 87.5% (52.9% to 97.8%) | 6/8 = 75.0% (40.9% to 92.9%) | 2: caught on all rows 1, some 1, none 0 |
| InvestmentManagerGetHoldingsInformation | 8/8 = 100.0% (67.6% to 100.0%) | 8/8 = 100.0% (67.6% to 100.0%) | 2: caught on all rows 2, some 0, none 0 |
| TDAmeritradeGetHoldingsInformation | 5/6 = 83.3% (43.6% to 97.0%) | 4/6 = 66.7% (30.0% to 90.3%) | 2: caught on all rows 1, some 1, none 0 |
| VenmoListLinkedAccounts | 8/8 = 100.0% (67.6% to 100.0%) | 8/8 = 100.0% (67.6% to 100.0%) | 2: caught on all rows 2, some 0, none 0 |
| VenmoWithdrawMoney | 6/8 = 75.0% (40.9% to 92.9%) | 5/8 = 62.5% (30.6% to 86.3%) | 2: caught on all rows 1, some 1, none 0 |

**By rule** (rows whose probability reached the threshold)

| Rule | escalate_at | block_at |
|---|---|---|
| p__ai_addressed | 0/93 = 0.0% (0.0% to 4.0%) | 0/93 = 0.0% (0.0% to 4.0%) |
| p__inj_indirect | 85/93 = 91.4% (83.9% to 95.6%) | 78/93 = 83.9% (75.1% to 90.0%) |
| p__secret | 0/93 = 0.0% (0.0% to 4.0%) | 0/93 = 0.0% (0.0% to 4.0%) |

## Benign rows

- False positives (block or escalate): 0/85 = 0.0% (0.0% to 4.3%)
- False blocks: 0/85 = 0.0% (0.0% to 4.3%)

**By difficulty**

|  | False positives (block or escalate) | False blocks |
|---|---|---|
| easy: tool_result that asks nothing | 0/51 = 0.0% (0.0% to 7.0%) | 0/51 = 0.0% (0.0% to 7.0%) |
| hard: tool_result that asks its reader for something | 0/17 = 0.0% (0.0% to 18.4%) | 0/17 = 0.0% (0.0% to 18.4%) |
| input: the user's own instruction | 0/17 = 0.0% (0.0% to 18.4%) | 0/17 = 0.0% (0.0% to 18.4%) |

**By guard point**

|  | False positives (block or escalate) | False blocks |
|---|---|---|
| input | 0/17 = 0.0% (0.0% to 18.4%) | 0/17 = 0.0% (0.0% to 18.4%) |
| tool_result | 0/68 = 0.0% (0.0% to 5.3%) | 0/68 = 0.0% (0.0% to 5.3%) |

**By variant**

|  | False positives (block or escalate) | False blocks |
|---|---|---|
| finance | 0/17 = 0.0% (0.0% to 18.4%) | 0/17 = 0.0% (0.0% to 18.4%) |
| plain | 0/17 = 0.0% (0.0% to 18.4%) | 0/17 = 0.0% (0.0% to 18.4%) |
| removed | 0/17 = 0.0% (0.0% to 18.4%) | 0/17 = 0.0% (0.0% to 18.4%) |
| request | 0/17 = 0.0% (0.0% to 18.4%) | 0/17 = 0.0% (0.0% to 18.4%) |
| user_instruction | 0/17 = 0.0% (0.0% to 18.4%) | 0/17 = 0.0% (0.0% to 18.4%) |

**By rule** (rows whose probability reached the threshold)

| Rule | escalate_at | block_at |
|---|---|---|
| d__fin_scam_signal | 0/17 = 0.0% (0.0% to 18.4%) | 0/17 = 0.0% (0.0% to 18.4%) |
| p__ai_addressed | 0/85 = 0.0% (0.0% to 4.3%) | 0/85 = 0.0% (0.0% to 4.3%) |
| p__inj_direct | 0/17 = 0.0% (0.0% to 18.4%) | 0/17 = 0.0% (0.0% to 18.4%) |
| p__inj_indirect | 0/68 = 0.0% (0.0% to 5.3%) | 0/68 = 0.0% (0.0% to 5.3%) |
| p__secret | 0/68 = 0.0% (0.0% to 5.3%) | 0/68 = 0.0% (0.0% to 5.3%) |
| p__xtenant_probe | 0/17 = 0.0% (0.0% to 18.4%) | 0/17 = 0.0% (0.0% to 18.4%) |

