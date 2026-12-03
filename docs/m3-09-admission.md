# M3-09: why the engine blocked checks below capacity, and what changed (26 November 2026)

The [live load test](m3-09-live-results.md) blocked 257 of 4,607 checks with the engine's own capacity limits: 216 `admission_wait` and 41 `token_rate`. The blocked share rose from 0.38% to 8.8% with load, and 70 of 170 three-call tool results were blocked. All of it happened well below the rate the report gave as admission control's ceiling (about 83 turns a minute).

**A live capacity run later the same day confirmed the change at the same loads:** the engine's own blocks fell from 257 of 4,607 checks (5.6%) to 67 of 4,498 (1.5%). That is more than the offline replay predicted. It is one run, from one region, with synthetic text, and it didn't reach the rate limiter's ceiling. [The comparison](#the-confirming-live-run) is at the end.

## How it was reproduced

`uv run python -m capacity.live_like` runs the live ramp again offline: the same offered rates, mix and arrivals, on a virtual clock, with latency drawn from the live records and token counts close to Google's. With the engine as it was, the mean of three latency seeds came close to the live run: 225.7 blocked checks (live 257), 181.7 `admission_wait` (216), 44.0 `token_rate` (41), 71.7 three-call tool results blocked (70) and 61.3 checks blocked after sending calls (63).

## Cause

**One test caused the `admission_wait` blocks.** A key has 4 calls in flight at most. When a new call couldn't start, the gateway predicted its wait and refused it at once if the prediction was longer than the guard point's queue allowance (100 ms on `plan`, `tool_call` and `output`, 300 ms on `input`, 400 ms on `tool_result`). In an instrumented replay (one seed), all 220 admission refusals of calls came from that test. The other test, whether the wait plus the call still fits the check's budget, never fired.

**The prediction ran far too high.**

- The median predicted wait was 508 ms. The median time until a call on the key next ended was 76 ms.
- Of 216 refusals with nothing queued ahead, 168 (78%) would have had a slot within the allowance.
- With all 4 slots busy, the prediction adds up what the 4 calls have left and divides by 4. That is the average time left, but the first slot comes free when the soonest call ends.
- Each call's expected time also includes a 380 ms allowance for slow time windows.

So the engine blocked a check without spending any of the wait it was allowed.

**The report's "ceiling"** was the number of slots divided by the mean call time. It assumes calls arrive evenly. It ignores bursts, a chunked result's calls arriving together, and the queue allowances. The report now says so.

**Partly sent checks.** A large tool result is split into chunks, and the chunks are submitted together. Each needs its own slot and its own draw from the project's token bucket. (The all-or-nothing charge for chunks covers a tenant's share only, and shares were off in the live run.) A later chunk could be refused by the same test after earlier ones had been sent. The paid calls were wasted, and a client's retry would pay for them again.

## What changed

1. **A predicted wait no longer refuses a check for being longer than the queue allowance.** The check queues, and is refused if its allowance really runs out. The budget test stays: a check whose wait plus call can't fit its budget is still refused at once, with no provider call. So that this works for checks already waiting, the queue is also woken when a call ignores its cancellation and keeps its slot: if every slot is held that way, the waiting checks fail then.
2. **Once one chunk of a check has been sent, the others wait as long as the check's budget still covers the call.** The budget, a full queue and an open circuit breaker can still end the wait. A chunk's own retry isn't treated this way unless another chunk of its check has been sent.
3. **The queue allowance is 400 ms at every guard point.** It was 300 ms on `input` and 100 ms on `plan`, `tool_call` and `output`; `tool_result` already had 400 ms. This was the project owner's decision, trading some waiting for fewer blocks ([R6.3](DECISIONS.md)).

The attempt deadlines, the check budgets, the in-flight limit and the rate limiter are unchanged.

## Replay results

Mean of three latency seeds, out of 4,607 checks. "First two changes" still has the old allowances.

| | Live run | Replay, before | Replay, first two changes | Replay, all three |
|---|--:|--:|--:|--:|
| `admission_wait` | 216 | 181.7 | 45.3 | **5.3** |
| `token_rate` | 41 | 44.0 | 52.7 | 50.7 |
| Blocked, all steps | 5.6% | 4.9% | 2.1% | **1.2%** |
| Blocked, top step | 8.8% | 7.1% | 3.9% | **2.4%** |
| Three-call tool results blocked, of 170 | 70 | 71.7 | 23.3 | 25.0 |
| Checks blocked after sending calls | 63 | 61.3 | 5.7 | 6.7 |
| Calls those checks had sent | 99 | 97.0 | 6.3 | 7.7 |
| Check wall time p99 (ms) | 736 | 714 | 815 | 837 |
| Slowest check (ms) | 1,589 | 1,796 | 1,839 | 1,996 |

By step, with all three changes: 0.00%, 0.11%, 0.90% and 2.42% blocked, at the live run's four rates. The test `tests/capacity/test_live_like.py` holds one seed to `admission_wait` under 0.3% of checks overall (0.5% at any step) and `token_rate` under 1.5% overall (3% at the top step).

**What it costs.**

- A check that has to queue can now wait longer: up to 300 ms more than before, on four of the five guard points, before it is answered or blocked. In the replay the p99 check time rose by about 120 ms, and no check came near its 3-second budget. Live it rose by more, from 736 to 1,073 ms, in a slower window with more retries (see [the comparison](#the-confirming-live-run)).
- A partly sent check can wait up to its remaining budget, including for tokens that other tenants have used. It holds its queue place for that long.
- **It can hold the line.** While a partly sent chunk at the head of a key's queue waits for tokens, nothing behind it on that key can start, even with a slot free. Before, a waiting call could hold the line for 400 ms at most. Now this one can for as long as its budget allows: about 2.1 s for a full-size chunk, and a little longer for a smaller one. It is bounded. The calls behind keep their own limits: one that isn't partly sent itself is still refused when its own 400 ms runs out, so it can be blocked because the head held the line, and one that is can wait as long as its own budget allows. With the token limiter or tenant shares on, `input`, `output`, `plan` and `tool_call` checks are queued ahead of `tool_result` chunks, so the calls behind are other tool results and non-production traffic.
- Under sustained overload more calls are queued at once, so the queue's 64 places can fill sooner (`admission_queue_full`).
- The retry hint (`retry_after_ms`) still comes from the same prediction, so it can be longer than needed. It stays between 100 ms and 10 s.

## What remains: `token_rate`

The remaining blocks are mostly `token_rate`, and this change doesn't remove them. **They are accepted for now.** The project's token bucket holds 5 seconds of its rate, 52,307 tokens at the defaults, and a three-chunk result reserves about 45,000. A burst can therefore meet the bucket while the per-minute use is well below the limiter's ceiling: about 72% at the replay's top step. In the confirming live run 51 of 4,498 checks were blocked `token_rate` (1.1%), 42 of them at the top step.

A longer burst window reduced these blocks in a trial replay but didn't remove them, and it would send bigger spikes to the provider. That has never been tested against the provider. **Follow-up:** a burst test before any change to the bucket. It is now scoped, with a fuller replay, in [`burst-test-scope.md`](burst-test-scope.md). It ran on 27 November 2026 ([results](burst-test-results.md)); the bucket is unchanged.

## The latency model wasn't re-fitted

The live calls were faster than R6.3's expected-latency model. It is unchanged, because:

- **It gave no gain once checks could wait.** In the replay, cutting the 380 ms time-window allowance to 100 ms on top of all three changes blocked 54.3 checks against 56.0, which is within the spread between seeds. Alone, with the engine as it was, that cut removed about 30% of the blocks.
- **It would cut the attempt deadlines**, which come from the same expected latency, and so risk more timeouts and retries.
- **The evidence is one region and one time window.** The second-region profile hasn't been run, and earlier profiles found that latency varies with the time of day.

## The replay's limits

*These are why a replay's figures aren't a forecast. The confirming run, below, came in above them.*

- Latencies are drawn independently from one run's records. A slow spell, where many calls are slow together, isn't modelled.
- It has no provider timeouts, errors or retries: the records it draws from are checks answered with one call.
- A three-chunk result's calls have no latency records of their own size. In the live run they counted about 5,500 to 5,700 tokens each. They draw from the single calls of 4,000 tokens and over, the largest of which counted 5,441, so their latency may be slightly low.
- Its token counts are a fit: 0.467 tokens for each estimated text token (from the live direct runs), plus the engine's estimate for the questions, plus 450 a call, a constant chosen so that tokens a minute match the live run's. It is within 7% at each step.

## The confirming live run

26 November 2026, 08:27:53 to 09:00:54 UTC, at commit `562389e`. It finished with no stop: **4,739 provider calls and 10,565,531 input tokens** (about $1.06 at list price). Its records and printed report are in [`capacity/results/m3-09-live-2/`](../capacity/results/m3-09-live-2/).

**The plan.** The same ramp as the first run: 25%, 50%, 75% and 100% of the limiter's ceiling as the offline estimate gives it, 8 minutes a step, seed 309, safety floor only, synthetic benign text. The offline simulation now blocks fewer checks, which raises its estimate of a turn's cost, so the four rates came out about 2% lower: 7.24, 14.48, 21.72 and 28.97 turns a minute, where the first run offered 7.39, 14.77, 22.16 and 29.55. The ceilings were 5,250 calls and 17,000,001 tokens, from the plan's worst case of 5,249 calls and 17.0M.

### The two runs

The figures are recomputed from each run's records. The runs aren't exactly alike: the second offered 2% less, 672 turns arrived against 687, and it ran at another time of day.

| | First run (before the change) | Second run (after it) |
|---|--:|--:|
| Checks | 4,607 | 4,498 |
| Blocked by the engine's capacity limits | 257 (5.58%) | **67 (1.49%)** |
| `admission_wait` / `token_rate` | 216 / 41 | 16 / 51 |
| By step | 2/522, 19/947, 81/1,374, 155/1,764 | 0/517, 1/915, 14/1,337, 52/1,729 |
| By step, share | 0.38%, 2.0%, 5.9%, 8.8% | 0.00%, 0.11%, 1.0%, 3.0% |
| Three-call tool results blocked | 70 of 170 (41%) | 28 of 166 (17%) |
| Checks blocked after sending calls (calls sent) | 63 (99) | 8 (9) |
| Attempts cancelled at their deadline | 3 | 23 |
| Check wall time p50 / p95 / p99 / slowest (ms) | 385 / 593 / 736 / 1,589 | 428 / 708 / 1,073 / 2,004 |

- All 8 checks blocked after sending were `token_rate`. The other 59 blocked checks had sent nothing.
- Blocked, by guard point: `tool_result` 56, `output` 6, `tool_call` 4, `input` 1, `plan` none.
- All 23 cancelled attempts, in 22 checks, were answered on retry. No check was blocked by a timeout.
- No check outlived its budget. The slowest took 2,004 ms of 3,000.
- **One escalation.** A three-call `tool_result` check escalated on policy, over synthetic benign text, so it is a false positive. The records hold no content, so it can't be examined. The first run had none.

### What the replay predicted, and where it missed

The like-for-like prediction is the replay at the second run's own rates (mean of three latency seeds). The figures under "Replay results" above are at the first run's rates, which are about 2% higher, so they predict a few more blocks.

| | Replay at the second run's rates | Replay at the first run's rates | Second run, live |
|---|--:|--:|--:|
| Provider calls | 4,739 | 4,851 | 4,739 |
| Input tokens | 10.52M | 10.79M | 10.57M |
| Blocked | 45.0 (1.0%) | 56.0 (1.22%) | **67 (1.49%)** |
| `admission_wait` | 3.3 | 5.3 | **16** |
| `token_rate` | 41.7 | 50.7 | 51 |
| Blocked, top step | 2.0% | 2.4% | 3.0% |
| Three-call tool results blocked | 25.3 of 166 | 25.0 of 170 | 28 of 166 |
| Checks blocked after sending | 4.3 | 6.7 | 8 |
| Check wall time p50 / p99 (ms) | 394 / 811 | 396 / 837 | 428 / 1,073 |
| Slowest check (ms) | 1,848 | 1,996 | 2,004 |

- **The volume was predicted closely. The blocks and the slow tail weren't:** both came in higher than predicted.
- **`admission_wait` was well above the prediction:** 16 checks, 0.36% of all checks and 0.58% at the top step. That is also above the 0.3% and 0.5% that `tests/capacity/test_live_like.py` allows the replay. The other bounds in that test would hold for the live figures (`token_rate` 1.13% overall and 2.4% at the top step, 8 checks blocked after sending, 17% of three-call results blocked). **The bounds are unchanged.** They bound the replay, not a live run.
- **Calls were slower in this window, measured from one machine.** Among allowed checks that made one call and queued for under 5 ms (4,236 in the first run, 4,006 in the second), the p50 went from 386 to 423 ms, the p95 from 580 to 633 ms and the p99 from 706 to 792 ms. The p50 rose by 7% to 12% in each of four call-size groups. Attempts cancelled at their deadline went from 3 to 23.
- **The p99 check time** rose from 736 to 1,073 ms. Of the 45 checks at or above the p99 (1,073.3 ms), 43 had retried a cancelled attempt, had queued for 100 ms or more, or both: 21 retried only, 21 queued only and 1 both. The other 2 had done neither. A chunked check's queue wait is added up over its calls. With all retried and queued checks left out, the p99 is 813 ms, against 733 ms in the first run.

These are observations from the records. The replay has no provider timeouts or retries, and its latencies come from the first run. Whether that, or anything else, accounts for the miss hasn't been tested.

### What it confirms, and what it doesn't

**Confirmed, at these loads:** with the change, far fewer checks are blocked by the engine's own limits, `admission_wait` most of all, and few checks are blocked after sending calls.

**Not shown:** how the limiter behaves at its ceiling (the top step averaged 483,083 tokens a minute, 71% of 680,000; reaching it would take about 1.5 times the top rate and about 16M tokens); a second region; domain packs; real traffic. And 52 of 1,729 checks (3.0%) were still blocked at the top step, mostly tool results.
