# M8-04 · Mute over MCP on HTTP, steps 0 to 3 (as built)

The first part of the [HTTP design](m8-04-mcp-http-design.md): agent identity in the signed
context, the context issuer and its registry, and the MCP server over Streamable HTTP as an
OAuth resource server.

**What this is, and isn't:**

- **One copy, for local tests only.** The MCP server listens on loopback. There is no TLS here,
  and Mute isn't deployed.
- **Tested offline only**, with a test authorization server, test keys and the fake model. It
  made no provider call. **No real authorization server was run**
  ([step 0](m8-04-step-0.md) looked at Keycloak's documentation only).
- **The context issuer has no command to run it.** The tests put it together from its parts.
  Running the whole thing outside the tests isn't possible yet.
- **Not built here:** the shared store (step 4, [built since](m7-10-shared-store.md)), agent
  registration by tenant administrators (step 5, [built since](m8-04-onboarding.md)) and run
  start (step 6, [built since](m8-04-run-start.md)). **More than one copy of
  the guard service needs the shared store.**

## The context, `v3`, and the agent

A `v3` context is a `v2` one with the agent (`aid`) and, optionally, a run id and its start
(`rid` and `rst`, together). The signature covers the version. The guard service takes `v2` and
`v3`; **switching `v2` off isn't built.** [Run start](m8-04-run-start.md) puts the run claims
there. [M6-04's run store](m6-04-run-store.md) reads them.

A **`v4`** context is a `v3` one for a run begun for an end user: with the run's `rid` and `rst`,
the person's pseudonym `eid`, `eks` (when the end-user key last changed) and `eko` (the run's
pseudonym is of an older key), **all five or none**
([M6-04 step 5](m6-04-end-user.md)). The guard service takes `v2`, `v3` and `v4`; an older one
refuses a `v4`, and every check of that run fails closed.

The agent comes only from a verified context. It reaches:

| Where | |
|---|---|
| the verdict and the decision record | record schema 9, a column (migration 058) |
| the audit query | a new `agent` filter, and `agent_id` on each result |
| the escalation item and its view | immutable once written |
| the escalation webhook | `agent_id` |

It is never sent to the provider. **Two agents that send the same content under one request id
now get two escalation items**, so that neither is recorded as the other's. An item without an
agent keeps the id it would have had. A check refused because its tenant is terminated records
no agent, as it records no tenant. All of a tenant's agents share the tenant's policy; nothing
decides by agent.

## The MCP server over HTTP

```sh
uv run --extra mcp python -m guardrail_engine.mcp_server.serve_http \
    --resource-url http://127.0.0.1:8081/mcp --port 8081 \
    --authorization-server <issuer identifier> --jwks-url <its key set> \
    --context-issuer-url <url> --context-issuer-id <identifier> \
    --client-id <id> --client-key-id <kid> --client-key-file <private key, PEM, mode 0600> \
    --guard-url http://127.0.0.1:8080
```

It has the tools, refusal rules and skill of the [stdio server](m8-01-mcp.md), and the same
refusal to start beside a provider key or a database DSN. The caller setting, the signed context
and the limiter now come **per request**.

**Each HTTP request, in order:**

| Check | If it fails |
|---|---|
| `Origin`, when sent, is on the list (empty by default) | 403, on every path |
| `Host` is the resource URL's | 421 |
| the path: the MCP endpoint, `/healthz`, or the resource metadata | 404, or 405 |
| one `Authorization: Bearer` header with a token that verifies (never from the URL) | 401 with `resource_metadata` and `scope`; 503 if the key set can't be read, [or hasn't been for an hour](#how-long-kept-keys-serve) |
| the scope `mute:check` | 403 `insufficient_scope` |
| `POST` | 405 |
| the body is at most 4 MiB | 413 |
| `MCP-Protocol-Version` matches the version in the body's `_meta` | 400 `-32020` |

**A token verifies** only with: RS256 or ES256, the key its `kid` names; type `at+jwt`; the one
authorization server as issuer; **this server's URL as its audience, with nothing beside it**;
`exp`, `iat`, `sub` and `client_id`; at most **10 minutes** from `iat` to `exp` (twice what the
authorization server is to issue, since cutting off relies on short tokens); and well-formed
`mute_tenant`, `mute_agent` and `mute_caller` claims. There is no default for any.

- **The token goes to the context issuer and nowhere else.** It isn't logged or written down.
- **The caller setting is the token's `mute_caller`**, so one server serves host-only and
  model agents side by side. `host-only` takes Mute's `_meta` keys; `model` refuses them.
- **The context is cached per token** (keyed by its hash) until 10 s before it expires, at most
  10,000 of them. Concurrent first calls make one exchange. A failed exchange isn't kept or
  retried: the check is withheld. It gets 1 second.
- **This copy's own limits, nobody's allowance:** per agent 8 checks in flight and 120 a minute,
  64 in flight in all, and 30 exchanges a minute per client. Agents and clients are counted for
  each tenant apart (at most 1,000 of one tenant's at once), so one tenant's never take another's
  room. With *n* copies an agent would get *n* times as much. A limit on requests with no valid token belongs at the edge, and **isn't
  here**.
- **No sessions.** Clients that open with the older handshake are served too, without a session
  id. A dropped connection cancels the check in both.

### How long kept keys serve

If a key set can't be re-read, the keys already held keep verifying, **for one hour from the last
read that succeeded** (decided on 1 December 2026). **Then they verify nothing**: every check of a
token or of an assertion answers **503**, so the check is withheld, until a read succeeds. A
removed key therefore stops within 5 minutes while the key set can be read, and **within the hour
when it can't**. The price: an outage of the key set longer than an hour stops agents' checks
over HTTP.

| Where | If its keys can't be used |
|---|---|
| the MCP server's check of the agent's token | 503 |
| the context issuer's check of the agent's token | 503 `temporarily_unavailable` |
| the context issuer's check of the MCP server's assertion | 503 `temporarily_unavailable` |

**One setting, `keys_max_held_s`**, default **3600**: `--keys-max-held-s` on the MCP server, and
the argument of that name on the issuer's two verifiers, which the code that builds the issuer
passes. It can't be under 300, the time between reads, and can't be switched off. Tries to read
the key set go on, at most one every 30 s. The Admin API's key cache isn't limited this way.

## The context issuer

`POST /token`, shaped as a token exchange (RFC 8693). **Only the MCP server may call it**: it
authenticates with `private_key_jwt`, with the issuer's identifier as the assertion's only
audience and a life of at most 2 minutes. **A copied assertion works until it expires**
(replay isn't tracked), so that hop needs TLS.

It takes seven parameters, each once, and **refuses any other**: none can name a tenant, an
agent or a lifetime. It verifies the agent's token itself, then requires its registry entry to
be **enabled**, with **the same tenant, agent and caller setting**, and the tenant to be
**active**. It signs a `v3` context for **at most 120 s and never past the token**. Success is
`token_type` `N_A` and `issued_token_type` `urn:x-mute-guardrails:signed-context:v3`. Every
refusal of a token is the same `invalid_request`; the log says why, with the client, tenant and
agent, never a token or a context. **Keys that can't be used are not a refusal:** whether they are
the agent tokens' or the MCP server's, it answers 503 `temporarily_unavailable`
([how long kept keys serve](#how-long-kept-keys-serve)).

**The registry** is in Postgres (migrations 059 to 061), under forced row-level security, with
a class A event written in the same transaction as each change. A row is never removed and, as
these steps built it, only `enabled` could change. The issuer has its **own database role**, which
these steps let only read ([step 6](m8-04-run-start.md#what-is-kept-and-deploying-it) lets it
write one table, the runs). The in-memory registry is for tests. **Offboarding keeps the registry**: it holds
ids and settings only, like the directory's row of a terminated tenant, and the issuer signs
nothing for a tenant that isn't active.

[Step 5](m8-04-onboarding.md) added the routes by which a tenant's administrators register
agents. It also lets the caller setting change (an agent's ids still can't), and gives an agent a
readable name, [kept apart and deleted at offboarding](m8-04-onboarding.md#what-is-kept).

## Found while building

- **The SDK's JSON-only mode doesn't notice a dropped connection**, so a check would run on
  after the caller left. The server uses the default mode, which does; quick answers are still
  plain JSON.
- **The SDK chooses its rules from `MCP-Protocol-Version`.** Under an older version's header it
  compares no headers with the body, even for a body stating the new version. The server makes
  that comparison itself. `Mcp-Method` and `Mcp-Name` are checked by the SDK under the new
  revision only. Nothing here decides anything from those headers; a proxy that does should
  require the new version.
- **The Admin API's key cache refused good tokens at start-up**: while the first read of the key
  set was running, other requests found no key. They now wait for it. The cache is shared with
  the new verifiers, which also re-read keys after 5 minutes so that a removed key stops
  working. While the last read failed, a token naming a key that isn't held gets 503, not 401.

## Deploying

- Apply migrations `058` to `061`; give the issuer's role `apply_issuer_role_grants`. What that
  role needs to read the tenant directory depends on the directory it is given.
- **Update every guard service before any issuer signs `v3`**: older code refuses it
  (`forbidden`).
- Older code can't read a schema 9 decision record. **After a rollback it skips those lines in a
  spill file, with one error in its log, and then deletes the file: those records are lost.** Roll
  back a copy only when it has [no spill file](m7-04-durable-audit.md#rolling-back).

## Tests

| | |
|---|---|
| `tests/guard/test_m8_04_agent_context.py` | `v3` and `v2`; the agent on records, queries, escalations and the webhook |
| `tests/issuer/` | which tokens verify; the exchange and its endpoint |
| `tests/store/test_m8_04_agent_registry.py` | the registry, in memory and (with a database) on Postgres with both roles |
| `tests/mcp_server/test_m8_04_cache.py` | the context cache and limits (no MCP library needed) |
| `tests/mcp_server/test_m8_04_http.py` | all four parts on loopback: bad tokens go no further, nothing but the issuer sees a token, no request gets another's context, cut-off, limits, cancellation, the SDK's `private_key_jwt` client end to end, and the server as a process |

The Postgres tests need `GUARDRAIL_TEST_PG_DSN`; the HTTP tests need the `mcp` extra. **No real
authorization server or MCP host has been tried.** The two-copy tests of the counts are with
[step 4](m7-10-shared-store.md#tests), on two engines; two copies of the MCP server haven't been
run together.
