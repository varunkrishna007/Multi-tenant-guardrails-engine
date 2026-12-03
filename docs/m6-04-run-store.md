# M6-04 step 2 · The run store, and limits over a run (as built)

The second step of the [run-risk design](m6-04-run-risk-design.md): limits over the
money-moving tool calls of one **run**, such as many small transfers that each look harmless.
The run is the one the check's [signed context](m8-04-mcp-http.md) names.

**What this is, and isn't:**

- **Off twice over.** Nothing changes unless the deployment [declares where runs are
  kept](#1-declare-where-runs-are-kept) **and** a tenant [sets a limit over a
  run](#2-set-the-limits). [Step 1's limits on one call](m6-04-run-limits.md) need neither, and
  work as before.
- **It limits a run, not a person.** A new run counts from nothing. Whoever can start runs (such
  as whoever holds a host-only agent's key, [with run start](m8-04-run-start.md)) can start as
  many as the [start limits](m8-04-run-start.md#limits) allow. [Limits for each end user over
  time](m6-04-end-user.md) follow the person across runs, once the host names them.
- **Not built:** a tenant's daily total. [A payee the user
  didn't type](m6-04-payee-named.md), the mark for what the user typed and the list of known
  payees are step 4.
- **Tested offline only,** with the fake model, Postgres and a local Valkey. No provider call.
  Its effect on latency **hasn't been measured**.
- **It doesn't replace the control in the payment tool.**

## 1. Declare where runs are kept

Two settings, **both needed**:

| Setting | |
|---|---|
| `run_limits.store` | `memory` or `shared`. **No default** |
| `serving_copies` | how many engine processes serve checks. **It has to be written**: its default of 1 doesn't count as a declaration |
| `run_limits.lifetime_s` | a run's life from its start: 86400 (24 hours), 60 seconds to 7 days. **Keep it at least the context issuer's**: past it, a run's money calls are held |
| `run_limits.max_runs_per_tenant` | 10,000 |
| `run_limits.max_calls_per_run` | 1,000, which is also the most |

**Without them:**

- a bundle with a limit over a run **can't be published** (`run_limits.no_run_store`), as a draft
  or by validation either;
- a version **already published** still loads, so the tenant's other checks go on, and **each
  money call it limits is blocked** (`run__state`), whatever the tenant chose for a missing run.
  (If every limit over a run only logs, it is only logged.)

**The engine doesn't start** with `memory` and any `serving_copies` but 1, or with `shared`
without a configured shared store that answers and without the payee key.

### `memory`: one process

Right only where **exactly one engine process** serves checks. That process keeps every run, so
**the Admin API has to run in it too**: that is how a reviewer's decision reaches the run.

- **With a Postgres store, the process also has to hold a lease:** a Postgres advisory lock, one
  for each database schema, taken at start on a connection it keeps (one of the pool's). Before
  each write to a run it asks over that connection, so **it can't believe it holds a lease it has
  lost**: the lock lasts exactly as long as the session. **No lease, or a lost one:
  `run__state`.** A process that gets it back drops its runs and starts its record again, since
  another may have counted in between. Connect to Postgres directly, or through a pooler in
  **session** mode.
- **Without a shared database there is nothing to hold, and nothing checks the declaration.**
  Two such processes would each count only its own calls, **and so split every limit**, with
  nothing to show it. In library mode the declaration is the integrator's word.
- A caller that passes `build_engine` a policy store of its own passes `run_lease` as well, or
  `NoSharedDatabase()` to say there is none: the engine can't look into that store.
- In a rolling restart the new process doesn't get the lease until the old one has gone, and
  holds money calls until then.

### `shared`: any number of processes

Runs are kept in [M7-10's shared store](m7-10-shared-store.md), with its [server
requirements](m7-10-shared-store.md#the-server). Every copy that serves checks, and the Admin
API, use the same one.

- **`GUARDRAIL_RUN_PAYEE_KEY`**, at least 32 bytes, **the same on every copy**: the secret under
  which payees are hashed. It is a credential, so the SDK's remote client refuses to start where
  it is set. If it changes, payees already in a run count again as new ones.
- **One reservation is read, judge, write only if unchanged.** The judging is in the engine, the
  same code as for `memory`, because a Redis script's numbers can't hold these amounts exactly.
  The server's scripts only read, and write if nothing has changed. In one process the calls of
  one run take turns; between copies, a write that finds a change is tried again, **at most 20
  times, and then the call takes `run__state`**. It is never judged on a state known to be old.
- **While the store can't be reached, money calls under these limits take `run__state`.** A copy
  has no counts of its own to fall back on.
- **A restart or a failover of the server starts the record again, and every run begun before
  has its money calls held**, until host code starts new runs. The record is tied to the server's
  own run id, so this happens **even where persistence kept every key**: nothing can show that no
  write was lost. A flush does the same. So treat a restart of the store as ending every run in
  progress. (Tried once with a real restart of a Valkey that saves each write: the data was there,
  the run begun before was held, and a run begun afterwards was counted.)
- Each run's keys expire with the run. One key, which says since when the record is complete,
  doesn't.

**The cost of a money call** (not measured as latency): with `shared`, four round trips to the
store, two to reserve and two to settle, more when copies collide; with `memory` and a Postgres
lease, one round trip to the database for each of the two writes.

## 2. Set the limits

In the bundle's `run_limits` (schema version 2), beside [step 1's
two](m6-04-run-limits.md#2-set-limits-run_limits-bundle-schema-version-2):

```json
{"schema_version": 2,
 "run_limits": {
   "total_per_run": {"mode": "enforce",
                     "currencies": {"EUR": {"escalate_above": 2000, "block_above": 5000}}},
   "money_calls": {"mode": "log", "escalate_above": 5},
   "payees": {"mode": "log", "escalate_above": 2, "block_above": 5},
   "held_step": {"mode": "enforce", "action": "escalate"},
   "on_missing_run": "block"}}
```

| Limit | Rule | Hits when, **this call included** |
|---|---|---|
| `total_per_run` | `run__total_amount` | the run's total in the call's currency is **over** a line. Amounts as in step 1, and exact. A currency with no line is `run__currency` (`unlisted_currency`); amounts are never converted. A changed payment's new amount counts as a new one would |
| `money_calls` | `run__money_calls` | the run's money calls are over a line (whole numbers, 1 to 1,000). **Every call to a mapped tool counts**, a change that names no amount too |
| `payees` | `run__payees` | the run's **distinct** payees are over a line. Written forms are made alike (width, case, spacing; something shaped like an IBAN loses its spaces). Two names for one payee count as two |
| `held_step` | `run__held_step` | [a step of the run was held](#6-the-held-step); `action` is `escalate` or `block` |
| `on_missing_run` | `run__state` | `block` (default) or `escalate`: what a money call takes when [its run can't be trusted](#3-which-run-and-when-it-cant-be-trusted) |

`mode` is required on each limit, `log` or `enforce`. A logged hit changes no decision, **but the
run is counted all the same**, so a trial shows real totals. A run both limits and logs. As in
step 1, a limit only makes a decision stricter, a hit is a rule id and an action, **never an
amount, a payee or a run**, and loosening one takes what loosening a threshold takes.

## 3. Which run, and when it can't be trusted

A run is the **verified** context's tenant, agent, run id and start. Nothing the request says can
name one. **A run belongs to one agent.** Each of these is `run__state` on a money call:

| Case | Why it isn't a fresh run |
|---|---|
| the context names no run (every `v2` context) | there is nothing to count against |
| the run began before the store's record did, or within 30 s of it | **after a restart**, its earlier calls are lost |
| the run is past its lifetime | its state may be gone |
| it starts more than 30 s in the future, or the start or the **agent** differs from the stored run's | the claim is wrong |
| the tenant has as many live runs as the store holds | **a live run is never dropped to make room** |
| the run holds as many calls as one may | **always a block** |
| the store can't be reached or read, the lease isn't held, or the tries run out | what it holds can't be known |
| no run store is declared | **always a block** |

It takes `on_missing_run` except where the row says otherwise. If every limit over a run only
logs, it is only logged. Limits on one call still apply.

**Choosing `escalate` has a price.** A call with a state that can't be used **reserves
nothing**, so one a person then approves **is counted nowhere**, and the run's later totals read
low. That includes every payment approved while the store is down.

## 4. Reserve, then settle

A money call is **reserved** when the deterministic rules have run, and only if none of them
blocks it. **A reserved call counts as much as an allowed one**, so two calls at once can't both
fit under one line. The check's final decision settles it:

| The check ends | The call |
|---|---|
| `allow` | counts, even if the tool then fails |
| `escalate` | **stays reserved and counted** until a person decides |
| anything else, or the check is cancelled | freed |

**Whatever isn't reported stays reserved: a total can read high, never low.** So a settlement
that can't be written, an escalation item that [was dropped](m4-05-escalation-queue.md), or one
nobody answers (ending unanswered ones isn't built) keeps its room until the run ends. A retry
counts again: calls aren't merged by `request_id`, which the caller chooses.

**Draft tests, calibration, publish gates and shadow candidates reserve nothing** and don't judge
the limits over a run: they have no run. A `plan` check counts nothing.

## 5. A person's decision

Resolving a `tool_call` item in the [escalation queue](m4-05-escalation-queue.md) tells its run:
`allow` counts the payment, `block` frees it. **Telling it twice counts once.** The run finds the
reservation by the item's own id.

- **If the run can't be told, the decision still stands**, the answer carries
  `"run_report": "failed"`, and the payment stays counted. **Send the same resolution again**
  (the same reviewer, the same decision): the run is told again before the answer. If the label
  was attached already, the answer is then the usual `409 already_resolved`, or `503
  run_report_failed` while the run still can't be told.
- Another reviewer, or another decision, gets `409` and tells the run nothing.
- Two checks **of one run** with one `request_id` and one content share an item, so one decision
  settles both. **The item's id doesn't name the run:** the same check sent again under another run
  shares the item too, and a decision then settles only the run that reserved under it last. The
  other keeps its payment reserved until it ends, so its totals read high.

## 6. The held step

With `held_step` set, **an `input` or `tool_result` check of a run that isn't allowed marks the
run**, and each later money call of it takes the limit's action. **The mark is never removed:**
neither a later check that passes nor a person approving the held step clears it.

- **A passing platform failure marks nothing:** `model_failure`, `policy_unavailable` and
  `engine_closed`, which the caller may retry. Otherwise one timeout would hold every later
  payment of the run. A cancelled check, and a request refused as malformed before any policy
  was read, mark nothing either.
- **A gap:** if the mark can't be written, that process holds the run itself. It writes the mark
  with its next reservation in the run, **or sooner: once a later call of the process reaches the
  store, it tries the marks it owes in the background,** at most every 5 s. **Until a mark is
  written another copy doesn't see it**, and one still unwritten when the process ends is lost.
- A mark of a run [past trusting](#3-which-run-and-when-it-cant-be-trusted) is forgotten: that
  run's money calls are held without it.
- A process keeps at most 10,000 unwritten marks. With no room for one, it drops it, and **until
  that mark's run is past trusting** (at most a run's lifetime, 24 hours by default) **judges as
  held each run of that tenant that started no later:** any of them could be the one. A run it
  reserves in meanwhile is written down as held, and stays so. Other tenants' runs, and runs
  that started later, aren't touched.

## What is kept

For each run: the agent and start; the count of allowed calls and a **total for each currency**
(not each amount); the distinct payees **as keyed hashes**; for each call not yet decided, its
currency, amount, payee hash and escalation item id; and the held mark. **No payee in the clear
and no content.** It is in the process's memory, or in the shared store until the run ends, so
offboarding has nothing of it to delete from the database. (In memory mode an expired run is
never answered, and its entry is removed by a sweep at the next read or write by any tenant, at
most once a minute; a process nobody uses holds it until it restarts.) (A run begun for an end
user also keeps the person's [pseudonym](m6-04-end-user.md#1-who-the-end-user-is), and so does
the person's own state.)

A run's state grows with its undecided calls and distinct payees. Nothing bounds all tenants
together, and its memory at the limits **hasn't been measured**.

The decision record holds the rule ids as before. **It doesn't name the run.**

## What it doesn't see

- **The same transfers split over runs, or over a tenant's agents.**
- A new run's totals start from nothing. So do an agent's after someone [disables and enables
  it](m8-04-run-start.md#getting-an-agent-going-again).
- A tool with no money map, and money moved by a general tool, [as in step
  1](m6-04-run-limits.md#what-it-doesnt-see).
- A runtime that doesn't check a call, names another of its runs, or runs something else.
- A payment to an account the user never named: [step 4](m6-04-payee-named.md) holds it where
  the tenant sets the limit.

## Deploying it

- **An older replica can't read a bundle with the new members:** it fails closed
  (`policy_unavailable`) for that tenant. Publish them after every replica is updated.
- Give the Admin API the same `run_limits` and `serving_copies`: it refuses publishes without
  them, and it is what reports decisions.

## Tests

| File | What it shows |
|---|---|
| `tests/guard/test_m6_04_run_ledger.py` | each case that is held, reserve and settle, decisions, the held step, many calls at once, and the design's twenty payments of 900 |
| `tests/guard/test_m6_04_run_checks.py` | what the claims now do through the Guard Service and the queue. **It replaces the test that held the service to reading nothing of them** |
| `tests/shared/test_m6_04_run_state_store.py` | the run store in memory, on the shared store's fake and, with a server, on Valkey: **a hot run with many payments at once from several copies passes no line and loses no reservation** |
| `tests/store/test_m6_04_run_lease.py` | the lease on Postgres, a lost connection, and two engines on one database |
| `tests/engine/test_m6_04_run_settings.py` | the declarations, what stops a start or a publish, and a published limit where no run is kept |
