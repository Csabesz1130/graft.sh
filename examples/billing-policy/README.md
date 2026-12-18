# Billing policy audit

This synthetic pack tests an independent overcharge policy against simulated payment calls.
It imports the [release billing sandbox](../saas-billing-ops/sandbox.py) for its in-memory ledger and tool
behavior. [This adapter](sandbox.py) adds stricter payment checks outside the original example. Keep the two
directories together if you move the pack. With the installed Graft CLI, run these from the checkout root.

```sh
graft audit-policy examples/billing-policy --count 100
graft wrap --sandbox examples/billing-policy/sandbox.py:BillingDesk examples/billing-policy/shadow.jsonl
```

The audit compares each decision with a separate [boundary generator and oracle](audit.py). The wrap command
summarizes two synthetic sessions and three calls. Two violate policy, for a combined attempted amount of
$175. No payment is submitted.

For a negative control, run the stricter oracle against the original date-only sandbox.

```sh
graft audit-policy examples/billing-policy --sandbox ../saas-billing-ops/sandbox.py:BillingDesk --count 20
```

Expect exit 1. The findings cover credits without an invoice, fractions of a cent, a non-USD currency and
unsupported timestamps. These are differences from the original sandbox's input contract. No historical
episode or customer data is read. The adapter checks timestamps as elapsed time in UTC, with calendar dates
at midnight. Amounts in payment calls are USD and ledger values are integer cents.

The audit exercises trusted Python code, including the sandbox class and the plan. Use synthetic records
because a finding can include the starting state and the failing calls. This fixture has no external effects.
It provides no evidence of real-world incident rates or live authorization.
