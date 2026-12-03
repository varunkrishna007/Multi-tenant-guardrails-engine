# M7-10 step 5: the shared store's cost, three versions

[What they are and what the figures mean](../../docs/m7-10-shared-store.md#what-it-costs). Each report below is `python -m bench.shared_store`'s own, on the same machine and server.

## Before A (one synchronous round trip per counter operation)

`python -m bench.shared_store`, 200 checks a row in the first table, on a 8-core development machine with a Valkey 8 container on loopback. The fake model answers at once; the repeat counts, token-rate limiter and tenant quotas are on. The load average at the end was 0.9.

| Scenario | Store calls a check (sync + async) | Loop held by sync calls, a check | One check, p50 / p99 |
|---|---|---|---|
| No shared store | 0.0 + 0.0 | 0.00 ms | 0.90 / 1.29 ms |
| Shared store, nearby (loopback) | 15.0 + 3.7 | 5.26 ms | 8.05 / 10.05 ms |
| Each reply 1 ms late | 15.1 + 3.7 | 35.55 ms | 48.32 / 58.01 ms |
| Each reply 5 ms late | 15.2 + 3.7 | 103.45 ms | 130.71 / 139.67 ms |

At about 50 checks a second (8 callers, each pausing between checks), for 7 s:

| Store | Checks answered | Check p50 / p99 | Longest loop stall | The same without garbage collection |
|---|---|---|---|---|
| No shared store | 339 | 4.8 / 20.2 ms | 14 ms | 13 ms |
| Healthy, nearby | 289 | 23.3 / 109.1 ms | 71 ms | 71 ms |
| 1 ms late | 164 | 140.4 / 389.3 ms | 131 ms | 131 ms |
| 5 ms late | 64 | 498.8 / 1099.8 ms | 350 ms | 350 ms |

With 8 callers, for 7 s from the moment of the fault:

| Store | Longest loop stall | The same without garbage collection | Longest garbage collection | Checks answered | Check p50 / p99 | Verdicts |
|---|---|---|---|---|---|---|
| No shared store | 45 ms | 6 ms | 41 ms | 4150 | 2.2 / 5.5 ms | allow 4150 |
| Healthy, nearby | 94 ms | 25 ms | 80 ms | 960 | 34.9 / 60.2 ms | allow 960 |
| **1 ms late** (a store in the same zone) | 172 ms | 172 ms | 2 ms | 203 | 233.7 / 355.8 ms | allow 203 |
| 2 ms late | 248 ms | 248 ms | 1 ms | 159 | 277.1 / 474.2 ms | allow 159 |
| 5 ms late | 347 ms | 347 ms | 1 ms | 327 | 3.1 / 739.7 ms | allow 327 (store out at the end) |
| 9 ms late (at about the slow limit) | 130 ms | 129 ms | 47 ms | 3852 | 2.4 / 29.5 ms | allow 3852 (store out at the end) |
| 20 ms late (over it) | 213 ms | 213 ms | 40 ms | 3786 | 2.5 / 31.4 ms | allow 3786 (store out at the end) |
| 45 ms late (just under the timeout) | 301 ms | 301 ms | 73 ms | 3726 | 2.4 / 30.0 ms | allow 3726 (store out at the end) |
| Stops answering | 116 ms | 116 ms | 71 ms | 3850 | 2.4 / 26.9 ms | allow 3850 (store out at the end) |
| Connections dropped | 71 ms | 12 ms | 69 ms | 3894 | 2.5 / 26.9 ms | allow 3894 (store out at the end) |

## A (one script per step, synchronous)

`python -m bench.shared_store`, 200 checks a row in the first table, on a 8-core development machine with a Valkey 8 container on loopback. The fake model answers at once; the repeat counts, token-rate limiter and tenant quotas are on. The load average at the end was 1.0.

| Scenario | Store calls a check (sync + async) | Loop held by sync calls, a check | One check, p50 / p99 |
|---|---|---|---|
| No shared store | 0.0 + 0.0 | 0.00 ms | 0.91 / 1.14 ms |
| Shared store, nearby (loopback) | 4.0 + 1.9 | 2.10 ms | 3.90 / 4.71 ms |
| Each reply 1 ms late | 4.0 + 1.9 | 10.08 ms | 15.85 / 22.92 ms |
| Each reply 5 ms late | 4.1 + 1.9 | 29.18 ms | 42.12 / 49.34 ms |

At about 50 checks a second (8 callers, each pausing between checks), for 7 s:

| Store | Checks answered | Check p50 / p99 | Longest loop stall | The same without garbage collection |
|---|---|---|---|---|
| No shared store | 335 | 5.3 / 22.2 ms | 12 ms | 12 ms |
| Healthy, nearby | 315 | 14.4 / 48.4 ms | 24 ms | 24 ms |
| 1 ms late | 310 | 18.4 / 132.7 ms | 24 ms | 24 ms |
| 5 ms late | 193 | 89.4 / 420.0 ms | 82 ms | 82 ms |

With 8 callers, for 7 s from the moment of the fault:

| Store | Longest loop stall | The same without garbage collection | Longest garbage collection | Checks answered | Check p50 / p99 | Verdicts |
|---|---|---|---|---|---|---|
| No shared store | 47 ms | 5 ms | 45 ms | 4069 | 2.3 / 5.3 ms | allow 4069 |
| Healthy, nearby | 12 ms | 12 ms | 1 ms | 1779 | 15.8 / 21.2 ms | allow 1779 |
| **1 ms late** (a store in the same zone) | 147 ms | 68 ms | 120 ms | 587 | 60.4 / 168.8 ms | allow 587 |
| 2 ms late | 83 ms | 83 ms | 2 ms | 405 | 99.0 / 151.5 ms | allow 405 |
| 5 ms late | 138 ms | 138 ms | 3 ms | 269 | 173.2 / 211.9 ms | allow 269 |
| 9 ms late (at about the slow limit) | 109 ms | 109 ms | 48 ms | 3756 | 2.7 / 15.7 ms | allow 3756 (store out at the end) |
| 20 ms late (over it) | 91 ms | 85 ms | 87 ms | 3744 | 2.7 / 17.1 ms | allow 3744 (store out at the end) |
| 45 ms late (just under the timeout) | 294 ms | 294 ms | 78 ms | 3650 | 2.7 / 15.2 ms | allow 3650 (store out at the end) |
| Stops answering | 163 ms | 163 ms | 68 ms | 3728 | 2.6 / 14.9 ms | allow 3728 (store out at the end) |
| Connections dropped | 85 ms | 9 ms | 82 ms | 3800 | 2.7 / 15.4 ms | allow 3800 (store out at the end) |

## B, as built (the final code)

`python -m bench.shared_store`, 200 checks a row in the first table, on a 8-core development machine with a Valkey 8 container on loopback. The fake model answers at once; the repeat counts, token-rate limiter and tenant quotas are on. The load average at the end was 0.8.

| Scenario | Store calls a check (sync + async) | Loop held by sync calls, a check | One check, p50 / p99 |
|---|---|---|---|
| No shared store | 0.0 + 0.0 | 0.00 ms | 0.86 / 1.01 ms |
| Shared store, nearby (loopback) | 0.0 + 5.9 | 0.00 ms | 3.29 / 4.28 ms |
| Each reply 1 ms late | 0.0 + 5.9 | 0.04 ms | 11.50 / 17.81 ms |
| Each reply 5 ms late | 0.1 + 5.9 | 0.45 ms | 36.92 / 44.76 ms |

At about 50 checks a second (8 callers, each pausing between checks), for 7 s:

| Store | Checks answered | Check p50 / p99 | Longest loop stall | The same without garbage collection |
|---|---|---|---|---|
| No shared store | 337 | 5.6 / 19.6 ms | 12 ms | 11 ms |
| Healthy, nearby | 298 | 28.8 / 41.2 ms | 12 ms | 11 ms |
| 1 ms late | 280 | 37.0 / 49.0 ms | 12 ms | 11 ms |
| 5 ms late | 281 | 39.1 / 105.2 ms | 40 ms | 10 ms |

With 8 callers, for 7 s from the moment of the fault:

| Store | Longest loop stall | The same without garbage collection | Longest garbage collection | Checks answered | Check p50 / p99 | Verdicts |
|---|---|---|---|---|---|---|
| No shared store | 44 ms | 7 ms | 42 ms | 4056 | 2.4 / 5.0 ms | allow 4056 |
| Healthy, nearby | 69 ms | 3 ms | 68 ms | 2242 | 14.3 / 22.2 ms | allow 2242 |
| **1 ms late** (a store in the same zone) | 47 ms | 10 ms | 47 ms | 1888 | 18.9 / 35.9 ms | allow 1888 |
| 2 ms late | 50 ms | 7 ms | 46 ms | 1237 | 33.0 / 55.9 ms | allow 1237 |
| 5 ms late | 12 ms | 12 ms | 1 ms | 719 | 75.1 / 99.4 ms | allow 719 |
| 9 ms late (at about the slow limit) | 52 ms | 13 ms | 51 ms | 3013 | 3.3 / 126.2 ms | allow 3013 (store out at the end) |
| 20 ms late (over it) | 62 ms | 26 ms | 61 ms | 3262 | 3.0 / 212.0 ms | allow 3262 (store out at the end) |
| 45 ms late (just under the timeout) | 72 ms | 50 ms | 72 ms | 3117 | 3.1 / 29.9 ms | allow 3117 (store out at the end) |
| Stops answering | 65 ms | 4 ms | 65 ms | 3820 | 3.0 / 15.9 ms | allow 3820 (store out at the end) |
| Connections dropped | 64 ms | 3 ms | 63 ms | 3963 | 3.0 / 13.2 ms | allow 3963 (store out at the end) |
