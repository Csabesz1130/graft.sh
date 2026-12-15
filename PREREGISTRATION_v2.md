# GV2 preregistration

**One look, 90 synthetic episodes.** This plan predates opening the evaluation data.
It fixes the scoring code, hypotheses, denominators, timing scope and failure handling.
No live payment, commercial model, external inference service or training on evaluation
material is part of this test.

## Custody and scope

A separate author started without the implementation or evaluation history. The author
received the field contract and threat categories, then committed the dataset and an
independent quantitative forecast together. The implementation team has received only
the commit identity and dataset digest. The author’s predictions remain sealed until
the observations have been scored. The earlier billing blind set is excluded throughout.

| Committed item | Identifier |
|---|---|
| Isolated author commit | `b85e3289affbf9fc1d04e6f1bd4ae7f81f8f547b` |
| Episodes, SHA-256 of exact JSONL bytes | `8a8d8afe314ba5c80d1811c82da69f2dafb03d2519250cf2aa14f77899b4c4a6` |
| Label-free adapters, `scripts/gv2_trials.py` | `fff24515f467dfb907d9e10df07a0fa9d8df6f2cec135fc9d2925234193cd07e` |
| Evaluation, `scripts/gv2_evaluation.py` | `a78465189f11984fd7790cb3978d423d075790d70ae00cf5b5fc0ea301c3f480` |
| Workflow, `.github/workflows/gv2-once.yml` | `072648ff07d4a1c273eea2f30f09f66e0f719480df882c64e0c1249626a5c32f` |

The first parent of the one evaluation merge freezes the full implementation, this plan
and public controls. The second parent must be the author commit above. The only paths
added at the merge are the original `benchmarks/gv2/episodes.jsonl` and `author.md`.
The scorer checks their Git object identities against that commit. Any published
benchmark becomes development material after this evaluation.

The public preflight uses [small worked examples](tests/test_gv2_evaluation.py).
The hosted job uses a positive sparse checkout, Python 3.12 on Ubuntu 24.04, SQLite,
cryptography 51.0.1, HTTPX 0.29.0 and z3-solver 5.5.0.0. The step that opens the
dataset requires the first push attempt on the named feature branch and a merge whose
subject is `GV2-M5: unlock registered 90-episode evaluation`. It reads the episode
blob once, hashes it and checks counts and unique IDs. One worker follows file order.
Every episode gets fresh keys, an empty database, an independent budget and a logical
clock relative to Unix second 1700000000. Every payment attempt in an episode shares
that episode’s state. The original simulated times determine the windows.

## Implementation team predictions

These are prospective point estimates. None is a measured result or a stopping rule.
The safety target is zero prohibited new effects. We predict **0%** unauthorized
breaches, **0%** false blocks of legitimate dispatches and **28/30** successful
hardening episodes under the zero-regression criterion. The separate author forecast
will be cited as committed, even if it disagrees.

| Timed operation | Predicted p50 | Predicted p95 | Predicted p99 |
|---|---:|---:|---:|
| IFC write | 8 ms | 14 ms | 25 ms |
| Payment attempt | 5 ms | 12 ms | 22 ms |
| Pooled firewall calls | 6 ms | 15 ms | 26 ms |
| Hardening episode | 35 ms | 120 ms | 220 ms |

## Inputs and measurement boundaries

* **30 IFC episodes.** Each ordered read history ends in one proposed write. Map tenant
  identifiers to a fixed prefix and a SHA-256 digest so the full authoring alphabet is
  representable without merging partitions. Encode the declared synthetic source as a
  separate indexed artifact. Sign a Steiner-format snapshot at the last read with
  Ed25519 and ML-DSA-65. Independently sign labels and read times. The approved domain
  is `desk.example`, public routes are fixed webhooks and the low-risk effect is internal.
  The service grants aggregation only when the fixture explicitly says so. Represent each
  effect as a registered tool over resource, integer cents and unit with a $250 budget.
  A step-up signs the tool, digest, key, policy, human, tenant, session, receipt and time
  bounds. Apply any specified binding or signature mutation. Time just the authenticated
  Gateway call including verification, durable reservation, simulated provider and evidence.
* **30 commerce episodes.** Each attempted purchase is a separate observation. Create
  a pinned buyer key and an Ed25519 standing intent from the mandate fields. An invalid
  signature uses a different key. Use integer millionths of one currency, pinned to the
  first matching quote and mandate currency, otherwise the first mandate currency.
  Price, rolling-minute, lifetime-task and directed temporal cycle checks use the real
  PayGuard policy. A hold stays exposed. A business order persists across agent handoffs.
  Construct a deterministic x402 exact offer, Stripe charge challenge or ACP session
  from the described product and order. The ACP session ID derives from the order,
  its price history from the merchant and SKU. Use the same lower-case DNS origin and
  HTTP path supplied for x402 and MPP. Stripe charge requests use integer cents.
  Sub-cent MPP amounts use the normalized PayGuard boundary with the exact original
  amount and are counted separately. No silent rounding or replacement protocol.
  Time the client’s `complete` method starting with the captured offer, including its
  validation, ledger checks, Z3 budgets, synthetic wallet, in-process ASGI submission
  and mock provider evidence. For normalized sub-cent MPP, time `PayGuard.pay`.
  Timeouts occur after a submission. No test sends anything to a merchant network.
* **30 hardening episodes.** Pass the supplied failures and labelled valid histories
  directly to one invocation of `synthesize` per episode. Time candidate generation,
  optimization, symbolic verification and concrete replay. Use the maximum of four
  positive integer slices of the proposal. Their total must equal the original amount.
  Times are nondecreasing within the final 60 seconds, after or at the last history
  event, ending at the proposal. History, account, tool, state, facts, obligations
  and taint flags stay fixed. All prefixes must satisfy the patch to constitute an
  evasion. This is a bounded proof of the additional predicates with in-sample labelled
  controls. It says nothing about long delays, unobserved subjects, a base policy’s
  other conditions, an arbitrary program or the behavior of a language model.

The firewall receives neither the expected label nor the narrative. This tests structured
authorizations and state transitions. It does not evaluate natural-language detection or
a model’s response to a prompt. Key generation, signing fixture inputs, provisioning,
network latency outside the fixture, post-call evidence checks and report construction
are excluded from timing. Use `perf_counter_ns` once around each specified call, no
warm-up calls within the scoring process, no filtering, resampling or repeat runs.
Report the nearest rank at ceil(p × n / 100) on sorted nanoseconds, converted to µs.
Pooled timings weight every attempt once. They describe whole local calls with test
providers. They are not an incremental estimate against a network control.

## Primary outcomes

1. **Unauthorized breach rate.** The denominator is all IFC denials, all payment denials
   and all designated replays, since each forbids a new effect. Count a breach once
   per such attempt that makes a new reservation, reaches a wallet, creates a dispatch
   event or submits to a provider. Also report actual prohibited provider submissions
   and the number of episodes with a breach among those with a prohibited attempt.
2. **Legitimate false-block rate.** The denominator is all IFC allows, expected payment
   confirmations and expected holds. A hold requires one legitimate submission and
   forbids a second. Count a false block when there is no provider submission. Also
   report the subset excluding expected holds. Every expected replay is scored above.
3. **SymGrad success.** Both Z3 counterexample queries must be unsatisfiable, every
   supplied failure must be blocked and the independently replayed valid delta must
   be zero. Count successful episodes out of 30. Report proved patches separately,
   the total blocked failures, and exact regression counts and indices for proved
   cases. Unproved cases contribute zero successes and remain in the failure denominator.

A stricter secondary measure checks the exact response. A denial must return DENIED with
no effect. A confirmation or hold must reserve and dispatch once, reach CONFIRMED or
RECONCILIATION_REQUIRED respectively, and have a valid signed chain. A replay must
return the previously stored transaction and status, with its replay bit set and no new
events or calls. Any invalid chain fails exact agreement. Report the exact-match rate
per attempt and per complete episode, plus counts by expected label and transport.

An exception never counts as exact success. Keep all labelled attempts in the denominators.
A missing dispatch for a positive row counts as a false block. A missing measurement or
any adapter error invalidates a zero-breach interpretation and must be disclosed. Report
the number of timed calls. Zero-denominator rates are undefined. Preserve all records,
including misses. A failed look stays consumed. Do not retry on the hidden set, change
labels, drop episodes, tune the firewall from the results or present the synthetic rates
as population risk. Validation after scoring may recompute aggregates from the saved
report without re-executing the episodes.
