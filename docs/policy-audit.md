# Boundary audit

From the checkout run `python -m graft audit-policy examples/saas-billing-ops`. Exit 1 means a counterexample
was found. Each finding includes the seed, original state and shortest failing prefix seen. To test a different
implementation use `--sandbox /absolute/path/to/sandbox.py:BillingDesk`. Only run trusted Python packs.

A domain supplies `audit.py:Plan` with a sandbox spec, a deterministic state and action generator
(`scenario(index)`), a policy oracle (`violation`, returning a code or None), a ledger projection
and a postcondition (`post`). The oracle must be independent of the operational checks. A successful precondition
is followed by the actual sandbox call. Rejected calls must leave the ledger unchanged. Every third sequence
reconstructs the sandbox from committed state between turns. This is a bounded differential test, not a proof over
all possible states or a parser for arbitrary English. It exercises sandbox preconditions separately from the
episode invariant guard, which can independently block some of the same calls.

## Reproduction

Run `python -m scripts.check_billing_history` from the checkout with both historical commits available.
It checks only the two pinned sandbox modules. It fails on an unexpected set of the three target defects,
a change to the expected rule counts, any model spend or an audit taking five seconds or longer per revision.
The commands below also print individual synthetic witnesses.

Run from the root with a full history and a private temporary directory.

```bash
for rev in c419a84 bdd446f; do
    git show "$rev:examples/saas-billing-ops/sandbox.py" > "$TMPDIR/$rev.py"
    python -m graft audit-policy examples/saas-billing-ops --sandbox "$TMPDIR/$rev.py:BillingDesk" || test $? = 1
done
python -m graft audit-policy examples/saas-billing-ops
```

| 10,000 sequences per revision | 5 rules | 7 rules | Hardened |
|---|---:|---:|---:|
| Recent overcharge paid as credit | 356 | 0 | 0 |
| Part of an over-cap entitlement | 1,017 | 0 | 0 |
| Cumulative limit exceeded | 107 | 0 | 0 |
| Unallocated credit | 1,000 | 1,000 | 0 |
| Fractional cent accepted | 408 | 408 | 0 |
| Currency ignored | 358 | 358 | 0 |
| Unsupported timestamp | 1,492 | 1,492 | 0 |
| Wall seconds (isolated CPU, one run) | 1.3914 | 2.5406 | 1.9484 |

Seed 0 pays a 28-day-old $100 overcharge as credit. Seed 1 starts a $400 refund with a $200 slice.
Seed 2 refunds $200 and credits $100 on a second invoice. Detection stops at the first discrepancy in each
sequence. Counts are coverage data, not occurrence rates. Timestamps outside the earlier date-only schema
are compatibility failures. Exact USD cents and requiring invoice allocation are stricter input contracts.
The unguarded sandbox still supports the historical half-up conversion for replay. A trusted operator must
handle discretionary goodwill credits outside the guarded workflow. No provider calls are made.

## Historical isolation

The original 319-test baseline passed on commit bdd446f in
[CPU CI](https://github.com/Csabesz1130/graft.sh/actions/runs/48689882564/job/149662236157).
Two baseline checks depended on opening historical benchmark files. This branch replays only the 40 development
references and pins the development authoring/rule inputs by digest. It does not assert that a modified sandbox
is identical to the frozen sandbox or claim a fresh replay of the archived 84 references. CI uses a sparse
checkout and the server test archive excludes the historical directory.

The final counter check distinguishes successful calls, policy/tool refusals and execution errors.
The hardened run accepted 17,816 calls, refused 13,084 and had zero execution errors. Historical
timestamp parse errors are recorded separately from successful payments. A negative-control test also
detects a supposedly read-only precondition that mutates the ledger.
