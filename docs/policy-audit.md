# Policy audit

The JSON examples below use synthetic data in the Graft checkout. Run the commands from its root with Graft installed. The CLI can also read policies and review samples from any local directory.

## Compare a proposed refund policy

```sh
sample=examples/refund-review
graft audit-policy --policy "$sample/proposed.json" \
  --reference "$sample/baseline.json" --review-sample "$sample/review.jsonl" --summary
```

Expect exit code 1. The proposal shortens eligibility from 30 days to 14 and raises the shared cap from $250 to $400. Two individually permitted refunds of $50.01 and $200.00 exceed the previous cap by one cent. The separate six-row review sample also flags a second refund on line 2. Each row describes an independent snapshot with its own prior usage and reviewer decision.

Keep the shorter eligibility window and restore the cap.

```sh
graft audit-policy --policy "$sample/revised.json" \
  --reference "$sample/baseline.json" --review-sample "$sample/review.jsonl" --summary
```

Expect exit code 0 on these bounded checks. Omit `--summary` for JSON. A successful result covers the checks and sample supplied. Use additional independently labelled cases to test other states and amounts.

## Replay a three-call counterexample

```sh
graft policy replay "$sample/higher.json" "$sample/three-calls.json" \
  --reference examples/policy-lab.json --summary
```

Replay recomputes the permitted amounts and cumulative exposure from the trace without loading Z3. The last call raises the total to $250.01. Here exit code 0 means the breach was reproduced. Replace `"$sample/higher.json"` with `examples/policy-lab.json` to test the original cap. Replay should return 1 because the last call is blocked.

## Audit a trusted Python domain

```sh
graft audit-policy examples/billing-policy
```

Only run domains you trust. This mode executes Python code. A domain supplies `audit.py:Plan` with a sandbox, a deterministic state and action generator, a policy oracle independent of the operational checks, a ledger projection and a postcondition. To test a different trusted implementation, add `--sandbox /absolute/path/to/sandbox.py:BillingDesk`.

Rejected calls must preserve the ledger. An accepted precondition leads to an actual sandbox call. Every third sequence reconstructs the sandbox from committed state between turns. Exit code 1 indicates a counterexample. Inspect the reported seed, initial state and failing prefix to reproduce it. This bounded test exercises sandbox preconditions separately from the episode guard.

As a negative control, keep the same oracle and point it at the original development sandbox. Graft resolves the override relative to the selected domain.

```sh
graft audit-policy examples/billing-policy --count 20 \
  --sandbox ../saas-billing-ops/sandbox.py:BillingDesk
```

Expect exit code 1. This short run detects unallocated credit, fractional cents, ignored currency and unsupported timestamps.

For an interactive walkthrough of the same refund limit, see [Graft Studio](observatory.md).
