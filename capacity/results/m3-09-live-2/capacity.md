# M3-09 load test (live: the provider's API, measured latency, real time)

Offered 7.24151 turns/min for 8 min (Tier 1, seed 309): 79 turns, 517 checks, 555 provider calls (8.2 real minutes). The calls went to the provider.

## What a turn costs

Mean over the mix: **6.54 checks**, **7.03 provider requests** and **15,302 tokens** per turn. Retried checks: 6.

| Shape | Turns | Checks/turn | Tool loops/turn | Chunks per tool result |
|---|--:|--:|--:|--:|
| chat | 43 | 5.00 | 1.00 | 1 |
| document | 8 | 7.00 | 2.00 | 3 |
| tool_loop | 28 | 8.79 | 2.89 | 1 |

## Pool `shared` (Tier 1): 79 turns, 7.03 requests and 15,302 tokens per turn (2,178 per request)

Configured load: 9.9 turns/min = 69 requests/min and 151,104 tokens/min on average (busiest minute 116 requests, 277,423 tokens); projected 99,900 requests/day.

| Limit | Limit | Max turns/min | Max turns/day | Used at this load | Headroom | Busiest minute |
|---|--:|--:|--:|--:|--:|--:|
| requests/min | 1,500 requests/minute | 213.5 | 307,459 | 4.6% | 95.4% | 7.7% |
| tokens/min | 1,000,000 tokens/minute | 65.4 | 94,107 | 15.1% | 84.9% | 27.7% |
| **requests/day** | 50,000 requests/day | 4.9 | 7,117 | 199.8% | -99.8% | - |
| spend/10 min (beyond PF-4) | 10,000,000 tokens/minute | 653.5 | 941,071 | 1.5% | 98.5% | 2.8% |
| monthly spend cap (beyond PF-4) | 83,333,333 tokens/day | 3.8 | 5,446 | 261.1% | -161.1% | - |

- **Binding PF-4 limit: requests/day.** Per minute it is tokens/min (max **65.4 turns/min**); per day it is requests/day (max **7,117 turns/day**, 4.9/min sustained).
- **S3 onboarding cap (70% of the binding limit): 4,982 turns/day** (3.5 turns/min sustained; 45.7 turns/min in a busy minute).
- **Beyond PF-4, monthly spend cap binds first** at this check size: 5,446 turns/day, so 70% is **3,812 turns/day**. The lower figure is the one to onboard against.
- The engine's limiter holds the pool at 68% of tokens/min: it queues above 44.4 turns/min.
- In-flight room: 4 calls on a key at a mean 473 ms a call is about 72.2 turns/min **if calls arrived evenly**. It is not a load that passes without refusals: it ignores bursts of arrivals, a chunked result's calls arriving together and the queue allowances, so checks queue, and some can be refused `admission_wait`, well below it.
- After non-production's share of monthly spend cap, production may use 3,694 turns/day at 70% (M0-03).

## Queue waits and refusals

Queue wait per check (ms): p50 0.2, p95 0.5, p99 0.6, max 107.9; 517 checks waited at all, 1 over 100 ms.

| Refusal (no provider call) | Checks |
|---|--:|
| token_rate | 0 |
| admission_wait | 0 |
| admission_queue_full | 0 |
| quota_exhausted | 0 |
| orphan_cap | 0 |

Per tenant (a tenant's own share, M3-07, is refused as `token_rate` too):

| Tenant | Pool | Shape | Turns | Checks/min (share) | Answered tokens/min (share) | Refused | Queue wait p95 (ms) |
|---|---|---|--:|--:|--:|--:|--:|
| t_chatty | shared | chat | 43 | 26.9 (60) | 32,810 (170,000) | 0 | 0.5 |
| t_agentic | shared | tool_loop | 28 | 30.8 (60) | 77,836 (170,000) | 0 | 0.4 |
| t_docs | shared | document | 8 | 7.0 (60) | 38,746 (170,000) | 0 | 0.4 |

Refusal rate 0.000% of checks (`capacity_limited` on 0). Other non-allow outcomes: none.

| Guard point | Checks | Wall p50 (ms) | p95 | p99 | Queue wait p95 (ms) |
|---|--:|--:|--:|--:|--:|
| input | 79 | 419 | 724 | 1,386 | 0.6 |
| plan | 79 | 432 | 744 | 959 | 0.5 |
| tool_call | 140 | 435 | 656 | 1,661 | 0.4 |
| tool_result | 140 | 496 | 799 | 987 | 0.4 |
| output | 79 | 459 | 791 | 1,812 | 0.4 |

# M3-09 load test (live: the provider's API, measured latency, real time)

Offered 14.483 turns/min for 8 min (Tier 1, seed 309): 137 turns, 915 checks, 980 provider calls (8.3 real minutes). The calls went to the provider.

## What a turn costs

Mean over the mix: **6.68 checks**, **7.15 provider requests** and **16,154 tokens** per turn. Retried checks: 6.

| Shape | Turns | Checks/turn | Tool loops/turn | Chunks per tool result |
|---|--:|--:|--:|--:|
| chat | 74 | 5.00 | 1.00 | 1 |
| document | 15 | 7.00 | 2.00 | 3 |
| tool_loop | 48 | 9.17 | 3.08 | 1 |

## Pool `shared` (Tier 1): 137 turns, 7.15 requests and 16,154 tokens per turn (2,258 per request)

Configured load: 17.1 turns/min = 122 requests/min and 276,636 tokens/min on average (busiest minute 183 requests, 423,205 tokens); projected 176,400 requests/day.

| Limit | Limit | Max turns/min | Max turns/day | Used at this load | Headroom | Busiest minute |
|---|--:|--:|--:|--:|--:|--:|
| requests/min | 1,500 requests/minute | 209.7 | 301,959 | 8.2% | 91.8% | 12.2% |
| tokens/min | 1,000,000 tokens/minute | 61.9 | 89,142 | 27.7% | 72.3% | 42.3% |
| **requests/day** | 50,000 requests/day | 4.9 | 6,990 | 352.8% | -252.8% | - |
| spend/10 min (beyond PF-4) | 10,000,000 tokens/minute | 619.0 | 891,424 | 2.8% | 97.2% | 4.2% |
| monthly spend cap (beyond PF-4) | 83,333,333 tokens/day | 3.6 | 5,159 | 478.0% | -378.0% | - |

- **Binding PF-4 limit: requests/day.** Per minute it is tokens/min (max **61.9 turns/min**); per day it is requests/day (max **6,990 turns/day**, 4.9/min sustained).
- **S3 onboarding cap (70% of the binding limit): 4,893 turns/day** (3.4 turns/min sustained; 43.3 turns/min in a busy minute).
- **Beyond PF-4, monthly spend cap binds first** at this check size: 5,159 turns/day, so 70% is **3,611 turns/day**. The lower figure is the one to onboard against.
- The engine's limiter holds the pool at 68% of tokens/min: it queues above 42.1 turns/min.
- In-flight room: 4 calls on a key at a mean 468 ms a call is about 71.8 turns/min **if calls arrived evenly**. It is not a load that passes without refusals: it ignores bursts of arrivals, a chunked result's calls arriving together and the queue allowances, so checks queue, and some can be refused `admission_wait`, well below it.
- After non-production's share of monthly spend cap, production may use 3,499 turns/day at 70% (M0-03).

## Queue waits and refusals

Queue wait per check (ms): p50 0.2, p95 0.6, p99 207.0, max 905.7; 915 checks waited at all, 15 over 100 ms.

| Refusal (no provider call) | Checks |
|---|--:|
| token_rate | 0 |
| admission_wait | 1 |
| admission_queue_full | 0 |
| quota_exhausted | 0 |
| orphan_cap | 0 |

Per tenant (a tenant's own share, M3-07, is refused as `token_rate` too):

| Tenant | Pool | Shape | Turns | Checks/min (share) | Answered tokens/min (share) | Refused | Queue wait p95 (ms) |
|---|---|---|--:|--:|--:|--:|--:|
| t_chatty | shared | chat | 74 | 46.2 (60) | 56,393 (170,000) | 1 | 0.6 |
| t_agentic | shared | tool_loop | 48 | 55.0 (60) | 144,414 (170,000) | 0 | 0.4 |
| t_docs | shared | document | 15 | 13.1 (60) | 72,636 (170,000) | 0 | 182.7 |

Refusal rate 0.109% of checks (`capacity_limited` on 1). Other non-allow outcomes: {'model_failure': 1}.

| Guard point | Checks | Wall p50 (ms) | p95 | p99 | Queue wait p95 (ms) |
|---|--:|--:|--:|--:|--:|
| input | 137 | 433 | 683 | 914 | 0.6 |
| plan | 137 | 405 | 657 | 940 | 0.6 |
| tool_call | 252 | 441 | 694 | 996 | 0.5 |
| tool_result | 252 | 468 | 889 | 1,094 | 11.7 |
| output | 137 | 453 | 738 | 851 | 0.5 |

# M3-09 load test (live: the provider's API, measured latency, real time)

Offered 21.7245 turns/min for 8 min (Tier 1, seed 309): 199 turns, 1,337 checks, 1,427 provider calls (8.2 real minutes). The calls went to the provider.

## What a turn costs

Mean over the mix: **6.72 checks**, **7.17 provider requests** and **16,387 tokens** per turn. Retried checks: 3.

| Shape | Turns | Checks/turn | Tool loops/turn | Chunks per tool result |
|---|--:|--:|--:|--:|
| chat | 103 | 5.00 | 1.00 | 1 |
| document | 28 | 7.00 | 2.00 | 3 |
| tool_loop | 68 | 9.21 | 3.10 | 1 |

## Pool `shared` (Tier 1): 199 turns, 7.17 requests and 16,387 tokens per turn (2,285 per request)

Configured load: 24.9 turns/min = 178 requests/min and 407,630 tokens/min on average (busiest minute 218 requests, 582,117 tokens); projected 256,860 requests/day.

| Limit | Limit | Max turns/min | Max turns/day | Used at this load | Headroom | Busiest minute |
|---|--:|--:|--:|--:|--:|--:|
| requests/min | 1,500 requests/minute | 209.2 | 301,219 | 11.9% | 88.1% | 14.5% |
| tokens/min | 1,000,000 tokens/minute | 61.0 | 87,874 | 40.8% | 59.2% | 58.2% |
| **requests/day** | 50,000 requests/day | 4.8 | 6,973 | 513.7% | -413.7% | - |
| spend/10 min (beyond PF-4) | 10,000,000 tokens/minute | 610.2 | 878,738 | 4.1% | 95.9% | 5.8% |
| monthly spend cap (beyond PF-4) | 83,333,333 tokens/day | 3.5 | 5,085 | 704.4% | -604.4% | - |

- **Binding PF-4 limit: requests/day.** Per minute it is tokens/min (max **61.0 turns/min**); per day it is requests/day (max **6,973 turns/day**, 4.8/min sustained).
- **S3 onboarding cap (70% of the binding limit): 4,881 turns/day** (3.4 turns/min sustained; 42.7 turns/min in a busy minute).
- **Beyond PF-4, monthly spend cap binds first** at this check size: 5,085 turns/day, so 70% is **3,560 turns/day**. The lower figure is the one to onboard against.
- The engine's limiter holds the pool at 68% of tokens/min: it queues above 41.5 turns/min.
- In-flight room: 4 calls on a key at a mean 449 ms a call is about 74.5 turns/min **if calls arrived evenly**. It is not a load that passes without refusals: it ignores bursts of arrivals, a chunked result's calls arriving together and the queue allowances, so checks queue, and some can be refused `admission_wait`, well below it.
- After non-production's share of monthly spend cap, production may use 3,449 turns/day at 70% (M0-03).

## Queue waits and refusals

Queue wait per check (ms): p50 0.3, p95 136.8, p99 599.8, max 1,824.4; 1,337 checks waited at all, 76 over 100 ms.

| Refusal (no provider call) | Checks |
|---|--:|
| token_rate | 9 |
| admission_wait | 5 |
| admission_queue_full | 0 |
| quota_exhausted | 0 |
| orphan_cap | 0 |

Per tenant (a tenant's own share, M3-07, is refused as `token_rate` too):

| Tenant | Pool | Shape | Turns | Checks/min (share) | Answered tokens/min (share) | Refused | Queue wait p95 (ms) |
|---|---|---|--:|--:|--:|--:|--:|
| t_chatty | shared | chat | 103 | 64.4 (60) | 78,074 (170,000) | 3 | 64.2 |
| t_agentic | shared | tool_loop | 68 | 78.2 (60) | 203,845 (170,000) | 5 | 94.4 |
| t_docs | shared | document | 28 | 24.5 (60) | 123,025 (170,000) | 6 | 980.5 |

Refusal rate 1.047% of checks (`capacity_limited` on 14). Other non-allow outcomes: {'model_failure': 14}.

| Guard point | Checks | Wall p50 (ms) | p95 | p99 | Queue wait p95 (ms) |
|---|--:|--:|--:|--:|--:|
| input | 199 | 405 | 642 | 862 | 24.5 |
| plan | 199 | 416 | 652 | 896 | 48.6 |
| tool_call | 370 | 429 | 670 | 888 | 46.2 |
| tool_result | 370 | 475 | 874 | 1,622 | 401.4 |
| output | 199 | 450 | 714 | 798 | 192.7 |

# M3-09 load test (live: the provider's API, measured latency, real time)

Offered 28.966 turns/min for 8 min (Tier 1, seed 309): 257 turns, 1,729 checks, 1,777 provider calls (8.3 real minutes). The calls went to the provider.

## What a turn costs

Mean over the mix: **6.73 checks**, **6.91 provider requests** and **15,038 tokens** per turn. Retried checks: 7.

| Shape | Turns | Checks/turn | Tool loops/turn | Chunks per tool result |
|---|--:|--:|--:|--:|
| chat | 133 | 5.00 | 1.00 | 1 |
| document | 32 | 7.00 | 2.00 | 3 |
| tool_loop | 92 | 9.13 | 3.07 | 1 |

## Pool `shared` (Tier 1): 257 turns, 6.91 requests and 15,038 tokens per turn (2,175 per request)

Configured load: 32.1 turns/min = 222 requests/min and 483,083 tokens/min on average (busiest minute 265 requests, 593,374 tokens); projected 319,860 requests/day.

| Limit | Limit | Max turns/min | Max turns/day | Used at this load | Headroom | Busiest minute |
|---|--:|--:|--:|--:|--:|--:|
| requests/min | 1,500 requests/minute | 216.9 | 312,392 | 14.8% | 85.2% | 17.7% |
| tokens/min | 1,000,000 tokens/minute | 66.5 | 95,760 | 48.3% | 51.7% | 59.3% |
| **requests/day** | 50,000 requests/day | 5.0 | 7,231 | 639.7% | -539.7% | - |
| spend/10 min (beyond PF-4) | 10,000,000 tokens/minute | 665.0 | 957,600 | 4.8% | 95.2% | 5.9% |
| monthly spend cap (beyond PF-4) | 83,333,333 tokens/day | 3.8 | 5,542 | 834.8% | -734.8% | - |

- **Binding PF-4 limit: requests/day.** Per minute it is tokens/min (max **66.5 turns/min**); per day it is requests/day (max **7,231 turns/day**, 5.0/min sustained).
- **S3 onboarding cap (70% of the binding limit): 5,062 turns/day** (3.5 turns/min sustained; 46.6 turns/min in a busy minute).
- **Beyond PF-4, monthly spend cap binds first** at this check size: 5,542 turns/day, so 70% is **3,879 turns/day**. The lower figure is the one to onboard against.
- The engine's limiter holds the pool at 68% of tokens/min: it queues above 45.2 turns/min.
- In-flight room: 4 calls on a key at a mean 417 ms a call is about 83.2 turns/min **if calls arrived evenly**. It is not a load that passes without refusals: it ignores bursts of arrivals, a chunked result's calls arriving together and the queue allowances, so checks queue, and some can be refused `admission_wait`, well below it.
- After non-production's share of monthly spend cap, production may use 3,758 turns/day at 70% (M0-03).

## Queue waits and refusals

Queue wait per check (ms): p50 0.3, p95 229.6, p99 519.0, max 1,634.4; 1,729 checks waited at all, 144 over 100 ms.

| Refusal (no provider call) | Checks |
|---|--:|
| token_rate | 42 |
| admission_wait | 10 |
| admission_queue_full | 0 |
| quota_exhausted | 0 |
| orphan_cap | 0 |

Per tenant (a tenant's own share, M3-07, is refused as `token_rate` too):

| Tenant | Pool | Shape | Turns | Checks/min (share) | Answered tokens/min (share) | Refused | Queue wait p95 (ms) |
|---|---|---|--:|--:|--:|--:|--:|
| t_chatty | shared | chat | 133 | 83.1 (60) | 100,726 (170,000) | 5 | 112.7 |
| t_agentic | shared | tool_loop | 92 | 105.0 (60) | 262,954 (170,000) | 24 | 197.4 |
| t_docs | shared | document | 32 | 28.0 (60) | 108,838 (170,000) | 23 | 966.8 |

Refusal rate 3.008% of checks (`capacity_limited` on 52). Other non-allow outcomes: {'model_failure': 52}.

| Guard point | Checks | Wall p50 (ms) | p95 | p99 | Queue wait p95 (ms) |
|---|--:|--:|--:|--:|--:|
| input | 257 | 385 | 616 | 745 | 169.0 |
| plan | 257 | 391 | 647 | 794 | 139.9 |
| tool_call | 479 | 405 | 613 | 977 | 86.1 |
| tool_result | 479 | 426 | 820 | 1,376 | 403.9 |
| output | 257 | 426 | 658 | 873 | 155.1 |

