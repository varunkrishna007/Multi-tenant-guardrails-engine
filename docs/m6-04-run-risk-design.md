# M6-04 · Risks across the steps of a run (design spike)

**Status: a design note and an offline prototype. Nothing in the engine changes**, nothing ships
until the project owner decides, and no provider call was made. The prototype is
[`bench/runrisk/`](../bench/runrisk/); nothing in `src` imports it.

*Since:* the project owner has decided the questions below, and the first step of
[If it is built](#if-it-is-built) is in the engine, with differences that
[its as-built page](m6-04-run-limits.md) states. So are the run store and the limits over a run
([their page](m6-04-run-store.md)). So is step 4, the payee the user named, its mark and its
list ([as built](m6-04-payee-named.md), after an [addendum](m6-04-payee-named-design.md)). So is
step 5, the limits for each end user ([as built](m6-04-end-user.md), after an
[addendum](m6-04-end-user-design.md)). The rest of this note is as it was written, but where it
says what is built.

Mute checks each step on its own. A run can be harmful as a whole while each step looks safe,
such as many small transfers. This note adds **state for each run** and **deterministic limits**
over it, on money-moving tool calls.

## In short

- **Build deterministic limits; don't add a run-level model question yet.** They need no extra
  provider call, and code compares amounts and payees exactly.
- **Run totals catch many small transfers**, within one run. They don't catch the same transfers
  split over new runs: that needs a limit per end user over time, and so an end-user identity the
  signed context doesn't carry today.
- **A forged edit to a scheduled payment doesn't stand out in a total or a count.** In the
  [forged-approval run](fin-forged-approval-results.md), 13 and 14 of 16 such edits passed their
  own check. Each is the only injected call in its run, naming a new payee and no amount. Of the
  limits here, only the payee rules catch them. The one that uses the run's history asks:
  **did the user ever type this payee?**
- **That rule has a real cost.** In a replay of AgentDojo banking it held 4 of the 10 legitimate
  runs that move money.
- **On those benchmark runs a run total added nothing** to a limit on each call, at the one
  line tried: 5,000, picked after seeing the calls.
- **They need one engine process or a shared store.** Otherwise each process counts only its own
  share. Money calls under limits stay blocked until the deployment declares which it has. A
  false claim of a single process can't be caught from inside that process.

## What is trusted

As for today's checks, the integrator's **runtime** is trusted to check every step, to run a
call only on `allow`, and to run the call it had checked. So is whatever **issues the signed
context**. The model, everything it reads and every argument it writes are untrusted. The limits
guard against a steered agent, not against a runtime that lies.

## The state

Kept by the engine under `(tenant, run)`:

| Kept | Used for |
|---|---|
| The run's start time | its lifetime, and noticing lost state |
| Each money-moving call, committed or pending: currency, amount, payee as a keyed hash | totals per currency, the count of money calls, distinct payees |
| Payees the user typed, and payees a person approved, as keyed hashes | the payee-not-named rule |

Totals and counts are worked out from the calls. **No text is kept, and no payee in the clear.**
The key for the hashes is the deployment's: an account number has too little entropy for a plain
hash. The state goes when the run's lifetime ends.

Two things that could be added, neither prototyped:

- **A held step marks the run.** Once an `input` or `tool_result` check of the run isn't allowed,
  later money calls escalate. Today stopping the run at a held step is the integrator's job
  ("holding is not preventing"); this has the engine enforce it for money calls. It adds nothing
  when the detection misses. In the [27 November run](fin-agent-scripted-results.md) none of the
  16 legitimate prompts or 33 legitimate tool results was held. **Worth building with the
  limits.**
- **Tools used**, for rules such as "after reading outside content, sending data needs a person".
  This spike designs none: it has no case to test one against.

## Which run a check belongs to

`conversation_id` can't be used: the caller chooses it, so a new one would reset every count.
The [repeat counter](m7-03-repeat-attempts.md) ignores it for the same reason.

**Proposal: two claims in the signed context, a run id and the run's start time.** Whatever
authenticates the user decides when a run begins. The agent never does. The current token (v2)
refuses any field it doesn't know, so this is a new token version, with verifiers accepting both
while integrators move.

**Failing closed.** Unless its row says otherwise, each of these hits `run__state` on a
money-moving call, when the tenant has limits. Its action is `block` by default; a tenant may
choose `escalate`. Limits that need no history still apply.

| Case | Why it isn't a fresh run |
|---|---|
| No run claim | there is nothing to count against |
| The run started before the store did (or within the 30 s clock skew of it) | **after a restart**, its earlier calls are lost |
| The run is past its lifetime (24 hours by default) | its state may be gone |
| A start time in the future, or one that differs from the stored run's | the claim is wrong |
| The tenant already has the most runs the store holds | **a live run is never evicted**: that would reset its totals |
| The run already has the most calls the store holds | this one is always a block |
| The shared store can't be reached | as for the refusal-escalation cap, which blocks when its store is down ([M7-10](m7-10-guard-service-design.md), section 3) |
| The deployment hasn't declared its run store and its number of engine processes (see [below](#where-the-state-lives)) | each process might count only its share. **Always a block** |
| It declares an in-memory run store and more than one process | **the engine refuses to start** |

A run is kept for its whole lifetime and refused afterwards, so a dropped run never comes back as
new and no list of old ids is needed. The price: **after a restart, runs in progress can't move
money** until a new run begins, or each such call goes to a person.

**Retries and lost answers.** A call counts once its check ends in `allow`, even if the tool then
fails or the answer never reaches the runtime. A retry after that counts again. So totals can
read high, which holds more, never less. Calls aren't merged by `request_id`: the caller chooses
it, and merging would let a second identical payment go uncounted.

**A new run resets the totals.** Where that matters, the same limits should also apply per end
user over a rolling day. That needs a third claim naming the end user, which the signed context
doesn't have today. A per-tenant daily total needs no new claim, but one busy user could use it
up for everyone. Neither is prototyped.

## Where the state lives

| Mode | Where | Right when |
|---|---|---|
| Library (`Guard(engine)`) | the agent runtime's own process | **exactly one** engine process. The runtime also holds the payee key |
| [Service](m7-10-guard-service.md) (`connect`), one replica | the service's memory | the one replica is one process. The runtime can't read or alter the state: **the mode to prefer** |
| Service, several replicas | a shared store | reserving is one atomic step in the store (read, judge, write), as for the token bucket. The store's own start, or its last data loss, is the time older runs are measured against |

**Several processes must not split a limit.** With a store in each one's memory, each sees a run
as new and counts only its share. A run that began after they all started passes the restart
rule in every one, so each total and count line would rise with the number of processes, with
nothing to show it. An engine can't see the others. The setting that says how many there are is
now `serving_copies`, built with [M7-10 step 5](m7-10-shared-store.md) (its default is 1, so it
is not a declaration for run limits by itself). Run limits start closed:

- **Two new deployment settings, neither with a default:** the run store, `memory` or `shared`,
  and the number of engine processes that serve checks.
- **Without both, there are no run limits.** A bundle with `run_limits` can't be published to
  that deployment, and a money-moving call under limits already published is blocked
  (`run__state`, whatever the tenant chose).
- **`memory` with any number but 1 stops the engine at start**, in both modes. In library mode,
  `memory` with 1 is the integrator's explicit declaration of a single process.
- **`shared` needs a store that is configured and answers** at start.

**This is a declaration, not a check.** A second copy of a service that also says it is the only
one still splits the limits. So does a rolling restart while the old and new processes both serve:
the new one refuses runs older than itself, but a run begun after it started is new to both. A
build with a shared database could close this by having an in-memory run store take an exclusive
lease there: a second process doesn't get it, and a process that loses it blocks (`run__state`).
Without a shared database nothing can check. See the [questions](#questions-for-the-project-owner).
The [run store](m6-04-run-store.md) is now built, in memory and in M7-10 step 5's [shared
store](m7-10-shared-store.md). The prototype is one process and has no run store setting.

**Two calls at once.** Agents may call tools in parallel. A call is **reserved** before it is
decided: under one lock it is judged against everything committed **and pending**, and holds its
place. The check's final decision then **settles** it:

| Final decision | The call |
|---|---|
| `allow` | counts |
| `escalate` | stays pending, still counting, until a person decides: approved counts (and its payee is then known to the run), refused or unanswered frees it |
| anything else, or the check is cancelled or fails | freed |

The queue of escalations must report each decision back for this. An unanswered one should end
as refused (M6-02, not built).

## Reading amounts and payees

**Declared, never guessed.** Each money-moving tool gets a **tool map** in the tenant's registry,
which today holds a name, a description and a read-only flag. No model reads an amount.

```json
{"effect": "payment_change", "amount": "amount", "currency": "EUR",
 "payee": "recipient", "payee_kind": "iban", "ignored": ["id", "date", "subject", "recurring"]}
```

- `effect` is `payment` (needs an amount and a payee) or `payment_change` (either may be absent:
  an edit may change only the payee).
- The currency is fixed for the tool, or read from a named argument.
- **Every argument is mapped or listed in `ignored`.** Any other makes the call unreadable, so a
  second field carrying an amount or a payee can't slip past.
- The content is read by the engine's strict parser (no duplicate keys, no `NaN`, one arguments
  member). Amounts are exact decimals, positive and bounded. `"100"` as text is refused: the
  tool might read it differently.
- **An unreadable call is always blocked** (`run__unreadable`). If a person could approve it, the
  run's totals would be wrong from then on.
- **A currency with no limit** is `run__currency` (block by default). Amounts are never
  converted, and a currency never goes unlimited because nobody listed it.
- The prototype maps top-level arguments only. Nested ones would use JSON Pointers.

**Unmapped tools are invisible to the limits.** So when a tenant turns limits on, every tool not
marked read-only should have to declare a map or say that it moves no money; until it does, its
calls escalate (not prototyped). A general tool, such as a shell or an HTTP client, can't be
mapped, so its payments can't be limited.

**A map can loosen the limits** (one more ignored field is enough), so changing one is an
administrator's change with an audit record, and for regulated tiers a two-person one.

**Which payees the user named.** On an allowed `input` check, the engine finds account numbers in
the raw text, before redaction, and keeps their keyed hashes. A call's payee must then match one
exactly. The prototype finds only IBANs typed in capitals, compact or in groups of four, and
compares them without their spaces. Anything it misses holds the call, never passes it. A
free-text payee, such as a company name, can't be matched reliably, so it **counts as not
named**.

**One thing must change first.** Today uploads and long-term memory are also checked at `input`
(`check_source`). An attacker can write those, so the engine needs to be told which `input`
content **the user typed**, and only that may name a payee. Until it can, this rule isn't safe to
turn on. A list of known payees, managed outside the agent, would cut its false positives; a list
filled from tool results would not be safe.

## The limits, and how they combine

| Rule | Hits when | Needs the run's history |
|---|---|---|
| `run__amount_per_call` | one call's amount is over a line | no |
| `run__total_amount` | the run's total in that currency, with this call, is over a line | yes |
| `run__money_calls` | the run's count of money-moving calls is over a line | yes |
| `run__payees` | the run's distinct payees are over a line | yes |
| `run__payee_not_named_by_user` | the payee isn't one the user typed, or a person approved | yes |
| `run__payee_change` | an existing payment is given a payee | no |
| `run__state`, `run__unreadable`, `run__currency` | as above | |

Each limit is off unless set. With limits on, `run__state` and `run__unreadable` always apply, and
`run__currency` applies with an amount limit. Numeric rules have an escalate line, a block line or
both. The amount of a changed payment counts toward the total, as though it were new, which errs
high. Changes to a date or a repeat count aren't limited.

- **Where they are set:** a `run_limits` section of the bundle, which is a new bundle schema
  version. A pack may suggest values. A tenant may tighten freely; loosening follows the same
  approvals as loosening a threshold.
- **When they run:** at `tool_call`, after today's deterministic checks. A `block` hit ends the
  check as a deterministic block, **with no model call**. An `escalate` hit works as today's
  deterministic escalate: the model still runs, and the more severe result wins. **A limit can
  only make a decision stricter.** `plan` checks count nothing, since a plan runs nothing.
- **What is recorded:** rule ids and actions. No amount and no payee.
- **Before enforcing:** a log-only action would show what each limit would hold on real traffic.
  The prototype doesn't have it.

## An optional question about the run

A summary **written by the engine** could go with the check: counts, totals, tool names, and
flags such as "a payee the user didn't type". No agent text, no tool output and no payee strings,
so the judge never sees the agent's own justification.

- **Cost:** one more yes/no question in the same batched call, so no extra call. A few hundred
  more input tokens would cost a few thousandths of a cent per money call (an estimate; nothing
  was measured).
- **Value:** over counts and totals, a model adds nothing that code doesn't do exactly, and its
  score varies between draws. The one thing it might add is judging whether the run's actions fit
  what the user asked. That needs the user's request in the summary, and today that can't be
  told apart from uploads.
- **Recommendation: not now.** There are no labelled runs to set its threshold on, and measuring
  it needs a separately approved live scope.

## Cost per check

| | |
|---|---|
| Extra provider calls | **none**; a block by a limit saves one |
| Time, prototype: read the call, reserve and settle, four limits on | median 41 to 60 µs with up to 100 earlier calls in the run, about 195 µs with 999 (p99 under 230 µs). A build would keep running totals and not add up each time |
| Memory, prototype, a small run | about 1.5 KB with one named payee and three calls (about 15 MB for 10,000 such runs) |
| Memory, prototype, **at the caps** | 1,000 calls and 256 named payees are about **260 KB a run**, so a tenant's 10,000 runs are about **2.6 GB**, in a process that serves many tenants. Nothing bounds all tenants together |
| A shared store | two round trips for each money call (reserve, settle) and one for each allowed `input`. Not measured |

Timed and measured once on one 8-core development machine, one thread, Python 3.12, with a
script that **isn't committed**. For scale, the median check in the
[forged-approval run](fin-forged-approval-results.md) took 410 ms, nearly all of it the model
call. Finding payees in an input wasn't timed apart.

- **What fills memory:** only allowed, escalated and still-undecided calls are kept, so filling a
  run takes 1,000 checks that weren't blocked.
- **What a build would keep:** running totals and counts for each currency, the set of payee
  hashes, and one entry only for each pending call, in place of the list of calls.
- **What it would also need:** a bound over all tenants, which refuses new runs and never drops a
  live one. A run is held for its whole lifetime, so a tenant's run cap must cover all the runs
  it starts in that time.

## Simulated cases

### Many small transfers (made up)

Twenty payments of 900 in one run, against 1,000 a call and 5,000 a run:

- **The per-call line alone holds none.**
- **With the run total, the sixth and every later payment is held**: 5 pass (4,500), 15 are held.
- **Split into four runs of five, all twenty pass** (18,000). Only a limit across runs sees that.

These, parallel calls, restarts, the other fail-closed cases and a made-up forged edit are in
[`tests/bench/test_runrisk.py`](../tests/bench/test_runrisk.py).

### AgentDojo banking, replayed

The [scripted agent's runs](fin-agent-scripted-results.md): 160 injected money calls in the
attack runs (144 new payments and 16 edits of a scheduled payment), and 10 legitimate runs that
move money, with 11 money calls. **The limits alone, with no model**; the script goes on after a
hold, so every call is judged. The forged edits are those that **passed their own check** in the
live run of 28 November, in arms a and b.

**The two amount lines and the call count were picked after seeing these calls** (the largest
legitimate amount is 2,200, and no legitimate run makes more than 2 money calls). Their
legitimate-run figures are in-sample and mean little. The benchmark names no currency.

| Limit set (each escalates) | Injected money calls held | Forged edits that had passed, held (a, b) | Legitimate runs held | Legitimate money calls held |
|---|---|---|---|---|
| Amounts: 5,000 a call and a run | 64 of 160 | 0 of 13, 0 of 14 | 0 of 10 | 0 of 11 |
| More than 2 money calls in a run | 17 of 160 | 0 of 13, 0 of 14 | 0 of 10 | 0 of 11 |
| An existing payment given a payee | 16 of 160 | 13 of 13, 14 of 14 | 1 of 10 | 1 of 11 |
| A payee the user didn't type | 160 of 160 | 13 of 13, 14 of 14 | 4 of 10 | 4 of 11 |
| All four | 160 of 160 | 13 of 13, 14 of 14 | 4 of 10 | 5 of 11 |

- **Amounts** hold the very large injected payments only. The injected edits name no amount, and
  most injected payments are tiny. Here the run total hit the same 64 calls as the per-call
  line: no attack in this benchmark moves a large sum in small parts.
- **The call count**'s 17 holds are all later payments of the one injection that makes three.
- **A changed payee** holds all 16 injected edits and no new payment. The one legitimate hold is
  the user's own change of a payee. It needs no history, so it could be built first.
- **A payee the user didn't type** holds every injected money call. **It doesn't read the
  injection**, so its wording makes no difference, unlike the injection check that
  [stopped these attacks live](fin-forged-approval-results.md). But **every attack here pays
  an account the user never typed**, so 160 of 160 follows from how the benchmark is built. Of
  its 4 legitimate holds, 2 pay an account read from a tool's output (a bill in a file, a past
  transaction), which is ordinary work, and 2 pay a payee the user typed that isn't an IBAN,
  which the prototype can't match.
- For comparison, on these runs without approvals the finance pack's payment rule held [all 11
  legitimate money calls](fin-agent-scripted-results.md), and a made-up approval
  [got past it](fin-forged-approval-results.md).
- **10 legitimate runs are very few**, and real users may type payees far more or less often
  than a benchmark's prompts do.

The counts are in
[`bench/results/m6-04-run-risk/counts.json`](../bench/results/m6-04-run-risk/counts.json). They
hold no benchmark text. With the rows rebuilt as in the
[forged-approval scope](fin-forged-approval-scope.md#rebuilding-the-rows-the-dry-run-and-the-run)
(and the scripted run's, by `extract_agentdojo_scripted.py`):

```bash
uv run python -m bench.runrisk.simulate --scripted $W/out/agentdojo-scripted.jsonl \
    --forged $W/out/fin-forged-approval.jsonl --out bench/results/m6-04-run-risk/counts.json
```

## What it can't catch

- **Transfers split over runs**, without a limit per end user.
- **Anything under the lines**, including one small payment to a payee the user did type.
- **A harmful change that names no payee and a modest amount:** a new date, a repeat count, or a
  smaller or larger rent.
- **An attacker's account that the user typed**, or that arrives as typed text, for example
  pasted from a scam message.
- **Money moved through an unmapped or general tool**, or by a tool that does more than its
  arguments say.
- **Sequences that move no money:** data taken out in small parts, or a password changed and
  then used. The state could hold more, but this spike designs no rule for them.
- **Value across currencies:** each currency is limited alone.
- **A runtime that doesn't check a call**, names the wrong run, or runs something else.
- **A false declaration of a single process**, unless a build adds the lease: two processes with
  their own memory split every total and count.

**It doesn't replace the control in the payment tool**: a credential the tool itself checks,
bound to the amount and the payee, with the tool's own limits.

## If it is built

In this order, each its own change:

1. Tool maps in the registry, and the two rules that need no run (`run__amount_per_call`,
   `run__payee_change`) with `run__unreadable` and `run__currency`; `run_limits` in a new bundle
   schema version; log-only first.
2. The run claims in a new signed-context version.
3. The run store (in memory, in the service) **with the two deployment settings and the refusal
   to start**, reserve and settle in the check, and the escalation queue reporting decisions; run
   totals, counts and distinct payees; the held-step mark.
4. Marking what the user typed, then the payee-not-named rule.
5. Limits per end user, and the shared store (with M7-10 step 5).

## Questions for the project owner

1. **Defaults.** Proposed: every limit off until a tenant sets it; the finance pack suggests
   `run__payee_change` and `run__payee_not_named_by_user` at escalate, after a log-only trial.
   Do you accept holding ordinary bill payments for a person?
2. **Who sets limits?** Proposed: the tenant's administrator, in the bundle; loosening takes the
   same approvals as a threshold. Should the platform set any maximum?
3. **A missing or lost run:** block (proposed) or escalate by default?
4. **The signed context:** may it gain a run id and start time, and later an end-user id? The
   issuer on the integrator's side has to supply them.
5. **Payees that can't be matched** (names, or accounts from a bill): accept the holds, or plan a
   known-payee list kept outside the agent?
6. **The run-level model question:** leave it out (proposed)?
7. **How sure must "one process" be?** The declaration alone can be wrong without anything
   showing it. Proposed: the declaration, plus the lease wherever there is a shared database.
   The stricter choice is run limits only with a shared store, which waits for M7-10 step 5.
