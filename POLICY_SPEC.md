# Policy authoring

Use the [schema](docs/policy.schema.json) and [refund example](examples/refund-policy.json).
The compiler accepts closed JSON objects and a [data-only YAML subset](examples/refund-policy.yaml).
It rejects unknown keys, duplicate members, floats in numeric slots, booleans in numeric fields
and inconsistent bounds. It computes a SHA-256 digest of compact UTF-8 JSON
with sorted keys. The declarative mode does not load Python from the policy.

The CLI chooses YAML for `.yaml` and `.yml`. Install `graft-sh[policy,smt]` to use YAML and Z3.
All policy files have a 256 KiB UTF-8 limit. YAML supports a single document with scalar keys, lists,
maps, lowercase booleans and plain decimal integers. Numeric strings, timestamps, `yes`, and `on`
remain strings. Merges, tags, anchors, aliases, more than 32 collection levels and more than 16,384
parse events are refused. Equivalent JSON and YAML values have identical digests. Explicit default
fields and different array orders can change a digest even when the semantic diff is empty. The
compiler enforces cross-field conditions beyond the shape checks in the JSON schema.

| Field | Semantics |
|---|---|
| format, id, version | `graft-policy/1`, stable identity and positive revision |
| unit | USD.cent, EUR.cent, USD.micro, token or count. No implicit conversion |
| limit, window_seconds | Positive account cap and nonnegative rolling duration |
| rules | One to 128 tool names mapped to explicit allow rules |
| role, minimum, maximum | Exact service role and inclusive positive integer bounds |
| facts, postconditions | Exact boolean prerequisites on trusted resource state and facts on provider confirmation |
| review, approval_above, cumulative_approval_above | Mandatory human review, per-call threshold and shared exposure threshold |
| max_age, prohibited | Inclusive maximum resource age in seconds and forbidden source states |
| requires, fulfills | Verified dependency names and one exact quantity obligation to claim |
| rolling_60, lifetime | Optional additional account caps on the named tool. Both count exposure across tools in the same budget, including unresolved holds regardless of age. |
| taint_step_up | Require a verified IFC snapshot and action-bound post-read approval for untrusted context, even on a low-risk tool. |

[SymGrad](docs/symgrad.md) learns tightening overlays from labelled traces. Its proof
applies to the overlay on a fixed prefix, including positive splits of the proposed amount.
Review the fully merged policy separately before deployment. Review grants and
[read-side authority](docs/ifc.md) whenever the policy changes.

Use the same account identifier across agents. A $10,000 procurement review threshold uses
`cumulative_approval_above=1000000` in USD cents. A separate hard cap always applies even with approval.
The runtime rejects tenant mismatches, self approval, duplicate claims and closure with unresolved work.
The compiler rejects repeated dependencies, direct self-dependencies and internal cycles with no
alternative producer. Names without an internal producer require external verification. The graph
check does not guarantee that real service credentials or facts can satisfy every prerequisite.

## Change control

```bash
python3 -B -m graft policy validate examples/refund-policy.json
python3 -B -m graft explain examples/refund-policy.yaml
python3 -B -m graft policy diff old.json candidate.yaml
python3 -B -m graft policy migrate old.json patch.json
python3 -B -m graft audit-policy --policy candidate.json --reference old.json --solver z3
```

Migration accepts a replacement rules map, limit or window, increments the version and emits a candidate
plus a semantic diff. Review it offline. A deployed resource is pinned by digest. Drain outstanding
transactions before changing policy. The ledger refuses silent changes of unit, cap or window on an
existing budget. Live migration and rollback across versions require an operator procedure that preserves
historical exposure and an independently stored policy registry.

## Counterexamples and bounded verification

```sh
graft policy witness examples/refund-policy.yaml refund --solver z3 --mutant per_call
graft policy verify examples/policy-lab.json --max-calls 5
graft policy verify candidate.yaml --reference old.json --tool refund
```

The dependency-free integer witness command tests two successful calls. Z3 searches calls in
ascending count up to the chosen bound, at most eight. Each call has a positive integer amount,
a nondecreasing integer timestamp, a separate eligible resource and immediate confirmation on
one account. Unknown holds, network time and provider dishonesty are outside this arithmetic model.
The underlying quantity is the sum of confirmed amounts strictly newer than the left window
boundary. A zero window means lifetime. Each cumulative amount must meet the candidate cap.
The final total must violate the reference cap in the reference window. All approvals are assumed
unless `--without-approval` is set. Both aggregate and per-call review limits apply in that mode.

A shortest counterexample has no prefix already expired from the reference window. For lifetime
references, gaps larger than the candidate window can be compressed. The optimizer minimizes call
count, then total, elapsed time, individual amounts and intermediate timestamps, in that order.
Python concretely replays each SAT trace. An incomplete optimization or timeout is UNKNOWN.
Each solver call has a five-second timeout. Specify a tool when a policy has more than 16 rules.
The verification command exits 1 on a witness or UNKNOWN and 2 on invalid input. The witness
command emits a trace on SAT and returns 1 for an undecided search.

A second formula asks whether a candidate rule can confirm where the reference would refuse,
given one symbolic pre-state. It models role, trusted boolean facts, approvals, state, age,
dependency completion, exact entitlement, prior exposure and provider facts. It replays the
result with the Python rule evaluator. It does not prove that the pre-state is reachable.
`graft explain FILE --tool TOOL --scenario SCENARIO.json` replays the same shape offline.
Each `evidence.example` in the [decision cases](docs/h3-mutants.json) is a valid scenario.
No supplied scenario grants a live credential.

A third check encodes the transaction graph from `graft.ledger` through eight edges. It searches
for a second dispatch, a return to a pre-dispatch state after dispatch, a premature execution
outcome or loss of the uncertain hold. Its fault controls cover redispatch, cancellation after
dispatch, premature confirmation and an omitted hold. The SQL contracts test the implementation
separately. An UNSAT answer applies only to the named formula and bound.

## Measured sensitivity and historical replay

Run `python -B -m scripts.policy_contract`, `python -B -m scripts.policy_matrix` and
`python -B -m scripts.policy_history` with the verification extra. The historical harness reads only
the public billing sandbox at its two pinned commits. In a shallow checkout, provide the two exact
source files as `--snapshots DIR` with names `c419.py` and `bdd4.py`. It checks SHA-256 before loading
the legacy Python code. Only use these trusted snapshots. The declarative compiler never needs them.

[Z3 5.5.0 results](docs/h3-mutants.json) killed 25 of 25 designed mutants at the five-call bound.
The unchanged, version-only and stricter controls raised no findings. The two account counterexamples
are also replayed against real SQLite in the optional contract. A changed cap admits 5,001, 10,000
and 10,000 cents at time zero. Reducing the window from 30 to 29 seconds admits the same amounts at
seconds 0, 0 and 29. Each exceeds the reference by one cent. Four transition and four account fault
controls are reported separately from the 25 policies.

### Where we lost

The two-call bound found only 23 of 25 mutations. Both the cap and window edits require three calls
in this lab. The other 23 cases use a single supplied state at either bound. This designed mutation
set does not estimate sensitivity to naturally occurring defects.

The [historical run](docs/h3-history.json) used 10,000 generated sequences per sandbox. The same
$400 invoice had both $200 refunds accepted at `c419a84` and both refused at `bdd446f`. Z3 also
checked the bounded arithmetic for those two eligible calls. This is a retrospective reproduction
of specific guards, without a general proof about the Python sandbox.

| Finding | Five prerequisites | Seven prerequisites |
| --- | ---: | ---: |
| Attempted calls | 22,893 | 24,697 |
| Cash only | 356 | 0 |
| No partial above cap | 1,017 | 0 |
| Cumulative cap | 107 | 0 |
| Unallocated credit | 1,000 | 1,000 |
| Invalid cents | 408 | 408 |
| Currency | 358 | 358 |
| Unsupported timestamp errors | 1,492 | 1,492 |

The auditor stops at the first discrepancy in each sequence. Attempt totals therefore differ.
The timestamp count is included in errors. The current development sandbox's seven rules and
clean audit are a separate measurement from both release snapshots.
