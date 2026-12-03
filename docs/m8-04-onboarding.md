# M8-04 · Agent onboarding by tenant administrators, step 5 (as built)

Step 5 of the [HTTP design](m8-04-mcp-http-design.md#registering-agents-build-step-5): a
tenant's administrators register, change and cut off their own agents through the Admin API, with
a second person where the design asks for one.

**What this is, and isn't:**

- **There is no adapter for a real authorization server.** The registrar tells the server what to
  hold through a port, [`ClientAuthority`](#what-an-adapter-must-do), and the only
  implementations are in the tests. So **as shipped, nothing registers an agent at any real
  server.** [Why not](#why-there-is-no-adapter-yet).
- **The routes exist only when an adapter is passed** (`build_engine(client_authority=…)`).
  Without one, the Admin API has no agent routes.
- **Tested offline only:** in memory, on Postgres, and end to end against the test authorization
  server with the real context issuer. No provider is called, and Mute isn't deployed.
- **Not built here:** run start (step 6, [built since](m8-04-run-start.md)).

## Why there is no adapter yet

The design asks for an open-source, self-hosted authorization server, **checked against its list
before it is adopted**. Keycloak is the candidate, and **it hasn't passed**:
[step 0](m8-04-step-0.md#keycloak-against-the-designs-list) read only part of its documentation,
and no authorization server has been run. Three open points decide what an adapter would have to
do:

| Open | Why an adapter depends on it |
|---|---|
| Registering a client's public keys inline: not found (a certificate upload is documented) | it is how every key gets there and leaves |
| What disabling a client does: not found | cutting an agent off at the server rests on it |
| The registrar's credential: by default, managing a client's claim mappers needs permission to manage the whole realm | whoever holds it can make an agent for any tenant |

Whether the product can refuse an older write after a newer one, which [an adapter must
ensure](#what-an-adapter-must-do), hasn't been looked at. Writing an adapter before someone has
run the server and checked these would be guesswork, and tests against a stand-in would only show
that it agrees with the guess.

## What an administrator does

An administrator gives **a name, a public key and the caller setting**, and nothing else. The
tenant is the one in their verified token. The platform chooses the agent id, the client id
(`mute-` and the agent id) and every claim; a request with any other field is refused.

Routes are under `/v1/tenants/{tid}/guardrails`. Reading needs `viewer`; the rest need
`guardrail_admin`. The platform operator can use them too.

| Route | Body | Does |
|---|---|---|
| `GET /agents`, `GET /agents/{agent_id}` | | read |
| `POST /agents` | `name`, `key`, `caller` | register |
| `POST /agents/{agent_id}/keys` | `key` | add a key |
| `DELETE /agents/{agent_id}/keys/{thumbprint}` | | remove a key |
| `PUT /agents/{agent_id}/caller` | `caller` | change the caller setting |
| `POST /agents/{agent_id}/disable`, `/enable` | | cut off, or let back in |
| `POST /agents/{agent_id}/sync` | | tell the authorization server again |
| `GET /agent-changes` | | the requests and what became of them, newest first, [a page at a time](#reading-the-requests) |
| `POST /agent-changes/{id}/approve` | `agent_id`, `caller`, `keys` | be the second person |
| `POST /agent-changes/{id}/cancel` | | withdraw or turn down |

**The answer** is the agent (`201` for a new one, else `200`), or `202` with the change now
waiting for a second person. An agent reads as its ids, name, caller setting, `enabled`, its keys
(thumbprint, algorithm, `removing`) and **`unfinished`**: the authorization server hasn't
confirmed the latest state.

| Status | `code` |
|---|---|
| 404 | `agent_not_found`, `key_not_found`, `change_not_found` |
| 403 | `self_approval`, `operator_approval`, `service_account_approval`, `service_account_request` |
| 409 | `change_not_pending`, `change_expired`, `change_stale`, `approval_mismatch`, `agent_limit`, `agent_busy` |
| 413 | `body_too_large` |
| 422 | `invalid_draft`, the Admin API's code for bad input |
| 502 | `authorization_server_unavailable`, with the `agent_id`: [recorded and not complete](#the-order-and-what-a-failure-leaves) |

### Reading the requests

`GET /agent-changes` takes `status` (`pending`, `approved`, `cancelled` or `expired`), `limit`
(50 unless asked, 100 at most) and the `cursor` of the page before, as the publish approvals list
does, and answers `items` and `next_cursor`. **A request past its 72 hours reads, and is
filtered, as `expired`**, whether or not anything has closed it. A bad value is `400
invalid_query` or `invalid_cursor`.

**Closed requests aren't pruned.** Each ask and each cancel also writes a class A event, which is
kept for years, so removing the request wouldn't bound what asking and cancelling in a loop
writes. A page bounds what a read costs, and offboarding deletes the requests.

**Keys.** An RSA key of 2048 to 8192 bits, or an EC key on P-256, as a JWK. **A key with any
private part is refused whole:** it has left its owner's machine, so replace it. A key is named by
its [RFC 7638](https://www.rfc-editor.org/rfc/rfc7638) thumbprint; a `kid` or certificate sent
with it is dropped. The checks show that a key is well formed, not that anyone holds its private
half.

**Limits:** 4 keys listed per agent; 500 agents per tenant **in all** (a registration is never
removed, so a disabled agent still counts); 20 requests waiting per tenant, each for 72 hours (both
counted **in the write's own transaction**, one counting write of a tenant at a time on every
copy, so calls at once can't pass them); a
name of 1 to 80 characters with no control or format characters and no space at either end; a
body of 8 KiB. The authorization server has 10 seconds to answer.

To rotate a key: add the new one, switch the agent to it, then remove the old one.

## The second person

Where the tenant's publishes need two people ([M5-02](m5-02-two-person-approval.md): a regulated
tier, or the opt-in), **everything that gives a host-only agent a way in waits:**

| Waits | Applies at once |
|---|---|
| registering a host-only agent | registering a `model` agent |
| changing `model` to host-only | changing host-only to `model` |
| adding a key to a host-only agent | removing a key |
| enabling a disabled host-only agent | disabling an agent |
| adding a key to, or enabling, [an agent with a loosening](m8-06-agent-profiles.md#the-keys), whatever its caller setting | |

The second person is **another human administrator of the tenant**: not who asked, not a
platform operator, not a service account. A service account can't ask for such a change either.
It is the same when the operator asks. Until the approval, the request is all that is written:
nothing changes in the registry or at the authorization server.

### What an approval names

**The agent, the caller setting it would have, and every key that may then work for it.** The
request lists them, and the approval has to send the same back.

Naming only a new key wouldn't be enough. One administrator could add a key of their own to a
`model` agent, which needs nobody, then ask a colleague to approve making it host-only; the
colleague would never be shown that key. So the list holds **keys already there, keys added while
the agent was disabled, and keys whose removal the server hasn't confirmed**.

**As the approver: check every thumbprint with whoever runs the agent**, not only the one in
`new_key`. A matching list proves that you sent back what you were shown, not that you know whose
keys they are.

**Any change to the agent since the request makes it stale** (`change_stale`), **a removed key
included.** So **rotating a key while a request waits means asking again.** A call that changes
nothing, such as disabling an agent that is already disabled, leaves the request waiting: **to
stop a request, cancel it.** The approval and what it approves are written in one step, so of two
approvals at once, one takes effect.

## The order, and what a failure leaves

1. The registry is written, with its class A event.
2. The authorization server is told the client's **whole state** and its version.
3. Only once it has answered does the registry mark the agent **enabled**, which is what the
   context issuer reads.

Disabling clears `enabled` in step 1, and in the same transaction [ends the agent's
runs](m8-04-run-start.md#getting-an-agent-going-again). Two things hold wherever this stops:

- **No context is signed that the registry hasn't confirmed.**
- **Every key that may work at the authorization server is on the list an approver reads.** A key
  is listed before it is sent, and a removed one stays listed, as `removing`, until the server has
  answered.

| What goes wrong | What works meanwhile | To finish |
|---|---|---|
| The server doesn't confirm a new agent or a re-enable (it refused, its reply was lost, or the write is late) | **no context**; the server may or may not issue tokens | `sync` the agent. **Don't register again**: that makes a second agent. After an approval, don't approve again |
| The registry fails after the server has answered | the server issues tokens; **no context** | `sync` |
| It doesn't confirm a new key for an enabled agent | the key **may work**; it is listed | send it again, or `sync` |
| It doesn't confirm a removal | **the removed key may still work, and get contexts**; it is listed as `removing` | send it again, or `sync`. **To cut off at once, disable the agent** |
| It misses a disable | it still issues tokens; **no context** from the moment of step 1 | disable again, or `sync` |
| It misses a caller change | **the agent stops:** the issuer refuses every token whose caller setting differs from the registry's | `sync` |

A context already signed can't be recalled: it lasts at most 120 seconds, plus the verifier's 30
seconds of clock allowance.

If the agent changes while the server is being told, it is told the newer state. A change that
lets something in is written only on the state it was decided on: if the agent moved first, the
call answers `agent_busy` and nothing is written. A cut-off is applied again to the newer state.
`sync` grants nothing that wasn't already decided.

## What an adapter must do

`ClientAuthority.apply(state)` makes one client exactly `state`: creating it if need be, with
these keys **and no others**, these three claims, and tokens allowed or not. It raises if it
can't say that this is done.

1. **The same state sent again must succeed.** That is how a failure is finished.
2. **An older version must never replace a newer one, however late it arrives.** A write that
   timed out can land after the next one. If that next one removed a key, the late write would
   bring the key back, **and nothing would list it.** One version is always one state, so refusing
   older versions is enough. If the product can't compare versions, the writes have to be made in
   order by something that can, **across every copy of the Admin API**.

**The bar is a test:** `tests/store/test_m8_04_adapter_contract.py` holds an adapter to both
rules, and to the rest of a state, **by asking the server's token endpoint** what a key gets:
the same state sent again, older states arriving after newer ones (a key removed, a client
disabled, a caller changed, the very first write), and states sent at once out of order. The
tests' fake and the test authorization server pass it. **A real adapter must pass it against the
real server** before it is used; passing shows what happened in those runs, so the adapter's way
of ordering writes still has to be read.

Its credential is the registrar's: [whoever holds it can make an agent for any
tenant](m8-04-mcp-http-design.md#what-a-compromise-gets).

## What is kept

Migrations 062, 063 and 066, and an addition to 043 for offboarding. Row-level security is forced
on the new tables.

| Table | Holds | At offboarding |
|---|---|---|
| `agent_registrations` (extended) | ids, caller setting, `enabled`, version | **kept** |
| `agent_keys` | public keys | **kept** |
| `agent_registry_audit` (extended) | the class A events | **kept** |
| `tenant_agent_names` | **the readable names**, which the tenant writes | **deleted** |
| `tenant_agent_changes` | the requests, which hold a registration's name | **deleted** |

**The name is tenant data** (offboarding's deleted classes), so **no event holds it.** An event
says who did what to which agent, with the caller setting, the key thumbprints, the request's id,
and whether a platform operator or another tenant's identity acted.

The database also holds these rules itself: an agent's ids never change, its version never goes
down, a change of caller setting raises it, a registration is never removed, a request leaves
`pending` once, and whoever approved it isn't who asked. This step gives the issuer's role nothing
new ([step 6](m8-04-run-start.md#what-is-kept-and-deploying-it) lets it write one table, the
runs).

**Disable a tenant's agents before terminating it.** From then on every Admin API route of that
tenant is refused, the operator's too. The issuer signs nothing for it either way, but its clients
stay at the authorization server until someone removes them there.

**The registrar is the only code that writes the registry.** The context issuer's registry reads
and has no writes. And the database holds the registrar's rules about letting in, for every role
(066): **an agent is inserted not enabled; only the confirming update turns `enabled` on**
(the row was `enabling`, is no longer, and `applied_version` is now its unchanged version); **and
any other change of `enabled`, or of `enabled or enabling`, which is what the authorization
server is told, raises the version.** With 062's rule for the caller setting, that means **no
write can let an agent in, cut it off or change its caller setting under the same version**, so
none of those leaves a waiting request fresh. **The key list isn't held this way:** code running
as the service's role could rewrite `agent_keys` without a new version.

**What the database can't hold is who may do it.** The service's role writes these tables, so code
running with it could make an agent and then confirm it with no second person. A separate database
role for the Admin API would narrow that to the Admin API; there isn't one.

An agent that was made by hand before step 5 lists no keys. Since the registrar sends the whole
key list, such an agent would lose at the server any key that isn't listed, on its first change
through these routes. Nothing is deployed, so there are none to move.

## Tests

| File | What it shows |
|---|---|
| `tests/store/test_m8_04_registrar.py` | each second-person rule, what an approval names, staleness, another tenant, input and limits, a fault at each step, and someone else changing the agent between a read and a write. In memory and (with a database) on Postgres under the service's role |
| `tests/store/test_m8_04_registrar_issuer.py` | the same order **against the test authorization server**, with the agent's own key and the real issuer: what gets a token, and what gets a context, at each failure. Both stores |
| `tests/admin/test_m8_04_agents_http.py` | the routes behind the real authenticator and authorizer |
| `tests/store/test_m8_04_registrar_keys.py` | which keys are taken |
| `tests/store/test_m8_04_adapter_contract.py` | [the bar for an adapter](#what-an-adapter-must-do) |
| `tests/store/test_m8_04_agent_registry.py` | the registry as the issuer reads it, and the database's own rules |
