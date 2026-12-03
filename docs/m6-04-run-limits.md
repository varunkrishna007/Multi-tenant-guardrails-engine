# M6-04 step 1 · Money limits on tool calls (as built)

The first step of the [run-risk design](m6-04-run-risk-design.md): limits on a single
money-moving tool call, which need no run state. **Every limit is off until a tenant sets one.**
It makes no extra provider call.

**This page is the limits on one call.** Totals and counts over a run are [step
2](m6-04-run-store.md), which needs a deployment that keeps run state. "A payee the user didn't
type" is [step 4](m6-04-payee-named.md). And **the limits see only tools that have a money map**
(below).

## 1. Say which arguments carry money: the tool's money map

In the tool registry, `PUT /v1/tenants/{tid}/guardrails/tools/{name}` takes an optional
`money` object:

```json
{"description": "Changes a scheduled payment.",
 "money": {"effect": "payment_change", "amount": "amount", "currency": "EUR",
           "payee": "recipient", "ignored": ["id", "date", "subject", "recurring"]}}
```

| Member | Meaning |
|---|---|
| `effect` | `payment`, which needs `amount` and `payee`; or `payment_change`, an edit of an existing payment, which maps either or both |
| `amount`, `payee` | the names of the arguments that carry them (top-level arguments only) |
| `currency` or `currency_argument` | the tool's one currency, or the argument that names it. Three capital letters |
| `ignored` | **every other argument a call may carry** (at most 50). A call with an argument that is neither mapped nor ignored can't be read |

- **A `PUT` without `money` keeps the map.** `"money": null` removes it. A read-only tool has
  none.
- The map is configuration. It is never sent to the model and isn't screened.
- Each class A row of the tool trail carries the map the change leaves in force, or proposes.

### Changing a map where publishing needs two people

A looser map is a looser limit: ignoring one more argument can hide an amount. So for a tenant
whose publishes need a second person ([M5-02](m5-02-two-person-approval.md): a regulated tier,
or the opt-in):

| Change | What happens |
|---|---|
| A tool's **first** map | applies at once: it only tightens |
| **Changing or removing** an accepted tool's map | held (`hold_reason` `money_map`). The map in force stays until **another administrator** approves it at the tool's review route (not the submitter, not a platform operator) |
| **Deleting** a mapped tool | refused (`409 money_map_needs_approval`): remove the map first, so that deleting and registering again can't get round the second person |

A `PUT` that also edits the description is held or accepted as one edit.

**A review names the map.** The description's hash doesn't change with the map, so a review of a
held edit that changes the map, or of a new tool that has one, also sends `money_hash` (shown
with the tool and with its held edit). Without it, or with another map's, it is
`409 money_map_changed`. While a new tool is held, only its submitter can change its map.

**Approving a change or removal of the map in force takes the same second person as loosening a
threshold:** someone other than the submitter who holds `guardrail_admin`, and who also holds
the role the tool review route asks for (`guardrail_reviewer`). Anyone holding only
`guardrail_reviewer` gets `403 admin_required`. A platform operator is still refused, and so
is a service account (`403 service_account_approval`), as for a publish approval. Every
other tool review keeps its roles: a new tool, a tool's first map, and a held edit that leaves
the map in force need only the review route's role. Rejecting a held change needs only that role
too, since it leaves the map in force.

## 2. Set limits: `run_limits`, bundle schema version 2

```json
{"schema_version": 2,
 "run_limits": {
   "amount_per_call": {"mode": "log",
                       "currencies": {"EUR": {"escalate_above": 1000, "block_above": 10000}}},
   "payee_change": {"mode": "log", "action": "escalate"}}}
```

| Limit | Rule it hits | When |
|---|---|---|
| `amount_per_call` | `run__amount_per_call` | one call's amount is **over** a line: `escalate_above`, `block_above` or both. Numbers, not text, over 0, at most 1e15, at most 8 decimal places, and **at most 15 significant digits**: a line with more is refused when the bundle text is read, because a number with more digits can't be held exactly as written (`999999999999999.99` would become `1e15`). Compared exactly |
| | `run__currency` | the call's currency has no line. `unlisted_currency` says `block` (the default) or `escalate`. Amounts are never converted |
| `payee_change` | `run__payee_change` | a `payment_change` call names a payee. `action` is `escalate` or `block` |
| any limit | `run__unreadable` | a call to a mapped tool can't be read in full (below) |

- **`mode` is required on each limit: `log` or `enforce`.** There is no default, so nothing is
  enforced, or quietly left unenforced, by leaving it out.
- **`log` changes no decision.** Each hit is recorded in the verdict and the audit record with
  action `log`, and the hit also names what it would have done (`would_be`: `escalate` or
  `block`). For the amount line, that says which of the two lines the call crossed. Run a limit
  in `log` first. `would_be` appears only on logged hits, and like every hit it holds ids and
  actions only, with no amount and no payee.
- **`run__unreadable` blocks while any limit is enforced**, since an enforced limit can't judge
  the call. While every limit only logs, it is only logged. It can't be set to escalate.
- A version 1 bundle reads, hashes and compiles exactly as before, and is refused if it has
  `run_limits`. A policy without limits compiles to the same bytes as before.
- Packs and the floor can't set limits.

**Loosening a limit takes what loosening a threshold takes.** The limits are part of the bundle,
so a change goes through a draft and a publish, with the two-person approval where the tenant
needs it, the class A diff, versions and rollback (one person, and the administrators are told).
A shadow candidate's limits are judged on its own side and never act.

## 3. At the check

At `tool_call` only (`plan` runs nothing), after the argument schema, the allow-list and the
tool-mismatch check:

- **The tool is the check's `tool`**, the one the runtime will execute.
- **Reading:** the content must be strict JSON with exactly one of `arguments` and `args`, no
  duplicate keys and no `NaN`. Every argument is mapped or ignored. The currency is three
  capital letters. An amount is a positive JSON number within the bounds (`"100"` as text isn't
  one). A payee is non-blank text. A `payment` has both.
- **With no `tool` on the check** while the tenant maps any tool, nothing says the call moves no
  money: it is unreadable.
- **A `block` makes no model call. An `escalate` leaves the model to run**, and the more severe
  result wins. A limit never makes a decision less strict.
- A hit is a rule id and an action (and `would_be` on a logged hit), with kind `run_limit` and
  layer `tenant`. **Never an amount, a payee or an argument.** The limits compare no payee and
  keep none.

## What it doesn't see

- **A tool with no map, and a tool the registry doesn't know.** Their calls aren't limited, and
  nothing says so on the check. **Map every tool that can move money.** The design's rule that,
  with limits on, each tool not marked read-only must declare a map or say it moves no money
  isn't built.
- A bundle with limits in a tenant with no mapped tool limits nothing. The compiler doesn't warn.
- A change that names no payee and a modest amount (a new date, a repeat count).
- Many calls under the line: that takes [the limits over a run](m6-04-run-store.md).
- Money moved by a general tool, such as a shell or an HTTP client.

It doesn't replace the control in the payment tool: a credential the tool itself checks, bound
to the amount and the payee.

## Deploying it

- Apply migration `057_tool_money_map.sql` before the new code.
- An older replica can't read a version 2 bundle: it fails closed (`policy_unavailable`) for
  that tenant. Publish version 2 only after every replica is updated. Older replicas also ignore
  tool maps. A logged hit's audit record is version 8, so an older replica can't read it.
- **Make no tool deletes, and no other tool-registry changes, until every replica is updated.**
  An older replica doesn't know a tool has a map, so it deletes a mapped tool without the
  `409`, which would get round the second person.

## Tests

`tests/policy/test_m6_04_run_limits_compile.py` (schema and compiler),
`tests/guard/test_m6_04_run_limits.py` (checks with the fake model, including that the engine
reads calls as the design's prototype does), `tests/admin/test_m6_04_money_maps.py` (the
registry and its second person), and a Postgres round trip in
`tests/store/test_store_postgres_lifecycle.py` (needs a database).

Run over the AgentDojo banking calls the design replayed, with a 5,000 line and the payee-change
limit, the engine hits the same rules the prototype did: the amount line on 64 of the 160
injected money calls, and the payee change on all 16 injected edits and on 1 of the 11
legitimate calls. That was a one-off offline run over the rows, which aren't in this
repository. The design says what those figures can and can't show.
