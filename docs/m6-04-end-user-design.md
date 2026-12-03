# M6-04 step 5 · Limits for each end user: design addendum

An addendum to the [run-risk design](m6-04-run-risk-design.md), written before step 5 of its
[build order](m6-04-run-risk-design.md#if-it-is-built) is built. It settles what the design
left open: who says which person a run is for, how the signed context carries it, what is
limited and over what time, where it is kept, what a restart does, and how an operator sees it.
**It is [built](m6-04-end-user.md)**, and where the build differs from this note, the
[as-built page](m6-04-end-user.md) says so: a state is kept for the longest window a limit may have
(168 hours) rather than one window, runs and people are counted apart against their own caps, the
route also shows the longest window, a reservation counts in every window until it is decided and
an approval in the hour it was decided, and a run start (not an exchange) writes the key's row. It
makes no provider call.

**What it is for.** A run's totals start from nothing, so the same transfers split over new runs
pass every limit over a run (twenty payments of 900 in four runs of five: all pass). A limit for
each **end user over a rolling window** is the limit that sees them. It follows the person across
runs, and across all of a tenant's agents.

## 1. Who the end user is, and who says so

**The host code of a host-only agent says so, at run start, and nobody else.** It is the code
that already starts the run, and the design's rule applies: whatever authenticates the user
decides which user a run is for. The agent, the model and everything it reads never do. A `model`
agent has no run, so it has no end user.

| Step | What changes |
|---|---|
| Run start (`POST /runs` on the [run-start listener](m8-04-run-start.md)) | takes **one optional JSON member, `end_user`**: an opaque, stable id of the person, `[A-Za-z0-9._~-]{1,128}`. Today a body is `400`; any other member still is |
| The issuer | **never keeps or signs the id.** It hashes it: `HMAC-SHA256(end-user key, tenant id, id)`, 128 bits as 32 hex characters (the **pseudonym**), keeps that on the run's row (a nullable column, migration 074), and signs it as `eid`, with **`eks`: when this key was last put into use** ([the key's epoch](#the-keys-epoch)) |
| The signed context | a new token version, **`v4`**: exactly the `v3` fields plus an optional **`eid`, `eks` and `eko`, together**, **only with `rid` and `rst`**. A run with no end user signs a `v3` context as today |
| The guard service | reads `eid`, `eks` and `eko` from the verified context and keeps them under the run's claim. **It never sees the id, and holds no key** |

- **The issuer's key** is `GUARDRAIL_END_USER_KEY`, at least 32 bytes, **the same on every copy
  of the issuer**; the deployment keeps it apart from the payee key. Without it the run-start
  listener refuses a body with `end_user` (`400`). If it changes, a person's pseudonym changes,
  and their windows start again: **every limit for each end user holds for one window**, as after
  [a restart](#4-a-restart-and-what-is-held). The guard is told by the key's epoch.
- **Why a pseudonym.** The id is personal data. Hashing at the issuer keeps it out of the signed
  context (a bearer token that travels through the MCP server), the guard service, the run store,
  the logs and every record. The tenant is in the hash, so one person's pseudonyms don't match
  across tenants.
- **The host must send an id that is the same for the same person every time,** and a different
  one for another person. It is the host's: the engine can't tell a stable id from a new one per
  run, and a host that sends a new id each run defeats the limit. That is the host being wrong,
  not an attack on it, since only host code can say.
- **A run with no end user, under a limit for each end user,** can't be judged by it: every money
  call it limits takes `run__state`, as a run that can't be trusted does.
- **A run has one end user for its life.** The issuer's row doesn't change, and a context for the
  run always carries the same `eid`. A `v3` context for a run that began with an end user is
  not signed.

### The key's epoch

**After a change of key, every pseudonym is new, so the guard would see fresh people with empty
totals and pass payments the limits should hold.** The guard has to be told when the current
pseudonym space began. The simplest way that can't be forgotten is for the issuer to **record it**.

- **One row,** in the issuer's database (migration 074, with the column): `key_check` (a short
  check of the end-user key, as the
  [known-payee list](m6-04-payee-named.md#3-the-tenants-list-of-known-payees)
  keeps for the payee key) and `since` (Unix seconds). The issuer's role can read and write it
  and nothing else of the platform's.
- **When an issuer copy touches it** (as built: a **run start** for a person writes it, before
  the pseudonym is made, and an **exchange** only reads it, at most every 10 seconds; the run's
  row keeps the check of the key its pseudonym is of; see the
  [as-built page](m6-04-end-user.md#the-keys-epoch)):
  - **no row:** it writes `(its key check, 0)`. There was no earlier key, so there is nothing
    to be incomplete: `eks` is 0, and **the first use of the first key holds nothing**;
  - **the row has its key check:** `eks` is the row's `since`;
  - **the row has another key check:** it **writes `(its key check, now)`**, and `eks` is now.
    That is a **change of key**, and a **rollback to an older key** is the same thing: the row
    holds the key now in use and **the time since which it has been in continuous use.**
- **The guard holds until `eks` plus the window.** For each limit for each end user with window
  *W*, the record of the end user's state is complete since **`max(the store's record start,
  eks)`**, and a money call before that time plus *W* takes `run__state` and `run__user_window`,
  as for a restart. `eks` is 0 for a key never changed, so it holds nothing.
- **A rollback to the old key.** The old pseudonyms' buckets may still be live, but they lack
  every payment made while the new key was in use: those were counted under other pseudonyms. So
  the rollback is a change of key: `eks` is the time of the rollback, and the window runs from
  there, **by when every bucket from before the rollback has left it.**
- **Two keys at once** (a rolling update where some copies hold the old key): each copy that finds
  another's key check writes its own, moving `since` to now. While both run, `since` keeps moving
  and **every covered money call holds**; each copy logs `two end-user keys are in use` at error.
  Once one key is left, the window runs from its last change. That is the safe direction, and a
  reason to change the key all at once.
- **The row doesn't name a person,** a tenant or a key: the key check is eight hex characters of
  an HMAC.

## 2. What is limited

In `run_limits`, beside the others, two limits with a **window**:

```json
{"total_per_user": {"mode": "log", "window_hours": 24,
                    "currencies": {"EUR": {"escalate_above": 2000, "block_above": 5000}}},
 "money_calls_per_user": {"mode": "log", "window_hours": 24, "escalate_above": 10}}
```

| Limit | Rule | Hits when, **this call included** |
|---|---|---|
| `total_per_user` | `run__user_total` | the end user's total in the call's currency over the last `window_hours` is **over** a line. Lines, `unlisted_currency` and `mode` as [`total_per_run`](m6-04-run-store.md#2-set-the-limits); a currency with no line is `run__currency` |
| `money_calls_per_user` | `run__user_money_calls` | the end user's money calls over the window are over a line |

- `window_hours` is a whole number from **1 to 168**, default **24**. **Each limit has its own.**
- **Across a tenant's agents:** the state is the person's, not the agent's. Two agents of the
  tenant add to one total.
- **Off until a tenant sets one.** It needs the run store, as every limit over a run, and the
  same missing-run action (`on_missing_run`).
- **Not limited here:** distinct payees over time, and a total for the whole tenant over a day
  (one busy user could use it for everyone). Neither is designed.
- A profile may **add** these to its own `run_limits`. It **can't replace** the tenant's: they are
  not among the limits `loosens` may replace, since they guard the tenant's budget for a person
  across all its agents.
- Hits name the rule and the action, `would_be` on a logged one. **No amount, no end user, no
  pseudonym.**

## 3. Where it is kept

A **state for each end user** per tenant, in the run store beside the runs (`memory`, or the
shared store), under a key the runs can't have (`u:` and the pseudonym). It reuses what runs have:
read, judge, write only if unchanged; the store's own start as the time before which nothing is
known; expiry; and the cap on live states.

| Kept | |
|---|---|
| **Hourly buckets** for the last `window_hours` (at most 168), each with a **total per currency** and a **count** of money calls | **a bucket counts until its hour has left the window, so the window reads up to an hour wider than said, never narrower** |
| The calls **reserved** and not yet decided: time, currency, amount, escalation item id | counted as an allowed call is; **in every window until it is decided or 29 days old,** and a decision counts in its own hour; see [as built](m6-04-end-user.md) |
| Nothing else | no amount of one call once it is counted, no id, no payee, no run |

- **Reserve, then settle,** as for a run: the call is reserved in the end user's state, then in
  its run, and if the run's own limits block it the end user's reservation is freed. A freed or
  failed settlement can leave a reservation behind, which counts until its hour passes: **a total
  can read high, never low.**
- **A person's decision** reaches both states: the run's state keeps the end user's pseudonym
  (an optional member, as the names are), so that resolving an escalation item finds the user's
  reservation too.
- **A state per currency is bounded** (8 currencies each hour); a ninth takes `run__state`.
- **A cap** of live end-user states per tenant, **100,000** by default
  (`run_limits.max_users_per_tenant`, 1 to 1,000,000). **A live state is never dropped to make
  room:** a tenant at the cap holds the money calls of an end user it has no state for
  (`run__state`). A state expires an hour after its last bucket leaves the window.
- **Size.** About 1 to 2 KB for a person active in each hour of a day: **100,000 people are about
  100 to 200 MB** in the run store's memory, in a process that serves many tenants. Nothing
  bounds all tenants together. **Not measured.**

## 4. A restart, and what is held

**A restart of the run store, a failover, or a change of the end-user key loses the windows.**
The store knows the time since which its record is complete (its own start, or its last data
loss). A window older than that can't be told. **The project owner chose to hold** (2026-12-02):

> For **one window** after that time, **each money call under a limit for each end user takes
> `run__state`**: `block` by default, or `escalate` where the tenant chose it with
> `on_missing_run`. Then the window is whole again.

**Say it plainly to operators and tenants: payments can wait for up to the longest window a
tenant set** (24 hours by default, at most 7 days). It is the same hold a run gets when it began
before the store's record did, and nothing is passed that the limits would have held. A tenant
chooses how long it can be with `window_hours`, and whether those payments go to a person
(`escalate`) or are refused (`block`). **A tenant with a 168-hour window and `block` can't move
money under that limit for a week after a restart of the run store.** The Admin API's validation
of a draft with such a limit says so, with the window it would hold for.

A **lost** record (the store can't be reached, the lease isn't held, the tries run out) takes
`run__state` as for a run, for as long as it is lost, and the window is held again from the time
the record is whole. **A change of the end-user key**, or **a rollback to an older one**, has the
same effect for every
person at once, and [the key's epoch](#the-keys-epoch) is how the guard knows: without it, the
first call of an unknown pseudonym would look like a new person's, with empty totals.

### How an operator sees that a tenant is in the window

Three places, none showing an amount, a person or a pseudonym:

| Where | What it shows |
|---|---|
| **The decision record** | a money call held for this reason has **two** rules: `run__state` (the hold, as decided) and **`run__user_window`**, which only this cause adds, with the same action. A query of the [decision records](m4-07-audit-query.md) by rule finds every held call of a tenant, and `run__state` alone is any other cause. The tenant's [existing metrics route](m4-06-metrics.md) (`GET …/guardrails/metrics`) already shows each rule's block and escalate rate over a window, so **`run__user_window` at a high rate is a tenant in its window** |
| **A tenant's route** | `GET …/guardrails/run-store` (viewer): `{"record_complete_since", "held_until"}`. **`record_complete_since`** is the later of the store's record start and the end-user key's `since`. **`held_until`** is when the record has been whole for the longest window of the tenant's active version's limits for each end user, and **null** when none is in the window now. A tenant's administrators and the platform's operators read it |
| **An alert** | `run_record_reset` (severity `warning`, on the existing alert sink), **with a `reason` of `store` or `end_user_key`**, each time a guard copy sees the store's record start, or a verified context's `eks`, move later than any it had seen. **That is the moment every tenant with these limits goes into its window.** It says when the record began, and when it will be whole for the default window and for the longest one any tenant has set. A copy that has just started alerts once for what it first sees |

The run store's own **start time** is also logged where the ledger first reads it, and an operator
who restarts the store plans for it: **tell the tenants first.**

## 5. Cost per check

| | |
|---|---|
| Extra provider calls | **none** |
| A money call under a limit for each end user | **two more reads and two more writes of the store** (the end user's state, reserved and settled), on top of the run's. With `shared`, **four more round trips**, eight in all. In `memory`, two more dictionary updates, and the lease's round trip each with Postgres. Not measured |
| A call under no such limit, and a run with no end user | nothing |
| The run start | one HMAC |
| An exchange that signs an `eid` | the key-epoch row, read at most every 10 seconds by a copy: one small read |
| The signed context | 32 more characters and the epoch in a `v4` token |

## 6. Rolling it out

1. **Verifiers first.** Every guard service takes `v2`, `v3` and `v4`; an older one refuses a `v4`
   context, and **every check of that run fails closed** (`forbidden`, context invalid). So no
   issuer signs a `v4` until every guard service and every other verifier can read it.
2. Migration 074 (the column and the key-epoch row), then the issuer with its key. **The first
   key holds nothing; every later change of it, a rollback included, holds for one window.**
3. Then a host sends `end_user`, then a tenant sets a limit, in `log` first.
4. **Rolling back past step 5** leaves a bundle with these limits unreadable to the older replica
   (`policy_unavailable`), and any `v4` context refused: stop the hosts' `end_user` first.

## What it doesn't see

- **A person who has two ids** with the host, or a new id per run: the host's to prevent.
- **Many people paying one account,** and many accounts for one person under one id: it limits
  what one id moves.
- **An attacker who is the person:** it limits what is moved, not who benefits.
- **The first window after a restart,** under the choice not proposed.
- **A host that doesn't send `end_user`:** a tenant with the limits and such a host holds every
  covered money call.
- **A key change that never reaches the issuer's row,** such as one made on copies that use another
  database: the guard sees only the row's epoch. The key and the row are one deployment's.

## Decided

1. **After a restart of the run store, a failover, or a change of the end-user key, the limits for
   each end user hold covered money calls for one window** (the project owner, 2026-12-02).
   The alternative, to count from the restart and let totals read low for up to one window, was
   not chosen.
