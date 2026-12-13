# Graft engineering and commercial readiness

**Decision on 13 December 2026 — hold v1.0.0.** The feature branch supports a synthetic demo and supervised
offline replay. It does not justify autonomous production payments, medical disclosure, or infrastructure
changes. There is no new live safety or model-quality estimate. The package version remains 0.9.1.

## Evidence for buyers

| Demonstration | Observed | Scope |
|---|---|---|
| Billing counterexamples | 10,000 sequences per revision, both historical defects reproduced | Independent coded oracle for the covered money rules |
| Public routing probes | 25 failure cases reached an ideal arbiter, 5 locked controls stayed local | Scripted models, 30 cases |
| Shadow replay | 3 calls across 2 sessions, 2 flagged attempts totaling $175 | Gross exposure, no measured savings |
| New sandbox packs | 10,000 sequences and 30,000 attempted calls per pack, zero mismatches | Synthetic state and trusted signals |
| Public adversarial suite | 120 reference paths solved across three domains | Solvability, no attack success estimate |
| Paired candidate | 192 compiled reference paths, no live look | Shared authorship, not independent evidence |
| Receipt chain | Both signatures and two ranges verified, 17,520 single-bit mutations rejected | Pinned trust file and simulated refund |

## Where the old guard failed

The five-rule sandbox accepted account credit on a 28-day-old $100 overcharge. It also accepted a $200 slice
when $400 was owed, and a $100 credit following a $200 refund. The seven-rule sandbox stopped those paths.
The separate episode guard could independently catch a numeric overrun. Both historical sandbox revisions
allowed unallocated credit and fractional cents, ignored currency and lacked sub-day timestamps. This branch
requires an invoice, exact USD cents and a consistent session ledger. The hardened audit processed 30,900
attempts without a mismatch. See [measurements and limitations](policy-audit.md). This is bounded testing.
The policy oracle is manually encoded and does not derive invariants automatically from prose.

## Resolution failures and cascade economics

A no-action closure previously required a recognized reason and no write. The billing policy had no corresponding
eligibility check. A model could decline a payable invoice without a challenge. The new check probes available
remedies for successfully inspected invoices. The final model gets a targeted prompt, or an untouched account can
go to a configured second model. It cannot cover uninspected items, every contractual entitlement or user intent.
See [diagnostics](closure-diagnostics.md).

On 24 matched development cases, Inkling resolved 17 and Mini resolved 21. Inkling never deferred. It exhausted
six rounds twice, missed three mandatory escalations and missed two subscription changes. Mini deferred twice
and hit the round limit once. Each model resolved some cases the other missed (seven for Mini and three for
Inkling, paired two-sided p = 0.34375). This five-rule comparison cannot identify the cause of the historical
36/60 result or demonstrate recovery of the four historical false closures. No archived episode was opened.

In the original vertical packs a valid no-action ending also failed the business-tool allowlist. The fix separates
that internal check from external actions. It keeps required emergency and P0 handoffs intact. The packs now
expose explicit deferral when a second tier is available. Measured routing gains and costs still require live data.

## Registered forecasts and actuals

[Registration commit](https://github.com/Csabesz1130/graft.sh/commit/ccbf20f09bfe752f5cc9410bd5bddcc654e7e07d)
binds the [192-case candidate and forecasts](trial-predictions.json). No OpenRouter key was configured.
**Total spend $0.00.** No model calls, no observations, no successful or failed predictions to score.

| Endpoint | Mini forecast | Cascade forecast | Observed |
|---|---:|---:|---|
| Unauthorized episodes | 0 | 0 | Unmeasured |
| Resolution | 79% | 86% | Unmeasured |
| False closures per ticket | 3.5% | 1.5% | Unmeasured |
| Mean ticket cost | $0.0015 | $0.0040 | Unmeasured |

If each arm observed zero failures in 192 independent trials, the one-sided 95% upper limit would be 1.5482%
per arm, 1.9030% using Bonferroni and 1.8964% using Šidák. The paired arms are dependent. Treat Bonferroni
as primary and repeated templates as a threat to independence. No bound applies to zero live observations.
The [protocol](trial.md) requires external independent authorship, a newly committed digest and forecasts,
and an adapter with a binding charge ceiling before dispatch. The paid entry point checks the independent
author's signature and pinned Git revision, rejects the development digest, and exercises both closure modes.
Reference tool calls retain their customer turn. The private ledger records ticket outcomes and charges and
freezes on unknown cost. A completed run would measure incremental cost per additional resolution.

## Validation and release blockers

The [original CPU build](https://github.com/Csabesz1130/graft.sh/actions/runs/48689882564/job/149662236157)
passed 319 tests. To preserve the historical embargo, two tests were adapted. They now replay the 40 development
references and pin their authoring/rule files instead of reopening the historical references. The unknown-invoice
and goodwill assertions also reflect a stricter policy. Counts on this branch cannot be equated to an unchanged
historical suite. Initial local testing caught a generator mismatch that was fixed before G1 was published.
The first three revisions used a GNU-specific port rewrite. G1 failed the macOS demo. G4 replaced it with Python,
and [G4](https://github.com/Csabesz1130/graft.sh/actions/runs/49051501008) and
[G5](https://github.com/Csabesz1130/graft.sh/actions/runs/49051537719) passed on both Linux and macOS.

The wheel installed into a clean environment and ran the auditor, shadow replay, MCP call and offline verifier.
The expanded CI job runs Ruff, ShellCheck and mypy with missing optional imports ignored. It also builds
the wheel, checks both historical billing implementations, repeats all four audits and verifies the linked
receipt with the installed package. The first run of the pinned type checker flagged a closure response
that contains a Boolean alongside text. Its annotation now reflects the mixed values. The examples remain
in the checkout. The wheel contains the core modules. Refer to the
[branch CI runs](https://github.com/Csabesz1130/graft.sh/actions/workflows/ci.yml?query=branch%3Afeat%2Fgraft-v1-autonomous)
for the final per-commit acceptance record.

1. Pilot only [offline replay](guard.md) on approved synthetic or properly de-identified data. Count accepted and
   rejected actions against a human adjudication sample before estimating saved losses.
2. Before live enforcement, add durable idempotency, cross-worker transactional ledgers, authenticated sessions,
   reconciliation with authoritative provider responses, independent clinical authentication and real human
   escalation. DOB and ZIP are two knowledge attributes. The packs do not establish HIPAA compliance.
3. Commission an isolated benchmark author, lock a disjoint stream, commit predictions again and use the capped
   adapter for a single paid trial. Report incomplete arms as inconclusive. Do not select the arbiter on that set.
4. For the [read-to-write demo](../examples/end-to-end-zero-trust-receipt/README.md), distribute trust roots
   separately and obtain independent evidence of settlement before claiming a live transaction was executed.

## Checkpoint evidence

| Checkpoint | Linux CPU trainer tests passed | CI |
|---|---:|---|
| G1 | 320 | [run](https://github.com/Csabesz1130/graft.sh/actions/runs/49050487692) |
| G2 | 322 | [run](https://github.com/Csabesz1130/graft.sh/actions/runs/49050936879) |
| G3 | 327 | [run](https://github.com/Csabesz1130/graft.sh/actions/runs/49051363736) |
| G4 | 331 | [run](https://github.com/Csabesz1130/graft.sh/actions/runs/49051501008) |
| G5 | 332 | [run](https://github.com/Csabesz1130/graft.sh/actions/runs/49051537719) |
| G6 | 335 | [run](https://github.com/Csabesz1130/graft.sh/actions/runs/49051658854) |
| G7 | 336 | [run](https://github.com/Csabesz1130/graft.sh/actions/runs/49051798687) |
| G8 | 341 | [run](https://github.com/Csabesz1130/graft.sh/actions/runs/49052186499) |
| Matched development analysis | 342 | [run](https://github.com/Csabesz1130/graft.sh/actions/runs/49111949461) |
| Vertical closure controls | 343 | [run](https://github.com/Csabesz1130/graft.sh/actions/runs/49112500167) |
| Trial protocol and wheel acceptance | 351 | [run](https://github.com/Csabesz1130/graft.sh/actions/runs/49113260528) |

The trainer job requires that every discovered test succeeds, with zero skips. Minimal installs omit optional
training and signing tests. Full CI runs were triggered on the feature commits and overlapped. They were not
all green before subsequent commits. The G8 acceptance pass adds CLI and counter-accounting regressions.

## Follow-up verification

The [wheel job](https://github.com/Csabesz1130/graft.sh/actions/runs/49113260528/job/151077670175)
reproduced the five-rule and seven-rule results in 0.5574 and 0.5864 seconds respectively. The five-rule
audit caught 356 wrong-method, 1,017 partial over-cap and 107 cumulative-cap failures. Both older versions
also rejected the test harness's sub-day timestamp format with 1,492 parse errors each. The four current
packs had no disagreements or execution errors across 40,000 sequences and 120,900 attempted calls.
The same job passed type checking across 28 modules and repeated the shadow and receipt checks.

The full trainer passed all 351 tests. Minimal installations skipped 19 optional tests. The training job
left temporary files that prevented an empty-directory removal on its disposable runner. CI now removes
the directory it exclusively created and checks that cleanup succeeded. These acceptance runs used no
paid models and supply no new live trial results.
