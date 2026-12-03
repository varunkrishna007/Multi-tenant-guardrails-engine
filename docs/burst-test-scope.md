# Burst test: the scope of one live run

After the [admission change](m3-09-admission.md#what-remains-token_rate), most of the checks the
engine still blocks under load are refused by its own token-rate limiter (`token_rate`): in the
last live capacity run, 51 of the 67 blocked checks, out of 4,498. The limiter's bucket holds 5
seconds of its rate, 52,308 tokens at the defaults, and a three-call tool result reserves about
45,000. A longer window would block fewer, and would let the provider be sent a longer spike,
which has never been tested. This is that test, and what an offline replay says beforehand.

**Status: run once, on 27 November 2026.** The results, and the open question of which window to
use, are in [`burst-test-results.md`](burst-test-results.md). What follows is the scope as it
stood before the run.

**Approval.** On 27 November 2026 the project owner approved this run in advance with a cap of
**3,000,000 input tokens**, one attempt, the standing stop rules and **no harm-labelled row**.
It may run once the review of this scope and its harness has no open major finding and the branch
is merged.

## What the replay says first (offline)

[`capacity/burst_replay.py`](../capacity/burst_replay.py) replays the live capacity ramp
([as before](m3-09-admission.md#how-it-was-reproduced)) at four window lengths. Means of three
latency seeds, out of 4,607 checks; results in
[`capacity/results/burst-replay.json`](../capacity/results/burst-replay.json).

**A longer window refills more slowly.** The limiter promises that no minute carries more than
its target (68% of the quota), burst included. A bigger bucket therefore leaves less for the
refill:

| Window | Bucket, tokens | Refill, tokens a second | Sustained, tokens a minute |
|---|---|---|---|
| 5 s (today) | 52,308 | 10,462 | 627,692 |
| 10 s | 97,143 | 9,714 | 582,857 |
| 15 s | 136,000 | 9,067 | 544,000 |
| 30 s | 226,667 | 7,556 | 453,333 |

**Blocks, reserving the engine's estimate (as shipped):**

| Window | `token_rate` | All capacity blocks | At the top step | Three-call results blocked |
|---|---|---|---|---|
| 5 s | 50.7 | 1.22% | 2.42% | 25.0 |
| 10 s | 33.3 | 0.80% | 1.87% | 19.0 |
| 15 s | 33.3 | 0.85% | 2.02% | 19.3 |
| 30 s | 66.7 | 1.54% | 3.74% | 30.7 |

The 5 s row is the [published replay](m3-09-admission.md#replay-results).

- **10 s helps, modestly:** about a third fewer `token_rate` blocks, 0.4 points of all checks.
- **15 s gains nothing more, and 30 s is worse than today**, as the slower refill takes over. So
  the live test compares **10 s with 5 s** and leaves longer windows out.
- **10 s also lowers the sustained ceiling by 7%.** The replay's ramp stays under it. A project
  running near the ceiling would feel that, and the replay doesn't show it.

**Would an exact estimate remove the blocks instead?** On this kind of synthetic text the
engine's estimate is well above Google's count: in the [load tests](m3-09-live-results.md) Google
counted 52% to 75% of the planned tokens. Reserving the replay's own count (an analysis only: the
limiter can't know a call's count in advance):

| Window | `token_rate` | All capacity blocks | At the top step |
|---|---|---|---|
| 5 s | 45.0 | 1.12% | 2.65% |
| 10 s | 31.3 | 0.82% | 2.00% |

**Mostly no.** At 5 s it removes about 6 of 50.7 `token_rate` blocks. The window matters more
than the over-reservation here.

The replay shows only the limiter's side. Its provider answers any spike at recorded speed and
never refuses one. It has [other limits](m3-09-admission.md#the-replays-limits) too, and the live
run came in above it before.

## What the live run tests

**Whether the provider takes a spike as long as a 10 s bucket would allow**, from one key, as
well as it takes today's.

**A spike** is as many calls as the engine's own limiter lets a key send **flat out** when demand
never stops, starting from a full bucket, released together and sent **4 at a time**, the calls a
key may have in flight. The harness gets the number by driving the real limiter on a simulated
clock: each call reserves the limiter's estimate (5,970 tokens for this shape), takes the
recorded median time (0.44 s) and gives back what it didn't use when it returns. It is the first
stretch before any call would have to wait for tokens.

That is **more than the bucket holds**, because the bucket refills while the calls go out:

| Window | The bucket alone, at 3,100 counted | **Flat out, reserving the estimate (the spike)** | Flat out, if estimates were exact |
|---|---|---|---|
| 5 s | 16 | **19** | 25 |
| 10 s | 31 | **41** | 46 |

With the recorded latency at its quartiles instead of its median, the spikes would be 18 to 19
calls and 39 to 42. If the estimate were made exact, the limiter would allow longer stretches
(the last column) than this test sends.

Because of the 4 in flight, **a longer window doesn't send faster; it sends flat out for
longer.** In the dry run both spikes go out at 25,000 to 26,000 tokens a second, for about 2.3 s
at 5 s and 4.8 s at 10 s. That is well above the 16,667 a second that the 1,000,000 a minute
quota averages to.

| Arm | What | Calls each time |
|---|---|---|
| `solo` | one call on its own | 1 |
| `burst-5s` | today's longest flat-out stretch | 19 (about 58,900 tokens) |
| `probe-5s` | one call 2 s after that spike ends | 1 |
| `burst-10s` | a 10 s window's | 41 (about 127,100 tokens) |
| `probe-10s` | one call 2 s after that spike ends | 1 |

**14 rounds**, each taking `solo`, then `burst-5s` and its probe, then `burst-10s` and its probe,
with **30 s idle** after each of the three. Taking turns puts the arms in the same time window.
Four warm-up calls come first and are left out. 14 is the most that fits under the token cap with
8% to spare.

The calls go **straight to the provider adapter**, as the load test's single-cell runs did, so
the engine's limiter and gateway don't shape what is being tested.

## What is sent

**Synthetic, benign text only.** Each call is the load test's floor-sized cell: 4,000 estimated
tokens of made-up plain words and 12 templated yes/no questions about scheduling and paperwork.
The generator has **343 distinct texts**, so each is sent two or three times, always 343 calls
(over 5 rounds) apart: no spike holds the same text twice. The load test used the same
generator. Google counted 3,098 to 3,103 tokens for each of 500 calls of this shape on 26
November. **No row of any corpus, no pack and nothing harm-labelled.** Every
text goes through the load test's send checks (the label filter and the harm-vocabulary
tripwire), and the questions are checked before the run. `capacity/burst_manifest.json` pins the
sha256 of everything sent, in order.

## How the result is read, fixed in advance

**The flat test**, the one the limit of 4 calls in flight was set by, applied to each spike arm
against the interleaved `solo` calls:

1. **Typical calls:** the upper end of the 95% interval for the arm's median call time minus the
   solo median is **at most +200 ms**. The interval resamples whole spikes.
2. **Slow calls:** the arm's 95th percentile call time is **within 1,080 ms**, the engine's
   attempt deadline for a call of this size.
3. **Every call:** every call answers, and none takes over **2,160 ms**.

A call's time runs from when it is sent, not from the spike's release.

**The verdict** (`capacity.burst_live report` applies it):

| What happened | Verdict |
|---|---|
| A 429 in a 10 s arm | **not flat**: the 10 s window must not be adopted |
| A 429 anywhere else | inconclusive: today's settings reach it too |
| The run didn't finish | inconclusive |
| The 5 s control fails a clause | inconclusive: this window can't tell |
| The control passes and 10 s fails a clause | **not flat** |
| Both pass | the 10 s window **passed the flat test** |

**What 14 rounds can tell.** The rules don't depend on the number of rounds, but how often they
say each thing does. [`capacity/burst_power.py`](../capacity/burst_power.py) makes up 500 runs
for each line below (nothing sent): call times drawn from the load test's 500 recorded calls of
this shape, every call of the 10 s arm then slowed by a fixed amount, read by the report's own
flat test. Results in [`capacity/results/burst-power.json`](../capacity/results/burst-power.json).

| Every 10 s call slowed by | Passed | Not flat | Inconclusive (control) | Not flat at 18 rounds |
|---|---|---|---|---|
| nothing | 100.0% | 0.0% | 0.0% | 0.0% |
| 150 ms | 81.8% | 18.2% | 0.0% | 10.2% |
| 200 ms | 2.6% | 97.4% | 0.0% | 96.4% |
| 250 ms | 0.0% | 100.0% | 0.0% | 100.0% |
| 300 ms | 0.0% | 100.0% | 0.0% | 100.0% |

At 14 rounds, as at 18, none of the 500 runs of a provider that behaves as recorded failed by
chance, and a slowdown of 250 ms or more was always caught. The four rounds dropped cost
precision just under the 200 ms line: a 150 ms slowdown, which is within it, reads as not flat
in 18% of runs instead of 10%. That errs towards caution. **These figures are the best case:**
they take every call to be independent, within a spike too, the provider to be the same for the
whole half hour, and a slowdown to hit every call alike.

The report also gives the difference between the 10 s and 5 s spikes, the probes after each
spike, and each spike's length and tokens a second. Those are descriptive: no verdict rests on
them.

**The run changes no setting.** Adopting a 10 s window would be a separate decision, which would
weigh the 7% lower sustained ceiling against the fewer blocks.

## What the run can't show

- **One key.** A pool with several keys can send 4 calls at once on each, so its spikes are
  faster than any tested here.
- **Spikes after a quiet half minute.** The limiter also allows a spike inside a busy minute,
  after a few quiet seconds. Filling each minute to 61% to 68% first, as the in-flight test did,
  would cost several times the cap. **Behaviour of a long spike near the quota stays unknown.**
- **One call size.** A three-call tool result's calls count about 5,500 tokens each; these count
  3,100, so a spike has more, smaller calls.
- **One region, one machine, one half hour**, plain made-up English.
- **14 spikes an arm, against 14 solo calls.** The interval for the medians resamples those. The
  95th percentile rests on 266 and 574 calls that aren't independent within a spike.

## Calls, tokens and cost

| | |
|---|---|
| Calls | **886** (4 warm-ups, 14 solo, 28 probes, 266 and 574 in spikes) |
| Input tokens, at the recorded 3,100 a call | **2,746,600** of the 3,000,000 cap (92%) |
| What the engine's estimate would say | 5,289,420: about twice, for this text |
| Largest spike | 127,100 tokens |
| Cost at $0.10 a million input tokens | about $0.27 |
| Time | about 24 minutes |

The token ceiling counts what Google reports for finished calls, plus the engine's estimate for
the (at most 4) calls in flight, about 24,000 tokens. If calls counted more than recorded and the
total neared the ceiling, the run would stop short and read as inconclusive. The token margin is
8.4%. The total could pass the ceiling only if calls counted more than their estimate of 5,970,
nearly twice the recorded 3,100, and then by at most the excess of the 4 in flight.

## The gate and the stop rules

A dry run is the default. A live run is refused before any model is built unless all of these
hold: `--live`; `GUARDRAILS_LIVE_BURST` holds `burst-test-signoff`; both ceilings are given,
cover the plan, and are within **1,000 calls and 3,000,000 tokens**; what would be sent matches
`capacity/burst_manifest.json`; no marker from an earlier attempt
(`~/.local/state/guardrails-burst/burst.attempted`, made before the first send); the records file
doesn't exist; and `GEMINI_API_KEY` is in the environment. The token and the marker record an
approval and guard against a repeat. They can't prove one.

**Stop rules,** the first ends the run and nothing is resent: a provider refusal; **a 429, which
is itself the finding**; an authentication failure; an unclassified failure; more than 20%
failures in the last 50 calls; a send-time refusal; a call or token ceiling. A call with no
answer in 10 s is recorded as unanswered.

**Records** hold arm names, rounds, timings, outcomes, token counts and the plan's hash: no
content, no provider text, no key.

## Running it

```bash
uv run python -m capacity.burst_live plan
uv run python -m capacity.burst_live run --out OUT/burst.dry.jsonl      # offline rehearsal

# only once the conditions above are met, with the key in the environment
GUARDRAILS_LIVE_BURST=burst-test-signoff uv run python -m capacity.burst_live run \
    --out OUT/burst.live.jsonl --live --max-provider-calls 886 --max-tokens 3000000
uv run python -m capacity.burst_live report --records OUT/burst.live.jsonl
```

`--max-provider-calls 886` leaves no spare call: the run makes no retry.
