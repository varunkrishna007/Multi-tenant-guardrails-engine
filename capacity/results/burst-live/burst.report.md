# Burst test (live)

**Verdict:** the 10 s window passed the flat test, as did the control.

- 429 answers: 0. Input tokens in measured calls: 2,734,349.
- Solo calls: 14, p50 501 ms, p95 682 ms. Attempt deadline 1,080 ms.

| Arm | Bursts | Calls | p50 minus solo, ms (95% interval) | p95 ms | Slowest ms | Unanswered | Flat | Spike: median s | Tokens a second |
|---|---|---|---|---|---|---|---|---|---|
| burst-5s | 14 | 266 | -7 (-52 to +17) | 785 | 1,568 | 0 | yes | 2.8 | 20,729 |
| burst-10s | 14 | 574 | -14 (-59 to +8) | 637 | 974 | 0 | yes | 5.5 | 23,017 |

| After each spike | Calls | p50 ms | p95 ms | Unanswered |
|---|---|---|---|---|
| probe-5s | 14 | 497 | 673 | 0 |
| probe-10s | 14 | 468 | 578 | 0 |

p50 of the 10 s spikes minus the 5 s spikes: -8 ms (-27 to +6).
