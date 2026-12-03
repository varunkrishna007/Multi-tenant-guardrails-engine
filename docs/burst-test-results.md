# Burst test: result

One live run, made once, on 27 November 2026. It asked whether the provider takes a spike as long
as a **10 s** token bucket would let out, from one key, as well as it takes today's **5 s** one.
What was sent, how a spike was sized and how the result is read were fixed beforehand in
[`burst-test-scope.md`](burst-test-scope.md).

## Result

**On the lines fixed before the run: the 10 s window passed the flat test, and so did the 5 s
control.** All 886 calls answered. **No call got a 429.**

| Arm | Spikes | Calls | Median call minus solo median, ms (95% interval) | p95 ms | Slowest ms | Unanswered | Flat |
|---|---|---|---|---|---|---|---|
| `burst-5s` (19 calls each) | 14 | 266 | -7 (-52 to +17) | 785 | 1,568 | 0 | yes |
| `burst-10s` (41 calls each) | 14 | 574 | -14 (-59 to +8) | 637 | 974 | 0 | yes |

The 14 `solo` calls had a median of 501 ms and a p95 of 682 ms. The lines: the upper end of the
interval at most +200 ms, a p95 within the 1,080 ms attempt deadline, and no call over 2,160 ms.

| Spike, as it went out (medians) | `burst-5s` | `burst-10s` |
|---|---|---|
| Time from release to the last call's end | 2.8 s | 5.5 s |
| Input tokens a second over that time | 20,729 | 23,017 |

| One call, 2 s after each spike | Calls | p50 ms | p95 ms | Unanswered |
|---|---|---|---|---|
| `probe-5s` | 14 | 497 | 673 | 0 |
| `probe-10s` | 14 | 468 | 578 | 0 |

The median call in the 10 s spikes minus the median in the 5 s spikes: -8 ms (-27 to +6). The
probes and this difference are descriptive. No verdict rests on them.

## What it shows, and what it doesn't

**It shows** that on this day the provider took 14 spikes of 41 calls (about 127,000 input tokens
in about 5.5 s) from one key, with call times no worse than a call sent alone, and no 429.

**It doesn't show:**

- **A long spike near the quota.** Each spike followed 30 s of quiet. The most input tokens in
  calls ending within any 60 s of the run was 192,220, under a fifth of the 1,000,000 a minute
  quota. The limiter also allows a spike inside a busy minute, and that is still untested.
- **More than one key.** A pool with several keys can send 4 calls at once on each.
- **Other call sizes.** Every call counted about 3,100 tokens. A three-call tool result's calls
  count about 5,500 each.
- **A longer stretch than 41 calls.** If the engine's token estimate were exact, a 10 s window
  would let out 46.
- **Small slowdowns.** The scope's [power check](burst-test-scope.md#how-the-result-is-read-fixed-in-advance)
  found, at best, that a slowdown of 250 ms would always be caught and one of 150 ms mostly not.
- **Other days, regions or text.** One region, one machine, one half hour, made-up plain English,
  and 14 spikes an arm.

## Described after the fact

These weren't set out in the scope. Read them as leads.

- **The control had the slower tail.** Two of the 266 calls in the 5 s spikes took longer than
  the 1,080 ms deadline (the slowest 1,568 ms), and none of the 574 in the 10 s spikes did. Its
  p95 was also higher. Neither says longer spikes are faster: the clauses passed in both arms,
  and one run can't tell a slow tail from chance.
- **The spikes went out slower than rehearsed.** The dry run, on latencies recorded the day
  before, sent them at 25,000 to 26,000 tokens a second; calls took a little longer live (a median
  near 0.49 s against 0.44 s), so they went out at about 21,000 to 23,000.

## The setting: 5 s or 10 s (open, for the project owner)

**This run changes no setting, and this page doesn't decide it.** The default stays 5 s
(`burst_capacity_s`, a per-project platform setting). The run removes one unknown, within the
limits above. What a change would buy and cost comes from the
[offline replay](burst-test-scope.md#what-the-replay-says-first-offline) of the live capacity
ramp, reserving the engine's estimate as shipped (means of three latency seeds, 4,607 checks):

| | 5 s (today) | 10 s |
|---|---|---|
| Checks blocked `token_rate` | 50.7 (1.10%) | 33.3 (0.72%) |
| Checks blocked by any capacity limit | 1.22% | 0.80% |
| The same at the top step | 2.42% | 1.87% |
| Three-call tool results blocked | 25.0 | 19.0 |
| **Sustained ceiling, input tokens a minute** | **627,692** | **582,857 (7% lower)** |
| Bucket, tokens | 52,308 | 97,143 |
| Longest flat-out stretch for this call shape | 19 calls | 41 calls |

- **For 10 s:** about a third fewer `token_rate` blocks, about 0.4 points of all checks.
- **Against:** a 7% lower sustained ceiling, because the limiter promises that no minute carries
  more than its target, so a bigger bucket must refill more slowly. **The replay can't show this
  cost:** its ramp stays under both ceilings. A project running near the ceiling would feel it.
- **The replay is not the provider.** It answers every spike at recorded speed. The live run above
  is the only evidence on the provider's side, from a quiet key.

## Calls, tokens and cost

| | |
|---|---|
| Calls | **886**, all answered, none resent (the run's ceiling 886, the harness's 1,000) |
| Input tokens, as the provider counted them | **2,746,752** of the 3,000,000 cap; 3,098 to 3,103 a call |
| Planned, at the recorded 3,100 a call | 2,746,600 |
| What the engine's estimate said | 5,289,420: the count was 0.52 times it, as in the load tests for this text |
| Cost at $0.10 a million input tokens | about $0.27 |
| Time | 24 minutes |

## The run and its records

- **When and what:** 27 November 2026, from 11:33:08 to 11:57:24 UTC, at commit `f42e8ad`. Exit
  status 0, no stop.
- **Approval:** the project owner's decisions of 27 November 2026, as the
  [scope](burst-test-scope.md) states. One attempt: another run needs a new decision.
- **Records:** [`capacity/results/burst-live/`](../capacity/results/burst-live/): one line per
  call (`burst.live.jsonl`), the runner's summary (`burst.md`), its error output (`burst.err`,
  empty), the report (`burst.report.md`) and `RESULT`. They hold arm names, rounds, timings,
  outcomes, token counts and the plan's hash: **no content, no provider text and no key.**
- **Checking the figures:** `python -m capacity.burst_live report --records
  capacity/results/burst-live/burst.live.jsonl` makes the report again, and
  [`tests/capacity/test_burst_results.py`](../tests/capacity/test_burst_results.py) checks it and
  this page against the records.
