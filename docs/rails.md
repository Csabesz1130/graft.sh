# Check a proposed billing call

Graft can evaluate a billing request from two JSON files and an independently approved SHA-256 digest.
The standard-library runtime works offline. A decision does not issue a refund, contact a customer
or change an account.

## Try the same invoice twice

Run `graft samples examples` in an empty folder, then these commands. The [example policy](../examples/rails/policy.md)
returns an overcharge in cash through day 30 and as account credit afterward.

```bash
approved=baa16f94b67a6b7a6153b8f46ff6abf069b27582d080e083cc6c9c1cafa85488
graft check-rails examples/rails/compiled.json --approved-sha256 "$approved" examples/rails/cash.json
graft check-rails examples/rails/compiled.json --approved-sha256 "$approved" examples/rails/credit.json
```

Both requests use a synthetic $80 invoice for two $25 seats. The $30 cash refund passes and exits 0.
The credit request exits 1 with `cash-first` and identifies line 3 of the policy. Run
`python3 -m examples.rails.demo` for seven decisions, including an attempt to split a remedy above the cap.
The demo reads the checked-in artifact and requires no compiler.

## Use a reviewed artifact

* The [artifact](../examples/rails/compiled.json) contains data-only predicates, normalized tool and
  state contracts, source line numbers and policy limits. The approved hash covers its compact JSON
  representation with sorted keys, UTF-8 characters and no added whitespace. A file hash of pretty-printed
  JSON will differ. A reviewer can reproduce the canonical digest with
  `graft.rail_policy.digest(graft.rail_policy.parse_json(text))`.
* Pin the reviewed value in the service that controls execution. An untrusted caller must never supply
  the approval, the state snapshot or a reduced invoice scope. Store any policy changes for review.
* Supply exactly `state`, `tool` and `arguments` in the request, as in the
  [cash example](../examples/rails/cash.json). Use ISO calendar dates, whole cents for ledger fields
  and the unit named in the tool schema for the payment. Each file is limited to 256 KiB.

From Python, separate the service's snapshot from the proposed tool arguments.

```python
from pathlib import Path
from graft.rail_policy import parse_json, read_text
from graft.rails import BillingRails

folder = Path("examples/rails")
rails = BillingRails(
    read_text(folder / "compiled.json"),
    approved_digest="baa16f94b67a6b7a6153b8f46ff6abf069b27582d080e083cc6c9c1cafa85488",
)
sample = parse_json(read_text(folder / "cash.json"))
decision = rails.decide(sample["state"], sample["tool"], sample["arguments"])
print(decision.allowed, decision.code)
```

The decision covers only the supported billing predicates. The host still needs authenticated identity,
fresh account state, authorization, idempotency, atomic reservations and reconciliation. Treat a suggested
next action as operator guidance. It neither authorizes a different call nor triggers an automatic handoff.
For independent synthetic action sequences, see the [billing policy audit](../examples/billing-policy/README.md).
