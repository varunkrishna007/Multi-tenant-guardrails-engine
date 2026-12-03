# M3-09 live load test: results (26 November 2026)

Three runs against Gemini Decision 1 on one Tier 1 project, one after another, from about 01:33 to 04:06 UTC, at commit `77fc9f5`. The text was synthetic and benign. The plan and the gates are in [`docs/m3-09-load-test.md`](m3-09-load-test.md), section 6.

No stop rule fired and the provider refused nothing. One call timed out. In all there were **7,177 provider calls and about 50.0M input tokens** (about $5.00 at the list price of $0.10 per million; this isn't the bill). The plan was 6,782 calls and 73.1M tokens. The token figure is Google's reported count, with the engine's estimate for calls that reported none (cancelled and timed-out calls).

**A second capacity run** was made later the same day, after admission control was changed. It is reported [below](#a-second-capacity-run-after-the-admission-change). Apart from that section and where they say otherwise, the figures on this page are from the first three runs.

## In short

- **Capacity.** Of 4,607 checks, 4,350 were allowed and **257 were blocked by the engine's own capacity limits** (216 `admission_wait`, 41 `token_rate`). The blocked share rose with load, from 0.38% to **8.8%** at the top step.
- **Chunked tool results were hit hardest.** Of 170 `tool_result` checks that took three calls each, **70 were blocked (41%)**.
- **After the admission change** (second capacity run): 67 of 4,498 checks blocked (1.5%), 3.0% at the top step.
- **Daily limit.** Over the two capacity runs, of the provider's three limits, requests per day binds first, at about 7,000 to 7,650 turns a day. The monthly spend cap is lower, at about 5,100 to 5,800. 70% of that is about 3,560 to 4,075 turns a day for this mix (about 3,650 to 4,075 in the first run, 3,560 to 3,880 in the second). **Plan from about 3,560 turns a day** (see below).
- **Latency.** The floor-sized call had a p50 of 444 ms against 675 ms modelled. The largest calls had p50s of about 550 to 730 ms against 880 and 1,180 ms.

## Read these limits first

1. **No second region.** The latency and largest-call runs came from the same development machine as the earlier measurements. The backlog asks for a latency profile from a second region, and that is still not done. All the figures also come from one time window, and earlier profiles found that the provider's latency varies with the time of day.
2. **The synthetic text is cheap in Google's tokens.** In the direct runs Google counted 52% to 75% of the tokens the plan estimated. In the capacity run a turn cost 14,300 to 16,000 tokens, where the offline estimate for the same mix was about 23,000. Real text may cost more per turn, which would lower the turns-a-day figures. The "largest compilable" calls were the largest by the engine's estimate, but smaller in Google's tokens than planned.
3. **The ramp didn't reach the limiter's ceiling.** The steps were 25%, 50%, 75% and 100% of a ceiling worked out from those offline estimates (29.5 turns a minute). With Google's counts the ceiling is about 42.6 to 47.5 turns a minute. The top step averaged 468,761 tokens a minute, **69% of the 680,000** the limiter allows, and its busiest minute 577,813 (85%). So this run doesn't show how the limiter behaves under a sustained load at its ceiling. It did refuse 41 checks below it.
4. **A narrow mix.** The safety floor only, no domain pack, per-tenant shares off, three turn shapes (chat, tool loop, document), 8 minutes a step, 687 turns in all. Packs add questions, and so tokens.
5. **Refused checks make a turn look cheaper.** A refused check sends fewer calls or none, which lowers the measured cost of a turn and raises the turns a day. The highest end of each range comes from the top step, which refused the most.

## Capacity: the first run

The nominal rates were 7.4, 14.8, 22.2 and 29.5 turns a minute. With this seed more turns arrived: 687, where about 591 were expected.

| Step | Turns | Turns/min that arrived | Checks | Provider calls | Blocked by capacity (`admission_wait` + `token_rate`) | Check wall time p50 / p95 / p99 (ms) | Mean tokens/min (share of 680,000) |
|---|--:|--:|--:|--:|--:|--:|--:|
| 25% | 80 | 10.0 | 522 | 553 | 2 = 0.38% (2 + 0) | 396 / 621 / 793 | 150,444 (22%) |
| 50% | 141 | 17.6 | 947 | 994 | 19 = 2.0% (19 + 0) | 394 / 606 / 734 | 281,364 (41%) |
| 75% | 204 | 25.5 | 1,374 | 1,392 | 81 = 5.9% (71 + 10) | 386 / 592 / 753 | 394,107 (58%) |
| 100% | 262 | 32.8 | 1,764 | 1,713 | 155 = 8.8% (124 + 31) | 380 / 572 / 718 | 468,761 (69%) |
| **All** | **687** | | **4,607** | **4,652** | **257 = 5.6% (216 + 41)** | **385 / 593 / 736** | |

Wall times include the blocked checks. The slowest check took 1,589 ms. Six checks waited more than 100 ms for admission.

- **What a block means here.** Each of the 257 is a `block` with the reason `model_failure` and the kind `unavailable`. On live traffic these would be legitimate requests blocked, with a retryable reason.
- **By guard point:** `tool_result` 103, `tool_call` 55, `input` 36, `plan` 32, `output` 31.
- **Partly sent checks.** 194 of the 257 sent nothing. The other **63 were three-chunk tool results that sent one or two chunks before a later chunk was refused** (36 `admission_wait`, 27 `token_rate`). Those calls were spent, and the check was still blocked. Seven more three-chunk checks were refused before sending anything.
- **Retries.** Three attempts passed their attempt deadline and were cancelled. All three checks were answered on the retry.
- **`admission_wait` starts well below the reported ceiling.** The report puts admission control's ceiling at about 83 to 93 turns a minute. That is an average-rate figure: refusals began at the first step and rose with load. Don't read it as a rate that passes without refusals. The cause was analysed after these runs, and admission control changed: see [`m3-09-admission.md`](m3-09-admission.md). The figures on this page are from before that change.

### Turns a day, by step

From the four step reports. Each is a projection from that step's measured cost per turn; no daily limit was reached.

| Step | Requests/turn | Tokens/turn | Requests/day limit | Tokens/min limit (turns/min) | Monthly spend cap | 70% of the spend cap |
|---|--:|--:|--:|--:|--:|--:|
| 25% | 6.91 | 15,044 | 7,233 | 66.5 | 5,539 | 3,877 |
| 50% | 7.05 | 15,964 | 7,093 | 62.6 | 5,220 | 3,654 |
| 75% | 6.82 | 15,455 | 7,328 | 64.7 | 5,392 | 3,774 |
| 100% | 6.54 | 14,313 | 7,647 | 69.9 | 5,822 | 4,075 |

- **Of the provider's three limits, requests per day binds first.** Per minute it's tokens per minute. Requests per minute is far off (213 to 229 turns a minute).
- **The monthly spend cap binds before any of them.** It comes from the capacity model (`capacity/model.py`), not from the three limits.
- **The onboarding figure (S3)** is 70% of what binds first: about 3,650 to 4,075 turns a day in this run. The low end is the one to use, for the reasons in limits 2 and 5, and [the second run](#a-second-capacity-run-after-the-admission-change) puts it lower still, at about 3,560. It is an average over a day, and the table above shows checks being blocked at short-term rates far higher than that average. This run doesn't say what share a real day's peaks would block.

## Latency: the floor-sized call

4,000 estimated tokens of text and 12 questions, one call at a time, 500 measured calls after 5 warm-ups. All 500 were answered.

| p50 | p95 | p99 | Max | Modelled p50 | Attempt deadline | Over the deadline |
|--:|--:|--:|--:|--:|--:|--:|
| 444 ms | 591 ms | 677 ms | 1,556 ms | 675 ms | 1,080 ms | 1 |

The plan estimated 5,970 tokens a call; Google counted about 3,100.

## The largest compilable calls

13,308 estimated tokens of text, with 200 questions (a full `input` check) or 50 (a full critical-path check), one at a time and 4 at once. 500 measured calls per cell after 5 warm-ups: 2,000 measured, 1,999 answered. **One call in `input` at 4 in flight timed out after 10 s.**

| Cell | Answered | p50 | p95 | p99 | Max | Modelled p50 | Attempt deadline | Over the deadline | Tokens/call, plan → Google |
|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|
| `input`, 1 at a time | 500 | 722 | 945 | 1,292 | 2,137 | 1,180 | 1,888 | 2 | 35,142 → 26,453 |
| `input`, 4 at once | 499 | 731 | 903 | 1,556 | 6,675 | 1,180 | 1,888 | 3 | 35,142 → 26,453 |
| critical path, 1 at a time | 500 | 547 | 711 | 851 | 1,834 | 880 | 1,408 | 1 | 20,778 → 11,272 |
| critical path, 4 at once | 500 | 551 | 712 | 967 | 1,598 | 880 | 1,408 | 1 | 20,778 → 11,272 |

Times are in ms. p95 was under 950 ms in every cell. "Over the deadline" counts answered calls slower than the attempt deadline the engine would give them. The direct runs don't apply that deadline, so those calls finished; the timed-out call isn't in the count.

These runs measured the latency model's figures; they didn't re-fit it. Changing the model, which also feeds the engine's budgets and admission control, is a separate decision.

## A second capacity run, after the admission change

26 November 2026, 08:27:53 to 09:00:54 UTC, at commit `562389e`, to confirm the [admission change](m3-09-admission.md). The same ramp and mix; the plan's rates came out about 2% lower (7.2, 14.5, 21.7 and 29.0 turns a minute nominal). 672 turns arrived. No stop rule fired: **4,739 calls and 10,565,531 input tokens** (about $1.06 at list price). Limits 2, 4 and 5 above apply to it too, and it also stayed below the limiter's ceiling.

| Step | Turns | Turns/min that arrived | Checks | Provider calls | Blocked by capacity (`admission_wait` + `token_rate`) | Check wall time p50 / p95 / p99 (ms) | Mean tokens/min (share of 680,000) |
|---|--:|--:|--:|--:|--:|--:|--:|
| 25% | 79 | 9.9 | 517 | 555 | 0 | 445 / 747 / 1,386 | 151,104 (22%) |
| 50% | 137 | 17.1 | 915 | 980 | 1 = 0.11% (1 + 0) | 442 / 736 / 1,039 | 276,636 (41%) |
| 75% | 199 | 24.9 | 1,337 | 1,427 | 14 = 1.0% (5 + 9) | 440 / 714 / 1,082 | 407,630 (60%) |
| 100% | 257 | 32.1 | 1,729 | 1,777 | 52 = 3.0% (10 + 42) | 411 / 664 / 1,026 | 483,083 (71%) |
| **All** | **672** | | **4,498** | **4,739** | **67 = 1.5% (16 + 51)** | **428 / 708 / 1,073** | |

- 28 of 166 three-call tool results were blocked, and 8 checks were blocked after sending 9 calls between them.
- 23 attempts passed their deadline and were cancelled; all were answered on retry. The slowest check took 2,004 ms.
- One three-call `tool_result` check **escalated** on policy, over synthetic benign text: a false positive. The records hold no content, so it can't be examined. Every other check that wasn't blocked was allowed.
- The block rate is lower than in the first run but higher than the offline replay predicted, and the p99 check time is higher than in the first run. [The comparison](m3-09-admission.md#the-confirming-live-run) sets them side by side.

Turns a day, from this run's four step reports:

| Step | Requests/turn | Tokens/turn | Requests/day limit | Tokens/min limit (turns/min) | Monthly spend cap | 70% of the spend cap |
|---|--:|--:|--:|--:|--:|--:|
| 25% | 7.03 | 15,302 | 7,117 | 65.4 | 5,446 | 3,812 |
| 50% | 7.15 | 16,154 | 6,990 | 61.9 | 5,159 | 3,611 |
| 75% | 7.17 | 16,387 | 6,973 | 61.0 | 5,085 | 3,560 |
| 100% | 6.91 | 15,038 | 7,231 | 66.5 | 5,542 | 3,879 |

The figures are **about 3,560 to 3,880 turns a day** at 70% of the monthly spend cap, which still binds first. Fewer checks were blocked than in the first run, and limit 5 explains why that matters: a blocked check makes a turn look cheaper. **Plan from the low end, about 3,560.**

## Files

[`capacity/results/m3-09-live/`](../capacity/results/m3-09-live/) holds, for each run, the records (`.jsonl`) and what the command printed (`.md`; for the two direct runs it is JSON). They are unchanged. The records have sizes, timings, outcomes and token counts, and no content.

[`capacity/results/m3-09-live-2/`](../capacity/results/m3-09-live-2/) holds the second capacity run's records, printed report, standard error, and its exit status files, also unchanged. Its report is labelled live. The two notes below about its tables apply to it as well. A check's queue wait, in either run's records, is added up over its calls.

- The records hold one line per check or call. They don't hold turns or tenants, so the per-turn costs and the turns-a-day figures come from `capacity.md` (one report per step). The other capacity figures, and the latency figures, can be recomputed from the records.
- **The first run's `capacity.md` is mislabelled.** Each of its four reports is headed "offline: fake model, modelled latency, virtual clock" and says "No provider was called". Both are wrong: the report writer had those words fixed in it. This run was live, in real time. The writer now takes the label from the run's mode.
- Two more things to know when reading it. Its table headed "Refusal (no provider call)" counts the 63 partly sent checks too. And its per-tenant table prints each tenant's share beside its rate although shares were off, so no share limited anything.

## What this leaves open

- The latency profile from a second region.
- A run that holds the limiter at its ceiling, with the ramp sized from Google's token counts.
- A mix with domain packs, and text closer to real traffic.
- A burst test of the limiter's token bucket, which now accounts for most of the blocks left after the [admission change](m3-09-admission.md). (It has since [run](burst-test-results.md).)
