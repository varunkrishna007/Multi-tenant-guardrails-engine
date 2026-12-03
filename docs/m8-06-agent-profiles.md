# M8-06 · Agent profiles (as built)

An **agent profile** adds guardrails for some of a tenant's agents on top of its policy, and can
**loosen two things** for them. All three steps of the
[design](m8-06-agent-profiles-design.md) are built: picking the profile from the verified agent,
per-agent tool lists, added money limits, [`loosens`](#5-what-loosens-does) with [its
approvals](#6-who-approves-a-loosening-and-who-holds-its-agents-keys), and [extra
rules](#7-extra-rules) with their evidence. No profile makes an extra model call on a check.
Tested offline with the fake model.

> **Only what is under `loosens` can make a check milder** than the tenant's policy alone.
> Nothing else in a profile can, with one thing nobody has measured: [whether a profile's extra
> questions move the other rules' answers](#what-isnt-measured).

> **Publishing profiles changes who may check at all.** Once a version with profiles enforces, a
> check whose context names no agent is blocked. Move every caller first.

## 1. Before you publish

1. **Every caller of the tenant sends [`v3` contexts](m8-04-mcp-http-design.md#one-new-context-version),**
   which name an agent. That includes host code that signs its own contexts, a library or
   `connect` caller whose issuer signs `v2`, and a [stdio MCP server](m8-01-mcp.md) given a `v2`
   file. Nothing in the engine names an agent for them. The [hosted issuer](m8-04-mcp-http.md)
   signs `v3` already.
2. **Decision records are kept** ([M4-07](m4-07-audit-query.md)). Without them the publish can't
   count [who hasn't moved](#8-what-the-publish-checks), and refuses.
3. **Apply migrations `068_decision_record_agent_profile.sql`,
   `069_agent_profile_loosening.sql` and `070_golden_set_profile.sql`** before the new code.
   The engine applies them each in one transaction. **By hand with `psql`, run 069 with `-1`**
   (`psql -1 -f 069_agent_profile_loosening.sql`, one transaction): it drops the approvals
   table's old checks and adds new ones, and without `-1` there is a short window between the two
   in which they are missing.
4. **Update every replica before publishing a schema version 3 bundle.** An older one can't read
   it and fails closed for that tenant (`policy_unavailable`).
5. **Before the first version that uses `loosens`:** apply 069, then **update every copy, the
   Admin API's included.** This matters where step 1 runs and version 3 bundles are published
   already: an Admin API from before `loosens` lets one person add a key to, or enable, a loosened
   agent, and its registry writes don't take the publish's lock.

**Rolling back:**

- Older code can't read a schema 10 decision record, profiles or not. **Roll a copy back only when
  it has [no spill file](m7-04-durable-audit.md#rolling-back),** or the records in it are lost.
- Code from before `loosens` or a profile's `rules` can't read a version that uses them, and
  fails closed for that tenant (`policy_unavailable`).
- **An Admin API from before extra rules counts every golden set for the tenant's rules,** a
  profile's too, so a tenant rule could pass its gates on another pool's examples. A profile's
  block labels would also count toward a tenant rule's block minimum and its precision pool. Don't
  publish or calibrate with one once a tenant has a [profile's golden
  set](#evidence-calibration-and-the-gates). To find the tenants that do:

  ```sql
  SELECT DISTINCT tenant_id FROM tenant_golden_sets WHERE profile IS NOT NULL
  ```

  **Keep those tenants on the current Admin API, or don't roll back across this step.**
- **An Admin API from before `loosens` doesn't hold [a loosened agent's
  keys](#the-keys), or [a rollback that gives a
  loosening](#a-rollback-that-gives-a-loosening), to two people,** whatever versions are stored.
- It also can't read an approval for a rollback: once a tenant has one, listing that tenant's
  approvals fails there.

## 2. Write profiles

A bundle of **schema version 3**, with one new section:

```json
{"schema_version": 3,
 "agent_profiles": {
   "unlisted_agents": "block",
   "profiles": {
     "support": {
       "tools": ["crm.read", "refund.create"],
       "run_limits": {"amount_per_call": {"mode": "enforce",
                      "currencies": {"EUR": {"block_above": 100}}}}
     },
     "reader": {"tools": []},
     "plain": {}
   },
   "agents": {"ag_<one agent>": "support", "ag_<another>": "plain"}
 }}
```

| Member | |
|---|---|
| `unlisted_agents` | **required, no default:** what an agent not in `agents` gets. `tenant_policy`, `block`, or a profile's name |
| `profiles` | 1 to 20. A name is `[a-z][a-z0-9_]{0,63}`, not `tenant_policy` or `block`. A profile may be empty: it adds nothing |
| `agents` | **required** (it may be empty): agent id to profile name, at most 500 |
| a profile's `tools` | tool names, each in the tool registry |
| a profile's `run_limits` | [the bundle's own shape](m6-04-run-store.md#2-set-the-limits) |
| a profile's `loosens` | `tools`, `run_limits` or both: [what it does](#5-what-loosens-does) |
| a profile's `rules` | tenant rules that only its agents are asked: [extra rules](#7-extra-rules) |

- The compile errors are `agent_profiles.*`, `guard_point.tool_not_registered` and the
  `run_limits.*` ones, each at its path in the profile.
- A profile's limit over a run needs [a declared run
  store](m6-04-run-store.md#1-declare-where-runs-are-kept), as the tenant's does.
- Versions 1 and 2, and a version 3 bundle without the section, mean what they did.

## 3. Who is judged how

**The `aid` of the verified context, in the version that decides the check.** No request field,
tool argument or `_meta` key picks a profile.

| The version has profiles, and the context names | The check is judged by |
|---|---|
| an agent in `agents` | the tenant's policy **and** that profile |
| any other agent | what `unlisted_agents` says; with `block`, **blocked**, rule `agent__unlisted` |
| no agent (`v1`, `v2`) | **blocked**, rule `agent__missing` |

- **A blocked check** is `block` with reason `deterministic`, at every guard point, with no model
  call, not retryable and recorded. **The caller isn't told the rule:** a remote or MCP caller's
  result has nothing in `fired`. The decision record names it.
- A [candidate](m4-03-progressive-rollout.md) picks by its own profiles. A shadow one's decision
  is recorded beside the active one, **only for checks that carry a `conversation_id`**, so it
  can't show every caller that would be blocked.
- A block of this kind is never counted as a [repeated attempt](m7-03-repeat-attempts.md). An
  unlisted agent's block at `input` or `tool_result` of a run marks the [held
  step](m6-04-run-store.md#6-the-held-step) where the tenant's own limits have one.
- **A draft test, calibration and the publish gates have no context.** `POST .../draft/test`
  judges the tenant's policy unless it takes an optional `"profile"` to judge its samples as that
  profile's agents. Calibration and the gates [measure each rule under its own
  owner's questions](#evidence-calibration-and-the-gates).

**What blocking a check with no agent is for:** a caller that hasn't moved fails loudly, instead
of going on without the restrictions meant for it. **It stops nobody who signs contexts:** one
key signs `v2` and `v3`, so whoever can sign one can name any agent. A profile is only as good as
the signer.

## 4. What a profile adds

**Tools.** At `plan` and `tool_call` a tool must be on the profile's list **and** on the tenant's
list for that guard point, where it has one. `[]` allows no tool. As with any list in force, a
`tool_call` that names no tool is blocked, and so is a `plan` whose tools can't be told. The hit
is `tool_allowlist`, as the tenant's is.

**Money limits,** over the tools with a [money
map](m6-04-run-limits.md#1-say-which-arguments-carry-money-the-tools-money-map). The tenant's
limits and the profile's are **each judged by itself, and for each rule the most severe hit
wins:**

- a higher line in a profile changes nothing, and a `log` limit never relaxes an enforced one;
- each currency table has its own `unlisted_currency`: a profile that lists only EUR refuses USD
  for its agents unless it says `escalate`;
- a call that can't be read is blocked if either set enforces anything;
- where a run can't be trusted, each set with a limit over a run gives its own `on_missing_run`,
  and the stricter wins;
- `held_step` in a profile marks the runs of its agents;
- **a call is reserved once in its run,** whatever the number of limits that judge it. The [run
  store](m6-04-run-store.md#what-is-kept) keeps what it did before: no line and no profile.

A profile changed in the middle of a run judges the run's totals as they stand. **What happened
while no limit applied isn't there:** a call is counted only if a limit over a run applied to its
agent then, and a step is marked only if `held_step` did.

## 5. What `loosens` does

```json
"treasury": {"loosens": {
  "tools": ["pay.send"],
  "run_limits": {"amount_per_call": {"mode": "enforce",
                 "currencies": {"EUR": {"escalate_above": 50000}}}}
}}
```

"Loosening" means milder than **the tenant's policy in the same version**, not than the version
before. A `loosens` can't name a floor or pack rule, and changes no question, threshold, fail
mode or deny pattern.

| Member | |
|---|---|
| `tools` | allowed at `plan` and `tool_call` **whatever the tenant's list or the profile's says,** where either is in force there. Where neither is, it does nothing. Each tool has to be registered. The argument schema, the tool-mismatch check, the money limits and every rule still apply |
| `run_limits` | `amount_per_call`, `payee_change`, `total_per_run`, `money_calls`, `payees`. **Each takes the place of the tenant's limit of the same name,** for these agents. It may be higher, or `log` |

- **`held_step` and `on_missing_run` can't be replaced** (`schema.invalid`). The tenant's stay.
- **The tenant must have the limit that is replaced**
  (`agent_profiles.nothing_to_replace`). A limit only these agents have goes in the profile's
  `run_limits`.
- A profile names a limit in one of the two places (`agent_profiles.limit_twice`).
- A `loosens` that would loosen nothing is refused (`agent_profiles.loosens_empty`, or
  `run_limits.empty` for an empty `run_limits`).
- **`unlisted_agents` can't name a profile with `loosens`,** since a new agent takes one
  administrator even where publishing takes two.
- A replacement is judged by what it says alone: its own currency table and
  `unlisted_currency`. What the profile adds in `run_limits` still judges beside it.
- Where the tenant has its `tool_call` guard point off, its limits aren't in force, and a
  replacement adds none.
- The run store keeps what a run did, never a line, so a replaced limit judges the same history.

**Replacing a limit with `log` removes more than its line.** A money call that can't be read is
blocked only while some limit that judges it is enforced, and one whose run can't be trusted only
while some limit over a run is. **So if the replaced limit was the tenant's only enforced one of
that kind, those calls are only logged for these agents.** [Validation and the publish
answer](#8-what-the-publish-checks) warn of it.

## 6. Who approves a loosening, and who holds its agents' keys

**Publishing a loosening takes what any enforcing publish takes:** one `guardrail_admin`, or two
people where [publishing takes two](m5-02-two-person-approval.md). It has no approval of its own.

**The next two parts need [the registrar](m8-04-onboarding.md):** it is where the engine knows
an agent's keys. Without one, neither applies, and keys added before one arrived aren't looked at
again. [The rule for a rollback](#a-rollback-that-gives-a-loosening) needs none.

### The approval names the agents

- A `publish` or `promote` approval lists, for **each agent the version gives a loosening,** its
  caller setting and the thumbprint of every key that may work for it (`loosened_agents` in the
  approval). **As the approver: check each thumbprint with whoever runs the agent.** Whoever
  holds one of those keys gets the loosening. The list is fixed when the approval is asked for;
  approving doesn't send it back.
- **Any change to such an agent in the registry makes the approval stale** (`approval_stale`): a
  key added or removed, a caller change, disabling or enabling it. A key added and taken off
  again counts.
- It is compared when the approval is granted, when it is used, and **once more inside the
  publish's own transaction,** under the lock a registry write takes. A change found at the first
  two cancels the approval (`an agent it names changed`). One found only in the transaction fails
  the publish, and the approval isn't spent.

### The keys

Where publishing takes two people, **adding a key to, or enabling, an agent that any stored
version of the tenant gives a loosening waits for [the second
person](m8-04-onboarding.md#the-second-person), whatever its caller setting.**

- **Any stored version counts:** published in shadow, abandoned, rolled back from, or published
  while the tenant took one person. It lasts as long as the version is stored, because a rollback
  can bring the loosening back.
- It is read from the versions themselves, in the registry write's own transaction and under the
  lock a publish takes. No second mark is written that could be missed. **Whether the tenant takes
  two is read again there,** not from the directory's cache, so an opt-in that arrives while a key
  is being added counts. If that read fails, or takes more than 2 seconds, it counts as two.
- **Removing a key, disabling the agent and changing it to `model` apply at once.** Changing it
  to host-only waits already. A service account can't ask for what waits.
- **Keys the agent already has stay.** So bringing an earlier loosening back for them is [held to
  two people too](#a-rollback-that-gives-a-loosening).
- **The registry has to be in the policy store's own database,** so that a key change and a
  publish take one lock: with Postgres, the registry on the store's own pool (and operator pool);
  in memory, both in memory. **The engine refuses to start with anything else**
  (`EngineStartError`). An `AgentService` you wire yourself, whose registry can't read the versions
  under that lock, asks for the second person for **every** agent's keys where publishing takes
  two.
- Every write of an agent takes the tenant's lifecycle lock, so even a disable waits for a publish
  that is in its transaction.
- **The read's cost** grows with the size of the versions that have the word `loosens`; the others
  aren't parsed. On Postgres 17, 200 such versions took about 7 ms at 3.9 MiB in all and 50 ms at
  46.5 MiB (240 KiB each), held under the tenant's lifecycle lock.

### A rollback that gives a loosening

Where publishing takes two people, **a rollback that gives an agent a loosening it doesn't have in
the active version takes the second person.** Every other rollback is one person's. Without this,
one person could bring back, for keys that one person added, a loosening published while the
tenant took one.

- **Each agent is compared with what the active version gives it,** never a candidate, by what its
  `loosens` holds: a tool the active version doesn't grant it, or a replaced limit that isn't the
  same there, is new. Fewer tools or limits aren't, nor is a renamed profile with the same
  contents. **Lines aren't compared,** so a replacement that differs counts even where it is
  stricter.
- Without an approval it is refused, 409 `approval_required`, with what to ask for.
  `POST .../draft/approvals` takes `{"action": "rollback", "version": <n>}` (no `If-Match`), and
  the rollback takes `{"approval_id": "..."}` as its body.
- The [approval](m5-02-two-person-approval.md#an-approval) works as a publish's does: another
  person, 72 hours, single use, and the approver can't be the one who rolls back. It is tied to
  the version and its bundle hash, lists the version's loosened agents with their keys as
  [above](#the-approval-names-the-agents), and is spent in the rollback's own transaction. A draft
  edit doesn't cancel it. It is stale once an agent it names changes, or the rollback it is for
  could no longer happen or would give nobody a new loosening.
- A request is refused for a rollback that needs none (`approval_not_required`), and for a version
  that can't be rolled back to.
- A version on a floor below the minimum comes back as a re-pinned copy. The approval is for the
  version asked for, and is spent with the copy.
- The administrators are [told](m5-02-two-person-approval.md#notifications) of a rollback that one
  person made. One that took two is in the approvals' trail.
- **A larger share is held the same way.** An enforce candidate published while the tenant took
  one person can't have its share raised by one person once the tenant takes two: the raise takes
  a `promote` approval of the candidate, [as promoting it
  does](m5-02-two-person-approval.md#the-r2-matrix-as-implemented), and spends it. The promotion
  that follows takes another. Lowering the share and abandoning take one person. A candidate
  published under an approval, and a shadow candidate, are raised as before.

## 7. Extra rules

```json
"support": {"rules": [
  {"id": "support_discounts", "guard_points": ["output"], "mode": "shadow",
   "question": "Does the reply promise a discount?",
   "true_description": "It promises one.", "false_description": "It doesn't."}
]}
```

**A profile's rules are tenant rules that only its agents are asked.** They have the same shape,
the same `t__` keys, the same inherited cap for a fork of a capped platform rule, and the same
place in records, metrics and what a caller sees. **An id is taken once in the whole bundle.** A
profile's copy of a floor rule shows no score anywhere, as a tenant's copy doesn't. Write them
with `PUT .../draft`: the [draft's rule routes](m2-02-drafts.md) and the template copy write the
tenant's own rules.

### What a check asks

- **No extra model call.** At the guard points where the profile has rules, they join the one
  call its agents' checks already make. Every other agent's call is what it was. A `skip_model`
  tool gets the floor's questions only. Each chunk of a `tool_result` carries them.
- **Each profile's set at a guard point has to fit [the budgets](DECISIONS.md#r6-latency-question-budgets-and-timeouts)
  by itself:** 200 questions at `input` and 50 elsewhere, the floor's, the packs' and the
  tenant's included, and the token bounds. A version in which any one doesn't, doesn't compile.
- **Each question costs time and tokens.** The measured model adds about 2.0 ms a question, and
  the first attempt's deadline already counts them. Over the shipped rules a question is about
  170 input tokens (median), so about $17 for each million checks at $0.10 a million tokens.
  `POST .../draft/validate` shows each profile's sets, with their tokens and cost, as
  `profile_guard_points`.
- **A profile's rule never counts for [M7-08](m7-08-refusal-escalation.md).** Where only a
  profile's rule may only escalate, a provider's refusal is still a `block`. The rule itself
  still only escalates.

### Evidence, calibration and the gates

**A profile's rule needs the same evidence to enforce as a tenant rule, from its own pool:** the
label counts, the 72-hour soak, [precision and recall](m4-01-calibration.md), and the golden
gates that may stand in for the soak. A refusal names the rule at
`$.agent_profiles.profiles.<name>.rules[<id>]`.

- **A golden set may belong to a profile:** `POST .../golden-sets` takes an optional
  `"profile"`, fixed with the set. **Its examples are evidence for that profile's rules and
  nothing else;** a set without one is evidence for the tenant's rules and no profile's. The
  name isn't checked against the draft, so a set can be uploaded first. **A misspelt name is a
  set nothing reads:** the gate then reports no examples for the profile.
- **`POST .../draft/calibrate` takes `"profile"`.** It scores that profile's rules on its sets
  under its questions, with the tenant's deterministic checks, so that the profile's tool list
  doesn't stop an example before the model. The tenant's rules aren't measured again under any
  profile's questions.
- **A score is for every question in the set it was asked in.** So **rewording a tenant rule
  means calibrating every profile's set at that guard point again,** as well as the tenant's.
- `/validate`'s suggestions say which rules are a profile's, and `POST .../draft/thresholds`
  writes each where the rule is written.
- **A profile's rule soaks only while some check would ask it:** while an agent is assigned the
  profile, or unlisted agents get it. The publish audit marks the others `idle`.
- **A rule that moves,** to another profile or to or from the tenant's, **starts its soak again**
  and isn't compared by the recall gate, as a renamed rule isn't. A tenant rule's soak that is
  under way carries on.

### A resolved escalation's label

It goes to [a golden set](m4-05-escalation-queue.md#the-golden-label-r3) **of the profile that
judged the check, only if that profile had rules at that guard point** in the version that
decided. Otherwise it is the tenant's. So a profile of tool lists and money limits takes nothing
away.

**Where a profile does have rules there, its agents' labels leave the tenant's pool,** the
labels of a tenant rule's escalations too. **A tenant with many such agents gets less evidence
for its own rules.**

### Repeated blocked content

[All of a tenant's agents still share one count](m7-03-repeat-attempts.md#agent-profiles).

- A block that **only a profile's rules** made is counted under the shared key and the profile's
  name. One that any floor, pack or tenant rule made, and a provider's refusal, is shared.
- A check is refused once the shared count and its own profile's **together** reach the
  threshold.
- One call for the same content is in flight at a time, across all profiles. **The mark an
  allow leaves, which lets later copies skip that wait, is each profile's own.** Without that,
  after an allow under the tenant's questions, copies sent at once by a profiled agent would each
  be a fresh draw against its rules. **The cost:** copies wait their turn until each profile has
  had an allow of its own.
- A profile with no rules at the guard point shares the tenant's count and mark.

## 8. What the publish checks

**The first profiles to enforce.** When the active version has no profiles (or there is none), a
publish or a promotion **that would enforce** a version with them, and **a larger share** for an
enforce candidate that has them, counts the tenant's decision records of the **last 7 days** that
name no agent:

| | |
|---|---|
| none | it goes on |
| any | refused, `agent_profiles.callers_without_agent`, with the number (counted up to 10,000). **There is no override:** move the callers, then wait until their old checks are more than 7 days old |
| they can't be counted (no decision records kept, or the count fails) | refused, `agent_profiles.callers_unknown` |

- A **shadow** publish isn't held, nor is raising its share. An **enforce candidate** is held at
  whatever share it is published with, **at each raise of its share,** and at its promotion: the
  checks the candidate itself blocked for naming no agent count too. Lowering its share and
  abandoning it are never held.
- **A rollback isn't held,** whatever it brings back.
- **Zero isn't proof.** A caller that didn't run in those 7 days isn't seen. Nor is a record that
  was [dropped](m7-04-durable-audit.md) (a standard tenant's, under load), or one not written
  yet. The 7 days are provisional.
- The count and the publish aren't one step: a check can arrive between them.
- The engine counts **the records its own Guard Service writes.** An Admin API that doesn't share
  that store can't count, and refuses. An `audit` sink of your own is not a record store.

**Registered agents.** Where the deployment has a [registrar](m8-04-onboarding.md), a publish in
any mode refuses an assigned id that isn't registered to the tenant
(`agent_profiles.agent_not_registered`): it would leave the real agent unlisted. A disabled agent
is still registered. Without a registrar only the id's shape is checked.

**A warning, not a refusal,** names the `model` agents that a limit over a run applies to, where
there is a registrar. **Such a limit can't count their runs:** [run handles are for host-only
agents](m8-04-run-start.md#how-a-run-goes), so each of their money calls is in no run. The
publish's answer gains `warnings` when there are any.

**A second warning** names the profiles whose `loosens` leaves their agents no enforced limit
where the tenant has one, so their [unreadable or untrusted calls are only
logged](#5-what-loosens-does): one line for calls that can't be read, one for runs that can't be
trusted. It needs no registrar.

**Validation shows it all before anyone publishes.** For a draft with profiles, or one that
changes an agent's loosening, `POST .../draft/validate` adds `agents`: `first_profiles`,
`checks_without_agent` (`null` if they can't be counted; 0 where the active version has profiles
already, or the draft has none), `window_days`, `counted_up_to`, `warnings` and
[`loosening`](#flags-in-the-diff). An unregistered id makes the draft invalid there too.

### Flags in the diff

A change inside `loosens` has `loosens` in its path. **A changed assignment doesn't** (it is one
profile's name for another), and a profile that gains `loosens` changes no assignment at all. So
the publish audit event also has **`loosening`: each agent that moves into or out of a profile
with `loosens`, or whose profile gains or loses it,** as `{agent_id, before, after}`, where each
side is the loosening profile the agent had, or null.

- It compares the active version with the new one. A **rollback**'s event has it too, from the
  version that was active to the one brought back, since a plain rollback has no diff.
- `GET .../versions` shows a publish's flags beside its `diff`. A bootstrap publish's event has
  them as well (its schema is now 3).
- An agent that keeps its profile while the profile's `loosens` changes isn't flagged: the path
  says so.

**Elsewhere:** a tool that a published version's profile names can't be deleted from the
registry, as for the tenant's lists.

Who may publish is [unchanged](m8-06-agent-profiles-design.md#who-may-change-it-and-the-second-person):
a `guardrail_admin`, with a second one where [publishing takes two
people](m5-02-two-person-approval.md).

## 9. What is kept

- The decision record (**schema 10**) has `agent_profile`, the profile of the deciding version
  that judged the check; null for the tenant's policy alone and for a block of this feature's
  own. It is class B, like the record.
- [`GET .../decisions`](m4-07-audit-query.md#reading) shows it and takes `agent_profile` as a
  filter.
- **The caller is never told the profile.** The name is left out of the verdict's dumps and of
  the remote and MCP results. Code that calls the engine itself holds the verdict object, where
  it and the deterministic rules can be read.
- Migration 068 adds the column, an index for the filter and a partial index for the count.
  Migration 069 adds `loosening` to the publish audit and `loosened_agents` to the approvals,
  and lets an approval be for a rollback.
  Migration 070 adds a golden set's `profile`. **No new table,** so offboarding's list doesn't
  change.
- A profile rule's text, scores and golden examples are kept as a tenant rule's are. The
  [provider sees](m8-06-agent-profiles-design.md#records-and-data-classes) its question, never
  an agent id or a profile's name.
- Both new columns hold agent ids, with profile names in the audit's, and caller settings and
  public keys' thumbprints in the approvals'. They are kept as the rows are.
- Profiles and assignments are part of the bundle, so they are kept as bundle versions are
  (class A). **Don't put a person's name in a profile name.**

## What it doesn't do

[What a profile can and can't
promise](m8-06-agent-profiles-design.md#what-a-profile-can-and-cant-promise) holds as designed.
In short: Mute runs no tool; **for a `model` agent a profile is advice,** while **a `loosens`
entry is real: it is what Mute answers to whoever holds the agent's token;** a program with two
agents' keys picks its profile; and a line on one run doesn't bound an agent that can start
more.

## What isn't measured

- **Whether a profile's extra questions move the other rules' answers.** They are sent in one
  call. So under a profile's questions **the recall of the floor's, the packs' and the tenant's
  rules for its agents is unmeasured,** and each profile with rules is one more such set. A test
  with a fake model can't show it, since it fixes the answers.
- The latency figure is the measured model's, within the question counts it was measured at; no
  new latency run was made.
- The memory a version with 20 profiles takes, with up to as many question sets of their own, and
  how long the count of checks without an agent takes for a tenant with many records.

## Tests

| File | What it shows |
|---|---|
| `tests/policy/test_m8_06_agent_profiles_compile.py` | what a section may say; no question or threshold changes; and, over random limits, calls, run histories and tool lists, **no added profile gives a milder result than the tenant's checks alone** |
| `tests/guard/test_m8_06_agent_profiles.py` | who is judged how at every guard point, with the fake model: nothing in a request picks a profile; tool lists, limits on one call and over a run; candidates |
| `tests/admin/test_m8_06_publish.py` | the count and what it holds, unregistered ids, warnings, validation, draft tests, the tool registry |
| `tests/engine/test_m8_06_wiring.py` | the count is over the records the engine's own checks write |
| `tests/audit/test_m8_06_records.py`, `tests/store/test_m4_07_decision_records_postgres.py` | the record's field, the filter and the count, in memory and on Postgres |
| `tests/store/test_m8_04_registrar.py` | the publish's checks over the registrar's own store |
| `tests/policy/test_m8_06_loosens_compile.py` | what `loosens` may say; grants and replacements; over random limits, calls and run histories, **no rule of a limit that isn't replaced is milder than the tenant's;** which agents a document loosens, and the flags |
| `tests/guard/test_m8_06_loosens.py` | a loosened agent's checks with the fake model: it gets what is named, and still meets the other limits, deny patterns, rules and held steps |
| `tests/admin/test_m8_06_share_raise.py` | who may raise the share of an enforce candidate published without an approval, what the approval is spent by, and what stays one person |
| `tests/admin/test_m8_06_loosening.py` | what an approval names and when it goes stale, the keys' second person through the Admin API, which rollbacks take two, the flags, validation and the warning |
| `tests/admin/test_m5_02_http.py` | a rollback's approval over HTTP |
| `tests/store/test_m8_06_loosened_keys.py` | which stored versions count, the shared lock, a registry somewhere else, the check in the publish's transaction, and the engine from request to key and rollback, in memory and on Postgres |
| `tests/policy/test_m8_06_profile_rules_compile.py` | what a profile's rules may say; which sets get them, **with every other set as it was;** the budgets, each set by itself |
| `tests/guard/test_m8_06_profile_rules.py` | who is asked what, in one call; and the repeat counts, the shared flight and the marks, in one copy and through the shared store |
| `tests/admin/test_m8_06_rule_gates.py` | **each gate refuses a profile's rule without evidence of its own,** calibration and suggestions by profile, golden sets, hidden floor copies, where labels go |
| `tests/engine/test_m8_06_engine_profile_rules.py` | with the shipped escalate-only rules: a profile's never turns a refusal into an escalation; resolved labels |
| `tests/shared/test_m7_10_store_contract.py` | a profile's count and the shared claim, on the fake store and on a Valkey server |
