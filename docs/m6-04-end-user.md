# M6-04 step 5 · Limits for each end user (as built)

The fifth step of the [run-risk design](m6-04-run-risk-design.md), as [settled before it was
built](m6-04-end-user-design.md): limits on what **one person** moves over a rolling window, across
runs and across all of a tenant's agents. **Off until a tenant sets one.** It makes no provider
call.

**What this is, and isn't:**

- **It limits a person the host names, not a person the engine can see.** The host code of a
  host-only agent says who a run is for when it starts the run. The engine takes its word, and a
  host that sends a new id for each run, or two ids for one person, defeats the limit. That is the
  host being wrong, not an attack on it: only host code can say.
- **After a restart, payments wait.** When the run store restarts or fails over, or the end-user
  key is changed or rolled back, the record of the windows begins again, and **every money call
  under a limit for each end user is held until the record has been whole for the limit's window:
  24 hours by default, up to 7 days.** See [what is held](#4-a-restart-and-what-is-held). The
  project owner chose this on 2026-12-02. Tell the tenants first.
- **It needs a run,** so it needs [the run store](m6-04-run-store.md) and a host that [starts
  runs](m8-04-run-start.md). A run with no end user can't be judged by it, and each money call it
  limits takes `run__state`.
- **Tested offline only,** with the fake model, Postgres and a local Valkey. **Its effect on
  latency, its memory for many people, and its holds on real traffic haven't been measured.** Run
  it in `log` first.
- **It doesn't replace the control in the payment tool.**

## 1. Who the end user is

| Step | What |
|---|---|
| **Run start** (`POST /runs` on the [run-start listener](m8-04-run-start.md)) | takes **one optional JSON member, `end_user`**: the host's opaque, stable id of the person, `[A-Za-z0-9._~-]{1,128}`. The body is exactly `{"end_user": "<id>"}` or empty. **Any other body, any other member, and a query are `400`.** An issuer built with no end-user key answers `400` to a body naming a person |
| **The issuer** | **never keeps, logs or signs the id.** It makes the **pseudonym**: `HMAC-SHA256(end-user key, ["end-user", tenant, id])`, 128 bits as 32 hex characters, keeps that on the run's row (`agent_runs.end_user`, migration 074) **with the check of the key it was made under** (`end_user_key`), and signs it |
| **The signed context** | a `v4` context: the `v3` fields with the run's `rid` and `rst`, and `eid` (the pseudonym), `eks` (when the end-user key last changed, Unix seconds, 0 if never) and `eko` (true when the run's pseudonym was made under another key than the one in use). **All five, or the token is refused.** A run begun for nobody gets a `v3` context as before |
| **The guard service** | reads both from the verified context. **It never sees the id and holds no key** |

- **The key** is given to the issuer by whoever builds it: `EndUserKeys(key, epochs)`, at least 32
  bytes, **the same on every copy of the issuer**, and apart from the payee key. The engine
  reads no end-user key: nothing in it builds the issuer. The suggested name for a deployment's own
  setting is `GUARDRAIL_END_USER_KEY`.
- **Why a pseudonym.** The id is personal data. Hashing at the issuer keeps it out of the signed
  context (a bearer token that travels through the MCP server), the guard service, the run store,
  the logs and every record. The tenant is in the hash, so one person's pseudonyms don't match
  across tenants. A pseudonym is still a stable identifier for the person, and so personal data.
- **A run has one end user for its life.** A context for a run that names another person, or none,
  is a run that can't be trusted (`run__state`).
- **Exchange.** An issuer with no end-user key refuses the exchange for a run begun for a person
  (`end_user_not_taken`), since the context couldn't say when the pseudonyms began.

### The key's epoch

After a change of key every pseudonym is new, and the guard would see fresh people with empty
windows. So the issuer **records when the key in use began**: one row in its database
(`end_user_key_epoch`, migration 074), with a short check of the key (eight hex characters of an
HMAC) and a time. It names no person, tenant or key.

**A run start writes it; an exchange only reads it.** The pseudonym and the time have to be of
one key, whichever copy made the run and whichever signs its context:

| | |
|---|---|
| **A run start for a person** | **first** writes the row, whatever a cache says, then makes the pseudonym and keeps it with its key's check. A start that can't write the row starts nothing (`503`) |
| the row has none | the copy writes `(its check, 0)`. There was no earlier key: `eks` is 0 and **the first key holds nothing** |
| the row has this key's check | `eks` is the row's time |
| the row has another key's check | the copy writes its own with **the time now** |
| **An exchange** | reads the row, **writes nothing,** and signs `eks` as the row says, **whichever key made the run's pseudonym.** A copy holding another key than the run's can exchange it; it can't sign it with an older time. It also signs **`eko`: true if the run's key check isn't the row's** (or there is no row for a run that has a key check). The row is read at most every 10 seconds by a copy, and at once for a run made under a key other than the one last read |

A **change of key** and a **rollback to an older key** are the same: the row holds the key now in
use and the time since which it has been in continuous use. After a rollback the old pseudonyms'
buckets may still be live, but they lack every payment made under the new key, so the window
starts again. **Two keys at once** (a rolling update where some copies hold the old key): each
copy that finds another's check writes its own, so the time keeps moving and every covered money
call is held; each copy that sees this logs `two end-user keys are in use` at error. Change the
key on every copy at once. **A run begun under the old key, exchanged after the change,** is
signed with the change's time too, **and with `eko` true.** Its pseudonym is the old key's, and the
person's new runs have another one, so the two never see each other's spend: **the guard holds that
run's covered money calls (`run__state` with `run__user_window`, the set's `on_missing_run`) for
the rest of its life, not only for a window.** Its other checks work as before, and the host's new
run is the way to pay again. A run whose key check isn't in the row, or with no row, is held the
same way. An exchange doesn't alert: only a later `eks` does. A copy that has itself read the row in
the last 10 seconds signs from that read, so a context made in the ten seconds after another copy's
change can still be signed as current; it lives at most two minutes, and the new key's runs are
held on every copy. **The guard also holds from the latest key time any context has told it of,**
whichever context it is checking, since the epoch is the platform's.

## 2. Set the limits

In the bundle's `run_limits` (schema version 2), beside [the
others](m6-04-run-store.md#2-set-the-limits):

```json
{"schema_version": 2,
 "run_limits": {
   "total_per_user": {"mode": "log", "window_hours": 24,
                      "currencies": {"EUR": {"escalate_above": 2000, "block_above": 5000}}},
   "money_calls_per_user": {"mode": "log", "window_hours": 24, "escalate_above": 10},
   "max_users_per_tenant": 100000}}
```

| Limit | Rule | Hits when, **this call included** |
|---|---|---|
| `total_per_user` | `run__user_total` | the person's total in the call's currency over the last `window_hours` is **over** a line. Lines, `unlisted_currency` and `mode` as [`total_per_run`](m6-04-run-store.md#2-set-the-limits); a currency with no line is `run__currency` |
| `money_calls_per_user` | `run__user_money_calls` | the person's money calls over the window are over a line (up to 100,000) |

- `window_hours` is a whole number from **1 to 168**, default **24**. **Each limit has its own.**
- **Across a tenant's agents:** the state is the person's, not the agent's. Two agents add to one
  total.
- **`max_users_per_tenant`** (1 to 1,000,000, default 100,000) is the tenant's own: **a profile
  can't set it**, and it needs a limit for each end user.
- **A profile may add these** to its own `run_limits`, and each set is judged by itself. It
  **can't replace the tenant's**: they are not among the limits `loosens` may replace.
  **The state is the person's, so a limit only a profile has sees the calls of every agent whose
  set has a limit for each end user, the tenant's or another profile's, and none of the agents
  that have none.** It isn't isolated to its profile.
- **Off until a tenant sets one.** It needs the run store, and the same missing-run action
  (`on_missing_run`) as the other limits over a run.
- **Not limited here:** distinct payees over time, and a total for the whole tenant over a day.
- Hits name the rule and the action, with `would_be` on a logged one. **No amount, no person, no
  pseudonym.**

## 3. Where it is kept

A **state for each person** per tenant, in the run store beside the runs, under a key no run can
have (`u:` and the pseudonym), with the same read, judge and write-if-unchanged as a run.

| Kept | |
|---|---|
| **Hourly buckets**: for each hour in which a call was allowed or approved, the total in each currency and the count of calls | **a bucket counts until its hour has left the window, so a window reads up to an hour wider than said, never narrower** |
| The calls **reserved** and not yet decided: the hour, currency, amount, escalation item id | counted as an allowed call is, **in every window until they are decided** (an escalation can wait for a person for days) **or 696 hours (29 days) old,** when the next write counts them in its hour. A call a person approves, or a check settles, is counted **in the hour it was decided**, so every window it falls in sees it |
| Nothing else | no payee, no run, no id of the person |

- **Reserve in the person's state first, then in the run.** If the run's own limits block the call,
  or its write can't be made, the person's reservation is freed. A reservation that can't be freed
  stays counted: **a total can read high, never low.**
- **A person's decision** (the escalation queue) reaches both states, **each by its own link** from
  the escalation item: the run's ends with the run, the person's lasts as long as the person's
  state keeps the undecided call (29 days). So a decision made after the run has ended, a day
  or a week later, still counts at its hour. **One thing isn't counted:** a call decided more than
  29 days after it was made, once the person's state has gone (a healthcare tenant's unresolved
  items expire at 30 days; others wait for a person for as long as it takes).
- **Bounds on a state.** A call that would put a **ninth currency** in an hour, or a **101st
  undecided call** in a person's state, is **blocked, whatever `on_missing_run` says** (an
  `escalate` there would be approved later and never counted), with `run__state`; a limit in
  `log` only logs it. Nothing is reserved.
- **A cap of live states** per tenant: **a live state is never dropped to make room.** A tenant at
  its cap holds the money calls of a person it has no state for (`run__state`). **Runs and
  people are counted apart** against their own caps.
- **A state is kept for the longest window a limit may have, 168 hours, after its last write (170
  with its margin), whatever its limit's window is; with an undecided call in it, 29 days (698
  hours).** The addendum said an hour after the last bucket leaves *the* window: that would lose
  what a profile's longer window needs, and the store can't know which windows a tenant's agents
  use. Cost: a state is kept up to a week after its person's last payment, and up to 29 days with
  a call waiting for a person. **Not measured:** a person with calls in each hour of a week holds
  up to 169 buckets; 100,000 such people are on the order of a gigabyte in a process's memory, and
  most people hold far less.
- **Offboarding doesn't reach it.** Like a run's state, a person's is in the process's memory or
  the shared store, not the database: it ends by itself, 170 hours after its last write (29 days
  and 2 hours with a call waiting) at the latest, **inside the 30 days** offboarding promises (the
  last write of a terminating tenant's person is about a minute after it began to terminate).
  On the shared store the server's expiry removes it; **in memory mode** an expired state is
  never answered and is removed by a sweep of every tenant's entries at the next read or write by
  any tenant, at most once a minute (a process nobody uses holds it until it restarts). It holds a
  keyed hash of the host's id, not the id. The run's row in the database, which keeps the same
  pseudonym, is deleted at offboarding as before.
- **Shared store:** a person's state is one key in the same Valkey, and the cap is a separate
  sorted set of its own.
- **In one process,** two calls of one person are served one at a time. Between copies, a write on
  old state is refused and read again, up to 20 times; the tries running out is `run__state`.

## 4. A restart, and what is held

**A restart of the run store, a failover, or a change of the end-user key loses the windows.** The
store knows the time since which its record is complete (its own start, or its last data loss), and
the context says when the key last changed. A window older than the later of the two can't be told.

> For **one window** after that time, **each money call under a limit for each end user takes
> `run__state`**, with **`run__user_window`** beside it: `block` by default, or `escalate` where
> the tenant chose it with `on_missing_run`. A hit of a limit in `log` mode is only logged.
> **The window is the longest of the set's limits for each end user,** plus 30 seconds of clock
> skew. Then the window is whole again.

**One exception lasts longer:** a run begun under a key since changed (its context says `eko`)
keeps its old pseudonym, so its covered money calls are held **for the rest of its life**, not for
a window. See [the key's epoch](#the-keys-epoch).

**Say it plainly to operators and tenants: payments can wait for up to the longest window a tenant
set** (24 hours by default, at most 7 days). Nothing is passed that the limits would have held. **A
tenant with a 168-hour window and `block` can't move money under that limit for a week after a
restart of the run store.** A tenant chooses how long with `window_hours`, and whether those
payments go to a person (`escalate`) or are refused (`block`). **A first deployment holds too:** the
store can't tell a first start from a restart.

A **lost** record (the store can't be reached, the tries run out) takes `run__state` for as long as
it is lost, and the window is held again from the time the record is whole.

### How an operator sees that a tenant is in the window

None shows an amount, a person or a pseudonym.

| Where | What it shows |
|---|---|
| **The decision record** | a held call has **two** rules: `run__state` and **`run__user_window`**, which only this cause adds. A [query of the decision records](m4-07-audit-query.md) by rule finds them; `run__state` alone is any other cause. The tenant's [metrics](m4-06-metrics.md) show each rule's block and escalate rate, so **`run__user_window` at a high rate is a tenant in its window** |
| **A route** | `GET …/guardrails/run-store` (`viewer`): `{"record_complete_since", "held_until", "longest_window_hours"}`. **`record_complete_since`** is the later of the store's record start and the key's last change (Unix seconds, null where this service can't see them). **`held_until`** is when the record will have been whole for the longest window of the tenant's active version, null if none is held now or the tenant has no such limit. In `memory` mode this is the Admin API of the same engine process |
| **An alert** | `run_record_reset` (warning, on the alert sink), with a **`reason` of `store` or `end_user_key`**, each time a guard copy sees the store's record start, or a verified context's `eks`, move later than any it had seen, and once by a copy that has just started. It says when the record began, when it is whole for the default 24 hours, and for the longest window **this copy** has judged (it can't know other tenants'). **That is the moment every tenant with these limits goes into its window** |
| **Validation of a draft and a publish** | a warning that says what the hold costs: "up to *N* hours for this draft", and whether a call is refused or sent to a person (the tenant's `on_missing_run`) |

The run store's own start time is logged where the ledger first reads it. An operator who
restarts the store plans for it: **tell the tenants first.**

## 5. Cost per check

| | |
|---|---|
| Extra provider calls | **none** |
| A money call under a limit for each end user | **one more read and, for a call that is reserved, up to two more writes of the store** (the person's state, reserved and settled), on top of the run's. With `shared`, up to **four more round trips**. Not measured |
| A call under no such limit, and a run with no end user | nothing |
| The run start | one HMAC |
| A run start for a person | one write of the key's row, never cached |
| An exchange that signs an `eid` | the key's row, read at most every 10 seconds by a copy (at once for a run of another key than the last read) |
| The signed context | 32 characters more for `eid`, `eks`, and their names |

## 6. Deploying it

1. **Verifiers first.** Every guard service takes `v2`, `v3` and `v4`; an older one refuses a `v4`
   context, and **every check of that run fails closed** (`forbidden`). No issuer signs a `v4`
   until every guard service and every other verifier can read it.
2. Apply migrations `074_end_users.sql`, `075_end_user_grants.sql` (by `apply_issuer_role_grants`)
   and `076_end_user_key_read_grants.sql` (by `apply_app_role_grants`). Then the issuer with its
   key. **The first key holds nothing; every later change of it, a rollback included, holds for one
   window.**
3. **An older replica can't read a bundle with these limits:** it fails closed
   (`policy_unavailable`) for that tenant. Publish it after every replica is updated.
4. Then a host sends `end_user`, then a tenant sets a limit, in `log` first.
5. **Rolling back past this step** leaves a bundle with these limits unreadable to the older
   replica, and any `v4` context refused: stop the hosts' `end_user` first.

## Before it is hosted

- **Measure the retention.** A state is kept up to a week after a person's last write (29 days
  with an escalation waiting), whatever the window, and the cost in memory and in the cap hasn't
  been measured. A tenant with many people who pay once could fill its cap with idle states.
  Measure it with real traffic before any hosting.
- Decide how a deployment hands the issuer its end-user key, since nothing here reads one.

## What it doesn't see

- **A person who has two ids** with the host, or a new id per run: the host's to prevent.
- **Many people paying one account,** and many accounts for one person under one id: it limits
  what one id moves.
- **An attacker who is the person:** it limits what is moved, not who benefits.
- **A host that doesn't send `end_user`:** a tenant with the limits and such a host holds every
  covered money call.
- **A key change that never reaches the issuer's row,** such as one made on copies that use another
  database: the guard sees only the row's time.
- **A payment made by a tool with no money map,** as for every limit here.

## Tests

| File | What it shows |
|---|---|
| `tests/deterministic/test_m6_04_user_state.py` | the windows, the hold and the state in text; a property that nothing reads low |
| `tests/guard/test_m6_04_end_user.py` | the limits through the Guard Service: across runs and agents, the window rolling, the hold after a restart and a key change, the reservation and its freeing, the cap |
| `tests/guard/test_m6_04_end_user_context.py` | the `v4` context |
| `tests/guard/test_m6_04_end_user_route.py` | the route, the draft warning and the alert |
| `tests/issuer/test_m6_04_end_user_issuer.py` | run start with a person, the pseudonym, the epoch |
| `tests/store/test_m6_04_end_user_epoch.py` | the pseudonym on the run's row and the epoch's row, in memory and on Postgres, and the roles' privileges |
| `tests/shared/test_m6_04_end_user_store.py` | a person's state on the stores, across copies and at once |
| `tests/policy/test_m6_04_end_user_compile.py` | the limits' schema and compilation |
