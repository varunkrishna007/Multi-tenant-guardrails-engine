# M8-04 · Mute over MCP on HTTP, for many tenants (design note)

**Status: steps 0 to 4 are built**, tested offline only: **[steps 0 to 3](m8-04-mcp-http.md)**
and **[step 4, the shared store](m7-10-shared-store.md)**. Everything else here is design. No
provider call was made. It follows the [M8-01 design](m8-01-mcp-design.md), whose
[stdio server](m8-01-mcp.md) is the first step. Mute isn't deployed.

**What it rests on.** The MCP statements come from the
[2026-07-28 authorization pages](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization),
the [Streamable HTTP page](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)
and the [client credentials extension](https://modelcontextprotocol.io/extensions/auth/oauth-client-credentials)'s
pages, read on 30 November 2026. Statements about the MCP Python SDK come from reading the
source of `mcp` 2.3.0, before it was run over HTTP; where running it showed otherwise, the
[as-built page](m8-04-mcp-http.md#found-while-building) says so.

**The extension's normative specification and the RFCs** were read at build step 0:
[what they add, and a first check of Keycloak](m8-04-step-0.md). **The MCP pages don't mention
token exchange.**

## In short

- **A tenant is an enterprise customer with many agents.** Each agent is **its own OAuth client**
  under its tenant, and can be cut off alone. "Agent" here means the customer's runtime that
  holds the key, not the model inside it. For now all of a tenant's agents share the tenant's
  policy.
- **Standard OAuth.** Mute runs an authorization server: **an open-source one that it hosts
  itself** (Keycloak is one candidate), not one written here. Each agent gets tokens for the
  MCP server with the client credentials grant.
- **Tenant administrators register their own agents**, through a narrow, audited route. Making
  one host-only takes a second person where the tenant's publishes do.
- **The HTTP MCP server is a resource server** for tokens issued to it. It never signs.
- **A separate context issuer holds the signing key.** The MCP server sends it the agent's
  token. The issuer verifies the token itself, takes the tenant and the agent from it, and signs
  both into the context. **The MCP server never says which tenant or agent, and the agent can't
  choose either.**
- **The hosted service is stateless:** any copy can serve any request. Counts that must be
  exact live in a [shared store](#stateless-any-copy-serves-any-request)
  ([built](m7-10-shared-store.md)). No outside tenant came before it.
- The tools, the refusal rules and the skill are those of the stdio build. No protocol sessions.
- The project owner's choices are listed under [Decisions](#decisions).
- **One provider project is small.** On the [live load figures](m3-09-live-results.md), plan on
  about 3,560 agent turns a day **in total**, shared by every tenant on it.

## The parts

```
agent ── client credentials ──> authorization server
agent ── HTTPS + its token ──> MCP server ── the token, to be exchanged ──> context issuer
                               MCP server <── a signed context ───────────  (signing key)
                               MCP server ── POST /v1/check + context ──> guard service ──> provider

agent's host code ── a run-start token ──> context issuer          (for runs)
tenant admin ── Admin API ──> registrar ──> authorization server and registry     (step 5)
```

| Part | Holds | Must never |
|---|---|---|
| Authorization server | its token signing key; each client's public key and settings | let a client choose its tenant, agent or caller setting |
| MCP server | its own credential for the issuer; in memory, tokens and contexts in use | sign anything, name a tenant or an agent, send an agent's token to the guard service |
| Context issuer | **the context signing key**; the client registry | sign a tenant or agent that it didn't read from a verified token and match in its registry |
| Guard service | public keys only, and the provider key | accept anything but a signed context |
| Registrar, behind the Admin API | a credential for the authorization server's admin interface; writes the registry | register under another tenant, or let a host-only agent in without the second person where one is required |

## The authorization server

**An open-source product that Mute's operator hosts itself** (decided; Keycloak is one
candidate). Writing one is security-critical work with nothing to gain. A candidate is checked
against this list at build step 0:

| It must | Why |
|---|---|
| offer the **client credentials** grant, with **one client per agent** | no one is at a browser. Dynamic Client Registration is deprecated in this revision, so clients are [registered for the customer](#onboarding-rotation-and-cutting-off) |
| accept **`private_key_jwt`** (RFC 7523), and **only** an assertion whose `aud` is its issuer identifier and nothing else (RFC 10070) | the extension recommends signed assertions and warns that secrets are long-lived. The SDK's client sends that audience |
| issue **JWT access tokens** (RS256 or ES256) with a published JWKS, typed as access tokens (RFC 9068) | the MCP server verifies them itself, and an ID token mustn't pass as one |
| set the token's **audience to the MCP server's URI** | the server must refuse a token not issued for it. Clients must send `resource` (RFC 8707), but **the pages put no matching MUST on the authorization server**: it has to honour it, or fix the audience per client |
| add, **from the client's registration**: the **tenant** id, the **agent** id and the **caller** setting (`host-only` or `model`) | none may be something the client can request |
| grant the scope `mute:check` | one scope is enough: there is one kind of operation |
| keep access tokens short (**5 minutes**), with no refresh tokens | the pages ask for short lifetimes. A JWT can't be withdrawn before it expires |
| publish metadata (RFC 8414 or OpenID Connect Discovery) over HTTPS, with `token_endpoint_auth_methods_supported` and the signing algorithms (the extension's MUST), **and `code_challenge_methods_supported` with `S256`** | clients discover it. The pages' PKCE rules aren't limited to one flow: a client that finds that field missing MUST refuse to proceed, so publish it even though client credentials uses no code |
| let one client be disabled | one agent's stolen key must be stoppable |
| let the **registrar** create, change and disable clients through an admin interface, with **as little other power as the product allows** | tenant administrators register agents through it. Whoever holds the registrar's credential can make an agent for any tenant |
| for runs: issue a token whose **only** audience is the issuer's run-start URI, as a request separate from the MCP server's token | [starting a run](#how-a-run-starts) must not accept a token the MCP server has seen |

## The MCP server as a resource server

- **Protected resource metadata** (RFC 9728), which servers **must** publish, at the well-known
  path for its endpoint, naming the authorization server and the scope.
- **401** for a missing or unusable token, with `WWW-Authenticate: Bearer`, `resource_metadata`
  and `scope`; **403** `insufficient_scope` for a token without the scope. The SDK's middleware,
  as read, sends `resource_metadata` but **no `scope`** on either, which the spec says servers
  should send. The build adds it.
- **Every request is verified**: signature against the JWKS with the key pinned by `kid`; RS256
  or ES256 only; one exact issuer; **audience exactly this server, and no other** (a token that
  also names another audience is refused); `exp`, `iat` and `sub`
  required; the token type; well-formed tenant and agent ids; a known caller setting. The
  signature, algorithm, issuer, audience and time rules are those of the Admin API's verifier
  (`signing/adapters/oidc.py`), which the build reuses; the type, the scope and the three claims
  are checked on top. **As built, the server does all of this itself, before the SDK sees the
  request**, and uses neither the SDK's verifier hook nor its audience check; it also requires
  `iss`, `aud` and `client_id`. The exact rules are
  [as built](m8-04-mcp-http.md#the-mcp-server-over-http), under "A token verifies".
- **A token that lacks any of the three claims, or has an unknown caller setting, is refused.**
  There is no default.
- The token is **never sent to the guard service, never logged, never stored on disk**.

## From a token to a signed context

**The MCP server never tells the issuer which tenant or agent.** If it did, anyone who took over
the MCP server could get a context for any of them, and what the
[signed context](m2-01-authz-design.md) guarantees would be gone.

So the request is a token exchange, shaped as RFC 8693:

1. The MCP server **authenticates as itself** (its own key, or mutual TLS).
2. It sends the agent's access token as the `subject_token` and asks for a Mute signed context.
3. The issuer **verifies the token again, by itself**: the same rules, its own copy of the JWKS,
   audience equal to the MCP server.
4. It looks the client up in **its registry**: enabled, and its **tenant, agent and caller
   setting all equal** to what the token says. A difference in any of them is refused. It checks
   that the tenant is **active** in the directory.
5. It signs a context of the [new version](#one-new-context-version) with the existing Ed25519
   signer: that tenant and agent, audience `guard-service`, its own name, and a lifetime of **at
   most 120 seconds and no longer than the token's** (the format's default is 300).

It takes no other parameter that could affect the tenant, the agent or the lifetime, and refuses
any it doesn't know. For a call in a run it takes one more, a [run handle](#how-a-run-starts),
which can only pick among the live runs of the token's own agent. If any step fails, there is
no context and **the check is withheld**. It
logs the client id, the tenant, the agent and the outcome, never a token or a context.

**Does the spec allow this?** It says an MCP server **"MUST NOT accept or transit any other
tokens"**, and that when it calls upstream APIs it **"MUST NOT pass through the token it
received from the MCP client"**. Here the token was issued for the MCP server. It is never used
to call the guard service: it goes to a token-issuing service, which returns a **separate**
credential, and the guard service sees only that. No page read says whether this is allowed.
**This is our reading, not the spec's words.** The project owner has accepted it: the agent's
token is exchanged only at Mute's context issuer.

| Other way | Verdict |
|---|---|
| Exchange at the authorization server first | not chosen; written down [below](#a-variant-closer-to-the-specs-words) |
| The MCP server names the tenant or agent, using its own credential | no: it could then get any of them. This is weaker than sending the token, not safer |
| The MCP server signs | no: it could then make any of them |
| The MCP server sends the agent's token to the guard service | no: the spec forbids it, and the token isn't meant for it |
| The guard service speaks MCP itself, so that nothing is exchanged | workable, but the guard service becomes an OAuth server's resource, with a second way in beside the signed context. Not the chosen design |

### A variant closer to the spec's words

**Not chosen.** It stays written down in case the reading above is ever rejected. It would also
need a product whose token exchange carries the three claims.

The pages say the token used upstream is **"a separate token, issued by the upstream
authorization server"**. To match that, the one authorization server also issues the tokens the
context issuer accepts:

1. The MCP server, authenticating as itself, exchanges the agent's token (RFC 8693) **at the
   authorization server that issued it**.
2. It gets a **separate** token whose audience is the context issuer, carrying the tenant, agent
   and caller claims.
3. The issuer verifies that token, which was issued for it, applies the same registry and
   directory checks, and signs the context.

The agent's token then goes back only to its own issuer, and the context issuer only ever sees
tokens issued for it. **A taken-over MCP server gets no more than before:** it can't make either
token, and can exchange only the live tokens it holds. The costs are that the product has to
support the exchange with those claims, and one more round trip.

**The issuer is the thing to protect**, in either form. It is a small service of its own, apart
from both the MCP server and the guard service. **Without run start, only the MCP server can
reach it.** [Starting a run](#how-a-run-starts) adds one entry that agents reach. An
authorization server product can't stand in for it unless it can produce the context format,
which isn't a JWT.

**Time.** The MCP server keeps a context **per access token** (keyed by a hash of the token),
until shortly before it expires. **Never keyed by tenant, agent or client id alone.** The cache
is bounded and in memory, and concurrent first calls on one copy make one exchange. The
exchange gets about 1 second inside the client's roughly 10; a failure or timeout is withheld,
with no retry.

## Agent identity

### One new context version

The `v2` payload must hold **exactly** its fields, so an agent claim can't be added to it.
M6-04's run claims need the same change, so **make one new version for both**:

| `v3` payload | |
|---|---|
| `tid`, `iat`, `exp`, `aud`, `iss` | as in `v2` |
| the **agent** id | required |
| the **run** id and the run's start time | both or neither ([run state](#run-state-m6-04)) |

As strict as `v2`: no other field. The guard service accepts `v2` and `v3` while issuers move,
and `v2` can then be switched off. The hosted issuer signs only `v3`.

- **The agent id is generated by the platform** when the agent is registered. It is opaque; a
  readable name stays in the registry.
- **Nothing else can name an agent.** It is no tool argument, `_meta` key or member of the check
  request's body, any more than the tenant is.

### Where the agent shows up

- the verified context, and from it the verdict;
- **the decision record** (a new field, so a new record schema version, a migration and a filter
  in the audit query);
- **the escalation item**, and what the tenant's webhook receives;
- offboarding deletes and keeps it with the records that hold it.

It isn't sent to the provider.

### Room for agent profiles (M8-06)

All of a tenant's agents share the tenant's policy, and **nothing here uses the agent to decide a
check**. Per-agent guardrails aren't designed here (their design came after: [agent
profiles](m8-06-agent-profiles-design.md)). The verified context carries the agent, so the engine
can use it then. One thing that story must settle: what a check whose context names **no** agent
(`v2`) gets, so that leaving the agent out can't escape an agent's restrictions.

### The caller setting belongs to each agent

Over stdio, `--caller` is one setting for the whole server. Over HTTP it belongs to **each
agent's registration**: required, with no default, carried as a claim the client can't request
or change, and compared by the issuer with its registry. An agent system that needs both, host
code and a model with tools, registers **two agents**. It is still a declaration nobody can
check: if a host-only agent's key ends up where a model can drive it, the declaration is false.

**One change the stdio build needs:** `build_server` takes the caller setting as one value. It
must take it per request, as it already does the context and the limiter.

## The transport

| | |
|---|---|
| Endpoint | one, `POST`, over HTTPS. A TLS proxy in front is fine if the hop behind it is private |
| Sessions | none. This revision has none; the SDK's stateless mode is meant to serve older clients without them, **to be tested** |
| `Origin` | a request with an `Origin` not on the allow-list gets **403** (a MUST). Machine clients send none, so the list starts empty. `Host` is checked too |
| `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` | must match the body, else **400** `-32020`. The SDK checks them under this revision; the server also compares the version header itself ([why](m8-04-mcp-http.md#found-while-building)) |
| `x-mcp-header` | **none is declared**: checked content must never be copied into a header |
| Size | 4 MiB, refused before the body is parsed |
| A dropped connection | is cancellation: the server cancels its guard request. Tested |
| Logs, here and in any proxy | no `Authorization` header, token, context or content |

All requests need a token, including discovery, `tools/list` and the skill, which are the same
for every tenant.

## Stateless: any copy serves any request

Each request carries its own token, and the tenant and agent come from it. **No copy holds a
session, and no tenant or agent is tied to a copy.** In-memory counting is for single-process
local use only.

### What may stay in one copy

- **Caches:** contexts by token (and by run handle), the JWKS, the
  context keyset, and the guard service's policy and
  directory caches. A copy without an entry builds it again. With *n* copies an agent may cost up
  to *n* exchanges where one would do, which is round trips, not correctness.
- **A copy's protection of itself, which is nobody's allowance.** The MCP server limits its
  checks in flight, and each agent's requests a minute **on that copy** (8 and 120 to start
  with), so that one looping agent doesn't take the copy from the others. Its cap on exchanges
  per client is the same kind of limit. **With *n* copies an agent can get *n* times as many.**
  Exact per-tenant shares are the gateway's, in the shared store. The edge also limits requests
  with no valid token.
- **The guard service's admission slots**, which each copy takes as the key's slots divided by a
  declared number of copies, `serving_copies`
  ([M7-10, section 3](m7-10-guard-service-design.md#3-shared-state)).

### What has to be in the shared store (M7-10 step 5)

| State | Kept per process today | If the shared store is down ([M7-10, section 3](m7-10-guard-service-design.md#3-shared-state)) |
|---|---|---|
| The project's token bucket, daily requests and monthly spend (M3-10) | yes | each copy falls back to its own counts |
| **Per-tenant shares** (M3-07), kept in the same store | yes | **each copy allows its share divided by the declared number of copies** (decided; this replaces that rule for shares). It bounds the per-minute shares if the number is right. A day's count can't be exact: a copy can't read what was counted in the store |
| Repeat counts (M7-03) | yes | no refusal; the check goes to the model |
| The refusal-escalation cap (M7-08) | yes | block, never escalate |
| The provider-health breaker (M7-11), **and an operator's hold on it**, which today is set on each process | yes | each copy uses its own state |
| The M6-04 run store | [built](m6-04-run-store.md) | `run__state` (a block by default). Its in-memory form, with the one-process declaration, is **not** for the hosted service |

- **The issuer's client registry is in Postgres** in the hosted service, as the directory is. In
  memory is for tests only.
- **Decision records wait in each copy**, and a regulated tenant's can spill to a **file on that
  copy's disk** ([M7-04](m7-04-durable-audit.md#the-spill-file)). A copy needs a disk that
  outlives it, or records not yet written are lost with it.
- **This isn't a full list of what the engine keeps in memory.** It comes from the documents
  above and notes in the code. The build starts that step with an inventory.

## Capacity shares

**Per-tenant shares already exist** ([`tenant_quota.py`](../src/guardrail_engine/gateway/tenant_quota.py),
M3-07), in the guard service's gateway, by tier, with per-tenant overrides: tokens a minute,
checks a minute, requests a day and a weight for fair queuing. They are on by default in
`production` and `staging`, and **exact for one process, or across copies with the
[shared store](m7-10-shared-store.md)**.
The defaults:

| Tier | Weight | Tokens a minute | Checks a minute | Requests a day |
|---|---|---|---|---|
| standard | 1 | 170,000 | 60 | 12,500 |
| regulated | 2 | 340,000 | 120 | 25,000 |
| dedicated | 4 | 680,000 | 240 | 50,000 |

**The MCP server adds nothing to these and can't replace them.** What is still open:

1. **No per-tenant share of the monthly spend.** The daily request share bounds it only loosely.
2. **No per-agent share.** One busy agent can use its tenant's whole share. Per-agent shares
   would be new counts in the shared store.
3. **The project is small.** About 3,560 turns a day in total on one Tier 1 project (safety
   floor only, synthetic text), because the $250 monthly spend cap binds first. A standard
   tenant's default daily share alone is a quarter of the project's daily requests: **the shares
   add up to more than the whole, on purpose**. With many tenants, someone has to choose lower
   shares, a higher cap or more projects (regulated tenants can already have their own,
   M5-06). **Capacity planning waits for a real tenant** (decided).

## Onboarding, rotation and cutting off

**The tenant**, by the platform operator. Steps 1 and 2 exist today:

1. Create it in the directory (generated id, reviewed slug, tier).
2. Publish its first policy version through the Admin API.
3. Set a quota override if the tier's share isn't right.

### Registering agents (build step 5)

**A tenant's administrators register and disable its agents** (decided), through a narrow route
of the Admin API. The platform operator can too. An administrator is a holder of
`guardrail_admin`, **for their own tenant only**: as on the API's other tenant routes, the
route's tenant must be the one in the administrator's verified token, and nothing else they
send can name one.

- **The administrator gives three things:** a readable name, the agent's **public** key and the
  caller setting. A key with any private part is refused.
- **The platform chooses the rest:** the client id, the agent id and every claim. Clients are
  made from one fixed template: client credentials, `private_key_jwt`, the one scope.
- The registrar writes the registry entry **disabled**, creates the client, then enables the
  entry. Disabling goes the other way round, the registry first. **Whatever fails halfway can't
  get a context.**
- Each action is a **class A event**: who, which agent, the caller setting and the key's
  thumbprint.

**The second person.** Where the tenant's publishes need two people
([M5-02](m5-02-two-person-approval.md): a regulated tier, or the opt-in), **everything that
gives a host-only agent a way in waits for a second person**:

| Waits for the second person | Applies at once |
|---|---|
| registering an agent as host-only | registering a `model` agent |
| changing an agent from `model` to host-only | changing it from host-only to `model` |
| **adding a key to a host-only agent.** Otherwise one administrator could add their own key to an approved agent and have its rights | removing a key |
| enabling a disabled host-only agent again | disabling an agent |

The second person is another administrator of that tenant: a human, not the submitter, not a
platform operator and not a service account, as for a publish approval. It is the same whoever
asked, operator included. **The approval names what it approves** (the agent, the caller setting
and the thumbprint of **every key that may then work for it**, not only a new one), so a request
changed after it was read isn't approved. Naming only a new key would let one administrator add a
key of their own to a `model` agent, which needs nobody, and have a colleague approve making it
host-only without seeing it. Until then nothing is created or changed at the authorization server,
or in the agent's registry entry.

Then:

4. Whoever runs the agent makes a key pair and sends **only the public key**.
5. An administrator registers it, as above.
6. They give the agent's operator the MCP URL, the authorization server's issuer identifier and
   the client id. The client **pins that issuer** (the SDK's `PrivateKeyJWTOAuthProvider` takes
   it). Check once with harmless text.

The authorization server and the registry hold the same facts, and can drift apart. Because the
issuer compares **tenant, agent and caller setting**, drift in any of them fails closed. To
rotate a key, add the new one, switch, then remove the old one.

| To cut off | What it does, and how soon |
|---|---|
| **One agent:** disable it (its administrator or the operator) | the registry first: no new contexts, and one already cached works until it expires, at most 120 s plus the verifier's 30 s of clock allowance. Then the client: no new tokens. A token already issued works until it expires (5 minutes), but **gets no new context**. The tenant's other agents carry on |
| **Suspend the tenant** in the directory | **all its agents' checks are withheld**, within about 35 s even with no change notice. If the directory can't be read, the last good policy can still be served, for up to 5 minutes by default |
| Terminate it ([M5-07](m5-07-offboarding.md)) | one way. Checks are refused as `tenant_terminated`. Disable its agents first |

## Audit

With the agent claim, a check's record and an escalation name **both the tenant and the agent**,
from the signed context. Registering, changing and disabling an agent are class A events.

## What a compromise gets

| Taken over | What the attacker can do |
|---|---|
| One agent's private key | check **as that agent**, using up the tenant's share, until the client is disabled. The tenant's other agents keep their identities. It can't change policy |
| One access token | use the MCP server as that agent until it expires. The guard service and Admin API refuse it (wrong audience) |
| **The MCP server** | act as every agent whose tokens pass through it, while they live. It **can't** get a context for an agent that sends nothing. But **it can answer `allow` to anything**, as can anything on the path between the host and the guard |
| A tenant administrator's account | register and disable agents **under that tenant only**, and use up its share. Where publishes need two people, it can't alone let a host-only agent in |
| **The registrar** (or whatever holds its credential) | **register an agent for any tenant**, at the authorization server and in the registry, and so check as it. Keep its credential apart from the rest of the Admin API where the deployment can |
| The context issuer | **make a context for any tenant and agent** |
| The authorization server or its signing key | make tokens for any registered client, so reach any agent that has one. **The registry comparison doesn't stop this.** Removing the stolen key from the key set ends it within 5 minutes while the verifiers can read the key set, and **within an hour of their last good read when they can't**: [past that, they verify nothing](m8-04-mcp-http.md#how-long-kept-keys-serve) |
| The guard service | it can't make a context (public keys only), but it decides the verdicts |

A context is a bearer credential: it names an agent but doesn't prove who is sending it, so **the
guard service must be reachable only by the MCP server and the integrator's own runtimes**. A
copied token would be useless if tokens were bound to the sender's key (DPoP or mutual TLS).
That isn't designed here, and the pages read don't cover it.

## Run state (M6-04)

**A run belongs to one agent.** The run store keeps, with each run, the agent it began with. A
context that names that run for another agent is a wrong claim, and gets `run__state` like the
other [failing-closed cases](m6-04-run-risk-design.md#which-run-a-check-belongs-to). Money
split across several runs, or across a tenant's agents, still gets past per-run limits. That
needs the limit per end user that M6-04 describes.

### How a run starts

**The agent's host code asks the context issuer** (decided), and gets back a handle tied to that
run and agent. **[Built](m8-04-run-start.md) before M6-04's run store, and off unless a
deployment turns it on.** It was to be built with the run-level limits, with no run claim in any
context until then. The two meet only in the signed claims, so run start came first. The [run
store](m6-04-run-store.md) came after it and reads them.

1. Host code gets a token from the authorization server whose **only audience is the issuer's
   run-start URI**. It is not the token it sends to the MCP server.
2. It asks the issuer to start a run with that token. The issuer verifies it as for the
   exchange, and **refuses a token that names the MCP server**, alone or with others.
   **Without this, the MCP server, which sees every agent's token, could start runs.** The
   registry and tenant checks are the same, and **the agent must be host-only**: a handle can
   only travel in `_meta`, which a `model` server refuses.
3. The issuer makes a random run id and notes the start time. It returns a random, opaque
   **handle**, and keeps its hash with the tenant, agent, run id, start time and expiry (the
   run's lifetime, 24 hours by default) **in Postgres**, so any copy of the issuer can answer.
4. Host code sends the handle with each call, in `_meta` as `mute-guardrails/run`.
5. The MCP server passes it with the exchange. The handle must be a live run **of the same
   tenant and agent as the token**, or there is no context.
6. The issuer signs the run id and start time into the context. The MCP server caches by
   **token and handle together**.

A call with no handle gets a context with no run claim. For a tenant with run-level limits, each
money-moving call is then held by `run__state` (a block by default). Limits on a single call
need no run. A handle is logged only as its hash.

**What a taken-over MCP server can and can't do.** It **can't start a run**, since it never sees
a token the run-start entry accepts, and it can't use another agent's handle. It can drop a
handle, which holds calls. **It can use any live handle of an agent that it has seen**, and so
move that agent's calls between its live runs. No run's total is reset, but each such run has
its own room under the limits. (It could also simply answer `allow`.)

**The cost:** the issuer, which holds the signing key, gets **an entry that agents can reach**.
Serve it on its own listener, with that one route, behind the edge's limits. And whoever holds a
host-only agent's key can start new runs at will, which is the limit per end user again.

## What isn't in this design

Agent profiles (M8-06), interactive users and the authorization code flow, Dynamic Client
Registration, Client ID Metadata Documents, enterprise-managed authorization, self-service
sign-up of new tenants, capacity planning (it waits for a real tenant), billing, scopes per guard point, a release path for escalations, and the
gateway (M8-03). The SDK's client credentials path, as read, doesn't check for PKCE support;
**other clients might**, so test the ones agents will use.

## If it is built

Offline: a test authorization server with test keys, the real issuer and HTTP server, and a
guard service with the fake model. A live test or a deployment is a separate decision.

0. **[Done](m8-04-step-0.md), from documents only.** Read the extension's specification and the
   RFCs; check an open-source, self-hosted authorization server against the list above.
   Keycloak hasn't passed yet: it must be run and checked before it is adopted. Offline tests
   use a test authorization server with test keys.
1. The `v3` context, accepted beside `v2`; the agent in the decision record and the escalation
   item.
2. `build_server` takes the caller setting per request. The context issuer and its registry in
   Postgres (in memory in tests only), and the class A events.
3. The HTTP server: metadata, verification, the exchange, the cache, its self-protection limits.
   **Up to here: one copy, for local tests only.**
4. **[Built](m7-10-shared-store.md). The shared store (M7-10 step 5)**, starting with the
   inventory, with the admission split.
   **It comes before the service runs as more than one copy, and before any outside tenant.** It
   covers the project's counts, per-tenant shares, repeat counts, the refusal cap and the
   breaker; the [run store](m6-04-run-store.md) joined it when run-level limits were built.
   It adds **one deployment setting for the number of copies that serve checks**: the admission
   split and the store-down rule for shares both need it, and it is the same setting as the
   M6-04 design's number of engine processes.
5. **[Built](m8-04-onboarding.md), with no adapter for a real authorization server yet.**
   Onboarding and cut-off: [agent registration by tenant
   administrators](#registering-agents-build-step-5) (the Admin API routes, the registrar, the
   second person and the class A events), and the same for the operator.
6. **[Built](m8-04-run-start.md), ahead of M6-04's run-level limits.** [Run
   start](#how-a-run-starts). Its handles are in Postgres. M6-04's [run
   store](m6-04-run-store.md), built after it, uses step 4's shared store.

Tests, with each step:

- every bad token (no signature or a shared-secret algorithm, wrong audience or issuer, expired,
  no `kid`, an ID token, any of the three claims missing) gets 401, and **nothing reaches the
  issuer or the guard service**; a missing scope gets 403;
- the agent's token never reaches the guard service or any log;
- **neither the MCP server nor the agent can choose a tenant or an agent**: the issuer refuses
  unknown parameters, and no argument, `_meta` key or body member names one;
- a disabled client, a mismatch of tenant, agent or caller setting, or an inactive tenant gets no
  context;
- disabling one agent leaves the tenant's other agents working;
- decision records and escalations name the right agent; `v2` and `v3` contexts both verify;
- with many tenants and agents at once, **no request ever gets another's context**, and the
  cache is keyed by token;
- **two copies:** any request is served by either; shares, repeat counts and the cap are exact
  across them; each store-down rule holds, with a fake store that injects delays and outages;
- `Origin`, header mismatches, the size limit and a dropped connection; older clients with no
  sessions;
- the SDK's `private_key_jwt` client, end to end;
- registration: an administrator of one tenant can't register, change or disable another's
  agent; no request chooses an id or a claim; a private key is refused; on an
  approval-required tenant **each** way in for a host-only agent waits for a second, different
  human administrator; a failure at any step leaves nothing that gets a context;
- run start: a token that names the MCP server, alone or with others, is refused, as are a
  `model` agent and another agent's handle; no handle means no run claim; the cache is keyed by
  token and handle.

The `mcp` extra already brings the web framework, the server and the JWT library it needs, as
locked. The authorization server and the shared store's server are separate products.

## Decisions

The project owner decided these on 30 November 2026:

| | Decided |
|---|---|
| Authorization server | **open-source and self-hosted** (Keycloak is one candidate), checked against the list above at step 0. Offline tests use a test one |
| Token exchange | the agent's token is exchanged **only at Mute's context issuer**. The variant stays written down |
| Client authentication | **`private_key_jwt` only**; no client secrets |
| Lifetimes | tokens **5 minutes**, contexts **120 s** |
| Who registers agents | **tenant administrators, from the start**, for their own tenant only; the platform operator too. A host-only agent takes a second person on approval-required tenants |
| Caller setting | per agent registration |
| Shares while the shared store is down | each copy allows its share **divided by the declared number of copies** |
| How a run starts | the agent's host code asks the context issuer, which returns a handle tied to that run and agent |
| Capacity planning | waits for a real tenant |
