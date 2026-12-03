# M6-04 step 4 · A payee the user named (as built)

The fourth step of the [run-risk design](m6-04-run-risk-design.md), as
[settled before it was built](m6-04-payee-named-design.md): a limit that holds a money call to a
payee **the user never named**, the mark that says what the user typed, and the tenant's list of
known payees. **Off until a tenant sets the limit.** It makes no extra provider call.

**What this is, and isn't:**

- **It holds a payment, it doesn't read an injection.** A forged edit to a scheduled payment, or
  an injected payment, names a payee the user never typed. The rule holds that call whatever the
  injection says. It can't tell a good payee from a bad one the user did type.
- **Only an IBAN can be named.** A payee written as a name is always taken as not named. See
  [when a payee matches](#when-a-payee-matches).
- **It needs a run,** so it needs [the run store](m6-04-run-store.md) and a host that [starts
  runs](m8-04-run-start.md). Without one, a money call under a limit over a run is held as for any
  of them (`run__state`).
- **Tested offline only,** with the fake model, Postgres and a local Valkey. Its effect on latency
  **hasn't been measured**, and neither have its holds on real traffic: run it in `log` first.
- **It doesn't replace the control in the payment tool.**

## 1. Set the limit

In the bundle's `run_limits` (schema version 2), beside [the others](m6-04-run-store.md#2-set-the-limits):

```json
{"schema_version": 2,
 "run_limits": {"payee_not_named_by_user": {"mode": "log", "action": "escalate"}}}
```

| | |
|---|---|
| `mode` | `log` or `enforce`. **Required, no default.** A logged hit changes no decision and names what it would have done (`would_be`) |
| `action` | `escalate` or `block`. A `block` makes no model call. An `escalate` leaves the model to run, and the more severe result wins |
| Rule | `run__payee_not_named_by_user`. A money call that names a payee **hits** unless the run, or the tenant's list, names the payee; and always where the payee isn't shaped like an IBAN. A call that names no payee (an edit of a date) doesn't |

A profile may add it to its own `run_limits`. It **can't replace the tenant's**: it isn't among
the limits `loosens` may replace. The [finance pack](../packs/finance/README.md) suggests
`escalate`, after a `log` trial, and sets nothing.

## 2. Say what the user typed

An allowed `input` check names the IBAN-shaped payees in its text, in its run, **only if the
runtime says the check is the user's own message**:

| Where | How |
|---|---|
| HTTP | `typed_by_user: true` in the body of `POST /v1/check`, on an `input` check. At any other guard point, or a value that isn't `true` or `false`, it is a `400` |
| SDK | `typed_by_user=True` on `Guard.check`, `start_input_guard`, `plan_with_input_guard` and `check_with_retry`. On any guard point but `input` it raises. **`check_source` never sets it**, so an upload, a memory or retrieved history can't name a payee. A `GuardContext` doesn't carry it, so a context reused for an upload can't leak it |
| MCP | the `_meta` key `mute-guardrails/typed_by_user`, `true`, on `mute_check_input` only, taken by a `host-only` server. **A `model` server refuses it**, like every Mute key |

- **The host sends it only for what the user typed.** A message that also carries a pasted document
  is the host's to split. The engine takes the host's word, and text pasted from a scam message
  counts as typed.
- **It is believed only for a run.** The names live in a run's state, and a run exists only for a
  host-only agent (the issuer refuses a run handle to a model agent). A mark with no run in the
  verified context is answered as usual and **names nothing**; so does one that carries another
  agent's run id.
- **Written after the decision, only on `allow`,** and only for a tenant with the limit (its own
  or a profile's): any other message costs nothing. A held, escalated, failed or cancelled input
  names nothing, and a name that can't be written leaves its payee unnamed (the call is held).
- **A person's approval names one:** an escalated money call that a reviewer allows names its
  payee in the run, if it is shaped like an IBAN (and the tenant had the limit when it was
  reserved): a payee that is no IBAN takes no room under the cap.
- **At most 256 names a run;** the rest aren't kept. Kept as **keyed hashes** with the run's
  other payees: no text.

## When a payee matches

**What is found in a message.** IBAN-shaped, ASCII text, written compactly (named if it is the
country's registered length, any IBAN length where the country isn't known to the code) or in
groups cut however the user cut them: the groups after the first are taken in one at a time and
the account is named **where they reach the country's length exactly**, so a word after it
(`for rent`, `to Bob`) is left out (for a country the code knows) and an irregular grouping names
the whole account.
Where the country isn't known, every point that could end an IBAN is named. A wrong entry in the
length table only costs a hold.

- **A word after an account is left out only for a country the code knows** (the registry's, as
  of this build; the table is in `guard/named_payees.py`). For any other, every point that could
  end an IBAN is named, so a second, longer text that no payee will be is named too.
- **At most 12 groups after the first.** An account typed in more (one character each, say) is
  not found, and its call is held.
- **Only whole characters.** NFKC turns a few characters into several (`Ŀ` into `L` and a middle
  dot, about 87 of them), so a run that starts or ends inside what one typed character became is
  not found: `9268 1Ŀ` names nothing, and neither does a mark that combines with the last
  character.

**Only when the call's payee and what names it are IBANs, and the same account.** An IBAN has one
standard written form, so these match: any case, any spacing, a non-breaking space, full-width
forms. **Only ASCII is folded to an IBAN:** upper-casing turns a few other characters into ASCII
(the German sharp s into `SS`, a dotless i into `I`), and text holding one is never an IBAN. These
**don't** match, and each is a test, those three included: a letter of another script drawn like a Latin one, a
character from another block, `O` for `0`, `l` for `1`, a zero-width character inside, a changed
or added last character. NFKC folds compatibility forms and not look-alikes across scripts.

**A name never matches,** whoever supplied it. Case, spacing and NFKC could make different
strings equal, and what a payment tool takes as one payee isn't defined by any standard. A tenant
whose payment tool pays by name runs the limit in `log`, or leaves it off. Matching a name
exactly, with no folding, would need a run to keep the call's own text beside its hash, which it
doesn't.

## 3. The tenant's list of known payees

A list of **IBAN-shaped** payees that count as named in every run of the tenant, written by
administrators, kept outside the agent. **It is the tenant's: it names a payee for every user of
the tenant**, so it fits the tenant's standing payees. A list for one end user waits for the
end-user id of [step 5](m6-04-run-risk-design.md#if-it-is-built).

| Route | Role | |
|---|---|---|
| `GET …/guardrails/known-payees` | viewer | `{"items": [...]}`: `id`, `hint` (the last four characters), `label`, `status` (`pending`, `active` or `expired`), **`counts`** (active, and under the key this deployment holds: false for an entry of another key), who added and approved them, when. **Never the payee or its hash.** Unpaged, bounded by the 1,000 entries and the pending ones that lapsed; one that lapsed more than 7 days ago isn't listed, and the next add deletes it |
| `POST …/known-payees` | guardrail_admin | `{"payee", "label"?}` → `201` |
| `POST …/known-payees/{id}/approve` | guardrail_admin | the second person. **Body `{"payee"}`: the account, typed again from the approver's own records** |
| `DELETE …/known-payees/{id}` | guardrail_admin | removes an entry, or withdraws a pending one |

- **Where publishing takes two people** ([M5-02](m5-02-two-person-approval.md)), **adding is a
  loosening:** the entry is `pending` for 72 hours and counts for nothing until **another human**
  with `guardrail_admin` approves it: not the adder (`403 self_approval`), not a platform operator,
  not a service account. A service account can't add there. **A removal takes one person**, always.
  The database refuses a self-approval too. On a tenant that takes one person an add is active at
  once, a service account's included.
- **The approver types the payee.** The entry shows them only its last four characters and its
  label, which an admin could match to an account of their own. The approval goes through only if
  the payee they type, written as a run writes it (case and spacing don't matter), hashes to the
  entry's. **A mismatch, or text that isn't an IBAN, is `409 known_payee_mismatch`, is written to
  the trail with the hint only, and leaves the entry waiting.** A self-approval, an operator and a
  service account are refused before the payee is looked at, and leave no such row.
- **Refusals:** `422 known_payees.payee_not_an_iban` for a payee that isn't shaped like an IBAN
  once written as a run writes it; `409 already_listed` (any writing of one IBAN); `409
  known_payees_full` (1,000 entries, active and not yet lapsed pending together); `409
  known_payee_expired`, `known_payee_not_pending`, `known_payee_mismatch`; `404
  known_payee_not_found`; and `503
  known_payees_unavailable` where the deployment has no payee key.
- **The key.** The list is hashed under **`GUARDRAIL_RUN_PAYEE_KEY`** (at least 32 bytes), the key
  the run store hashes payees under, **in every mode, `memory` included**. The Admin API and every
  copy that serves checks hold the same one. Each entry keeps a short check of its key: **a copy
  that holds another key ignores the entry, and logs nothing; the list shows it** (`counts` is
  false). Changing the key empties the list in effect: add the entries again.
- **The audit:** every add, approval, refused approval and removal is a row of an append-only trail, with the actor,
  the entry and its hint. **Never the payee or its hash.** Offboarding deletes the entries and
  keeps the trail.
- **At a check** the engine reads the tenant's active hashes through a cache of **15 seconds**
  (5 seconds after a read that failed). An Admin API in the same process tells the cache at once.
  **A list that can't be read is empty**, which holds more; it is logged. Nothing is read for a
  tenant without the limit.

## What it doesn't see

- **A payee the user typed that an attacker also chose,** such as one pasted from a scam message.
- **A payee that isn't IBAN-shaped:** a name, a phone number, a card or a wallet address.
- **Another user's saved payee** on the tenant's list: it names the payee for everyone.
- **A host that marks more than the user's own message as typed.**
- **Money moved by a tool with no money map,** as for every limit here.
- **A change that names no payee** (a date, a repeat count).

## Deploying it

- Apply migrations `071_known_payees.sql`, `072_known_payee_grants.sql` and
  `073_known_payee_operator_policies.sql` (the last two by `apply_app_role_grants` and
  `apply_operator_policy`), and re-apply `043_offboarding.sql`, which now knows the new table.
- **An older replica can't read a bundle with the new limit:** it fails closed
  (`policy_unavailable`) for that tenant. Publish it after every replica is updated.
- **An older host-only MCP server refuses the new `_meta` key,** and an older guard service
  answers `400` to the new body member: nothing is sent, and no payee is named. Update the guard
  service first.
- Set `GUARDRAIL_RUN_PAYEE_KEY` on the Admin API and on every copy that serves checks before the
  first entry is written.

## Cost per check

No extra provider call; an `escalate` leaves the model's call as it was and a `block` saves it.

| | |
|---|---|
| A typed, allowed `input` of a tenant with the limit | one scan of at most 100,000 characters, and one read and one write of the run state **only if it found a payee not yet named** |
| Any other `input`, or a tenant without the limit | nothing |
| A money call | a lookup in the run's names and one in the tenant's set; no extra round trip to the run store |
| The list | one query per tenant per copy every 15 seconds, only for a tenant with the limit |

These are counts of operations; nothing was timed.

## Tests

| File | What it shows |
|---|---|
| `tests/guard/test_m6_04_payee_named.py` | what is found in a message, the limit through the Guard Service, what counts as typed, an approval naming a payee, look-alikes, planting a name, and the tenant's list read at a check |
| `tests/service/test_m6_04_typed_by_user.py` | the mark over the HTTP contract, the SDK and the MCP tools |
| `tests/store/test_m6_04_known_payees.py` | the list in memory and on Postgres: two people, the lapse, the limits, the trail, the cache, and what the database itself refuses |
| `tests/engine/test_m6_04_known_payees_wiring.py` | the engine with and without the key, and the routes over HTTP |
| `tests/policy/test_m6_04_run_limits_compile.py`, `tests/policy/test_m8_06_agent_profiles_compile.py` | the limit's schema, its compiled flags, and that an added limit is never milder |
