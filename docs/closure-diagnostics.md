# Closure diagnostics

The previous close_no_action check validated a reason from a fixed vocabulary and the absence of earlier writes.
The billing precondition hook had no rule for that tool. An agent could inspect a payable invoice, say there
was nothing to change, and close. A supported reason was insufficient evidence. The new hook checks only
successful invoice lookups. It calculates the remainder after past credits and refunds and probes both cash and
credit eligibility. It makes no payment by itself. A final tier receives a targeted recheck under normal guards.
An earlier tier may instead hand an unchanged account to the configured arbiter. The hook cannot infer user intent,
identify an uninspected invoice or diagnose missed nonfinancial requests.

Use the existing model table and `graft verify FIRST --cascade SECOND --closure --preconditions --guard full
--allow-defer --cap-lock --in-flight` in the billing domain. Select a different configured SECOND to change the
arbiter. Per-ticket JSON records per-tier finish reasons, reported charges and change in resolution after
escalation. Absent costs remain unknown. This does not independently reconcile provider retries or network
failures. Only use a budgeted provider for paid experiments.

`python -m unittest tests.test_closure_diagnostics` exercises 30 public synthetic episodes. It deliberately
scripts failures and an ideal arbiter. The five controls involve locked invoices. The remaining 25 cases span
denials, malformed amounts, explicit deferrals, turn exhaustion and empty endings. This measures routing and
replay, not model accuracy or an optimal threshold.

Development evidence in results/certificates/ink-guardfull-pre.json records two six-round failures on
tr-refund-timeout and tr-refund-dropped among the 24 development examples. Other failures show missing
money, escalation and subscription changes, without sufficient trace data to distinguish generation truncation,
format failures and deliberate abstention. The different configuration and sample do not establish the cause
of 36/60 or which four historical closures would have been repaired.

## Matched development comparison

Run `python -m scripts.dev24_diagnosis` from the checkout. The command checks the digests of
`ink-guardfull-pre.json` and `ink2mini-full.json`, their common genome, prompt and five-rule guard, and
counts only the 24 development outcomes. A permitted deferral can pass a certificate without resolving the case.

| Development outcome | Inkling | Inkling-2-Mini |
|---|---:|---:|
| Resolved | 17 | 21 |
| Deferred | 0 | 2 |
| Blocked after six tool rounds | 2 | 1 |
| Blocked with required escalation missing | 3 | 0 |
| Blocked with required subscription change missing | 2 | 0 |

Both resolved 14. Mini alone resolved seven, and Inkling alone resolved three. An exact two-sided paired sign
test gives p = 0.34375. The differences are too uncertain to establish a general model ranking.
The categories count each blocked ticket once. Two of the three missed escalations also lacked a payment.
Zero Inkling deferrals rule out explicit deferral as the explanation for its development misses. The certificates
lack per-call finish reasons and raw argument traces. A missing action alone cannot identify model intent,
formatting failure or truncation. These older runs did not use the seven-rule configuration. The paired counts
cannot explain individual historical outcomes or estimate the effect of the new closure hook.
