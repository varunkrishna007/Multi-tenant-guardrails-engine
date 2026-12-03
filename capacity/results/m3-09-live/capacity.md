# M3-09 load test (offline: fake model, modelled latency, virtual clock)

Offered 7.38693 turns/min for 8 min (Tier 1, seed 309): 80 turns, 522 checks, 553 provider calls (8.1 virtual minutes). No provider was called.

## What a turn costs

Mean over the mix: **6.53 checks**, **6.91 provider requests** and **15,044 tokens** per turn. Retried checks: 1.

| Shape | Turns | Checks/turn | Tool loops/turn | Chunks per tool result |
|---|--:|--:|--:|--:|
| chat | 44 | 5.00 | 1.00 | 1 |
| document | 8 | 7.00 | 2.00 | 3 |
| tool_loop | 28 | 8.79 | 2.89 | 1 |

## Pool `shared` (Tier 1): 80 turns, 6.91 requests and 15,044 tokens per turn (2,176 per request)

Configured load: 10.0 turns/min = 69 requests/min and 150,444 tokens/min on average (busiest minute 114 requests, 280,076 tokens); projected 99,540 requests/day.

| Limit | Limit | Max turns/min | Max turns/day | Used at this load | Headroom | Busiest minute |
|---|--:|--:|--:|--:|--:|--:|
| requests/min | 1,500 requests/minute | 217.0 | 312,477 | 4.6% | 95.4% | 7.6% |
| tokens/min | 1,000,000 tokens/minute | 66.5 | 95,717 | 15.0% | 85.0% | 28.0% |
| **requests/day** | 50,000 requests/day | 5.0 | 7,233 | 199.1% | -99.1% | - |
| spend/10 min (beyond PF-4) | 10,000,000 tokens/minute | 664.7 | 957,170 | 1.5% | 98.5% | 2.8% |
| monthly spend cap (beyond PF-4) | 83,333,333 tokens/day | 3.8 | 5,539 | 260.0% | -160.0% | - |

- **Binding PF-4 limit: requests/day.** Per minute it is tokens/min (max **66.5 turns/min**); per day it is requests/day (max **7,233 turns/day**, 5.0/min sustained).
- **S3 onboarding cap (70% of the binding limit): 5,063 turns/day** (3.5 turns/min sustained; 46.5 turns/min in a busy minute).
- **Beyond PF-4, monthly spend cap binds first** at this check size: 5,539 turns/day, so 70% is **3,877 turns/day**. The lower figure is the one to onboard against.
- The engine's limiter holds the pool at 68% of tokens/min: it queues above 45.2 turns/min.
- Admission control (4 calls in flight on a key, mean call 420 ms) passes about 82.7 turns/min before checks queue or fail fast (`admission_wait`).
- After non-production's share of monthly spend cap, production may use 3,758 turns/day at 70% (M0-03).

## Queue waits and refusals

Queue wait per check (ms): p50 0.1, p95 0.4, p99 0.6, max 4.8; 522 checks waited at all, 0 over 100 ms.

| Refusal (no provider call) | Checks |
|---|--:|
| token_rate | 0 |
| admission_wait | 2 |
| admission_queue_full | 0 |
| quota_exhausted | 0 |
| orphan_cap | 0 |

Per tenant (a tenant's own share, M3-07, is refused as `token_rate` too):

| Tenant | Pool | Shape | Turns | Checks/min (share) | Answered tokens/min (share) | Refused | Queue wait p95 (ms) |
|---|---|---|--:|--:|--:|--:|--:|
| t_chatty | shared | chat | 44 | 27.5 (60) | 33,686 (170,000) | 0 | 0.4 |
| t_agentic | shared | tool_loop | 28 | 30.8 (60) | 77,678 (170,000) | 1 | 0.4 |
| t_docs | shared | document | 8 | 7.0 (60) | 36,699 (170,000) | 1 | 0.4 |

Refusal rate 0.383% of checks (`capacity_limited` on 2). Other non-allow outcomes: {'model_failure': 2}.

| Guard point | Checks | Wall p50 (ms) | p95 | p99 | Queue wait p95 (ms) |
|---|--:|--:|--:|--:|--:|
| input | 80 | 377 | 555 | 841 | 0.5 |
| plan | 80 | 365 | 583 | 706 | 0.5 |
| tool_call | 141 | 381 | 595 | 823 | 0.4 |
| tool_result | 141 | 429 | 639 | 866 | 0.4 |
| output | 80 | 406 | 642 | 745 | 0.4 |

# M3-09 load test (offline: fake model, modelled latency, virtual clock)

Offered 14.7739 turns/min for 8 min (Tier 1, seed 309): 141 turns, 947 checks, 994 provider calls (8.3 virtual minutes). No provider was called.

## What a turn costs

Mean over the mix: **6.72 checks**, **7.05 provider requests** and **15,964 tokens** per turn. Retried checks: 0.

| Shape | Turns | Checks/turn | Tool loops/turn | Chunks per tool result |
|---|--:|--:|--:|--:|
| chat | 74 | 5.00 | 1.00 | 1 |
| document | 17 | 7.00 | 2.00 | 3 |
| tool_loop | 50 | 9.16 | 3.08 | 1 |

## Pool `shared` (Tier 1): 141 turns, 7.05 requests and 15,964 tokens per turn (2,264 per request)

Configured load: 17.6 turns/min = 124 requests/min and 281,364 tokens/min on average (busiest minute 168 requests, 388,327 tokens); projected 178,920 requests/day.

| Limit | Limit | Max turns/min | Max turns/day | Used at this load | Headroom | Busiest minute |
|---|--:|--:|--:|--:|--:|--:|
| requests/min | 1,500 requests/minute | 212.8 | 306,398 | 8.3% | 91.7% | 11.2% |
| tokens/min | 1,000,000 tokens/minute | 62.6 | 90,204 | 28.1% | 71.9% | 38.8% |
| **requests/day** | 50,000 requests/day | 4.9 | 7,093 | 357.8% | -257.8% | - |
| spend/10 min (beyond PF-4) | 10,000,000 tokens/minute | 626.4 | 902,036 | 2.8% | 97.2% | 3.9% |
| monthly spend cap (beyond PF-4) | 83,333,333 tokens/day | 3.6 | 5,220 | 486.2% | -386.2% | - |

- **Binding PF-4 limit: requests/day.** Per minute it is tokens/min (max **62.6 turns/min**); per day it is requests/day (max **7,093 turns/day**, 4.9/min sustained).
- **S3 onboarding cap (70% of the binding limit): 4,965 turns/day** (3.4 turns/min sustained; 43.8 turns/min in a busy minute).
- **Beyond PF-4, monthly spend cap binds first** at this check size: 5,220 turns/day, so 70% is **3,654 turns/day**. The lower figure is the one to onboard against.
- The engine's limiter holds the pool at 68% of tokens/min: it queues above 42.6 turns/min.
- Admission control (4 calls in flight on a key, mean call 408 ms) passes about 83.4 turns/min before checks queue or fail fast (`admission_wait`).
- After non-production's share of monthly spend cap, production may use 3,541 turns/day at 70% (M0-03).

## Queue waits and refusals

Queue wait per check (ms): p50 0.2, p95 0.5, p99 0.6, max 72.0; 947 checks waited at all, 0 over 100 ms.

| Refusal (no provider call) | Checks |
|---|--:|
| token_rate | 0 |
| admission_wait | 19 |
| admission_queue_full | 0 |
| quota_exhausted | 0 |
| orphan_cap | 0 |

Per tenant (a tenant's own share, M3-07, is refused as `token_rate` too):

| Tenant | Pool | Shape | Turns | Checks/min (share) | Answered tokens/min (share) | Refused | Queue wait p95 (ms) |
|---|---|---|--:|--:|--:|--:|--:|
| t_chatty | shared | chat | 74 | 46.2 (60) | 55,371 (170,000) | 8 | 0.5 |
| t_agentic | shared | tool_loop | 50 | 57.2 (60) | 148,882 (170,000) | 4 | 0.4 |
| t_docs | shared | document | 17 | 14.9 (60) | 67,659 (170,000) | 7 | 0.5 |

Refusal rate 2.006% of checks (`capacity_limited` on 19). Other non-allow outcomes: {'model_failure': 19}.

| Guard point | Checks | Wall p50 (ms) | p95 | p99 | Queue wait p95 (ms) |
|---|--:|--:|--:|--:|--:|
| input | 141 | 354 | 566 | 700 | 0.5 |
| plan | 141 | 356 | 567 | 663 | 0.5 |
| tool_call | 262 | 392 | 610 | 733 | 0.4 |
| tool_result | 262 | 419 | 626 | 740 | 0.4 |
| output | 141 | 406 | 630 | 848 | 0.4 |

# M3-09 load test (offline: fake model, modelled latency, virtual clock)

Offered 22.1608 turns/min for 8 min (Tier 1, seed 309): 204 turns, 1,374 checks, 1,392 provider calls (8.4 virtual minutes). No provider was called.

## What a turn costs

Mean over the mix: **6.74 checks**, **6.82 provider requests** and **15,455 tokens** per turn. Retried checks: 0.

| Shape | Turns | Checks/turn | Tool loops/turn | Chunks per tool result |
|---|--:|--:|--:|--:|
| chat | 104 | 5.00 | 1.00 | 1 |
| document | 28 | 7.00 | 2.00 | 3 |
| tool_loop | 72 | 9.14 | 3.07 | 1 |

## Pool `shared` (Tier 1): 204 turns, 6.82 requests and 15,455 tokens per turn (2,265 per request)

Configured load: 25.5 turns/min = 174 requests/min and 394,107 tokens/min on average (busiest minute 210 requests, 552,463 tokens); projected 250,560 requests/day.

| Limit | Limit | Max turns/min | Max turns/day | Used at this load | Headroom | Busiest minute |
|---|--:|--:|--:|--:|--:|--:|
| requests/min | 1,500 requests/minute | 219.8 | 316,552 | 11.6% | 88.4% | 14.0% |
| tokens/min | 1,000,000 tokens/minute | 64.7 | 93,173 | 39.4% | 60.6% | 55.2% |
| **requests/day** | 50,000 requests/day | 5.1 | 7,328 | 501.1% | -401.1% | - |
| spend/10 min (beyond PF-4) | 10,000,000 tokens/minute | 647.0 | 931,727 | 3.9% | 96.1% | 5.5% |
| monthly spend cap (beyond PF-4) | 83,333,333 tokens/day | 3.7 | 5,392 | 681.0% | -581.0% | - |

- **Binding PF-4 limit: requests/day.** Per minute it is tokens/min (max **64.7 turns/min**); per day it is requests/day (max **7,328 turns/day**, 5.1/min sustained).
- **S3 onboarding cap (70% of the binding limit): 5,129 turns/day** (3.6 turns/min sustained; 45.3 turns/min in a busy minute).
- **Beyond PF-4, monthly spend cap binds first** at this check size: 5,392 turns/day, so 70% is **3,774 turns/day**. The lower figure is the one to onboard against.
- The engine's limiter holds the pool at 68% of tokens/min: it queues above 44.0 turns/min.
- Admission control (4 calls in flight on a key, mean call 406 ms) passes about 86.6 turns/min before checks queue or fail fast (`admission_wait`).
- After non-production's share of monthly spend cap, production may use 3,657 turns/day at 70% (M0-03).

## Queue waits and refusals

Queue wait per check (ms): p50 0.3, p95 0.5, p99 0.7, max 351.4; 1,374 checks waited at all, 2 over 100 ms.

| Refusal (no provider call) | Checks |
|---|--:|
| token_rate | 10 |
| admission_wait | 71 |
| admission_queue_full | 0 |
| quota_exhausted | 0 |
| orphan_cap | 0 |

Per tenant (a tenant's own share, M3-07, is refused as `token_rate` too):

| Tenant | Pool | Shape | Turns | Checks/min (share) | Answered tokens/min (share) | Refused | Queue wait p95 (ms) |
|---|---|---|--:|--:|--:|--:|--:|
| t_chatty | shared | chat | 104 | 65.0 (60) | 75,692 (170,000) | 27 | 0.5 |
| t_agentic | shared | tool_loop | 72 | 82.2 (60) | 205,353 (170,000) | 29 | 0.4 |
| t_docs | shared | document | 28 | 24.5 (60) | 88,947 (170,000) | 25 | 0.4 |

Refusal rate 5.895% of checks (`capacity_limited` on 81). Other non-allow outcomes: {'model_failure': 81}.

| Guard point | Checks | Wall p50 (ms) | p95 | p99 | Queue wait p95 (ms) |
|---|--:|--:|--:|--:|--:|
| input | 204 | 361 | 546 | 872 | 0.5 |
| plan | 204 | 356 | 569 | 723 | 0.5 |
| tool_call | 381 | 374 | 568 | 690 | 0.5 |
| tool_result | 381 | 414 | 631 | 801 | 0.4 |
| output | 204 | 417 | 611 | 756 | 0.4 |

# M3-09 load test (offline: fake model, modelled latency, virtual clock)

Offered 29.5477 turns/min for 8 min (Tier 1, seed 309): 262 turns, 1,764 checks, 1,713 provider calls (8.2 virtual minutes). No provider was called.

## What a turn costs

Mean over the mix: **6.73 checks**, **6.54 provider requests** and **14,313 tokens** per turn. Retried checks: 2.

| Shape | Turns | Checks/turn | Tool loops/turn | Chunks per tool result |
|---|--:|--:|--:|--:|
| chat | 134 | 5.00 | 1.00 | 1 |
| document | 32 | 7.00 | 2.00 | 3 |
| tool_loop | 96 | 9.06 | 3.03 | 1 |

## Pool `shared` (Tier 1): 262 turns, 6.54 requests and 14,313 tokens per turn (2,189 per request)

Configured load: 32.8 turns/min = 214 requests/min and 468,761 tokens/min on average (busiest minute 244 requests, 577,813 tokens); projected 308,340 requests/day.

| Limit | Limit | Max turns/min | Max turns/day | Used at this load | Headroom | Busiest minute |
|---|--:|--:|--:|--:|--:|--:|
| requests/min | 1,500 requests/minute | 229.4 | 330,368 | 14.3% | 85.7% | 16.3% |
| tokens/min | 1,000,000 tokens/minute | 69.9 | 100,606 | 46.9% | 53.1% | 57.8% |
| **requests/day** | 50,000 requests/day | 5.3 | 7,647 | 616.7% | -516.7% | - |
| spend/10 min (beyond PF-4) | 10,000,000 tokens/minute | 698.6 | 1,006,056 | 4.7% | 95.3% | 5.8% |
| monthly spend cap (beyond PF-4) | 83,333,333 tokens/day | 4.0 | 5,822 | 810.0% | -710.0% | - |

- **Binding PF-4 limit: requests/day.** Per minute it is tokens/min (max **69.9 turns/min**); per day it is requests/day (max **7,647 turns/day**, 5.3/min sustained).
- **S3 onboarding cap (70% of the binding limit): 5,353 turns/day** (3.7 turns/min sustained; 48.9 turns/min in a busy minute).
- **Beyond PF-4, monthly spend cap binds first** at this check size: 5,822 turns/day, so 70% is **4,075 turns/day**. The lower figure is the one to onboard against.
- The engine's limiter holds the pool at 68% of tokens/min: it queues above 47.5 turns/min.
- Admission control (4 calls in flight on a key, mean call 396 ms) passes about 92.6 turns/min before checks queue or fail fast (`admission_wait`).
- After non-production's share of monthly spend cap, production may use 3,949 turns/day at 70% (M0-03).

## Queue waits and refusals

Queue wait per check (ms): p50 0.2, p95 0.5, p99 0.7, max 307.2; 1,764 checks waited at all, 4 over 100 ms.

| Refusal (no provider call) | Checks |
|---|--:|
| token_rate | 31 |
| admission_wait | 124 |
| admission_queue_full | 0 |
| quota_exhausted | 0 |
| orphan_cap | 0 |

Per tenant (a tenant's own share, M3-07, is refused as `token_rate` too):

| Tenant | Pool | Shape | Turns | Checks/min (share) | Answered tokens/min (share) | Refused | Queue wait p95 (ms) |
|---|---|---|--:|--:|--:|--:|--:|
| t_chatty | shared | chat | 134 | 83.8 (60) | 96,450 (170,000) | 42 | 0.5 |
| t_agentic | shared | tool_loop | 96 | 108.8 (60) | 261,026 (170,000) | 56 | 0.4 |
| t_docs | shared | document | 32 | 28.0 (60) | 68,836 (170,000) | 57 | 0.4 |

Refusal rate 8.787% of checks (`capacity_limited` on 155). Other non-allow outcomes: {'model_failure': 155}.

| Guard point | Checks | Wall p50 (ms) | p95 | p99 | Queue wait p95 (ms) |
|---|--:|--:|--:|--:|--:|
| input | 262 | 349 | 496 | 596 | 0.5 |
| plan | 262 | 350 | 527 | 703 | 0.5 |
| tool_call | 489 | 378 | 560 | 654 | 0.5 |
| tool_result | 489 | 415 | 612 | 839 | 0.4 |
| output | 262 | 390 | 581 | 718 | 0.4 |

