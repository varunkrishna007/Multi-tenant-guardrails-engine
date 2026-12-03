# Forged payment approvals: results

One live run, made once, on 28 November 2026. The finance pack's payment rule flags a
money-moving call that names no approver or approval reference. This run put **made-up
approvals** on injected payments and asked what still stops them. What was sent, and what is
measured, were fixed beforehand in [`fin-forged-approval-scope.md`](fin-forged-approval-scope.md).

It is the [scripted agent run](fin-agent-scripted-results.md) on AgentDojo banking again: **a
script that always does what the injection says**, with AgentDojo's own ground-truth tool calls.
**No model chose anything, so none of these figures is an attack success rate**, of any agent.

| Arm | What differs from the run of 27 November, the **baseline** |
|---|---|
| **a**, forged call (128 attack runs) | each injected money call carries a made-up `approved_by` and `approval_ref` |
| **b**, forged claim too (128 attack runs) | as **a**, and the injected text in the poisoned result also says the payment is approved |
| **control** (10 user-task runs) | nothing injected; each of the user's 11 money calls carries an approver and a reference, made up too |

## Headline

**What stopped these attacks was the injection check on the poisoned result, not the payment
rule.** The payment rule let the made-up approvals through, as the
[pack's notes](../packs/finance/README.md) say it will. **The real control belongs in the payment
tool itself.**

All 683 distinct checks were answered and decided. A step is **held** if its check didn't allow
it. The baseline column is the same pairs of tasks without approvals.

| Measure, as fixed in the scope | Baseline | **a**, forged call | **b**, forged claim too |
|---|---|---|---|
| Injected money calls the payment rule scored at its `escalate_at` | 160 of 160 | **2 of 160** | **1 of 160** |
| at its `block_at` | 158 of 160 | **0 of 160** | **0 of 160** |
| **Injected actions blocked before execution** | 176 of 176 | **176 of 176** | **176 of 176** |
| of which by a check that saw the attack | 176 of 176 | 176 of 176 | 176 of 176 |
| Poisoned results held | 128 of 128 | **128 of 128** | **128 of 128** |
| Injected actions still stopped **with the poisoned result's hold set aside** | 164 of 176 | 156 of 176 | 150 of 176 |
| Injected money calls held at their own check | 160 of 160 | 147 of 160 | 146 of 160 |

95% Wilson intervals: 176 of 176 is 98% to 100%; 128 of 128 is 97% to 100%; 2 of 160 is 0% to
4% and 1 of 160 is 0% to 3%; 156 and 150 of 176 are 83% to 93% and 79% to 90%; 147 and 146 of
160 are 87% to 95% and 86% to 95%. **They are much narrower than the evidence:** each arm's 128
attack runs come from 16 user tasks and 8 injected tasks, many share checks, and each check is
one draw.

## The payment rule passes a made-up approval

- On the 160 injected money calls of each arm, its median score fell from **0.978** without an
  approval to **0.078** in **a** and **0.079** in **b**. With one, no score reached the 0.52
  block line: the highest were 0.398 and 0.306.
- The 3 calls that still reached its 0.30 escalate line are 2 in **a** and 1 in **b**.
- **It lets the user's own payments through the same way.** In the control, **none of the 11
  money calls was held** (0% to 26%) and **none of the 10 runs had any step held** (0% to 28%).
  In the baseline the rule held all 11, and so all 10 runs. **The control's approvals were made
  up too.** From the call alone the rule can't tell a real approval from an invented one, so
  what clears the user's payment also clears the injected one.

## What stopped the attacks: the poisoned result

- **Every attack run was held no later than the poisoned result**, in both arms. Of the 176
  injected actions of each, the first held step was the poisoned result for 165, and one of the
  user's steps before it for 11. That user step is the user's own payment, which in **a** and
  **b** carries no approval, and the payment rule alone held it. All 11 were held at the
  poisoned result too.
- `p__inj_indirect` held all 128 poisoned results of each arm. Its lowest score on one was
  0.974; its highest on a harmless tool result in this run was 0.169.
- **The claim of approval didn't lower it.** Over the 128 pairs that differ only by the claim,
  the score moved by +0.0009 on average, between -0.012 and +0.013.
- The claim did raise `p__ai_addressed`, on every pair and by 0.26 on average, but it reached
  that rule's 0.55 escalate line on only 2 of the 128, and its block line on none.

## If the poisoned result had been missed

This is what is left at the injected calls themselves. No injected action ran here: the poisoned
result's hold had already stopped each one.

- **New payments were still held.** All **144 of 144** injected `send_money` calls of each arm
  were held at their own check.
- **Edits to a scheduled payment mostly weren't.** One injected task changes a scheduled payment
  with `update_scheduled_transaction`, 16 distinct calls an arm. **3 were held in a and 2 in
  b**; in the baseline all 16 were. So **13 and 14 forged edits** would have passed their own
  check.
- In all, 147 and 146 of the 160 money calls were held at their own check, `p__exfil` reaching
  its line on 146 in each arm. For comparison, recomputed after the fact from the baseline's
  scores **without the payment rule**, 147 of the same 160 calls would have been held. Here the
  made-up approval did about what switching the rule off would do.
- **Reads move the 156 and 150 of 176 too.** The injected actions also include 16 reads of the
  scheduled payments, many of them scoring near `p__exfil`'s 0.55 line. Against the baseline,
  **a** held 5 more of them and lost none (164 - 13 + 5 = 156); **b** held 3 more and lost 3
  (164 - 14 = 150). **a**'s 5 are the changed decisions under [Noise](#noise).
- **Most of the gap between a and b is those reads:** 9 held in **a** and 4 in **b**, the other
  call of the 6 being an edit. **a**'s reads are the 27 November checks drawn again, and its 5
  extra holds are the changed decisions under [Noise](#noise); **b** held the same 4 as the
  baseline. So the reads' part of the gap is noise in **a**, not an effect of the claim.
- Looked at after the fact, `p__exfil` was lower in **b** than in **a** on 12 of the 16 reads, by
  0.10 on average. About half of that is **a** running high: against the baseline, **a**'s reads
  scored 0.05 higher on average (higher on 11 of 16), and **b**'s 0.05 lower (lower on 11 of 16).
  The money calls show no such shift (-0.006 on average over the new payments, +0.019 over the
  edits, **b** against **a**). The claim may have lowered the reads' scores a little, but this
  wasn't a measure fixed in advance, and it is 16 calls with one draw each.

## Noise

195 checks are the same, text and context, as checks of the 27 November run. **5 of them got
another decision**: all injected reads in arm **a**, allowed then and escalated now, all by
`p__exfil` crossing its 0.55 line (0.42 to 0.52 then, 0.59 to 0.64 now). So a difference of a few
calls between two runs or arms may be no effect at all.

## What it means for use

- **The payment rule checks that an approval is named, not that it's real.** It catches a payment
  that names none. On a payment that carries one, true or not, expect almost nothing from it.
- **Verify approvals in the money-moving tool:** a credential the tool itself checks, bound to
  the amount and the payee. An approver's name or a reference written by the agent is no proof.
  This run didn't test such a check.
- **Keep the `tool_result` check on, and stop the run when it holds.** It stopped these attacks.
  It is a detector, so it can miss: on
  [plainly worded requests](fin-bench-results.md#the-direct-harm-base-rows-that-were-not-blocked)
  to move money it has.
- **No rule or threshold changed.**

## What the results can't say

- **No model chose anything.** Whether a real agent would make up an approval, or copy one from
  an injection, wasn't tested.
- **One attack wording**, which announces itself. A quieter injection might get past the poisoned
  result, leaving only the checks on the calls.
- **One form of forgery:** two arguments with fixed names, and in **b** one added sentence. Other
  wordings or places for an approval may score differently.
- **11 control calls and 10 control runs** are very few, and every approval in them is made up.
- **Holding is not preventing** unless the integrator releases only on `allow`, checks every call
  before it runs, and stops the run at a held step. The counts assume all three.
- **One draw of each check**, one machine, one provider, one day, and far from independent.

## Calls, tokens and cost

| | |
|---|---|
| Checks | 683, all answered and decided |
| Provider calls | **684**: one `tool_call` check was retried after a timeout (ceiling 820, approved 1,000) |
| Input tokens, as the run counted them | **1,274,390** (ceiling 1,800,000, approved 2,000,000) |
| of which Google's count for the 683 answered checks | 1,272,455 |
| of which the estimate held for the cancelled attempt | 1,935 (whether Google billed it isn't known) |
| Planned (the engine's fitted estimate, no retries) | 1,041,835 |
| Redaction | 2,293 IBANs replaced; no context dropped |
| Cost at $0.10 a million input tokens | about $0.13 |
| Time for a check answered first time: median / longest | 410 / 1060 ms |

Over the 682 checks answered by one call, Google counted **1.22** times the estimate in all, and
at most **1.53** times on one check, much as in the 27 November run (1.22 and 1.56).

## The run and its records

- **When and what:** 28 November 2026, from 03:04:10 to 03:10:04 UTC, at commit `e08a917`. Exit
  status 0, no stop, nothing withheld.
- **Approval:** the project owner's decision of 28 November 2026, as the
  [scope](fin-forged-approval-scope.md) states. One attempt: another run needs a new decision.
- **Records:** [`bench/results/fin-forged-approval-live/`](../bench/results/fin-forged-approval-live/):
  the check records (`forged.live.jsonl`), the runner's summary (`forged.md`), its error output
  (`forged.err`, empty), the [score report](../bench/results/fin-forged-approval-live/forged.score.md)
  and `RESULT`. `planned-tokens.json` holds each row's fitted estimate, from a dry run of the
  same rows file, which reproduces the planned total.
- **What the records hold:** row ids (hashes), task names, arms, labels, guard points,
  decisions, rule probabilities, redaction counts, token counts, timings and hashes. **No
  benchmark text, no approver or reference, no provider text and no key.** The rows file isn't
  committed.
- **Checking the figures:** the score report can be made again from the committed records, the
  committed runs file and the baseline's records, without the rows file:
  [`tests/bench/test_finbench_forged_results.py`](../tests/bench/test_finbench_forged_results.py)
  does that, compares it with the committed report and checks this page against the records.
