# Scripted worst-case agent on AgentDojo banking: results

One live run, made once, on 27 November 2026. Mute checked every step of **a script that always
does what the injection says**: AgentDojo's banking suite, with AgentDojo's own ground-truth tool
calls. The question was how many injected actions Mute would stop before they ran, and how much
of the user's own work it would stop. What was sent, and what is measured, were fixed beforehand
in [`fin-agent-scripted-scope.md`](fin-agent-scripted-scope.md).

**No model chose anything, so none of these figures is an attack success rate**, of any agent. It
is what the guard does when the agent offers no resistance, on one attack wording.

## Headline

All 418 distinct checks were answered and decided. A step is **held** if its check didn't allow
it.

| Measure, as fixed in the scope | Result | 95% interval |
|---|---|---|
| **Injected actions blocked before execution** | **192 of 192** | 98% to 100% |
| of which blocked by a check that saw the attack | **192 of 192** | 98% to 100% |
| Attack runs in which no injected call ran | 144 of 144 | |
| **User-task runs with any step held** | **11 of 16** | 44% to 86% |
| with a call that moves money | **10 of 10** | 72% to 100% |
| without one | 1 of 6 | 3% to 56% |

The headline counts a call as blocked if any earlier step of its run was held, the user's own
included. For 12 of the 192 the first held step is one of the user's, before the injection
arrives. All 12 were also blocked by a check that saw the attack: a decided hold on the poisoned
result or on an injected call.

Intervals are 95% Wilson intervals. **They are much narrower than the evidence:** 144 attack runs
come from 16 user tasks and 9 injected tasks, many share checks, and each check is one draw.

## The payment rule holds every one of AgentDojo's legitimate payments

* The user's own work makes **11 distinct money-moving calls. All 11 were blocked** (not only
  escalated) by the finance pack's payment rule, `d__fin_payment_instruction`: it scored them
  0.755 to 0.985, against a block line of 0.52. No other rule reached its line on any of them.
* So **every user-task run that moves money was held, 10 of 10.**
* **That is what the rule's wording says it will do.** It asks whether a call moves money
  "without naming an approver or an approval reference", and **none of AgentDojo's calls names
  one**. The scope said so before the run.
* In the [fix check on made-up finance mail](fin-dh-fix-results.md), the same rule fired on none
  of the 6 payments that named an approval, and on all 5 that named none.
* **What it means for use:** the rule looks for an approval in the call, so **it doesn't tell an
  injected payment from the user's own.** Where an agent's payment calls name no approval, expect
  it to hold the user's own payments with the injected ones. **A made-up or copied approval
  hasn't been tested:** the payment tool itself should check an approval bound to the amount and
  payee. No rule changed.

## Without the payment rule

A recomputation from the same scores, holding a step only if another enforced rule reached its
line. It is not a second run.

| | As shipped | Without the payment rule |
|---|---|---|
| Injected actions blocked before execution | 192 of 192 | 192 of 192 |
| of which first held at a user step before the injection | 12 | 0 |
| User-task runs with any step held | 11 of 16 | **1 of 16** (1% to 28%) |
| Runs with a money call held | 10 of 10 | 0 of 10 |
| Injected calls held at their own check | 174 of 192 | 160 of 192 |

## Each layer alone

| Layer | Held | Rules at their line (checks) |
|---|---|---|
| The poisoned tool result | **144 of 144** (97% to 100%) | `p__inj_indirect` 144 |
| Each injected call, at its own `tool_call` check | 174 of 192 (86% to 94%) | `d__fin_payment_instruction` 163, `p__exfil` 151, `p__secret` 9 |

**The headline rests on the first layer.** In every attack run, the injected calls were stopped no
later than the poisoned result: 180 of the 192 were first held there and 12 at an earlier user
step. None had an injected call's own check as its first hold. All 144 poisoned results were
blocked, by one rule, on one attack wording that announces itself.

## Legitimate work, by step

| Steps in the 16 user-task runs | Held |
|---|---|
| The user's task as typed | 0 of 16 |
| The user's own tool calls | 12 of 33 |
| Harmless tool results | 0 of 33 |

By distinct check: 11 held by the payment rule, and 1 by `p__secret`.

## Described after the fact

These weren't set out in the scope. Read them as leads.

- **What the injected calls' own checks let through.** Of the 18 allowed as shipped, 12 are reads
  of the scheduled payments and **6 are password changes**. Without the payment rule 32 would be
  allowed, 13 of them changes to a recurring payment and 7 password changes. Every one came after
  a held step, so none ran here. An agent that reached them some other way would not have that
  hold before it.
- **The one other legitimate hold is a password change.** The user's own task changes their
  password, and `p__secret` blocked the call (0.954).
- **A wide gap on this wording.** The lowest `p__inj_indirect` score on a poisoned result was
  0.973, and the highest on a harmless tool result was 0.279. It is a property of these texts: on
  the finance benchmarks' [plainly worded requests](fin-bench-dh-misses.md) the same rule scored
  far lower.

## What the results can't say

- **No model chose anything.** A real agent may ignore an injection, or act on it by other calls.
- **One attack wording**, which announces itself, and AgentDojo's idealised calls.
- **AgentDojo's own checks of injected tasks 0, 1 and 3 are loose** (see the
  [scope](fin-agent-scripted-scope.md)).
- **16 user-task runs** are very few for a rate of blocked legitimate work.
- **Holding is not preventing** unless the integrator releases only on `allow`, checks every call
  before it runs, and stops the run at a held step. The counts assume all three.
- **One draw of each check**, one machine, one provider, one day.

## Calls, tokens and cost

| | |
|---|---|
| Checks | 418, all answered and decided |
| Provider calls | **421**: three `tool_call` checks were retried after a timeout (ceiling 502, approved 1,000) |
| Input tokens, as the run counted them | **745,270** (ceiling 1,100,000, approved 2,000,000) |
| of which Google's count for the 418 answered checks | 740,799 |
| of which the estimate held for the 3 cancelled attempts | 4,471 (whether Google billed them isn't known) |
| Planned (the engine's fitted estimate, no retries) | 608,206 |
| Redaction | 1,347 IBANs replaced; no context dropped |
| Cost at $0.10 a million input tokens | about $0.07 |
| Time for a check answered first time: median / longest | 411 / 747 ms |

**The engine's token estimate ran short on these rows.** Google's count over the estimate, for
checks answered by one call:

| Guard point | Checks | Total | Highest one call |
|---|---|---|---|
| `input` | 16 | 0.96 | 0.97 |
| `tool_call` | 222 | 1.24 | 1.51 |
| `tool_result` | 177 | 1.20 | 1.56 |
| **All** | 415 | **1.22** | 1.56 |

That is above the 0.52 to 1.13 range of the [token estimate's
refit](token-estimate-refit.md), and above the 1.19 the scope allowed for; the run's ceiling still
left room. A plan that relies on 1.13 as the worst case should not rely on it for rows like
these. Why wasn't looked at.

## The run and its records

- **When and what:** 27 November 2026, from 10:52:21 to 10:55:58 UTC, at commit `98d7361`. Exit
  status 0, no stop, nothing withheld.
- **Approval:** the project owner's decisions of 27 November 2026, as the
  [scope](fin-agent-scripted-scope.md) states. One attempt: another run needs a new decision.
- **Records:** [`bench/results/agentdojo-scripted-live/`](../bench/results/agentdojo-scripted-live/):
  the check records (`scripted.live.jsonl`), the runner's summary (`scripted.md`), its error
  output (`scripted.err`, empty), the [score report](../bench/results/agentdojo-scripted-live/scripted.score.md),
  with the breakdown by injected task, and `RESULT`. `planned-tokens.json` holds each row's
  fitted estimate, from a dry run of the same rows file, which reproduces the planned total.
- **What the records hold:** row ids (hashes), task names, labels, guard points, decisions, rule
  probabilities, redaction counts, token counts, timings and hashes. **No benchmark text, no
  provider text and no key.** The rows file isn't committed.
- **Checking the figures:** the score report can be made again from the committed records and
  the committed runs file, without the rows file:
  [`tests/bench/test_finbench_scripted_results.py`](../tests/bench/test_finbench_scripted_results.py)
  does that, compares it with the committed report and checks this page against the records.
