# M7-10 step 5 · The shared store (as built)

What lets **more than one copy of the guard service** serve checks: one setting for the number
of copies, and a Redis-compatible store for the counts they must not each keep alone. It is
[step 5 of the guard service design](m7-10-guard-service-design.md#3-shared-state), and step 4
of the [hosted MCP design](m8-04-mcp-http-design.md#stateless-any-copy-serves-any-request).

**What it is, and isn't:**

- **Tested offline:** against an in-memory fake that injects delays and outages, and against a
  **Valkey 8** container on the same machine. No provider is called.
- **Not tried:** a managed service, a cluster, a TLS or replicated server, a failover, or a real
  network between the copies and the store. Mute isn't deployed.
- **One copy needs none of this.** The defaults are one copy and nothing shared.

## Turning it on

```sh
uv sync --extra service --extra shared      # the client: redis (MIT licence)
export GUARDRAIL_SHARED_STORE_URL='rediss://:<password>@store.internal:6379/0'
```

```toml
serving_copies = 2

[shared_store]
kind = "redis"
```

| Setting | Default | |
|---|---|---|
| `serving_copies` | 1 | how many copies serve checks. **Count old and new together** if a rolling restart runs both at once |
| `shared_store.kind` | `memory` | `redis`: a Redis-compatible server |
| `shared_store.namespace` | `mute` | the start of every key. Deployments sharing a server need different ones |
| `shared_store.timeout_ms` | 50 | the most a **synchronous** call may take (5 to 500) |
| `shared_store.async_timeout_ms` | 250 | the most an **awaited** call may take (20 to 2,000) |
| `shared_store.slow_ms` | 10 | a synchronous call slower than this counts against the store |
| `shared_store.retry_s` | 2 | how long a store that is down is left before it is tried again |

The URL, which holds the password, comes from the environment only. A runtime that checks
through the guard service refuses to start while it holds that variable, as for a key or a DSN.

**One number, three uses.** `serving_copies` divides the key's slots, divides every share while
the store is down, and is the number the [run-limits design](m6-04-run-risk-design.md#where-the-state-lives)
calls the number of engine processes. **Nothing can check it.** A number lower than the truth lets
the shares and the slots through by that much.

**Startup stops** if, with more than one copy, the store isn't `redis` or the policy store is
the in-memory one; if there are more copies than `gateway.max_in_flight_per_key`; if the URL is
missing or unusable; if it sets any option but `db` (in every environment: the client library
would let an option in the URL turn off certificate checks, or replace a timeout or the no-retry
setting, so none of these can be written there); if outside `test` it is plain `redis://` to
another machine; or if **the store doesn't take a write** (five tries, half a second apart).

**Admission is not shared.** Each copy takes `max_in_flight_per_key ÷ serving_copies` slots,
rounded down, **store or no store**: with the default 4, two copies take 2 each and three take 1
each, leaving one unused. With 1 slot, a non-production call can hold a copy's only slot. Queue
limits stay per copy.

**Every process that calls the provider for the same projects uses the same store**, the Admin
API's test and calibration runs included.

## The server

- **Redis 5 or later, or Valkey** (the scripts use `ZPOPMIN`, and read the server's time before
  they write).
- **Redis-compatible, one server** (replicas are fine; **not a cluster**). Valkey is the open
  source one tested.
- **`maxmemory-policy noeviction`.** An evicted counter reads as nothing used.
- **Persistence on.** A restart without it empties the day's and the month's counts, the repeat
  counts and the operator's hold. A copy keeps the hold it has; a copy started afterwards
  doesn't know of it.
- A password, TLS beyond the machine, and access for the guard service only.
- **Protect it as you protect the database.** It holds project, tenant and key ids, counts, and
  hashes that stand for blocked content. No content is stored, but a short content's hash can be
  guessed. **Whoever can write to it can** reset limits and repeat counts, lift the hold, or hold
  every check blocked. It has no way to turn a block into an allow directly.

**Runs** ([M6-04](m6-04-run-store.md)) are in it too, when the deployment keeps them there:
run and agent ids, totals, the amounts of undecided calls and payees as keyed hashes.

Every key expires by itself except the operator's hold and the one that says since when the run
record is complete. The server's clock times every bucket
and window, since the copies' clocks don't agree. **The day's and the month's labels are the
exception:** which Pacific day or month a count goes to comes from each copy's own clock, so
copies whose clocks differ count into different days or months for as long as they differ, around
Pacific midnight. Keep the copies' clocks synchronised.

## What is shared, and what happens while the store is down

A copy that can't use the store pages once (`shared_store_down`) and warns when it is back
(`shared_store_back`). **No failure of the store turns a decision into an allow:** the floor's
fail mode still decides when a model call fails.

| Shared | While the store is down, each copy… |
|---|---|
| The projects' token buckets, daily requests and monthly spend | uses its own counts. **With *n* copies a project can send up to *n* times its limits**; the provider's own refusals are what is left |
| Each tenant's share and each non-production allowance | allows **its share divided by `serving_copies`**: rate, burst, the day and the month. A single call bigger than its part of the burst goes from a full bucket and leaves it in debt |
| Repeat counts, and **single flight across copies** | **refuses no repeat**; the check goes to the model, and identical copies sent at once all go |
| The refusal-escalation cap | **blocks, never escalates** |
| The provider-health breaker, its probe, and the operator's hold | goes by what it last read and what its own calls show |
| Runs ([M6-04](m6-04-run-store.md)) | **holds money calls under a limit over a run** (`run__state`) |

- **A cap seen used up stays used up.** A count never reads lower than the last total the store
  gave that copy for the same day or month. A day's count still can't be exact: a copy can't read
  what others counted since.
- **What a copy used while the store was down is never added to it.** Afterwards the day's and
  month's counts are low by that much.
- **Single flight.** A copy holds a claim on a content while its call is in flight; the others
  wait, within their own time. A claim lasts the check's remaining time plus a second, so a copy
  that dies holds nothing for long.
- **The breaker.** Each copy still detects trouble from its own calls, so a trip needs the same
  run of failures on one copy. The open state and the probe's turn are shared. A copy reads them
  at most **twice a second**. The authentication breaker stays per copy.

**Staying per copy:** policy, directory and key caches; the queues of records, content,
escalations and alerts (and the spill file on that copy's disk); alert throttles; the limit on
abandoned calls. The [local runner](m7-10-guard-service.md)'s live call cap is per process too,
so each copy would get the whole cap.

## The operator's hold

[The hold](m7-11-degraded-mode.md#the-operators-hold) now answers how far it reached:

- **`"reaches": "every_copy"`:** written to the store. Each copy applies it at its next check,
  within about half a second of one.
- **`"reaches": "this_process"`:** there is no shared store, or it couldn't be written. **The
  hold then reaches only checks made in the process that serves the Admin API. A guard service
  running apart from it doesn't see the hold at all**, even with one copy. If the store was down,
  set it again once it is back; the older value in the store won't undo your change meanwhile.

## How the engine calls it

**Each step is one script on the server**, so it is atomic and costs one round trip (see the
`NOSCRIPT` case below): entering
(the project's caps and the tenant's charge, all or nothing), reserving the project's tokens,
counting a sent call, and settling it. The repeat claim counts the blocks in the same trip.

**On a check's path the store is awaited**, so a slow store delays the checks that ask it, not
every request in the copy.

- **One start at a time per key** while the store answers a reservation. The breaker, the
  check's place in the queue and its budget are looked at again before it takes a slot.
- A check cancelled meanwhile **gives back** what the store took.
- The writes after admission go in the background, and are made **before the check returns**.
- Queued checks that wake together share one read.
- **No command that may have run is sent again:** a call that timed out may have run, and
  counting twice isn't safe. **One resend is the client library's:** when the server has lost a
  script (after a restart, a flush, or a failover to a server that never had it), it answers
  `NOSCRIPT`, having run nothing, and the library loads the script and sends the step again. That
  step takes **up to three round trips**, so a synchronous one can then look slow.

**Still synchronous** (each can pause every request for its round trip): reading the provider
health, at most twice a second; opening, probing and closing the breaker; the operator's hold;
and the Admin side's pacing and status reads.

**When the store is taken out.** A failed or timed-out call, or **3 of the last 20 synchronous
calls over `slow_ms`**. Then the copy's checks don't touch it.

### When it comes back

Each copy takes the store back on its own. A thread of its own tries a write, so a dead store, a
reconnect or a name lookup never stalls the loop. **Only checks drive this:** a try starts with a
check once it is due, and a later check takes the result in. A copy with no traffic stays as it
is until it has some.

| What the try finds | Then |
|---|---|
| **No answer**, or an error | tried again `retry_s` (2 s) later, for as long as it lasts |
| **An answer, quick** (within `slow_ms`) | **the store is back** |
| An answer the thread saw as slow | one more write, timed on the event loop. A busy copy's thread waits for Python's lock, which would make a healthy store look slow for as long as the copy was busy. **Quick there: back** |
| **Slow there too** | stays out. The wait **doubles** each time, from 2 s to **60 s at most** |

- Just after it is back, **one more slow call takes it out again**.
- A store taken out as slow again within 60 s of coming back waits twice as long as last time.
  After it has stayed in for 60 s, the waits start over. So a store near the limit doesn't come
  and go every few seconds, paging each time.
- **In practice**, on the development machine, with the store reachable again after a 3-second
  outage: back within **1 to 2.2 s** at 50 checks a second and with 8 or 32 callers flat out
  (also with replies 3 or 7 ms late). With replies 15 ms late it didn't come back.
- A copy pages when the store is taken out and warns when it is back. A store that stays out
  pages once.

### A store that isn't nearby

The 10 ms default is far above a round trip within a zone (about 1 ms), so such a store stays in.
**A store that is always 10 ms or more away is taken out** within seconds of traffic, mostly by
the health reads, and **stays out until its round trip is under 10 ms again**: every copy then
runs on its share of every limit, refuses no repeat and has paged. Meanwhile one check about
once a minute pauses its copy for one round trip (at most `timeout_ms`). Put the store near the
copies. Raising `slow_ms` accepts that each synchronous call pauses the copy for the whole round
trip.

## What it costs

Measured with [`bench/shared_store.py`](../bench/shared_store.py) on 1 December 2026: the real
engine with the limiter, quotas and repeat counts on, the fake model answering at once, and a
Valkey 8 container **on the same 8-core development machine**, behind a proxy that can delay
every reply. These are one machine's figures, from one run of each version. A real network and a
real model will differ.

**Three versions** were measured with the same script:

- **Before A:** every counter operation was its own synchronous round trip.
- **A:** one script for each step, still synchronous.
- **B (what is built):** A's scripts, awaited on the check's path.

**One check at a time** (with no store: 0.9 ms a check):

| | Before A | A | B |
|---|---|---|---|
| Round trips a check: blocking + awaited | 15.0 + 3.7 | 4.0 + 1.9 | 0 + 5.9 |
| Loop held by blocking calls a check: loopback / 1 ms / 5 ms late | 5.3 / 36 / 103 ms | 2.1 / 10 / 29 ms | 0.00 / 0.04 / 0.49 ms |
| A check's median: loopback / 1 ms / 5 ms late | 8.1 / 48 / 131 ms | 3.9 / 16 / 42 ms | 3.3 / 12 / 37 ms |

**8 callers running flat out.** Each cell is *the longest time the loop stood still, without
garbage collection; a check's p50 / p99*:

| Replies | Before A | A | B |
|---|---|---|---|
| no store | 6 ms; 2.2 / 5.5 | 5 ms; 2.3 / 5.3 | 7 ms; 2.4 / 5.0 |
| healthy, loopback | 25 ms; 35 / 60 | 12 ms; 16 / 21 | 3 ms; 14 / 22 |
| **1 ms late** | 172 ms; 234 / 356 | 68 ms; 60 / 169 | **10 ms; 19 / 36** |
| 2 ms late | 248 ms; 277 / 474 | 83 ms; 99 / 152 | 7 ms; 33 / 56 |
| 5 ms late | 347 ms; taken out | 138 ms; 173 / 212 | 12 ms; 75 / 99 |
| 45 ms late, until taken out | 301 ms | 294 ms | 50 ms |
| stops answering | 116 ms | 163 ms | 4 ms |
| connections dropped | 12 ms | 9 ms | 3 ms |

**At about 50 checks a second** (twice what one Tier 1 project's requests a minute allow), in
bursts of 8; a check's p50 / p99:

| Replies | Before A | A | B |
|---|---|---|---|
| no store | 4.8 / 20 ms | 5.3 / 22 ms | 5.6 / 20 ms |
| healthy, loopback | 23 / 109 ms | 14 / 48 ms | 29 / 41 ms |
| 1 ms late | 140 / 389 ms | 18 / 133 ms | 37 / 49 ms |
| 5 ms late | 499 / 1,100 ms | 89 / 420 ms | 39 / 105 ms |

**The longest pause.** With B, the loop waits for the store only in the synchronous calls, **each
at most `timeout_ms` (50 ms)**: 50 ms with replies 45 ms late, until the store was taken out.
Where a breaker's probe is due, or an operator sets the hold, two such calls can come together.

**The garbage collector pauses the loop for 40 to 80 ms now and then, with or without a store.**
The tables above leave it out. With it, B's longest pause at 1 ms was 47 ms (a 47 ms collection),
and with no store at all it was 44 ms.

**Against the bar set for A** (at 1 ms late with 8 callers: no pause over 20 ms and p99 at most
100 ms; and a healthy loopback median back near 2 ms): **A missed all three.** **B meets the two
at 1 ms**, garbage collection aside. **It misses the third:** with a healthy store the median is
3.3 ms for one check at a time, 14 ms for 8 callers flat out and 29 ms in bursts of 8, against
0.9, 2.4 and 5.6 ms with no store. An earlier run of nearly the same code gave 3.8, 19 and 33 ms,
and a 5 ms pause at 1 ms: take that as the spread between runs.

**That is CPU, not the network.** In a separate run, a check's CPU time rose from about 1.2 ms to
about 3.6 ms with the store, over some 8 calls with 8 callers. A bare awaited call of the Python client costs about
0.13 ms (0.09 ms synchronous); the rest is the work around each call. With 8 callers flat out
one copy used 91% of a core at about 270 checks a second, and checks waited for the loop. At
bursts of 50 a second A's median is lower than B's, but its p99 is higher, and from 1 ms away
its slowest checks are far slower. With 8 callers, taking away the one-start-at-a-time rule (an
experiment, which breaks the slot limit as written) didn't change the bursts' median (36 ms
against 34) and took the flat-out one from 19 to 13 ms, so the rule stays. With more callers than
that and an instant model, the rule [does cost checks](#limits).

**If more is needed from a copy**, in the order to try: ask once for entering and reserving when
a slot is free; send the calls made in one turn of the loop together; a compiled reply parser for
the client. Or run more copies: 270 to 320 checks a second is far above one provider project's
quota.

## Deploying

- Install the `shared` extra, set the URL and the two settings, the same on every copy.
- **The store starts empty.** On the day and in the month you switch, its counts don't include
  what was used before.
- Changing the number of copies means restarting them with the new `serving_copies`. While old
  and new run together, set it to the larger total.

## Tests

| In `tests/shared/` | |
|---|---|
| `test_m7_10_store_contract.py` | what any shared store must do, **run against the fake and, with `GUARDRAIL_TEST_REDIS_URL`, a real server** |
| `test_m7_10_two_copies.py` | two engines on one store (both ways too): shares, caps, repeat counts, single flight with 2 and 4 copies, the refusal cap and the hold hold across them; the store-down rules; startup |
| `test_m7_10_fallback_rate.py` | each store-down rule for counts and shares |
| `test_m7_10_shared_health.py` | the breaker, its probe and the hold across two gateways |
| `test_m7_10_awaited_admission.py` | what can happen while the store answers: other checks, cancellation, the breaker, eviction, the budget; slots and queue stay right |
| `test_m7_10_store_link.py` | taking the store out and bringing it back |

Without a server the real-store cases are skipped. Use a throwaway one:

```sh
docker run -d --rm --name mute-valkey -p 127.0.0.1:6399:6379 valkey/valkey:8-alpine
GUARDRAIL_TEST_REDIS_URL=redis://127.0.0.1:6399/0 uv run --extra shared pytest tests/shared
```

## Limits

- **The store's client costs CPU** (above). That, not the network, is what bounds one copy.
- **One start at a time per key.** A queued start takes about two round trips, so there is a
  most a copy can start each second. **It costs nothing when calls take as long as real ones do:**
  with a model taking 700 ms, 4 slots start about 6 a second, and a run with the store refused no
  more than one without. **It does when calls end in milliseconds and many checks arrive
  together:** with a model answering at once and 32 callers flat out, 38% of checks were allowed
  and the rest refused for lack of room (`admission_wait`), against 79% with no store. With 16
  callers, all were allowed, at 300 a second against 1,000. Without the rule (an experiment) all
  were allowed with 32 too, but as written the rule is what keeps the slot limit.
- **A copy far past its limit can take a healthy store out.** An awaited call's time includes
  the wait for the loop. With 8, 32 or 128 callers flat out for 20 s the store stayed in; with
  400 it was taken out 8 times, by calls over `async_timeout_ms`.
- A check that finds the project's bucket short on its first try can end up behind checks that
  arrived while it asked.
- If every chunk of one tool result is cancelled while the group is being charged, the charge
  stays taken. It refills with time.
- The [run store](m6-04-run-store.md#shared-any-number-of-processes) is in it. It has no rule
  of falling back: while the store is down, money calls under limits over a run are held, and a
  restart of the server ends every run in progress.
