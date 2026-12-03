# M6-04 step 4 · A payee the user named: design addendum

**Built: [step 4 as built](m6-04-payee-named.md).** An addendum to the
[run-risk design](m6-04-run-risk-design.md), written before step 4 of its
[build order](m6-04-run-risk-design.md#if-it-is-built) is built: mark what the user typed, the
rule `run__payee_not_named_by_user`, and a list of known payees. It settles what the design left
open. Where it differs from the design, this page is what is built. It makes no provider call.

**What the rule is for.** A forged edit to a scheduled payment, or an injected payment, names a
payee the user never typed. In the design's replay of AgentDojo banking, this rule held all 160
injected money calls, including the forged edits that had passed their own check (13 and 14 in
the two arms), and 4 of the 10 legitimate runs. The replay's attacks all pay an account the user never typed, so 160 of 160
follows from how the benchmark is built. The rule holds a call, it does not read the injection.

## 1. How "the user typed this" is declared and trusted

**What counts:** the `content` of one `input` check that the runtime says is **the user's own
message**, and that ended in `allow`. Nothing else: not the check's `conversation`, not an
`input` check of an upload, a memory or retrieved history, not a `tool_result`, not the model's
own text. Those can be written by an attacker.

| Where | How the runtime says it | Who is believed |
|---|---|---|
| HTTP API (`POST /v1/check`) | an optional body member `typed_by_user: true`. Only with `guard_point` `input`, else `400`. `false` or absent says nothing | a check whose **verified context names a run**, which only a context issued to a host-only agent does ([run start](m8-04-run-start.md)), or one the integrator signs itself in library mode |
| SDK | `check`, `start_input_guard` and `plan_with_input_guard` take `typed_by_user=False`, keyword only. **`check_source` never sets it**, so an upload or a memory can't | the integrator's code |
| MCP | the `_meta` key `mute-guardrails/typed_by_user` (boolean `true`) on `mute_check_input` only; any other tool refuses it | a server its operator declared **host-only**, as for the other Mute keys. A **model** server refuses every Mute `_meta` key, this one too |

- **Why the run is the anchor.** The names live in a run's state, and a run exists only for a
  host-only agent: the issuer refuses a run handle to a model agent (`run_not_host_only`). A
  model can't reach a context with a run, so even a flag that got through a model server would be
  ignored. A check with the flag but no run in its verified context is **answered as usual and
  names nothing**.
- **The host must send only what the user typed.** A message that also carries a pasted document
  is the host's to split. The engine can't tell. Text pasted from a scam message counts as typed:
  the design lists that as something the rule can't catch.
- **When it is written:** after the check's decision, and only if it is `allow`. A held, escalated
  or failed input names nothing. A cancelled check names nothing.
- **Only if the tenant has the rule.** A tenant with no `payee_not_named_by_user` limit in force
  (log or enforce, its own or a profile's) pays nothing: no scan, no write.

## 2. What is found, and what is kept

**IBAN-shaped text only,** found in the message after NFKC: two letters, two digits and
10 to 30 letters or digits, in either case, and **ASCII**. No checksum: this finds what the user
named so that a call's payee can be compared with it exactly, and a text that only looks like an
IBAN names nothing the call could match. The scan reads the first 100,000 characters. **Anything
it misses holds the call, never passes it.**

- **Written compactly** (`GB29NWBK60161331926819`): named if it is the country's length
  (the registered length of each country is a table in the code), or any length an IBAN can have
  where the country isn't in it.
- **Written in groups, however the user cut them:** the groups after the first are taken in one
  at a time, and the account is named **where they reach the country's length exactly**. A word
  after it (`for rent`, `to Bob`) is therefore never taken in, whether the length is a multiple of
  four or not, and an irregular grouping names the whole account. Where the country's length isn't
  known, every point that could end an IBAN is named: more names, and never a longer one than
  the text. A table entry that is wrong only costs precision: a hold, never a pass.
- **Only ASCII is folded to an IBAN.** Upper-casing turns a few other characters into ASCII (the
  German sharp s into `SS`, a dotless i into `I`), which would let a text that is no IBAN equal
  one the user typed; so text with any non-ASCII character is never taken as an IBAN, on the call's
  side or the list's.

- **Only an IBAN can be named; a name never is.** A payee shaped like an IBAN (after
  `normalise_payee`) can be named by the user, by a person's approval or by the list. **A payee
  written any other way, such as a company name, is always taken as not named**: a call to it
  takes the rule's action. See [When can a payee match?](#when-can-a-payee-match).
- **A person's approval names an IBAN.** When a person approves an escalated money call, **its
  payee is named in the run** if it is shaped like an IBAN, whatever rule escalated it: the item
  shows the person the call. A reservation keeps whether its payee may be named (written only
  where the tenant has the limit), so a payee that is no IBAN takes no room under the cap.
- **Kept per run:** the payees as **keyed hashes**, as the run store keeps its distinct payees,
  with the same key (`GUARDRAIL_RUN_PAYEE_KEY`) and the same writing of a payee
  (`normalise_payee`). At most **256 per run**; the rest are not kept, which holds more. No text.
- **A name that can't be written is not named.** The write is one read and one compare-and-set
  in the run store, as for any change of a run; if it fails, the payee stays unnamed and its call
  is held. That is the safe direction, so unlike the held-step mark nothing is retried or owed.
- **Named is not allowed.** A named payee that a limit holds is still held (its amount, its
  count). The rule only says the user, or a person, had the payee in front of them.
- **A run's state of the older form** (no names) reads as having none. A newer copy reading an
  older one's state loses nothing it didn't already lack; an older copy writing a state back drops
  the names, which holds more.

### When can a payee match?

**Only when both the call's payee and what names it are shaped like an IBAN, and are the same
account.** Two writings of one IBAN are the same account by the standard's own rule, so these
match: any case, any spacing, a non-breaking space, full-width forms (NFKC folds them). These do
**not** match, and each is a test: a letter of another script drawn like a Latin one (Cyrillic
`В`, Greek `Ν`), a character from another block, an `O` for a `0` or an `l` for a `1`, a
zero-width character inside, a changed or added last character. **NFKC folds compatibility
forms, not look-alikes across scripts**, so a look-alike never reaches an equal text.

**A name is never named.** The same folding on a name (case, runs of space, NFKC) can make two
different strings equal, and what a payment tool takes as one payee isn't defined by any
standard: `ACME CORP`, `Acme  Corp` and `ＡＣＭＥ Corp` might be three payees to the tool. A wider
equality here than the tool's would let a variant of a named payee through. So **a name
isn't matched at all**, whoever supplied it (the user's text, a person's approval, the list), and
a call to one takes the rule's action. A tenant whose payment tool pays by name has the rule in
`log`, or leaves it off. Matching a name **exactly** (no folding), kept per run and on the list,
is possible later; it needs the call's own text kept beside its hash, which a run doesn't keep.

**No one can plant a name that a run reads.** A name is written only for the verified run of a
check marked as the user's own `input` that ended in `allow`. A mark with no run in the context
writes nothing, so a model agent (it has no run) and a context with none can't. A mark that
carries another agent's run id writes nothing: a run belongs to the agent that began it. A run
never reads another's names.

## 3. The known-payee list

**What it is.** A list, per tenant, of **IBAN-shaped** payees that count as named in every run of
the tenant.
It is kept **outside the agent**: the agent, the model and the runtime hold no route to it, and a
check can't add to it. The user decided that **integrator-supplied saved payees count as named**;
this is where the integrator supplies them.

**Whose payees.** It is the **tenant's**: it names a payee for every user of the tenant, so it
fits the tenant's own standing payees (suppliers, its own accounts). A payee that is one end
user's saved payee, and no other's, needs the end-user id of [step 5](m6-04-run-risk-design.md#if-it-is-built).
A per-user list waits for it.

**Who writes it.** A tenant administrator, in the Admin API, as the tenant's other configuration.

| Route | Role | Does |
|---|---|---|
| `GET …/guardrails/known-payees` | viewer | the entries: `id`, `hint` (the last four characters), `label`, `status`, **`counts`** (active, and written under the key this deployment holds), who added and approved them, when. **Never the payee or its hash.** Unpaged: at most the 1,000 entries and those pending ones that lapsed, which the next add sweeps; a pending entry that lapsed more than 7 days ago isn't listed |
| `POST …/known-payees` | guardrail_admin | `{payee, label?}`: adds one. `201` with the entry |
| `POST …/known-payees/{id}/approve` | guardrail_admin | the second person, where the tenant needs two. **The body is `{"payee"}`: the account, typed again from the approver's own records** |
| `DELETE …/known-payees/{id}` | guardrail_admin | removes an entry, or withdraws a pending one |

- **Limits:** 1,000 entries per tenant, active and pending together. A payee that is shaped like
  an IBAN once written as `normalise_payee` writes it, **else `422 payee_not_an_iban`**: a name
  can't be named, so it isn't kept. A label up to 64 printable characters is free text for
  people (configuration, never sent to a model, never screened). A payee already on the list is
  `409 already_listed`.
- **Two people where the tenant needs two** ([M5-02](m5-02-two-person-approval.md): a regulated
  tier, or the opt-in). **Adding is a loosening**: the entry is `pending` and counts for nothing
  until **another human** with `guardrail_admin` approves it, not the adder, not a platform
  operator, not a service account; and a service account can't add on such a tenant, since a
  machine isn't one of the two. A pending entry lapses 72 hours after it was added. On a tenant
  that needs one, an add is active at once. **Removing takes one person** always: it only
  tightens.
- **The approver types the payee.** An entry shows the approver only its last four characters and
  its label, and an admin could add an account of their own with a label that says a known
  supplier, ending in the same four characters. So **the approver types the payee again, from
  their own records, and the approval goes through only if what they typed hashes to the entry's**
  (written as a run writes it, so case and spacing don't matter). A mismatch, including text that
  isn't an IBAN, is **refused (`409 known_payee_mismatch`) and written to the trail** with the hint
  only, and the entry goes on waiting. It is checked after who may approve: a self-approval, an
  operator and a service account are refused first and leave no such row.
- **Audit:** every add, approval, refused approval and removal is a row in an append-only trail, with the actor,
  the entry's id and its hint, **never the payee or its hash**, and the app role can insert and
  read it, not change it. Rows are deleted with the tenant ([offboarding](m5-07-offboarding.md)).
- **Stored as** the keyed hash, the hint and the label, in a table with the same row-level
  security as the tenant's other tables. The hash is the one the run keeps for a payee, so one
  comparison serves both. Each entry also holds a **short check of the key** it was written
  under: a copy that holds another key ignores the entry. **It logs nothing; the list shows it:**
  an entry's `counts` is false when it isn't active under the key this deployment holds, so a
  changed key can't quietly turn a list into a different one.
- **The key is needed on both sides.** The Admin API hashes at write and refuses the routes
  (`503 known_payees_unavailable`) without `GUARDRAIL_RUN_PAYEE_KEY`; the engine reads the list
  only with it. With `memory`, where the key has been optional, **the list needs it too**.
- **At a check** the engine asks a cache of the tenant's active hashes, **refreshed at most every
  15 seconds**. An entry removed reaches every copy within that. **A list that can't be read is
  empty**: payees are then judged as not named, which holds more, and the failure is logged. The
  cache is never asked for a tenant without the limit.

## 4. The rule

`run_limits.payee_not_named_by_user`, in the bundle beside the others:

```json
{"payee_not_named_by_user": {"mode": "log", "action": "escalate"}}
```

- **Hits** when a money call names a payee whose hash is not in the run's named payees and not
  on the tenant's list (a person's approval in the run names it too), **or whose payee isn't
  shaped like an IBAN**. A call that names no payee (an edit of a date) doesn't hit. A
  `payment_change` that names one does.
- `mode` is `log` or `enforce`, required, no default. `action` is `escalate` or `block`. A
  `block` makes no model call and an `escalate` leaves the model to run, as the other limits.
- **It needs a run**, so it takes `run__state` where a run can't be trusted, and no run
  store means no publish, as the limits over a run.
- **Off until a tenant sets it.** The **finance pack suggests** it at `escalate` after a `log`
  trial, in its README, and sets nothing.
- **A profile may add it** to its own `run_limits`. It **can't replace the tenant's**: it is not
  among the limits a profile's `loosens` may replace, so an agent's profile only adds to it.
- Hits name the rule and the action, `would_be` on a logged one. **No payee, no hash.**
- A bundle with it is unreadable to an older replica, which fails closed for the tenant
  (`policy_unavailable`). Publish it after every replica is updated.

## 5. Cost per check

| | |
|---|---|
| Extra provider calls | **none**. An `escalate` hit leaves the model's call as it was; a `block` saves it |
| A typed, allowed `input` of a tenant with the rule | one scan of the text (linear, 100,000 characters at most), and **one read and one write of the run state only if it found a payee not yet named**. In `memory` that is two dictionary operations, plus the lease's round trip with Postgres. With `shared`, two round trips |
| An `input` check with no flag, or a tenant without the rule | nothing |
| A money call | one lookup in the run's names and one in the tenant's set. The run state is read for the reservation as before. **No extra round trip** |
| The list | one query per tenant per copy every 15 seconds, only for a tenant with the rule |
| Memory | up to 256 hashes (64 characters each) per run, about **16 KB at the cap**; 1,000 hashes per tenant in the cache, about 64 KB |

These are counts of operations. Nothing was timed: its effect on latency **hasn't been
measured**.

## What it doesn't see

- **A payee the user typed that an attacker also chose**, such as one pasted from a scam message.
- **A payee that isn't IBAN-shaped:** a name, a phone number, a card or a wallet address. It is
  always held by this rule.
- **Another user's saved payee** on the tenant's list, which names it for everyone: the list is
  the tenant's.
- **A host that marks more than the user's own message as typed.** The engine takes its word.
- **Any money moved by a tool with no money map**, as for every limit here.

## Decided

1. **The list's scope: the tenant's list, now** (the project owner, 2026-12-02), written by
   administrators, for the tenant's standing payees. A per-user list comes with the end-user id
   in step 5, which this doesn't block. The alternative, to wait and build the list per user from
   the start, was not chosen.
