# M8-03 · The MCP gateway (design note)

**Status when written: a design only. Nothing was built**, and no provider call was made. The MCP
statements come from the
[2026-07-28 revision](https://modelcontextprotocol.io/specification/2026-07-28), as
[M8-01](m8-01-mcp-design.md) and [M8-04](m8-04-mcp-http-design.md) read it. **This note read no
spec page of its own.** What it relies on that those notes don't say is marked **unread**, and
build step 0 reads it first. Anything that adds something an attacker can reach is marked
**NEW SURFACE**, and a table near the end lists them.

**The project owner answered the questions on 3 December 2026** (marked in each question): 1 to 7
as proposed, **one MCP gateway for all tenants** (8), **the credential broker** (9) and **an
explicit tool list** (10). The note is revised to match. Nothing is open.

**Name.** This note calls the service the **MCP gateway** (module `mcp_gateway`). "The gateway"
alone already means the Decision Gateway (M1-04, `guardrail_engine/gateway`) in other pages, and
is not used here for the new service.

## In short

- **An MCP gateway is an MCP server toward the agent's host and an MCP client toward the
  tenant's tool servers.** Every `tools/call` is checked at `tool_call` **before** it is sent on,
  and its result at `tool_result` **before** the agent sees it. Nothing from a tool server reaches
  the agent without passing a check.
- **It enforces only where it is the agent's only route.** The route is closed by credentials:
  the tool servers accept the MCP gateway's credential, **which the agent never holds.** A tool
  server that admits by address alone is open to every tenant of a shared deployment, so it
  doesn't count. Mute can't see an agent that also reaches a tool server another way.
- **Stateless and hosted first**, a separate service beside `mute-mcp` with its own key. Identity
  is the [M8-04](m8-04-mcp-http.md) path unchanged: an agent token, exchanged at the context
  issuer for a signed context. Runs come from the signed context's claims, as no MCP session
  exists.
- **The tenant's tool registry stays the source of truth.** What the agent's model reads, and
  what the guard's `tool_metadata` section holds, is the **registered, screened** description,
  never the tool server's own text. A tool server that changes a tool is refused until an
  administrator approves the change.
- **Tool servers are registered by tenant administrators**, with a second person where
  publishing takes two. The database holds **references** to credentials, never the credentials,
  and **a reference means only the tenant's own**: it is resolved under the row's tenant.
- **Fail closed everywhere.** One thing no MCP gateway can undo: **a call that was allowed and
  executed, whose result is then withheld, has already happened.** The agent is told so.
- **An escalated call can't be released through it.** Escalate returns at once and stays final
  until a release path exists, and the M6-04 totals pay for that (see (e) and question 7).
- It sees **tool traffic only**: no user input, plan or answer. Those need host code or
  `mute-mcp`.

## The shape

```
agent host ──MCP/HTTP──> MCP gateway ──MCP/HTTP──> tool server (the tenant's or a vendor's)
 (model, host code)        │  ▲                  accepts only the MCP gateway's credential
                           │  └─ POST /token ──> context issuer  (agent token ─> signed context)
                           └──── POST /v1/check ─> guard service  (tool_call, tool_result)
```

For one `tools/call`, in this order, and each step ends the call if it fails:

1. verify the agent's token; get the signed context (cached, as in M8-04);
2. parse the request strictly (below); find the tool's binding; **make sure the tool server's pin
   is current; resolve the credential for this tenant, agent and tool server (from the credential
   broker, question 9 A); take the tenant's and the tool server's slots.** A call that can't
   be sent ends here, **before anything is decided**, so a money call is never counted and then
   refused;
3. **`tool_call` check.** Anything but `allow` ends it, and the tool server is **not called**;
4. make the call, with a request the MCP gateway builds itself;
5. read the whole result into memory, up to a cap;
6. **build the result to return** from the tool server's `content`, `structuredContent` and
   `isError` only, text blocks only;
7. **`tool_result` check** on exactly that result. Anything but `allow` ends it, and the result
   is **dropped**;
8. return it.

**The invariant to test:** no byte from a tool server reaches the agent except a result that
step 7 allowed, and no call leaves for a tool server unless step 3 allowed it.

## (a) Where it runs, and how it becomes the only route

**Proposed: hosted, a separate stateless service next to `mute-mcp`** (the project owner's
decision of 30 November: hosted is stateless, any copy serves any request). It is not the same
process or key as `mute-mcp`: `mute-mcp` holds no credential worth stealing, and the MCP gateway
holds the tenants' credentials for their tool servers (see [what a compromise
gets](#what-a-compromise-gets)). **NEW SURFACE: a service that holds credentials for many
tenants' systems.**

| | **Hosted** (proposed first) | **Local over stdio** (later, or never) |
|---|---|---|
| Who runs it | Mute's operator, one service for many tenants | the tenant, a process beside the agent |
| The agent reaches it | MCP over HTTP with an OAuth token, as `mute-mcp` | the host spawns it; the host's config names only it |
| Tool server credentials | in the MCP gateway's secret source, **never on the agent's machine** | in the process's own environment: **the agent's machine** |
| Closed route | yes if the tool servers accept only the MCP gateway's **credential**. **An address is not enough**: every tenant's calls leave from the same addresses | **only as strong as the machine's separation.** An agent with a shell can read the process's environment or start the tool server itself |
| Many tenants | yes | one |

So a local MCP gateway is useful for trying it out and for a host that can't use a network, but it
**doesn't close the route** against an agent with a shell, and the docs must say so. If the
project owner wants it, it is a later step with its own context file, as `mute-mcp` has one.

**How the route is closed, and what Mute can't check:**

- The host's MCP configuration lists the MCP gateway **and no tool server**. The agent holds no
  credential for any tool server, and no network path if the deployment can avoid it.
- **Each tool server accepts only the MCP gateway's credential, and refuses a request without it.**
  This is the real enforcement, and it sits in the tenant's systems. **A tool server that admits
  by source address alone is open to every tenant of that deployment**, since they share the
  egress addresses: **it can't be used behind this MCP gateway** (there is one deployment for all
  tenants). Mute can't see traffic sent elsewhere, can't tell that an agent also holds a tool
  server's key, and has no test for it.
  A runbook step says to check the host's MCP configuration lists no tool server, to try, from
  the agent's side, to reach each tool server directly, and to try each tool server with no
  credential.
- A tool the agent's host runs itself (not through MCP) is outside the MCP gateway.

## (b) Identity: tenant, agent, run

Nothing new is invented. The MCP gateway is a second **resource server** beside `mute-mcp`:

- **The agent's token** has the MCP gateway's URL as its only audience, with the claims
  `mute_tenant`, `mute_agent` and `mute_caller`, and is verified as `mute-mcp` verifies one
  (same key rules, the 1-hour cap on kept keys, 503 when keys can't be read). **The token is
  never logged and goes only to the context issuer.**
- **The signed context** comes from the issuer's `POST /token` exchange, with the MCP gateway
  authenticating by its **own** `private_key_jwt`. **NEW SURFACE: the issuer gets a second caller
  of its exchange.** It lists each exchanger with its own key **and its own audience**, so that a
  taken-over `mute-mcp` can't exchange an MCP gateway token and the reverse. The context is `v3`,
  or `v4` for a run begun for an end user, exactly as today. **The run-start verifier refuses to
  be built with an audience equal to either resource server's URL**, the MCP server's (as today)
  and the MCP gateway's: both see every agent's tokens.
- **Which tenant's tool server and which credential** are picked from the verified token's
  tenant and agent only. No tool argument, `_meta` key, header or URL path chooses either.
- **The caller setting** (`host-only` or `model`) is the token's `mute_caller`, per agent, as in
  M8-04. In an MCP gateway it decides one thing: a `host-only` agent may send the run handle in
  `_meta`; a `model` agent's call carrying any `mute-guardrails/` key is refused, nothing sent.
  (There is no typed-by-user mark: that is an `input` field, and the MCP gateway sees no input.)
- **Runs.** The agent's host code starts runs with the issuer and puts the handle in `_meta` of
  each `tools/call` (`mute-guardrails/run`), as [run start](m8-04-run-start.md) describes. **The
  MCP gateway never starts a run and never guesses one.** A call with no handle is in no run, and
  the tenant's `on_missing_run` decides about its covered money calls. An unknown or expired
  handle is refused, never taken for no run. **Consequence to know:** a stock MCP host that can't
  set `_meta` can't carry a run, so **limits over a run and over an end user don't apply to it**
  (and with `on_missing_run: block` its covered money calls are all held). See question 3.
- **`_meta` and the handle never go upstream.** The MCP gateway builds the tool server's request
  itself: tool name, arguments, and nothing from the agent's `_meta`.
- **Audit and profiles.** The agent id in the context reaches the decision record, the
  escalation item and the agent's [profile](m8-06-agent-profiles.md) (tool list, money limits,
  extra rules) exactly as for any check. The MCP gateway adds none of that logic.

## (c) The tenant's tool servers and their credentials

**Who registers.** A tenant's `guardrail_admin`, or the platform operator for the tenant, through
a new Admin API route family (`…/guardrails/upstreams`), each change a class A event in the same
transaction. **NEW SURFACE: administrators name addresses the MCP gateway will connect to**, and
give them a credential.

| Change | Who |
|---|---|
| Add a tool server, **change its address, its token endpoint or the credential it uses** | one administrator; **a second person where publishing takes two** (the address receives the credential: changing it is how a credential would be sent elsewhere) |
| Disable one | one person, always (it only removes) |
| Bind a tool to it (below) | as a tool's money map: a change of an accepted binding is held for a second administrator on such tenants |

A tool server row holds: an alias (`[a-z][a-z0-9_]{0,31}`), an `https` address, its auth kind,
the **name** of the credential (`[a-z][a-z0-9_]{0,63}`: no `/`, no `..`, no dot, checked on write
and again on read), for `oauth_client_ref` the **token endpoint**, and `enabled`. **No secret value
is ever written to, or returned by, the Admin API or the database.**

**Where an address may point (NEW SURFACE: server-side request forgery).**

- **The allow-list is per tenant.** The operator assigns hosts to tenants
  (`--upstream-allow <tenant>=<host>`; empty means none), and **a row's address and token
  endpoint must be on its own tenant's list.** One tenant can't register another's tool server,
  or a host the other shares, to reach it or to send it a credential. A match is the exact host,
  lower-cased, in its ASCII (IDNA) form, with a trailing dot dropped, with or without a port, and
  **no wildcards**.
- **Egress reuses `net_safety.py`**, which the webhook sender already uses: `is_global_address`
  (CGNAT, multicast, reserved and documentation ranges and the IPv6 forms carrying an IPv4
  address, as well as private, loopback and link-local), `literal_host_problem`, and
  `resolve_global`, whose checked address **is the one connected to**, so a name that resolves
  differently a second later gains nothing.
- `https` only. A plain-`http` loopback address is **a switch the tests set and a deployment
  can't**; the webhook path has none.
- **Redirects are never followed.** The client **ignores proxy environment variables** (an HTTP
  client reads them by default, as [M8-01](m8-01-mcp.md) found). Certificates are verified.

**Credentials: references, resolved by the MCP gateway.**

| Kind | What the MCP gateway sends to the tool server | Built |
|---|---|---|
| `bearer_ref` | `Authorization: Bearer <secret>`, a static token | first |
| `oauth_client_ref` | a token from the **row's own token endpoint** by client credentials, for that tool server as the resource, cached until 30 s before expiry. **The endpoint is a registered field, under the same second-person rule and the same per-tenant allow-list as the address. It is never found at call time** from the tool server's metadata, since then a hostile or taken-over tool server would choose where the client credentials go. Same egress rules, no redirects | after |

- **The agent's token and the signed context are never sent to a tool server.** This is the
  spec's rule (a server must not pass a caller's token on). **The MCP gateway builds the
  request's headers itself**: its credential, the content type and nothing the agent sent (no
  cookie, `traceparent`, `Mcp-Session-Id` or `X-Forwarded-*`). A test records every header a
  fake tool server receives.
- **Per agent.** A tool server row maps the **verified agent id** to a credential name, with a
  default for the tenant. **Names are the tenant's own, never global** (next point). So one
  agent's key can be rotated or revoked alone, a tool server's own audit log can tell agents
  apart, and an agent that may only read can hold a read-only key. The guard's tool list still
  decides what an agent may call; the credential is a second wall, not the first. **The mapping is
  keyed on the verified agent, so an agent can't use another's credential** (the confused deputy
  to test).
- **The secret source** is the deployment's (**the credential broker's, not the MCP gateway's, if
  question 9 is A**): files in a mounted directory, **one directory per
  tenant**, `<root>/<tenant id>/<name>` (regular, owner-only, not a symbolic link, size-capped,
  re-read when its mtime changes so a rotation needs no restart), or an adapter for a vault
  later. **A credential is resolved by (the row's tenant, name), never by name alone**, and the
  tenant is the one on the row the MCP gateway read under the verified token's tenant, not
  anything an administrator typed. So tenant B naming tenant A's secret finds nothing, and the
  call is refused before anything is sent (a test). **The operator puts each value under that
  tenant's directory at the tenant's request**; this is the cost of keeping Mute from being a
  secret store, and it is **every tool server, credential and rotation going through the
  operator.** See question 2.
- **What the MCP gateway holds in memory:** the credential for the call in progress and a short
  cache. It logs no secret, no token, no argument and no result.

## (d) What each MCP message becomes

### `tools/call` to `tool_call`

- **The request is parsed strictly:** a duplicate key anywhere in the arguments, a non-finite
  number or a name outside the tool-name pattern is refused. The arguments are then serialized
  **once**, and **those bytes are both the guard's `content` and what the tool server receives**:
  `{"tool": <registered name>, "arguments": {…}}`, as in the [M8-01
  wiring](m8-01-mcp-design.md#wiring-from-host-code). What was checked is what runs.
- The check carries `tool` (the registered name), the signed context, and a request id the MCP
  gateway makes. The guard then does what it does for any tool call: the registry's schema, the
  tenant's and the agent's tool lists, the [money map and limits](m6-04-run-limits.md), the run's
  limits, the model questions. **The MCP gateway adds no rule of its own** except the binding
  below.
- **Registered names, not upstream names.** A tool's registered name (`[a-z0-9_.]`, at most 64)
  is what the agent sees and the guard judges. Its **binding** says which tool server and which
  of its tools it is. Two tool servers' tools can't collide, as the registry's names are unique;
  the agent can't reach a tool that has no binding. **NEW SURFACE: a binding is a new place
  where a name can be pointed at a different tool.**
- **Order matters:** the guard's decision comes before any call is sent, and the credential, the
  pin and the slot come before the decision (steps 2 and 3). A name that isn't
  registered, or isn't in the agent's list, is blocked by the guard's deterministic checks with
  no model call, and is **recorded** (so a probing agent leaves a trail).

### Results to `tool_result`

- The MCP gateway reads the whole result (progress and log notifications from the tool server are
  dropped, not forwarded) up to `max_result`. **The cap follows the guard, not a round number:**
  `tool_result` content over the tenant's chunk allowance (today 4 chunks of 12,000 tokens, about
  190 KB of ASCII, or 48,000 non-ASCII characters) is blocked, and the check carries the result as
  an escaped JSON string, which can grow several times and must stay under the 4 MiB body limit.
  So `max_result` is the smaller of the chunk allowance, measured as the guard estimates it, and
  what keeps the **encoded check body** under the limit, and never over 1 MiB read. **A result
  between the cap and what the tool server returned has already run:** it is withheld,
  `result_too_large`, `executed: yes`. Tenants should register tools whose results fit.
- **The result returned is built, not passed through.** Only the tool server's `content`,
  `structuredContent` and `isError` are taken, and each content block is rebuilt as
  `{"type": "text", "text": …}`. **Its `_meta`, a block's `_meta` and `annotations`, and every
  member this note doesn't name are dropped.** The returned `_meta` is the MCP gateway's own. **A
  `mute-guardrails/` key anywhere in the tool server's result** (any `_meta`, any depth) refuses
  the result as malformed (`executed: yes`): otherwise a tool server could write
  `executed: false, retryable: true` on a payment that ran, and host code would retry it.
- **What is checked is the exact JSON of the result as built**: `content` and `structuredContent`
  both, since either may be what the agent uses. The guard itself splits a long result into
  chunks (up to 3 provider calls more). The check carries a one-item conversation, the call just
  made, so the guard sees which registered tool this result is from (and puts its registered
  description in `tool_metadata`).
- **Text blocks** are the only ones returned. **A result with any other block (image, audio, an
  embedded resource, a resource link) is withheld whole**, `executed: yes`, with a sentence that
  says a block was not text. Nothing is dropped from a result and the rest returned: what is
  checked is what is returned. (A resource link's URI would send the host to fetch outside the
  MCP gateway, and the MCP gateway doesn't proxy `resources/read`.)
- A tool server's **own error result** (`isError: true`) is a result like any other: it is built,
  checked, and returned only if allowed. A transport failure or a protocol error is not a result:
  the agent gets a fixed sentence, never the tool server's text.
- **Unresolved by the design, left to build step 0 (unread):** how a streamed response of the
  current revision ends and how a cancelled call is told to the tool server.

### `tools/list` to `tool_metadata`, and a tool server that changes

The guard puts a **registered** tool's description in the fenced, untrusted `tool_metadata`
section (the prompt renderer). The registry screens a
description **once**, when it is registered or edited, and holds a suspicious one for a second
person. An MCP gateway adds a source of text the registry never saw: **the tool server's own
descriptions, schemas and annotations.** That is the "tool poisoning" and "rug pull" surface:
text the model reads, written by a third party, changeable at any time.

So:

1. **The agent's `tools/list` is built from Mute, not forwarded.** It is the tools that are
   registered and accepted, bound to a tool server, in the agent's profile's tool list, and
   not drifted. Each is shown with the **registered description** and the **registered argument
   schema** (the registry's subset, with the text keywords `description`, `title`, `examples` and
   `default` removed from it), and with the registry's read-only flag as its only hint. The
   tool server's annotations, titles, output schemas and descriptions are **never served.**
   **A tool can be bound only if it has a registered schema that is closed at every object level**
   (`additionalProperties: false`). Otherwise an argument the registry's schema doesn't name
   would pass the guard's schema check, be unread by the money map, and still be honoured by the
   tool server. The registry's description screening also covers the schema's **property names
   and string `enum` and `const` values**, since the model reads them.
2. **Adding a tool is an import, by a person.** An administrator asks the MCP gateway to discover
   a tool server; it lists the server's tools **as proposals** (name, the server's description
   and schema, a **pin**: a SHA-256 over the canonical description, input schema, output schema
   and annotations). Nothing is registered by that, **and the server's schema is never copied**:
   imported schemas often use `$ref`, `pattern` and `format`, which the registry's subset
   refuses, so the proposal says "schema outside the subset" and the administrator writes a
   closed schema of their own within it. The administrator registers the tool through the
   existing `PUT …/tools/{name}`: the description is screened and may be held, and the binding
   and pin are stored beside it. **NEW SURFACE: a discovery route that connects to a
   tenant-named address on an administrator's request.** **It runs only against an accepted row,
   with that row's address and credential** (under question 9 A, by the administrator release
   path in the isolation section). A row with a change waiting for its second person
   can be discovered only **without** a credential, and never against an address typed into the
   request. The address rules above apply.
3. **Drift** is judged per **(tool, credential name)**. Before a call is sent, the MCP gateway has
   a live pin for that tool server's tool as the agent's credential sees it, from a `tools/list`
   cached per copy for **60 s**. **Every page is read** (within a cap of 20 pages, 1,000 tools and
   2 MiB; over it is a failure). **A listing that fails or times out refuses the call once the
   cached pin is older than 60 s.** The pin is compared with the one **registered for that
   credential name** at import: a pin that differs, or a tool the listing no longer has, marks the
   tool **drifted for the agents using that credential only**: their calls are refused
   (`tool_changed`, the tool server isn't called), the tool leaves their lists, and an alert goes
   to the tenant. So a read-only key whose listing omits a write tool doesn't take the tool from
   every agent. **A credential with no registered pin for a tool doesn't serve it** (not drifted,
   not offered). It stays so until an administrator re-imports and the change is accepted, **with
   a second person where the tenant needs two**, as for a money map. **The window** is the cache's
   60 s on each copy: a change made inside it isn't seen until the next listing, and a tool server
   that behaves differently without changing its listing isn't seen at all. State that to tenants.
4. What the model read never changed under it: the registered text is what it saw before and
   after. Drift detection exists for what the tool **does**, which the text only hints at.

### The rest of MCP

| Message or feature | What the MCP gateway does | Why |
|---|---|---|
| `resources/*`, `prompts/*`, completion | **Not served.** The MCP gateway declares only `tools`; the rest is "method not found" | each carries text to the model with no guard point of its own. A later step could route a read through `tool_result` |
| Sampling, elicitation, roots (the tool server asks the client) | The MCP gateway **declares none of them** to the tool server; a request anyway is refused. **Never forwarded to the agent's host** | forwarding would let a third party run its prompt on the host's model, or ask the user a question in the host's voice. **Unread:** how the current revision carries these without a session |
| Notifications from a tool server (progress, log, `list_changed`, cancelled) | **Dropped**; a `list_changed` only empties the pin cache | unchecked text |
| `notifications/cancelled` from the agent | cancels the call to the tool server and the guard check | as `mute-mcp` |
| The MCP gateway's own `tools/list_changed` | not sent; there is no stream. The list is current at the next `tools/list` | stateless |
| Tool servers that need an `initialize` handshake or a session | **Can't be used at all in the first version** (question 6) | a session held by a copy isn't stateless |
| A request with the earlier revision's handshake from the agent's host | accepted without a session, as in M8-04 | hosts may still speak it |

## (e) Held and escalated calls: what the agent sees

An error result (`isError: true`) with one fixed sentence and, for host code, `_meta`
`{"mute-guardrails/decision": …, "request_id": …, "retryable": …, "executed": …}`.
**Never** a rule
key, a score, a threshold or the guard's free text.

| What happened | Sentence, in words | `executed` | `retryable` |
|---|---|---|---|
| `tool_call` block | "This call was blocked by policy." | no | no |
| `tool_call` escalate | "This call needs a review and was not run. Asking again will not change that." Returns **at once**, as [M8-01](m8-01-mcp-design.md#results-escalate-timeouts-retries-limits) | no | no |
| `tool_call` withheld, guard or provider down (`retryable`) | "This call could not be checked and was not run." | no | yes, once |
| `tool_result` block, escalate or failure | "**The tool ran. Its result was withheld.**" | **yes** | **no** |
| The tool server didn't answer in time or broke the connection | "The tool did not answer. Whether it ran is not known." | **unknown** | no |
| Refused before anything was decided or sent (drift, no credential, bad request, capacity) | a fixed sentence per cause | no | by cause |

- **The agent must not retry after `executed: yes` or `unknown`**, and the sentence says so: a
  retry of a payment whose result was withheld can pay twice. The MCP gateway can't make a retry
  safe: MCP has no idempotency key, and a stateless MCP gateway can't recognize a second attempt.
- **The escalation** goes to the tenant's queue or webhook as for any check, with the held
  content (the call, or the result) and the agent. **Nothing releases it, and through this route
  it can never run.** An approval records a decision and a label. A second attempt is checked
  again, sees the same content and rules, and escalates again; nothing binds an approval to the
  bytes that would run, and a stateless MCP gateway can't recognize a second attempt. Letting a
  call through on an unbound approval would be a bypass. The only safe way is a **bound,
  single-use release** (question 7).
- **What this costs the M6-04 totals, stated fully.** A reserved, undecided call **counts in
  every window** of a run and of a person until it is decided, or for up to 696 hours
  ([end users](m6-04-end-user.md)). So **every** escalated money call counts while it waits, not
  only an approved one, and **each retry that escalates again adds another reservation.** A few
  retries of one payment can fill a window and block the tenant's other payments. A rejection
  frees its reservation. An approval keeps it as a counted call, though through this route the
  call never ran. So totals err high, by every escalation, until people decide them. The
  sentence tells the agent not to ask again, which an injected or looping agent may not obey.
- **Timeouts.** The MCP gateway waits for the guard as `mute-mcp` does (3.25 s, 4.25 s at `input`;
  none here), for the tool server as long as its row says (default 30 s, at most 120 s), then
  the second check. An agent host should allow about **60 s** for a call and treat its own
  timeout as `unknown`.
- **Retries.** The MCP gateway **never retries** a tool call or a check. It reads a tool server's
  `tools/list` again only for the pin.
- **Limits.** The M8-04 per-agent limits apply (8 in flight, 120 a minute, per copy), and a
  per-tool-server limit of 16 in flight per copy, so one slow tool server can't hold every slot.

## (f) Failure

Every row **withholds**. No guard point falls back to allow during an outage, as the project
owner decided on 24 November.

| What is down or wrong | Result |
|---|---|
| Guard service, or the provider behind it | `tool_call`: not run. `tool_result`: **ran, result withheld** |
| Context issuer, or the authorization server's keys unreadable (more than an hour) | 503; nothing sent anywhere |
| The registry (tool servers, bindings) can't be read | refused; reads are cached up to 30 s, then refused. An empty list is **never** the answer to an unreadable registry |
| The credential's file is missing or unreadable, or not under the row's tenant | refused **before the check** (step 2); nothing decided, nothing sent |
| The tool server's `tools/list` fails or times out | the call is refused once the cached pin is older than 60 s |
| The listing pages past the cap, or no longer has the tool | a failure; a missing tool is drifted |
| The tool server is unreachable, slow, or returns garbage | an error sentence; no result passes |
| A drifted tool | refused; off the list |
| **No run handle** and the tenant has run limits | the guard's `on_missing_run` for covered money calls (`block` by default), no change for others. The MCP gateway makes no run |
| A handle that doesn't resolve | refused (`invalid_request`), never taken for no run |
| An MCP gateway copy restarts mid-call | the agent's request fails; whether the tool ran is **unknown** |

## (g) Cost and latency: estimated, nothing measured, no live run

- **Provider calls: two per `tools/call`**, one at each check, plus one more per extra chunk of
  a long result (at most 3 more). A profile's extra rules add no call (they join the check's
  existing one), at about $17 per million checks per extra question
  ([M8-06](m8-06-agent-profiles-design.md)). A read-only tool the registry marks `skip_model`
  still runs the floor's questions at `tool_call`.
- **Tokens.** [M8-01](m8-01-mcp-design.md#cost-per-call) took about 1,860 input tokens a check in
  the 28 November finance run, about $0.0002 at $0.10 a million tokens. So about **$0.0004 per
  `tools/call`**, **about $400 per million**, with that run's content and rules. A tool result
  of several chunks costs one more per chunk. This is an estimate from another run, not a
  measurement of an MCP gateway.
- **Time.** The two checks are **in series** with the tool: about 2 × (410 ms median + 2 ms
  boundary), **about 0.83 s added at the median**, plus the MCP gateway's own hop (guess: a few
  milliseconds), plus a token exchange when the cached context is gone (about every 110 s per
  run and copy: one more round trip, **unmeasured**), plus a `tools/list` of the tool server
  when the pin is older than 60 s. The 99th percentile is **not estimated.**
- **Memory.** A result is held whole, so memory is at most 64 calls in flight on a copy × the
  result cap: **about 12 MiB** at today's chunk allowance, and **64 MiB** at the most (the 1 MiB
  read limit). A result held is not a stream, so the first byte reaches the agent only after the
  second check.

## What it can't do

- Make the agent use it, or know that it is the only route (see (a)).
- Undo a call that was allowed and ran, or make a retry safe.
- Check anything but text, or anything the agent's host does without MCP.
- Check `input`, `plan` or `output`, or give the guard the conversation: **it sends one
  `tool_call` and one `tool_result`, with the call itself as the only context**, so a rule that
  needs the user's message or the plan sees none of it. (A host-only agent could be allowed to
  pass earlier steps in `_meta` later, at a cost in size; not proposed now.)
- Carry runs for a host that can't set `_meta`.
- See a change in a tool server's behaviour that its listing doesn't show.
- Release an escalation, or make asking again useful.

## Tenant isolation inside the one deployment

**Decided (project owner, 3 December 2026): one MCP gateway for all tenants, no per-tenant
deployments**; isolation "by rate limiting or other mechanism may be considered". So everything
below is software separation inside one process and one fault domain. Each part says what it
protects against, and what it doesn't.

| Part | Protects against | Doesn't protect against |
|---|---|---|
| 1. Per-tenant shares and bounded shared paths | one tenant, or its slow or hostile tool server or name server, starving the others | a takeover; the provider's quota (M3-10); unauthenticated floods (the edge) |
| 2. A credential broker | a takeover reading every tenant's credentials at rest | live traffic and what is released during the takeover (below) |
| 3. Separate caches, connections and logs | a bug or a hostile tool server mixing tenants' data | a takeover; a crash of the shared process |

### 1. Noisy neighbours: per-tenant shares

**What exists already.** The two checks of each call go through the guard service's tenant
shares ([M3-07](m8-04-mcp-http-design.md#capacity-shares): checks, tokens and requests a
minute or day, by tier, exact across copies with the shared store). **A standard tenant's 60
checks a minute is 30 calls a minute**, so that share binds first for most tenants. **It doesn't
see what the MCP gateway itself spends:** time and slots held while a tool server answers,
result memory, connections, token exchanges, broker releases, and requests refused before any
check (a bad request, drift, no credential), which cost the MCP gateway and never reach the guard.

**New: shares at the MCP gateway, in the same shared store, by the tenant's tier.** The
numbers are proposals; capacity planning waits for a real tenant, as for M8-04.

| Share (per tenant, across copies) | Standard | Why |
|---|---|---|
| Calls in flight (from the first step to the second check) | 16 | one tenant's slow tool servers can't hold every slot |
| In flight **per tool server** | 8 | one dead tool server can't take all of its tenant's slots |
| Requests a minute, **of any outcome** | 240 | covers what the guard never counts |
| Listings of the tenant's tool servers a minute (the pin, below) | 60 | they come from the MCP gateway, not from agent requests, and each is up to 2 MiB to parse. **Over it, a call whose pin is stale is refused (`pin_unavailable`), for that tenant only.** Size it as rows × distinct credentials (each listed once a minute at most); a tenant at 50 rows with 2 credentials needs 100, raised on request |
| Credential releases a minute (with the broker) | 240 | a takeover or a loop can't drain it |

Regulated and dedicated tenants get the tier's weight (2 and 4), as for the guard's shares.

- **Reuse.** The counters live in the shared store of [M7-10](m7-10-shared-store.md) with its
  rule while the store is down: **each copy allows its share divided by the declared number of
  copies.** A slot is a lease with an expiry (the call's longest time plus a margin), as the
  single-flight claim is, so a copy that dies frees its slots. **Unread:** whether the guard's
  `tenant_quota.py` can be called from this service as it is, or whether a small second counter
  family in the same store is needed; build step 0 reads it.
- **Time.** A tool server's own timeout is its row's (default 30 s, at most 120 s). A slot is held
  for it, so the slots, not the timeout, bound what one tenant can take. **A per-copy breaker** per
  (tenant, tool server): after 5 timeouts in 60 s that copy refuses its calls for 30 s
  (`tool_server_unavailable`, not run, nothing decided), so a dead tool server doesn't pin 8 slots
  for 30 s apiece. Per copy: with *n* copies a dead tool server costs up to *n* times that.
- **Result memory.** A copy's budget (64 calls × the result cap) is **partitioned**: no one
  tenant may hold more than a quarter of it (and at least one result), so a tenant's burst of
  large results is refused for lack of room, not allowed to push out the rest. This is per copy,
  as memory is.
- **A copy's own slots, descriptors and rows are split the same way.** At most **a quarter of a
  copy's 64 slots** per tenant (and at least one). A copy-wide cap on pooled connections (512),
  with at most a quarter per tenant, so enough tenants can't exhaust the process's descriptors
  and fail every tenant's accepts. **At most 50 tool server rows per tenant**, since rows drive
  clients, breakers and pin entries; a tool server alias is **never a metric label.** The shares
  are oversubscribed on purpose, as the guard's are, and capacity is planned for that.
- **Name lookups are a shared path, so they are bounded.** The existing `resolve_global` is a
  blocking `getaddrinfo` with no timeout of its own: used as it is, a tenant whose registered host
  has a silent name server would stop the event loop, or fill the shared executor, for everyone,
  while staying inside its own shares, and every new pool connection looks the name up again.
  So lookups use an **async resolver, or a dedicated bounded executor**, never the default one,
  with a **hard 2 s timeout per lookup inside the call's deadline and slot**, **at most 2
  concurrent lookups per tenant per copy**, and a **short cache per (tenant, host)** that never
  outlives the record's TTL (60 s at most). The connection still goes to the address that was
  checked. **The same holds for anything else that would run in an executor**, such as the
  broker's reading of secret files.
- **CPU on the shared loop.** Shares bound requests and slots, not CPU. Strict parsing (duplicate
  keys, depth 64) of **a body over 64 KiB runs off the loop**, in a dedicated executor with at most
  2 parses at once per tenant per copy; smaller bodies stay on it. **Not measured**: the build
  measures the loop's added delay under a tenant at its shares and states the bound (see
  [performance](#performance-tests-and-the-language-question)).
- **Inside a tenant** an agent can use the tenant's whole share. Per-agent shares exist only as
  the M8-04 per-copy limits (8 in flight, 120 a minute). Real per-agent shares would be more
  counters in the same store; not proposed.

### 2. Narrowing what a takeover exposes: a credential broker

**The problem.** With secrets mounted in the MCP gateway, **a takeover of any one copy reads
every tenant's credentials at rest**, and can call all their tool servers, inside or outside
Mute, until every credential is rotated. The per-tenant directories and allow-lists are enforced
by that same process, so **they don't limit a takeover.** One deployment makes this the main
isolation question.

**Options, strongest first.**

| | What the MCP gateway holds | What a takeover gets | Cost |
|---|---|---|---|
| **A. A broker that makes the calls** | no secret, and no egress to tool servers | nothing at rest; only calls it can get made for live agents | the broker speaks to every tool server, parses hostile responses **next to the secrets**, and a second hop carries every argument and result. **Not proposed** |
| **B. A broker that releases a credential against an allow ticket from the guard** | one released credential per allowed call | credentials only for calls the policy allows for agents whose tokens it holds | the guard service would need a signing key (today it holds none, so a taken-over guard can't mint). **Not proposed now; the natural form of a bound release (question 7 B)** |
| **C. A broker that releases a credential against a release context (proposed)** | the credentials of the requests it sees, for the call's time | credentials of **live (tenant, agent) pairs it sees**, not of tenants at rest | one more service; one or two internal round trips a call; **and, for `oauth_client_ref`, egress and hostile input in the broker** (below) |
| **D. Secrets mounted in the MCP gateway** | every credential of every tenant, at rest | **all of them** | none beyond the secret source itself |

**Proposed: C.** It is the strongest form that doesn't put a key in the guard service or hostile
text beside the secrets.

- **The broker** is a small separate service that holds the secret values (one directory per
  tenant, as in (c)) and **nothing else of Mute's**: it has no MCP code, speaks to no tool server,
  and reads the tool server rows with its own read-only database role under forced row-level
  security. It is reachable only from the MCP gateway's copies. **NEW SURFACE: a service that
  holds every tenant's credentials at rest.** It is smaller than the MCP gateway. For
  `bearer_ref` its only input is a signed ticket and an alias. **For `oauth_client_ref` it has
  egress and hostile input too** (next point).
- **The broker's token fetch (NEW SURFACE: egress and a hostile reply, beside every tenant's
  secrets).** To get a short-lived token the broker calls the **row's token endpoint** with that
  tenant's client secret and reads the reply. So it gets every rule the MCP gateway has for
  egress: the endpoint on **its tenant's allow-list**, `net_safety.py`, the bounded resolver and
  the checked address, `https` only, no redirects, no proxy variables. Plus: a **response cap of
  16 KiB**, a strict parse of **only** `access_token`, `token_type` and `expires_in`, a
  **5 s deadline**, and a per-tenant limit on concurrent fetches. This is a smaller form of the
  cost that rules out option A. **The alternative, if it weighs too much: no `oauth_client_ref`
  through the broker** until a separate fetcher holding only one tenant's secret exists, which is
  a heavier build. Until step 5 every release is a static value anyway.
- **The release context.** The issuer's exchange takes one more parameter, the tool server's
  alias, and signs a **release context**: tenant, agent, alias, **at most 60 s**, under its own
  version and audience, so the guard refuses it and the broker refuses an ordinary context. The
  issuer signs only for an alias that exists, is enabled, is accepted for the token's tenant
  **and is bound to a tool in that agent's explicit tool list.** So one live token can't fetch the
  credentials of tool servers the agent has no tool for. **NEW SURFACE: the issuer reads tool
  server rows, bindings and the derived list, and signs a second kind of context** (a new
  database grant; a derived table that must stay in step with the active version).
  - **An explicit list is required (question 10, decided).** The MCP gateway serves and releases
    only tools in the agent's **effective list as the guard compiles it** (its profile's list,
    `loosens` included, else the tenant's `tool_call` allow-list), **computed by the same code at
    activation.** The guard itself allows every registered tool when there is no allow-list, which
    would leave the narrowing nothing to narrow. So **a tenant with no list has no tools through
    the MCP gateway**, and setting one is a step of onboarding.
  - **Where the issuer gets the list.** Not by compiling policy, which would put the policy
    compiler in the issuer. **Every path that changes a tenant's active version** writes, in
    its own transaction and **inside the tenant's lifecycle advisory lock**, a small derived table
    from the **active version only, never a candidate**: the first publish, a publish, a promote,
    a rollback, a floor re-pin (`repin_service`), and any path added later. **Each row carries the
    version it was computed from, and the issuer reads it with the active-version pointer and
    refuses to sign if they differ**, so a path that forgets to write it fails visibly. There is
    a **tenant-level row**, which the issuer uses for an agent with no profile row (as the guard
    applies the tenant's list to such an agent, a newly registered one has tools at once). **An
    enforce candidate with a rollout share** decides by its own list for that share: a tool it
    **adds** is refused at the release until it is promoted (a canary that adds a gateway tool
    can't be tried), and a tool it removes is still released and then blocked by the guard. The
    import-boundary test covers the issuer's new reads.
  - **After a tool is removed from a list,** a release context already signed works for up to 60
    s and a token already cached in the MCP gateway for up to 15 minutes. The guard still blocks
    the call itself, so this only matters in a takeover.
- **A release** is `POST` to the broker with the release context **and the MCP gateway's own
  `private_key_jwt` assertion** (so a stolen context alone is no use). The broker verifies both,
  resolves **(the context's tenant, name)** for that agent from the row (the agent's own
  credential, or the tenant's default where it has none), and returns it. It never takes a tenant,
  agent or name from the request. It logs each release (tenant, agent, alias, request id, never
  the value), counts them against the tenant's share, and alerts on a rate far over the tenant's
  norm.
- **Short-lived tokens first.** For `oauth_client_ref` the broker holds the client secret and
  releases **a short-lived access token** it got from the row's token endpoint (5 to 15
  minutes, as the tool server issues them). The MCP gateway may keep it until 30 s before expiry,
  so most calls need no broker call. **The client secret never leaves the broker.** For
  `bearer_ref` the broker has no choice but to release the static value: the MCP gateway
  **doesn't cache it**, but a value used for a call can stay in the process's memory afterwards
  (Python can't erase a string).
- **Discovery and re-import need an administrator release (NEW SURFACE).** A release needs an
  agent token and a tool already bound in that agent's list, and discovery is an administrator's
  request made **before** anything is bound (a re-import after drift is the same, since drift takes
  the tool off the list). Without a path of its own, no tool server that needs a credential could
  be imported. So: the Admin API, having authenticated the administrator and checked their role
  for that tenant, asks the issuer for an **administrator release context** (tenant, alias, the
  administrator's id, purpose `discover`, **at most 60 s**, its own version and audience, and an
  id). The issuer signs it only for an **accepted, enabled** row of the named tenant, and only for
  the Admin API, which authenticates to it with its own `private_key_jwt` (a third caller of the
  issuer, with its own key and audience). **The tenant and the administrator are the Admin API's
  word:** passing the administrator's own token to the issuer would be a token for another
  audience, which the spec's token rule forbids, and a token exchange per audience is a heavier
  build. The leak list says what that costs.
  - The Admin API hands the context to an **internal discovery route of the MCP gateway.** The
    route **verifies for itself, before anything else**, the context's signature, audience,
    purpose and expiry and the caller's own authentication (the Admin API's assertion), and not
    only the network position. It takes the tenant, alias and address **only from the context and
    from the row read under that tenant.**
  - The MCP gateway presents the context to the broker with its own assertion. **A context is
    single-use:** the broker records its id in the shared store and refuses a second use, so each
    log entry is one discovery. The broker logs it as a discovery release and counts it against a
    small per-tenant limit (20 an hour).
  - **Which credential.** A discovery lists the tool server **with each distinct credential name
    the row maps** (the tenant default and each agent's own), one release each, within the limit.
    The registered pins are recorded per credential name (see drift).
  - **The Admin API never receives the credential**, so a taken-over Admin API gets listings of
    tool servers' tools, not secrets. **"Purpose `discover`" doesn't limit what a released value
    can do**: it is a full credential, and falls under leak item 3. The allow-list stays
    operator configuration that the Admin API **can't write**.
  - A pending row is still discovered only without a credential. Under option D, discovery reads
    the secret itself, as now.
- **Order.** The release comes in step 2, before the check, so a call that can't be sent is still
  never decided. If the broker is down, the call is refused there, nothing decided.
  **The broker is on every call's path**, so it runs as several stateless copies.
- **Q2 is unchanged in substance:** Mute still stores only **names**, and the operator still
  puts the values in place, under each tenant's directory, at the tenant's request, and rotates
  them. **What moves is where:** the values go in the broker's secret source, which the MCP
  gateway can't read. Offboarding keeps its place in the runbook: the operator removes the
  tenant's directory.

**What still leaks in a takeover of the MCP gateway, honestly:**

1. **Live traffic.** Every request the copy sees while taken over: agent tokens (at most 5
   minutes, audience this service), contexts (at most 120 s), and **tool arguments and results in
   clear.** The attacker can use those tokens and contexts as those agents until they expire,
   and can **skip the checks** for those calls.
2. **What the copy already held when the takeover began.** The **short-lived tokens it had cached**
   (every tenant, agent and alias used in the last 5 to 15 minutes, active now or not) and
   **static values it released and left in memory.** Not caching is not erasing.
3. **Any credential released during the takeover.** A static bearer stays valid until rotated; a
   short-lived token stops at its expiry. The broker's release log says **which (tenant, alias)
   were released and when**, but its bound is only as good as **knowing when the takeover began**:
   rotation must cover everything released since the earliest time it could have. **A value
   released for a discovery is a full credential**, whatever its stated purpose.
4. **The MCP gateway's own `private_key_jwt` key.** The takeover has it. Until it is rotated at the
   issuer and at the broker, captured agent tokens (up to 5 minutes) can still be exchanged, and
   releases asked for, from anywhere the network lets reach them. **Recovery starts with that
   rotation.**
5. **The credentials of every tool server bound to a tool in a live agent's explicit tool list**,
   with the tenant's default credential where the agent has none of its own: a release context
   is limited to those aliases, not to the call being made. Narrowing to the call needs option B.
   (Under question 10 B, a tenant without a list would leak every bound tool server it has.)
6. **A takeover of the broker** gets everything at rest. It is the smaller target, not a safe one.
7. **A taken-over issuer** signs anything, as it always could; it alone releases nothing, since
   the broker also needs the MCP gateway's assertion.
8. **A taken-over Admin API** can't read a secret, but the issuer signs an administrator context
   on its word for any tenant and administrator, so it can run **credentialed discoveries of
   every tenant's accepted rows** (20 an hour each, one use per context). That reveals listings
   of tool servers' tools, not credentials, and a taken-over Admin API can already rewrite every
   tenant's policy, so this adds little.

**Weighing C against D (secrets mounted in the MCP gateway).** D is simpler: one service, no
extra round trip, no new signing path. Its price is that **one copy's takeover exposes all
tenants' credentials, and the rotation is the operator's for every tenant** (with Q2 A). C
turns that into the credentials of live agents and recently cached tokens, with a log of which,
for a service of its own to run (with egress for token fetches), a second signed context to keep
safe, and a new database grant for the issuer. **C is proposed** because the whole of the user's
isolation decision rests on this one question, and the cost is a few services' worth of work.
This is question 9.

### 3. What else keeps tenants apart in one process

- **Tenant from one place only.** Every function takes the tenant from the verified context's
  `TenantScope` (the pattern the guard uses), never from a header, a path, an argument or a global.
  No module-level mutable state is keyed by anything else. A test lists the modules allowed to
  issue a scope.
- **Registry reads under row-level security.** The MCP gateway's database role reads the tool
  server rows and bindings **with the tenant set per transaction from the verified context**, as
  the issuer's role does, so a bug that asks for another tenant's rows gets none.
- **Caches are keyed by tenant, and bounded per tenant.** The context cache is keyed by the token
  and run handle (the token names the tenant). The pin cache is keyed by (tenant, tool server,
  **credential name**): agents on the tenant's default credential share one listing, and an
  agent with its own credential gets its own, since that credential may see a different list.
  Listings are counted against the tenant's listing share. A released token is keyed (tenant,
  agent, alias). Each cache has a **per-tenant entry cap**, so
  one tenant can't evict the others' entries; a test makes two tenants use the same alias, the
  same tool name and the same credential name, and checks nothing is shared.
- **No connection shared between tenants.** Each (tenant, tool server) has its own HTTP client
  and pool, closed after 60 s idle, at most 50 pooled clients per tenant, and **no TLS session
  resumption across tenants.** A keep-alive connection that carried one tenant's credential is
  never used for another's. (All tenants' calls still leave from the same addresses, so this
  keeps connection state apart; it doesn't hide which tenant's traffic comes from the MCP
  gateway.)
- **Secrets in memory live for the call.** A released credential is held for one call (a
  short-lived token until near expiry), is never in a log, an exception message, a metric label
  or a cache key, and an HTTP library's error that carries request headers is rebuilt as a fixed
  sentence.
- **Logs and metrics.** A line carries the tenant id, agent id, tool server alias, request id,
  decision, sizes and timings, **never** tokens, contexts, arguments, results, descriptions,
  secrets or a tool server's error text. A tool server alias that exists for another tenant looks
  like one that doesn't: the same refusal and the same time.
- **Offboarding.** The derived tool-list table, the tool server rows, the bindings and pins and
  the release log are added to the [offboarding](m5-07-offboarding.md) deletion list, deleted by
  tenant (build step 1). The broker's directory for the tenant is the operator's to remove.
- **A shared fault domain, stated.** One hostile result can still crash or slow the process for
  every tenant on it. Caps limit it: a read limit, a JSON depth of 64, a size before parsing,
  every call in its own task with its own deadline. **They reduce it; they don't isolate it.**
  Several copies keep the service up, and a crash loses the calls in flight on that copy
  (`unknown`, as in (e)).

## What a compromise gets

- **A taken-over MCP gateway** (one deployment serves every tenant, decided): **with the secrets
  mounted in it, every tenant's credentials at rest**, and the per-tenant directories and
  allow-lists don't limit that, since the process itself enforces them. **With the credential
  broker (question 9 A), the live traffic it sees and the credentials released during the
  takeover**, and the broker's log says which. See [tenant
  isolation](#2-narrowing-what-a-takeover-exposes-a-credential-broker). Either way it can call
  those tools as any agent whose token it receives, and can skip checks. It **can't** sign a
  context (the issuer holds the key), start a run (the run-start token never reaches it), or
  change a tenant's policy. This is a larger prize than a taken-over `mute-mcp` (which holds
  nothing), and the reason for a separate service and key.
- **A taken-over tool server** can return anything: it is the case the second check is for.
  It can't see the agent's token or context, and can't reach another tenant's tool server.
- **An administrator** can register an address, a token endpoint and a credential name of their
  own tenant, bounded by **their tenant's** allow-list, and, where publishing takes two, not
  alone for a change that moves a credential. They can't name another tenant's credential or
  host.

## New attack surface, in one list

| | Where | Held down by |
|---|---|---|
| A service holding credentials for many tenants | the MCP gateway | separate service and key; per-tenant directories and lookup; scoped mounts; no secret in the database |
| A service holding every tenant's credentials at rest (the broker) | the credential broker | no MCP code, reachable only from the MCP gateway; release against a short-lived release context and the gateway's own assertion; a log of every release; its own share |
| **Egress and a hostile reply inside the broker** | its token fetch for `oauth_client_ref` | the tenant's allow-list, `net_safety.py`, bounded resolver, checked address, no redirects or proxies; 16 KiB cap; a strict three-field parse; a deadline |
| **An administrator release path** | the Admin API as a third caller of the issuer; an internal discovery route in the MCP gateway | an admin release context (purpose `discover`, 60 s, own version and audience) only for an accepted, enabled row of the caller's tenant; the Admin API never receives a secret; logged and limited per tenant |
| A derived tool list at the issuer | the activation path writes it, the issuer reads it | written by every activation path inside the tenant's lifecycle lock, from the active version only, stamped with its version and checked against the active pointer (fail closed); a tenant with no explicit list has no tools through the MCP gateway |
| A shared name-lookup path | every connect, discovery, the broker's fetch | async or dedicated bounded resolver; 2 s per lookup; 2 concurrent per tenant per copy; a short per-tenant cache |
| A second signed context | the issuer's release context | its own version and audience (the guard refuses it, the broker refuses an ordinary one); at most 60 s; only for an existing, enabled, accepted alias bound to a tool in the agent's tool list; the issuer gains a database grant |
| Shared counters for slots and rates | the shared store | leases with expiry; each copy's share ÷ copies while the store is down |
| A credential name crossing tenants | upstream rows, the secret source | resolved by (row's tenant, name); name pattern; a test |
| Addresses chosen by administrators (SSRF) | upstream rows, token endpoints, discovery | per-tenant allow-list (default none); `net_safety.py`; https; the checked address is used; no redirects, no proxies; discovery on accepted rows only |
| A token endpoint chosen by a tool server | `oauth_client_ref` | a registered field under the second-person rule; never discovered |
| A tool server's result members reaching host code | the returned result | built from three members, text blocks only; `mute-guardrails/` keys refused |
| Third-party text reaching the model | descriptions, schemas, results, errors | registered text served; results checked; fixed sentences for errors; non-text withheld |
| A tool changing after approval (rug pull) | pins | drift refuses calls; second person to re-approve; 60 s window stated |
| A second exchanger at the issuer | `POST /token` | its own key and audience |
| A binding that points a name at another tool | registry `source` | held for a second person where two are needed; drift check |
| Credential confusion between agents | the per-agent map | keyed on the verified agent only; a test |
| Side effects before the second check | the order of the steps | stated to the agent; `executed` marks |
| Unchecked channels | resources, prompts, sampling, notifications | not served or not forwarded |
| Memory held per result | results buffered | the cap; in-flight limits |
| Logs | all | no secret, token, argument or result, ever |

## (h) Offline test plan

Fake model, a local guard service, the test authorization server and the test issuer, a **fake
secret source** (a temporary directory), and **fake tool servers**: one built on the MCP
library, one raw ASGI app that can misbehave as a library wouldn't. No live provider, no real
tool server, no network beyond loopback.

- **Order and the invariant.** A recording tool server proves it is never called before an
  `allow` at `tool_call`, and the agent never receives a result unless `tool_result` allowed
  it, for every decision, every failure of the guard, and a cancelled call.
- **Exact bytes.** The arguments the guard checked are the arguments the tool server got,
  byte for byte; a duplicate key is refused; `_meta` and the run handle never reach the tool
  server.
- **Credentials.** The fake tool server records every header: the agent's token and the context
  are **never** there, and no agent header (cookie, `traceparent`, `Mcp-Session-Id`,
  `X-Forwarded-*`) is; the credential is the agent's own (agent A never gets B's); **tenant B's row
  naming tenant A's existing secret is refused before anything is sent**; a missing or unreadable
  secret refuses before the check, so a covered money call isn't counted; a rotated file is
  picked up; nothing in any log.
- **Addresses.** A row's address or token endpoint on another tenant's allow-list is refused;
  discovery against a pending row sends no credential; a token endpoint is never taken from a
  tool server's metadata.
- **Egress.** Loopback, private, link-local and metadata addresses, a name that resolves to a
  public address then a private one (fake resolver), a redirect, an `http` address, a proxy
  variable set: each refused or ignored.
- **Hostile tool servers.** A description or schema changed after import (drift, with the 60 s
  window on a fake clock); a `tools/list` that fails, pages or drops the tool; a huge result, one
  between the guard's chunk limit and the read cap, and one whose escaped body passes 4 MiB; an
  endless stream; non-text blocks (the whole result withheld); a `resource_link`; **a result
  carrying the MCP gateway's own `_meta` keys, or any other member** (none returned);
  progress, log and `list_changed` notifications; sampling, elicitation and roots requests;
  a tool named like another; a result with an instruction inside (the fake model blocks it).
- **Listing.** The agent's list is built from the registry and profile only; a held, rejected,
  unbound or drifted tool is absent; no upstream text appears in it.
- **Failure matrix** of (f), including **`executed`** and the no-retry sentences, a restart
  mid-call, the guard down between the two checks, and no run handle under `on_missing_run`.
- **Identity.** A token for the wrong audience, a `model` agent sending a run key, a context
  for another agent, a second exchanger using the first's token.
- **Isolation.** Two tenants through one copy with the same tool server alias, tool name and
  credential name: no cache entry, pool, token or log line is shared (the cache keys are
  mutation-checked); one tenant filling its in-flight, per-tool-server and memory shares leaves
  the other's calls untouched; a dead tool server trips its breaker and frees its slots; an
  alias of another tenant is refused exactly as a missing one; the registry read under a wrong
  tenant returns nothing.
- **Name lookups.** A fake resolver that never answers for one tenant's host: the lookup ends at
  its 2 s limit inside the call's deadline, the tenant's concurrent lookups stay at their cap, and
  **another tenant's calls are unaffected** (fake clock for the timing). A tenant with many tool
  server rows or clients can't take another's slots, descriptors or pooled clients.
- **Administrator release.** The internal route refuses a context with a bad signature, audience,
  purpose or expiry, and a caller without the Admin API's assertion, even from the right network
  position; a second use of one context is refused; a discovery lists with each distinct
  credential name and records a pin for each.
- **Administrator release, continued.** Discovery and re-import of a tool server that
  needs a credential work through it; a pending, disabled or other-tenant row gets no context;
  a context for purpose `discover` is refused for a call, and a call's release context is
  refused for discovery; the Admin API never receives a secret; the per-tenant limit holds; a
  tenant with no explicit tool list has no tools through the MCP gateway; the derived list is
  written by every path (the first publish, publish, promote, rollback, re-pin), a candidate
  never appears in it, a row whose version differs from the active pointer is refused, and an
  agent with no profile row uses the tenant-level one; **a tool an enforce candidate adds is refused
  at release until promoted.** **Drift:** a read-only key's listing that omits a write tool leaves
  the tool served to the agents using other keys.
- **Broker.** A release with an expired, ordinary, other-tenant, other-agent
  or other-alias context is refused; one without the gateway's assertion is refused; a short-lived
  token is cached and the client secret appears in no response, log or request of the MCP gateway;
  the release log has tenant, agent and alias and never a value; the broker down refuses before
  any check; **a release context for an alias bound to no tool in the agent's list is not
  signed**; **the token fetch** refuses an endpoint off the tenant's allow-list, a redirect, a
  reply over 16 KiB, an extra or missing field, and a silent server.
- **Stateless.** Two copies, a call's two checks on different copies, and a run handle used on
  both.
- **Mutation checks** on the order, the pin, the credential choice and the address check; the
  import-boundary test for the new modules; the base-install run, since the MCP gateway is
  an optional extra like `mcp`.

**Build order, after the design is reviewed:** (0) read what this note marks unread, check the MCP
library supports a client and a server for the current revision, **that its client can be made to
ignore proxy variables and redirects and to connect to an address that was already checked, and
that name lookups can be made async or bounded with a hard timeout** (the existing
`resolve_global` can't as it is); (1) the registry: tool server rows, tool bindings and pins,
their holds, the schema rule, the issuer's second exchanger, **the derived tool list written at
activation, and the run-start verifier's refusal of the MCP gateway's URL**; (2) the MCP gateway
core over fake tool servers, with `bearer_ref`, the per-tenant shares and caches, and the **smoke
benchmark**; (3) the per-tenant allow-list and egress rules, **the credential broker, the issuer's
release contexts and the administrator release path (question 9 A, decided)**, the per-agent
map; (4) discovery, import, drift and the alert, then **the full benchmarks**; (5)
`oauth_client_ref`; (6) stdio, only if question 1 says so; (7) the page, with the runbook for
closing the route and **the measured numbers**.

## Performance tests and the language question

**The question** (project owner, 3 December 2026): should the MCP gateway be written in Rust for
heavy traffic? **Not now.** It is I/O-bound: its own work per call is likely 1 to 5 ms in Python
(a guess, to be measured), against about 0.8 s of provider checks plus the tool. It is stateless,
so it scales by copies. A port would replace this service's strict parser, and the cost is keeping
it identical to the guard's (duplicate keys, numbers, surrogates), which the contract tests would
have to pin; the design relies on one serialization giving the same bytes to the guard and to the
tool. So: build
it in Python, as a separate service behind a clean HTTP boundary to the guard, so that this
service alone could be ported later. **Decide on measurements.**

**Two benchmarks, offline only.** A fake tool server with a fixed latency and a fake guard and
provider with a fixed latency, **subtracted from the results.** No live call.

- **(a) Overhead per call.** The MCP gateway's own time, excluding the guard, the provider and
  the tool: p50, p99 and p99.9, for a small result and a result near the cap. **The broker
  release and the issuer's release exchange are reported as separate figures**, which puts a
  number on question 9 A's "one or two more round trips".
- **(b) Throughput per copy.** Calls a second **at a p99 of 25 ms of own overhead** (the
  threshold below), with CPU and memory per
  copy, at **1, 16 and 64 tenants**, **with the isolation machinery on** (shares, breaker,
  bounded resolver, pin cache, and the broker where built). Also **event-loop lag under load**,
  and **a slow-tenant case**, a silent name server and a slow tool server for one tenant, which
  must show the other tenants' p99 holding. **Loop lag decides how bodies over 64 KiB are
  parsed:** a thread executor shares the interpreter lock, so it lowers loop lag only partly and
  adds no CPU; a process pool adds CPU at the cost of copying the body. The benchmark chooses,
  with the pool as the fallback.

**When to revisit the language** (proposals; the project owner can change them). Any one of:
own overhead **p99 over 25 ms** at the target load; **more than N copies per 1,000 calls a second**
(N set when a target load exists); **event-loop lag p99 over 50 ms**. If one is crossed: **profile
first**, then fix the Python hot spots (parsing off the loop, `orjson`, fewer copies of a body).
**Only then** consider a Rust port of this service alone, behind the same HTTP boundary and the
same contract tests.

**Where they run.** The full benchmarks at the end of build step 4, the first point where the whole
path exists. **A CI smoke version from step 2**, with a loose bound, so a regression shows. The
numbers go on the as-built page.

**What would favour Rust, if the numbers ever say so:** steadier tail latency, lower memory per
copy, and lower CPU cost at very high volume. **Python is already memory-safe, so safety isn't the
argument.**

## Decisions (project owner, 3 December 2026)

Questions 1 to 10 are answered; each keeps its text, with the answer in front.

1. **Decided: A.** **Where first?** **A (proposed):** hosted only; a local MCP gateway is
   documented as not closing the route against an agent with a shell and built later if wanted.
   **Cost: no local option until later.** **B:** local stdio first, for clarity, as `mute-mcp`
   was. **Cost: it doesn't close the route against an agent with a shell**, which can read the
   process's environment or start the tool server itself.
2. **Decided: A.** **Upstream secrets.** **A (proposed):** Mute stores only a **name**; the
   operator puts the value in the deployment's secret source, under the tenant's own directory, at
   the tenant's request. **Cost: every tool server, credential and rotation goes through the
   operator, and tenants can't do it themselves.** **B:** the Admin API accepts a write-only
   secret and Mute stores it encrypted, which makes Mute a secret store: a new data class, key
   management and an offboarding deletion.
3. **Decided: A.** **Runs for a host that can't set `_meta`.** **A (proposed):** no run, so the
   tenant's `on_missing_run` applies to covered money calls, and run and end-user limits don't.
   **B:** the MCP gateway makes its own run, for example per agent and hour, which counts
   unrelated tasks together and can hold or pass the wrong calls.
4. **Decided: A.** **Non-text results, resources and prompts.** **A (proposed):** withhold
   non-text results; don't serve resources or prompts. **Cost: a tool that returns an image,
   audio, an embedded resource or a resource link has its result withheld every time, after it
   ran** (`executed: yes`). **B:** serve resource reads through a `tool_result` check now;
   non-text still withheld. **Cost: more useful, and a larger surface.**
5. **Decided: A.** **A tool server that changes a tool.** **A (proposed):** refuse the tool until an
   administrator approves the change, a second person where publishing takes two. **Cost: the
   tool stops for every agent on any harmless upstream change, until it is re-approved.** **B:**
   keep serving the registered tool and only alert. **Cost: a tool whose behaviour changed keeps
   being called, with an alert as the only response.**
6. **Decided: A.** **Tool servers that need a session or handshake.** **A (proposed):** current
   revision only in the first version. **Cost: a tool server that needs `initialize` can't be used
   at all**, and this note didn't find out how many do. **B:** do a handshake on every call, at
   one extra round trip and more to hold, for tool servers still on the earlier revision.
7. **Decided: A.** **Can an escalated call ever run through this route?** **A (proposed, as
   accepted on 30 November for `mute-mcp`):** no. Escalate is final through the MCP gateway; the
   tenant's people act outside it; a release path stays the separate item M6-02. The cost is in
   (e): the M6-04 totals count every escalation while it waits, and an approved payment can't be
   made through the only route. **B:** plan a release path with M6-02 before or with the MCP
   gateway: an approval **bound to the exact argument bytes, the tool and the agent, usable
   once**, and consumed by the next identical call. B is what makes an approval useful where a
   tenant escalates money calls, and a larger build with its own surface.
8. **Decided: one MCP gateway for all tenants**, in the project owner's words: "Gateway by
   design should only be one. Tenancy isolation by rate limiting or other mechanism may be
   considered." There are no per-tenant deployments. **The consequence, stated plainly: a
   takeover of any one copy reaches every tenant's traffic, and with secrets mounted in it every
   tenant's credentials at rest, until they are rotated, which with question 2 A is the operator's
   for every tenant.** The per-tenant directories and allow-lists don't limit a takeover, since the
   process enforces them. The isolation section says what each part protects against, and
   question 9 is the choice it raises.
9. **Decided: A.** **Where do the credentials live?** **A (proposed): a separate credential
   broker** holds the values and releases one only against a release context, at most 60 s, for
   that tenant, agent and tool server, plus the MCP gateway's own assertion; short-lived tokens
   where the tool server issues them. A takeover then gets live traffic, **the tokens cached in
   the last 5 to 15 minutes**, the credentials released during it, and for each live agent
   **the credentials of the tool servers bound in its explicit tool list** (question 10), with a
   log of which, not every tenant's at rest. **Cost: one more service on every call's path
   (several stateless copies); a second signed context at the issuer, a new database grant for it
   and a derived tool-list table; an administrator release path for discovery (the Admin API as
   a third caller of the issuer, an internal discovery route, a third kind of signed context);
   one or two more internal round trips a call (unmeasured); egress and hostile input in the
   broker for `oauth_client_ref` (token fetches, with the tenant's secret); in the first version
   every release is a static bearer, so a takeover leaks every active agent's bearer until it is
   rotated, and the short-lived benefit comes only with step 5 and only for tool servers that
   issue tokens; recovery includes rotating the MCP gateway's own key at the issuer and the
   broker; and a service that holds every tenant's credentials at rest, smaller than the MCP
   gateway but still a target.** Question 2 doesn't change: names only, and the operator still
   places and rotates the values, now in the broker's source. **B: secrets mounted in the MCP
   gateway**, a per-tenant directory each. **Cost: one copy's takeover exposes every tenant's
   credentials at rest, and every one is rotated by the operator;** in return, no new service, no
   new signing path, no extra round trip.
10. **Decided: A.** **Is an explicit tool list required to use the MCP gateway?** **A
    (proposed): yes.** The MCP gateway serves and releases only tools in the agent's effective
    list. **Cost: setting a list becomes an onboarding step, and every new tool needs a list
    change, which is a publish (with a second person where a tenant needs two); and the default
    differs from the guard's** (no list means every registered tool there, and none here), which
    the docs must explain. **B: the guard's default.** A tenant with no list gets every bound tool
    through the MCP gateway. **Cost: under question 9 A, one live agent token in a takeover
    reaches every bound tool server of that tenant, and every agent is served every bound tool,
    so the narrowing does nothing for that tenant.**
