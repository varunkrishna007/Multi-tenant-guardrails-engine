# M8-04 · Run start, step 6 (as built)

> **Run start by itself protects nothing.** A run matters only where the deployment [keeps
> runs](m6-04-run-store.md#1-declare-where-runs-are-kept) and the tenant [sets a limit over a
> run](m6-04-run-store.md#2-set-the-limits). Without both, a call in a run is judged and
> recorded as one in none.

Step 6 of the [HTTP design](m8-04-mcp-http-design.md#how-a-run-starts): an agent's **host code**
starts a run with the context issuer, gets an opaque handle, and sends it with each call of the
run. It was built before M6-04's run store, which reads the two signed claims it adds, `rid` and
`rst`, carried by the [`v3` context](m8-04-mcp-http.md).

**What this is, and isn't:**

- **Off unless a deployment turns it on.** Run start is a second application of the issuer
  (`create_run_start_app`) that nothing builds or serves by itself, and the issuer takes a handle
  only if it is given a run store. As with the rest of the issuer, there is no command that runs
  it.
- **Tested offline only**, with the test authorization server. **No real authorization server
  has been shown to issue the run-start token** ([step 0](m8-04-step-0.md#keycloak-against-the-designs-list)
  didn't find a way to keep the two audiences apart in Keycloak).
- **Not built here:** the limits over a run ([built since](m6-04-run-store.md)) and the
  [limits for each end user](m6-04-end-user.md) across runs (also built since).

## How a run goes

1. **Host code gets a run-start token** from the authorization server: a separate request, whose
   token has the issuer's run-start URI as its **only** audience. It is not the token sent to the
   MCP server.
2. **It starts the run:** `POST /runs` on the issuer's run-start listener, with that token in
   `Authorization: Bearer` and **nothing else**, no query, and no body but one: **for a person**,
   `{"end_user": "<the host's id of the person>"}`, where the issuer has an [end-user
   key](m6-04-end-user.md#1-who-the-end-user-is). The answer is
   `{"run_handle": "mrh_…", "expires_in": 86400}`.
3. **It sends the handle with each call of the run**, in the call's `_meta`:

   ```json
   {"name": "mute_check_tool_call",
    "arguments": {"tool": "pay.send", "content": "…"},
    "_meta": {"mute-guardrails/run": "mrh_…"}}
   ```

4. **The MCP server passes it to the issuer** with the token, as one more parameter of the
   exchange (`mute_run_handle`). The issuer signs the run id and start time into the context.

A call with no handle gets a context with no run, as before.

| Run-start answer | When |
|---|---|
| 200 | the run is started |
| 400 `invalid_request` | the request has a query, or a body that isn't `{"end_user": "<id>"}` (an id is `[A-Za-z0-9._~-]{1,128}`), or names a person to an issuer with no end-user key |
| 401 `invalid_token` | no token, or one that starts no run. **No answer says why**; the log does |
| 429 `slow_down`, with `Retry-After` | this copy has started as many runs for the agent as it does in a minute |
| 429 `too_many_runs` | the agent or its tenant has as many live runs as it may: [see how to clear it](#getting-an-agent-going-again) |
| 503 `temporarily_unavailable` | the registry, the directory, the run store or the authorization server's keys can't be used |

## What the issuer checks

**To start a run:**

- the token verifies, and **its only audience is the run-start URI**. **A token that names the
  MCP server, alone or with others, is refused.** The MCP server sees every agent's token for
  itself: if one of those started runs, a taken-over MCP server could start them. The starter also
  refuses to be built with a run-start audience equal to the MCP server's URL;
- **the registry and tenant checks of the exchange**, with the same scope, `mute:check`;
- **the agent is host-only.** A handle travels only in `_meta`, which a `model` agent's calls may
  not use;
- the token isn't past its expiry (the verifier's clock allowance doesn't count here).

**To use a handle,** all of the exchange's checks, then: the agent is **still** host-only; the
handle is found **under the token's tenant**; it is **the same agent's**; and the run hasn't
expired. The context then lives at most 120 seconds, no longer than the token **and no longer
than the run**. A handle alone gets nothing: it only picks among the live runs of an agent whose
token is also presented. **Every refusal is the exchange's one `invalid_request`**, and the MCP
server withholds the check.

**A run-start token gets no context**, since its audience isn't the MCP server's.

**The handle** is `mrh_` and 256 random bits. **Only its SHA-256 is kept, and logged.** The run
id is separate and random. The handle goes from the host to the issuer, through the MCP server,
and nowhere else: not to the guard service, the provider or the authorization server. Treat it
like the token beside it.

## At the MCP server

- The key is taken **only on a host-only agent's call over HTTP**. A `model` agent's call with it
  is refused, as for any `mute-guardrails/` key. **The stdio server refuses it too**, since it has
  no issuer to ask: dropping it would let the host think its check was in a run. A value that
  isn't a handle's shape is refused without being sent anywhere.
- **Contexts are held for the token and the handle together.** A context carries its run, so it
  is never used for another run, or for a call in none.
- **Exchanges for calls in a run are counted apart:** by default as many a minute for each agent
  as it may make checks (120, `--max-per-minute`), on each copy. The limit on other exchanges (30
  a minute) is unchanged. A check passes the agent's own limit before any exchange, so run
  exchanges can't outnumber checks.

**What this costs.** Each live run needs its own exchange about every 110 seconds on each copy
that serves it. With one long run that is little. **With many short runs it is close to one more
round trip per run**, and with many runs at once, one per check. The cache holds 10,000 contexts.

## Limits

| | Default | |
|---|---|---|
| A run's life | 24 hours | `lifetime_s`, 60 seconds to 7 days |
| Live runs of one agent | 5,000 | `max_per_agent` |
| Live runs of one tenant | 10,000 | `max_per_tenant` |
| Starts for one agent in a minute, on each copy | 60 | `starts_per_minute` |

- **A live run is never dropped to make room.** An expired one counts no more, and each start
  clears up to 500 of its tenant's.
- **Why 60 a minute.** A run is meant to cover several checks, and the MCP server lets an agent
  make 120 checks a minute on a copy: more than 60 starts a minute would be under two checks a
  run, so a real host has room. It is counted for each agent on each copy (with *n* copies, up to
  *n* times as many), after the token has verified, so nobody spends another agent's, and refused
  starts count. **It only bounds a burst.** A runaway loop still fills an agent's 5,000 runs in
  about **83 minutes** on one copy, and 5,000 live runs over a 24-hour life is only about 3.5
  starts a minute kept up all day. So what gets an agent out again is [disabling
  it](#getting-an-agent-going-again).
- **Each tenant's agents are counted apart,** at most 1,000 of one tenant's at once on a copy, so
  one tenant's agents never take another's room. (The MCP server counts exchanges the same way.)
- Counting and adding are **one step**, one start at a time for each tenant across every copy.
- **That is the only limit on how often the run-start application is asked, and it is for
  requests with a good token. Put it behind the edge's limits.** A run-start token can be used
  again until it expires (at most 10 minutes), and each use starts a run.
- **Whoever holds a host-only agent's key can start new runs at will.** Limits per run don't hold
  against that: it takes the limit per end user that
  [M6-04 describes](m6-04-run-risk-design.md#which-run-a-check-belongs-to).

## When something fails or changes

| | |
|---|---|
| The run store can't be reached | run start answers 503; a call **with** a handle is withheld; **calls without one go on** |
| The agent is disabled | **its runs end, for good** ([below](#getting-an-agent-going-again)) |
| The agent becomes a `model` one | its handles are refused |
| The agent's keys change | its runs go on |
| **Ending one run early** | **there is no way** to end one. Disabling the agent ends all of its runs |
| Copies of the issuer whose clocks differ | a run's start is signed exactly as noted. Up to 30 seconds ahead of the signing copy's clock is accepted, as the verifier does; past that **nothing is signed** (503). Keep the clocks synchronised |

## Getting an agent going again

**Disabling an agent ends its live runs:** the database deletes them with the disable, in one
transaction and whoever made it (migration 067), and a start still under way can't add one
afterwards. **So disable and enable again is how to clear an agent that is locked out** by its
cap, whether a loop or a mistake filled it. Where several agents filled a **tenant's** cap, each
of them has to be disabled.

- **Host code then has to start new runs.** A call that carries an old handle gets **no context**,
  so the MCP server withholds the whole check, until the host stops sending it. Only a call with
  **no** handle gets a context with no run.
- A context already signed still names its old run until it expires: at most 120 seconds, plus
  the verifier's 30 seconds of clock allowance.
- **It resets that agent's run totals.** What [run-level limits](m6-04-run-store.md) count starts
  from nothing in the new runs. Disabling needs one administrator. **Where publishes need two
  people, enabling a host-only agent again [needs the second
  person](m8-04-onboarding.md#the-second-person)**; elsewhere one administrator can do both.

## What a taken-over MCP server can and can't do

It **can't start a run**, since it never sees a token the run-start application takes, and it
can't use another agent's handle. It can **drop** a handle, so the call is in no run (once limits
exist, a money-moving call with no run is held). It **can use any live handle it has seen** with
that agent's token, and so move the agent's calls between its live runs. It can also simply
answer `allow`.

## What the authorization server must do

Issue, **on a separate request**, a token whose only audience is the run-start URI, with the same
claims from the client's registration. A server that adds audiences, or gives one token both,
won't do: the issuer refuses such a token. The test server issues a token for exactly the one
resource asked for.

## What is kept, and deploying it

`agent_runs` (migration 064): tenant, **handle hash**, agent, run id, start and expiry. Ids and
times only. A row is never edited, which the database enforces. Row-level security is forced.

- **Migration 067** adds the trigger that ends an agent's runs when it is cut off. Its function
  runs as the tables' owner, since the service's role, which disables agents, has no privilege on
  runs. **It assumes `READ COMMITTED`,** Postgres's default: there its delete sees a start that
  committed while the disable waited for it. With a snapshot taken earlier (`repeatable read`) it
  doesn't, and that run stays, to work again if the agent is enabled. So leave
  `default_transaction_isolation` as it is.
- **It is the first table the issuer's role writes.** `apply_issuer_role_grants` now also runs
  065: `SELECT`, `INSERT` and `DELETE` on this table, no `UPDATE`. By `psql`, run 061, then 065.
  The service's role gets nothing on it.
- **Offboarding deletes it.** A tenant that stops starting runs keeps its expired rows until then,
  at most as many as its limit.
- **Starting a run is logged, not audited:** the client, tenant, agent, run id and handle hash.
  It isn't a class A event.
- Apply the schema before the new code. An older MCP server refuses a call with
  `mute-guardrails/run`, and an older issuer refuses an exchange with a handle, so a mixed
  deployment **withholds** such calls and doesn't run them outside their run.

**M6-04's [run store](m6-04-run-store.md) is another table of runs, with other keys.** It keeps
the agent each run began with, and treats a context that names the run for another agent as a
[wrong claim](m8-04-mcp-http-design.md#run-state-m6-04). This step's table is the issuer's: the
guard service never reads it.

## Tests

| File | What it shows |
|---|---|
| `tests/issuer/test_m8_04_run_start.py` | which tokens start a run, whose handle gets a context, expiry, limits, starts a minute, runs ending with a disable, clock skew, logs, and the run-start application's answers |
| `tests/mcp_server/test_m8_04_run_http.py` | end to end over loopback: the test authorization server, both issuer applications, the MCP server and a guard service with the fake model |
| `tests/mcp_server/test_m8_04_run_meta.py` | the `_meta` key, and a server with nowhere to take it |
| `tests/store/test_m8_04_run_store.py` | the run store in memory and (with a database) on Postgres: limits under starts at once, row security, both roles |
| `tests/guard/test_m6_04_run_checks.py` | what the guard service does with a run's claims ([run store](m6-04-run-store.md#tests)) |
