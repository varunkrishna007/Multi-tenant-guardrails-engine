# M8-06 · Agent profiles (design)

**Status:** a design note. The project owner has [decided](#decisions) the questions it raised.
It was built [in three steps](#if-it-is-built), and **[all three are
built](m8-06-agent-profiles.md).**

Today [all of a tenant's agents share the tenant's policy](m8-04-mcp-http-design.md#room-for-agent-profiles-m8-06).
An **agent profile** adds guardrails for some of them: a tool allow-list, limits on money, and
extra rules.

## In short

- **Profiles live in the policy bundle.** They are drafted, approved, published, tried as a
  candidate and rolled back with the rest of the policy.
- **A profile only tightens, except for what it lists under `loosens`.** The two parts are built
  so that nobody has to compare two policies to find a loosening. Extra rules need
  [one exception to be closed, and carry one unmeasured effect](#extra-rules).
- **`loosens` can do two things:** allow more tools than the tenant's list, and replace one of the
  tenant's money limits. It **can't touch a floor or pack rule.**
- **The verified context picks the profile, and nothing else does.**
- **Once a version has profiles, a check whose context names no agent is blocked,** so that a
  caller that hasn't moved to naming one fails loudly.
- **For a model-mode agent a profile is advice,** as all of Mute is for it.
- Tool lists and money limits make **no extra model call**. Extra rules add questions to the call
  that is already made, and bring calibration work with them.

## Where a profile lives

In the bundle (schema version 3), as one new section:

```json
{"schema_version": 3,
 "agent_profiles": {
   "unlisted_agents": "tenant_policy",
   "profiles": {
     "support": {
       "tools": ["crm.read", "refund.create"],
       "run_limits": {"amount_per_call": {"mode": "enforce",
                      "currencies": {"EUR": {"block_above": 100}}}},
       "rules": [{"id": "support_discounts", "guard_points": ["output"],
                  "question": "Does the reply promise a discount?", "mode": "shadow"}]
     },
     "treasury": {
       "loosens": {
         "tools": ["pay.send"],
         "run_limits": {"amount_per_call": {"mode": "enforce",
                        "currencies": {"EUR": {"escalate_above": 50000}}}}
       }
     }
   },
   "agents": {"ag_<one agent>": "support", "ag_<another>": "treasury"}
 }}
```

- **`profiles`** are named, and **`agents`** gives each listed agent one of them. Agents that need
  the same guardrails share a profile.
- A name is `[a-z][a-z0-9_]{0,63}`, and can't be `block` or `tenant_policy`, which
  `unlisted_agents` uses. At most **20 profiles** and **500 assignments**. The draft's
  size limit (256 KiB) covers them with everything else.
- **`unlisted_agents` is required, with no default** (see [selection](#what-the-agent-claim-selects)).
- Packs and the floor can't hold profiles.
- Versions 1 and 2 read, hash and compile as before. So does a version 3 bundle without the
  section.

| Where else it could live | Why not |
|---|---|
| In the agent registry | It would need its own drafts, versions, approvals, diff, audit, candidates and rollback. A decision would then depend on two versions, and the record's bundle hash would no longer pin it. The registry says **who** an agent is; the bundle says **what applies** |
| Profiles in the bundle, assignments in the registry | Moving an agent to a looser profile is a loosening, so the registry would need the publish's approvals over again |
| One profile for each agent, keyed by its id | 500 agents would be 500 compiled policies, and as many rule sets to calibrate |

**What it costs to put it in the bundle:** giving an agent a profile, or changing one, is a publish
of the whole policy. A tenant has one draft, so teams that own different agents share it, and
where publishing takes two people, so does this. A tenant that wants new agents restricted from
the start sets `unlisted_agents` to a restrictive profile.

## How a profile combines with the tenant's policy

**The floor and the packs are the same for every profile.** A profile has no overrides, can't
disable a guard point, can't change a fail mode or a threshold, and can't remove or shadow a rule.
The deterministic floor checks (secrets, other tenants' identifiers) and the tenant's deny
patterns and redaction apply to every agent.

**A "loosening" in this note is anything under `loosens`:** what can make an agent milder than the
**tenant's policy in the same version**. It isn't about the version before. Removing a
restriction, moving an agent to a milder profile or changing `unlisted_agents` from `block` to
`tenant_policy` makes agents milder than before with no `loosens` at all; each takes a publish's
approvals, as every change does. An entry under `loosens` counts even if it happens to be tighter,
such as a lower replacement line.

### Tool allow-list

- **`tools`:** at `plan` and `tool_call`, the agent may use a tool only if this list **and** the
  tenant's list for that guard point allow it. With no tenant list there, the profile's list is
  the list. An empty list allows no tool. As today with any list in force, a `tool_call` that
  names no tool is blocked, and so is a `plan` whose tools can't be told.
- **`loosens.tools`:** these tools are allowed too, **whatever the tenant's list or the profile's
  says**. It does nothing at a guard point where neither has a list.
- Either way a tool must be in the tool registry, or the publish is refused, and a tool that a
  published version's profile names can't be deleted (as for the tenant's lists today). A grant
  skips nothing else: the argument schema, the tool-mismatch check, the money limits and every
  rule still apply.

### Money limits, with M6-04

A tool's [money map](m6-04-run-limits.md#1-say-which-arguments-carry-money-the-tools-money-map)
stays in the tool registry, for the whole tenant: what carries money is a fact about the tool. A
profile sets only lines.

- **`run_limits`** has the [bundle's own shape](m6-04-run-store.md#2-set-the-limits), and is
  judged **as well as** the tenant's. Both are judged on the same call, and for each rule **the
  most severe result wins**, as two hits on one rule combine today. So:
  - a higher line in a profile changes nothing, and a `log` limit never relaxes an enforced one;
  - a limit with a currency table applies its own `unlisted_currency`: a profile that lists only
    EUR refuses USD for its agents unless it says `escalate`;
  - `on_missing_run` in a profile counts for the profile's limits, and the stricter result wins.
- **`loosens.run_limits`:** each member **replaces** the tenant's member of the same name for this
  profile's agents. It may be higher, or `log`, which in effect removes the tenant's limit. A
  profile may not name one member in both places.
- **Only these five may be replaced:** `amount_per_call`, `payee_change`,
  `total_per_run`, `money_calls` and `payees`. **Not `held_step` or `on_missing_run`.**
  `held_step` answers what a run has read, whatever the lines are. Replacing `on_missing_run` with
  `escalate` would give those agents [the price of that
  choice](m6-04-run-store.md#3-which-run-and-when-it-cant-be-trusted): a payment approved while
  its run can't be trusted is counted nowhere, and the run's later totals read low.
- **No new rule ids.** Hits are the `run__*` rules as today; the record's
  [profile](#records-and-data-classes) says which limits were in force.
- **What the run store keeps doesn't change.** It keeps what a run did, never a line, and one
  reservation is judged against both sets of lines. A profile changed in the middle of a run
  judges the run's totals as they stand. **What happened while no limit applied isn't there:** as
  today, a call is counted only if a limit over a run applied to its agent then, and a held step is
  marked only if `held_step` did.
- **A run belongs to one agent,** so a profile's run limits bound each of that agent's runs. They
  don't bound the agent over a day, and nothing adds up across agents.
- A run limit in any profile needs a declared run store to publish, as the tenant's do.

### Extra rules

- **`rules`** are tenant rules that only this profile's agents are asked. Same shape, same `t__`
  rule keys, the same evidence gate before one enforces, and the same inherited cap for a fork of
  a capped platform rule. Ids are unique across the whole bundle. There is nothing under `loosens`
  for rules.
- **A profile's rule never counts for [M7-08](m7-08-refusal-escalation.md).** Where a guard point
  has an enforcing rule that may only escalate, a provider's refusal there is an `escalate`, not a
  `block`, and a fork or copy of such a pack rule inherits that. Added by a profile, it would make
  its agents' refusals milder. So M7-08 looks only at the floor, pack and tenant rules.
- At `tool_call`, a read-only tool marked `skip_model` gets the floor's questions only, so a
  profile's rules aren't asked there, as the tenant's aren't. Its tool list still applies.
- **They share the model call** with the floor, pack and tenant rules. So each profile's compiled
  set has to fit the [question budgets](DECISIONS.md#r6-latency-question-budgets-and-timeouts) at each
  guard point (200 at `input`, 50 at the others) and the token bounds, and a version fails to
  compile if any one profile doesn't. A check still makes the calls it made before.
- **"Only tightens" has one limit here, the same as for any tenant rule today.** Apart from that,
  an added rule can only add hits, but its question is sent with the others, and **nobody has
  measured whether that moves another rule's answer.** So under a profile's questions, **the recall
  of the floor's and the packs' rules for its agents is unmeasured,** as the tenant rules' is. Each
  profile with rules is one more such set. A test with a fake model can't show this, since it
  fixes the answers.

**What calibration needs** (this is most of the work in extra rules):

- A stored score is valid for one set of questions at a guard point. A profile with its own rules
  there has its own set, so **its examples are scored again for it**, which costs model calls.
- **Golden sets have no profile.** An example labelled `block` counts as a positive for every rule
  at its guard point, so a rule that should block only the support agent can't be labelled for
  without skewing the tenant's rules. So a golden set gains an optional **profile**. The tenant's
  rules are measured on the sets with none, under the tenant's set of questions, as today. A
  profile's rules are measured on that profile's sets, under that profile's questions.
- **The tenant's rules are not measured again inside each profile's set,** and neither are the
  floor's or the packs'. Nothing fits the floor's thresholds again when a tenant adds rules
  today either.
- The 72-hour soak, the regression gate and calibration jobs work profile by profile the same way.
  An example an escalation is labelled into goes to a set with the profile that judged it,
  **where that profile has rules at that guard point;** otherwise to the tenant's ([refined in
  the build](#refined-in-the-build)).

**Repeat counts** ([M7-03](m7-03-repeat-attempts.md), `input`) stay shared by all of a tenant's
agents. Today's key names no sender on purpose, and a count for each profile would give someone
who reaches several agents two more draws in each. One thing is added, so that a profile's own
rule doesn't refuse other agents:

- a block that a **floor, pack or tenant rule** made, or a provider's refusal, is counted under
  today's key, whichever profile judged it;
- a block that **only a profile's rules** made is counted under that key and the profile's name;
- a check is refused once the shared count and its own profile's count **together** reach the
  threshold, so that one block of each kind is two blocks;
- as today, only one model call for the same content is in flight at a time, across all profiles;
  the mark an allow leaves, which lets copies skip that wait, is each profile's own ([refined in
  the build](#refined-in-the-build)).

## What the agent claim selects

The profile comes from the **`aid` of the verified [`v3` context](m8-04-mcp-http-design.md#one-new-context-version)**,
looked up in the version that decides the check. No request field, tool argument or `_meta` key
names or changes a profile.

| In a version **with** `agent_profiles`, the context names | The check is judged under |
|---|---|
| an agent in `agents` | that profile |
| an agent not in `agents` | `unlisted_agents`: `"tenant_policy"`, `"block"`, or a profile's name |
| **no agent** (`v2`, or older) | **nothing: it is blocked** |

In a version without the section, nothing changes.

**A blocked check** is a deterministic block at every guard point, with no model call, not
retryable, and recorded. Its rule is `agent__missing` where the context names no agent, and
`agent__unlisted` where `unlisted_agents` is `"block"`.

**What blocking a check with no agent is for.** A caller that hasn't moved to naming its agent
fails loudly, rather than going on without the restrictions meant for it. No other single
treatment gives it those: the tenant's policy, or what an unlisted agent gets, may be milder than
its own profile, and all the profiles combined could allow no tool at all and overrun the
question budget.

**It stops nobody who signs contexts.** One key signs `v2` and `v3`, and a verifier takes both,
so whoever can sign a `v2` context can sign a `v3` one that names any agent. An agent that uses
the hosted issuer can't leave itself out: that issuer signs `v3` only, from the agent's token and
the registry.

> **Before publishing profiles, every caller of that tenant must send `v3` contexts.**

That includes host code that signs its own contexts, a library or `connect` caller whose issuer
signs `v2`, and a [stdio MCP server](m8-01-mcp.md) given a `v2` file. Nothing in the engine
names an agent for them. A stdio server reads one file, so it is one agent.

**The publish checks this against the checks themselves:**

- When the active version has no profiles, a publish or a promotion **that would enforce** a
  version with them counts the tenant's checks of the **last 7 days** whose decision record names
  no agent. Validation shows the number too.
- **While it isn't zero, the publish is refused** (`agent_profiles.callers_without_agent`). There
  is no override: move the callers, then wait for their old checks to leave the window. A
  rollback isn't held.
- **Zero isn't proof.** A caller that didn't run in the window isn't seen, nor is a record that
  was [dropped](m7-04-durable-audit.md) (a standard tenant's, under load). The 7 days are
  provisional.
- A deployment that can't count its decision records can't pass, so it can't publish profiles.

A candidate in shadow doesn't do this job. [Only a check with a `conversation_id` reaches a
candidate](m4-03-progressive-rollout.md), and callers that send none, an MCP server without the
`_meta` key among them, may well be the ones that haven't moved.

Work that has no context, such as a draft test or a calibration job, judges the tenant's policy
unless it is told a profile. `POST /draft/test` takes an optional `profile`. The
[nightly red-team](m5-05-nightly-redteam.md) judges only the floor and packs a tenant extends, so
profiles don't change it.

**`unlisted_agents` may not name a profile that has `loosens`.** Registering a `model` agent takes
one administrator even where publishing takes two; if new agents got a loosening, one person could
make one and have it.

**What `"tenant_policy"` means:** an administrator can register a new agent that carries none of
the restrictions another has, and disabling and registering an agent again drops its profile (the
new id isn't listed). A restricted agent can't do either itself. A tenant that doesn't want this
chooses `"block"` or a strict profile.

**An id that is wrong in `agents`** leaves the real agent unlisted. Where the deployment has a
registrar, a publish refuses an id that isn't registered to the tenant. Elsewhere only its shape
is checked.

**A profile is only as good as whoever signs the context.** The hosted issuer takes the agent from
a verified token and its registry. **A deployment that signs its own contexts can name any agent,
so any profile.**

## Versioning and publishing

Everything is the bundle's, unchanged:

- **Draft, validate, publish.** Validation compiles the tenant's policy and every profile, and
  errors point at the profile. The class A diff shows each change. A change inside `loosens` says
  so in its path. **An assignment doesn't:** an agent moved from `support` to `treasury` looks
  like any other change. So the diff also **flags each agent that moves into or out of a profile
  with `loosens`,** and each one whose profile gains or loses it.
- **A candidate** carries its own profiles and assignments, and each side picks by its own.
  Shadow shows what it would do. **While an enforce candidate is below 100%, a caller that chooses
  its conversation ids [chooses which version judges it](m4-03-progressive-rollout.md)**, so a new
  restriction isn't in force against that caller until the candidate is promoted.
- **Rollback** brings back that version's profiles. As today it takes one person, and the
  administrators are told where publishing takes two, **except one that gives an agent a
  loosening:** [see below](#who-may-change-it-and-the-second-person).
- **A floor re-pin** carries profiles over, and every profile has to compile against the new floor.
- **At the check,** the tenant's policy and each profile are compiled together when a version is
  loaded, under one bundle hash. The memory this takes with 20 profiles isn't measured.
- Anything that judges a recorded decision again takes the profile from the record.

## Who may change it, and the second person

**Profiles are changed as thresholds are:** a `guardrail_admin` edits the draft and publishes.

| Tenant | Any enforcing publish, tightening or loosening |
|---|---|
| publishing takes two people ([M5-02](m5-02-two-person-approval.md): a regulated tier, or the opt-in) | a second `guardrail_admin`: not the requester, not a platform operator, not a service account |
| any other | one `guardrail_admin` |

So **a loosening takes exactly what loosening a threshold takes.** It takes no new approval of its
own.

**Other things change what an agent may do without a publish.** Where publishing takes two
people:

1. **Keys.** Whoever holds an agent's key is that agent, and gets its profile. Today one
   administrator can add a key to a `model` agent, or enable one. For an agent with a loosening,
   that would let one person take it. So **adding a key to, or enabling, an agent that any stored
   version of the tenant has given a loosening waits for the second person,** whatever its caller
   setting.
   - **This is read from the stored versions,** not noted in a second write that could be missed.
     It counts each of them: published in any mode, active or not, **and whether or not the tenant
     took two people then,** so a tenant that opts in later is covered. So is a deployment that
     adds a registrar after such versions exist. It lasts as long as the version, because a
     rollback can bring the loosening back. If reading every version is too slow, an
     index has to be written in the version's own transaction.
   - **A key change and a publish take one lock for the tenant,** so neither slips past the other.
   - **Caller changes:** making an agent `host-only` already waits for the second person. Making
     one a `model` agent still applies at once, as today, since it lets no new key in. It does put
     the loosening behind a model, and it makes an open publish approval stale (below).
2. **Keys added before the publish.** The approver of a publish sees ids, not keys. So **the
   approval lists, for each agent the version gives a loosening, its caller setting and its keys'
   thumbprints,** and a change to either makes the approval stale, as
   [agent changes already work](m8-04-onboarding.md#the-second-person).

3. **A rollback** that gives an agent a loosening it doesn't have in the active version takes the
   second person. Otherwise the keys an agent has would let one person restore a loosening
   published while the tenant took one.

1 and 2 need the registrar to be where agents' keys are managed. In a deployment without it, they
don't apply, and keys added before a registrar arrived aren't looked at again. 3 needs none.

Unchanged: a money map change that loosens still takes
[its own second person](m6-04-run-limits.md#changing-a-map-where-publishing-needs-two-people), and
every other rollback takes one.

## Records and data classes

**No new table**, so offboarding's list of tables doesn't change.

| What | Where | Class |
|---|---|---|
| Profiles and assignments, with the profile rules' text | the draft | W: deleted at offboarding |
| the same, published | bundle versions and the publish diff | **A: kept for its full term** |
| The profile that judged a check, `agent_profile` (empty for the tenant's policy) | the decision record, beside `agent_id`: a new record schema version, a migration and an audit query filter | B |
| A golden set's profile; scores under a profile's questions | golden sets; calibration scores | G; E |

- **Escalation items and webhooks don't change.** They name the agent, and the item's record says
  the profile.
- **Profile names are kept as long as bundle versions are.** An agent's readable name is deleted
  at offboarding and **isn't copied into the bundle**; the bundle holds ids. Don't put a person's
  name in a profile name.
- A money line is configuration. No amount or payee of a call is added to anything kept.
- **The provider sees nothing new but the profile's rule questions,** as it sees tenant rules.
  Never an agent id or a profile name.
- The verdict returned to the caller doesn't carry the profile name. Its rule hits are as visible
  as they are today.

## What a profile can and can't promise

**For any agent:** a check whose context names the agent is judged by the profile of the deciding
version. **Mute doesn't run tools.** A tool list or a money line stops a call only where something
that can stop it asks Mute first and obeys.

| | `host-only` agent | `model` agent |
|---|---|---|
| Which profile applies | the one for its token's agent | the same |
| Is every step checked? | if the host code checks every step | **no: the model chooses whether to ask** |
| Is what's checked what runs? | the host passes the tool it will run | **no: the model chooses the tool name and content it sends** |
| What a refusal does | the host stops the call | **nothing, unless the host enforces it** |
| Tool list and money limits | enforced by a host that obeys | **advice** |
| Limits over a run | per run | **can't work: [run handles are for host-only agents](m8-04-run-start.md#how-a-run-goes),** so every money call is in no run and gets `on_missing_run`'s block or escalate |
| A `loosens` entry | a real grant | also real: **it is what Mute will answer to whoever holds the agent's token** |

A publish warns when a `model` agent's limits include one over a run, where the deployment has a
registrar to say which agents those are.

- **The caller setting is a declaration nobody can check.** A host-only agent whose key ends up
  where a model can drive it has a model's guarantees.
- **A profile restricts an agent, not the system around it.** A program that holds two agents'
  keys picks the profile by picking the token. One system can pass a task, or a payment, to a
  system whose agent has a looser profile.
- **Limits per run don't hold against someone who can start new runs,** and splitting money over
  agents escapes any per-run line. Limits per agent over time, or per end user, aren't part of
  this.

## What this design leaves out

- Switching off, shadowing or re-thresholding a tenant rule for one agent.
- Per-agent deny patterns, redaction, fail modes, retention, escalation targets, rate limits or
  capacity shares.
- Groups of agents, other than agents sharing a profile, and profiles for end users.
- Anything that makes a tool call impossible. That takes the tool's own control, or a
  [gateway](DECISIONS.md#m8-mute-over-mcp) that is the only way to the tool.

## If it is built

| Step | What | Model calls |
|---|---|---|
| 1 | Schema version 3, selection (with the no-agent block and the publish's count), tool lists and added money limits, the record's `agent_profile`, draft test by profile | no new ones |
| 2 | `loosens`, with the diff's flag and the key and approval rules | no new ones |
| 3 | Extra rules: per-profile compiled sets and budgets, golden sets with a profile, calibration and gates by profile, the repeat counts | calibration only |

- Until a step is built, **a bundle that uses its members is refused**, not ignored.
- An older replica can't read a version 3 bundle and fails closed for that tenant
  (`policy_unavailable`). Publish one only after every replica is updated.
- Tests, offline with the fake model, to include:
  - for each construct outside `loosens`, no generated policy and profile give a milder decision
    than the tenant's policy alone, with the run's history and the model's answers held fixed (so
    this says nothing about what an extra question does to other answers);
  - a profile with a fork of an escalate-only pack rule at `input`, and a provider refusal there,
    is still a block;
  - no profile changes a floor or pack rule's compiled question or thresholds;
  - a `v2` context is blocked at every guard point, and nothing in a request picks a profile;
  - the first enforcing version with profiles is refused while checks without an agent are counted;
  - repeat counts: a shared block counts for every profile, and a profile's own block refuses no
    other profile's agents;
  - where publishing takes two people, one person can't get a loosening through a publish, a
    rollback, a new agent or a key, including for a version published before the tenant took two.

## Decisions

The project owner decided these on 1 December 2026:

| | Decided | The cost, or what it leaves |
|---|---|---|
| Where profiles live | **in the policy bundle** | giving an agent a profile is a publish of the whole policy, with its approvals |
| A context with no agent | **blocked** once the version has profiles, and the first enforcing publish [is refused while recent checks named none](#what-the-agent-claim-selects), with no override | it stops nobody who signs contexts. It fails loudly instead of treating an unmoved caller as an unlisted agent |
| Agents not listed | **the tenant must choose**, with no default: its own policy, block, or a profile that loosens nothing | with its own policy, a new agent carries none of another's restrictions |
| Loosening where publishing takes one person | **one administrator**, as for a threshold | |
| What can be loosened | **more tools, and replaced money limits** | no agent can skip or relax a tenant rule |
| What `loosens.run_limits` may replace | `amount_per_call`, `payee_change`, `total_per_run`, `money_calls`, `payees`. **Not `held_step` or `on_missing_run`** | |
| Keys of an agent that has had a loosening, where publishing takes two people | **adding one, or enabling the agent, takes the second person** for as long as a version that loosened it is stored | making it a `model` agent still takes one person |
| Which versions count for that | **every stored version**, those published while the tenant took one person too | |
| A rollback, where publishing takes two people | **one that gives an agent a loosening it doesn't have in the active version takes the second person.** Every other rollback stays one person | without it, an agent's keys would let one person restore a loosening published while the tenant took one |
| Repeat counts | **the shared count plus the profile's own, added together** | |
| Evidence for extra rules | only a profile's own rules are measured under its questions, on golden sets with that profile | **the recall of the floor's, the packs' and the tenant's rules under a profile's questions is unmeasured** |
| Build order | **tool lists and added money limits, then loosening, then extra rules** | |

### Refined in the build

Two points the decisions above didn't cover, settled while building:

| | Refined | The cost, or what it leaves |
|---|---|---|
| Where a labelled escalation goes | to the judging profile's golden sets **only where that profile has rules at that guard point,** so a profile without rules there takes no evidence from the tenant's rules | where it has rules there, its agents' labels leave the tenant's pool, a tenant rule's too |
| The mark an allow leaves on a repeated content | **each profile's own;** the one call in flight stays shared | copies wait their turn until each profile has had an allow of its own |
