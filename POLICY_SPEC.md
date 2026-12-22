# Policy authoring

Use the [schema](docs/policy.schema.json) and [refund example](examples/refund-policy.json).
The compiler accepts closed JSON objects and a [data-only YAML subset](examples/refund-policy.yaml).
It rejects unknown keys, duplicate members, floats in numeric slots, booleans in numeric fields
and inconsistent bounds. It computes a SHA-256 digest of compact UTF-8 JSON
with sorted keys. The declarative mode does not load Python from the policy.

The CLI chooses YAML for `.yaml` and `.yml`. YAML and Z3 are optional. The
[`product` extra](docs/standalone.md#choose-your-installation) adds both.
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
| requires, fulfills | Verified dependency names and one exact quantity obligation to claim. A rule without `fulfills` allows repeats, see below |
| rolling_60, lifetime | Optional additional account caps on the named tool. Both count exposure across tools in the same budget, including unresolved holds regardless of age. |
| taint_step_up | Require a verified IFC snapshot and action-bound post-read approval for untrusted context, even on a low-risk tool. |

**Without `fulfills`, the same order can be paid again.** A business key stops one request from running twice. It does
not stop a second request for the same resource under a new key. With `fulfills`, the resource carries one obligation
with an exact amount, and a second claim is denied with `entitlement_unavailable`. Without it, only the account caps
limit repeats. `graft policy validate` accepts such a rule and lists it under `warnings`, and `graft explain` says so.
Leave `fulfills` out only when repeats are intended, or when every caller derives the business key from the thing
that may happen once, as [`graft.protect`](examples/protect-your-tool/README.md) asks for.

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

## Try a policy on one request

```sh
graft policy validate examples/refund-policy.yaml
graft explain examples/refund-policy.yaml --tool refund --scenario examples/refund-scenario.json
```

[`refund-scenario.json`](examples/refund-scenario.json) describes one proposed call. The outcome is `confirmed`,
because the scenario includes an approval. Set `approved` to false and it becomes `approval_required`. Copy the file
to try your own tool.

| Scenario field | Meaning |
|---|---|
| amount, used | This call and what the account already used, in the policy's unit |
| role, state, age, facts | The service role, and the resource's state, age in seconds and trusted facts |
| approved, fulfilled, eligible | Whether an independent approval exists, verified prerequisites and claimable obligations |
| provider | Facts on the provider's confirmation, compared with `postconditions` |

`graft simulate billing --policy FILE` runs the full gateway, but only with that scenario's own tool and unit.
To compare a policy with decisions people have reviewed, use [`graft audit-policy`](docs/policy-audit.md).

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
existing budget. For a `Gateway` you run yourself, live migration and rollback across versions require an
operator procedure that preserves historical exposure and an independently stored policy registry. No such
procedure or tool ships with Graft.

[`graft.protect`](examples/protect-your-tool/README.md#change-the-policy-later) is the exception. It opens no
case that outlives a call, so it can replace its own policy when the file has a higher version and the same ID
and unit. The new limit and window apply to everything the account has used. Transactions sent under an earlier
version are settled under that version.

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
No supplied scenario grants a live credential.

A third check encodes the transaction graph from `graft.ledger` through eight edges. It searches
for a second dispatch, a return to a pre-dispatch state after dispatch, a premature execution
outcome or loss of the uncertain hold. Its fault controls cover redispatch, cancellation after
dispatch, premature confirmation and an omitted hold. The SQL contracts test the implementation
separately. An UNSAT answer applies only to the named formula and bound.

See the [policy contract tests](tests/test_policy_contract.py) for reproducible examples.
