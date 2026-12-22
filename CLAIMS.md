# Evidence and limits

## Reproduced development baseline

[H1](https://github.com/Csabesz1130/graft.sh/blob/48a57b8664620b052a422e4cfd7881eae0d95e84/docs/h1-reproduction.json) independently ran the two acceptance scripts at `bf68e71` on Linux.
There were 332 passes and 19 skips in the base environment, then 351 passes and zero skips with
the CPU trainer. The installed 0.9.1 wheel passed the four public policy audits across 120,900
synthetic calls. The old manifest rejected 17,520 one-bit changes. No RC ledger, production
adapter or new external read was exercised by this baseline.

### Where we lost

Two of three shadow calls violated the supplied policy. Their attempted exposure was $175.
There is no observed loss or realized saving here. The exact paired two-sided development
p-value remains 0.34375. Neither the synthetic audits nor the 24-case comparison supports
a population claim or a new estimate on independent data.

## Ledger conformance

[Both SQL backends](https://github.com/Csabesz1130/graft.sh/blob/48a57b8664620b052a422e4cfd7881eae0d95e84/docs/h2-contract.json) serialized the tested quota races, persisted a crashed
client's reservation and held unresolved execution across retries. The [stateful test](https://github.com/Csabesz1130/graft.sh/blob/48a57b8664620b052a422e4cfd7881eae0d95e84/docs/h2-stateful.json)
checked SQLite only. No test establishes external exactly-once settlement, distributed failover,
trusted identity federation or resistance to an operator with direct database write access.

## Policy evidence

The [25 deliberate mutations](https://github.com/Csabesz1130/graft.sh/blob/48a57b8664620b052a422e4cfd7881eae0d95e84/docs/h3-mutants.json) yielded 23 witnesses at the two-call bound
and 25 at the five-call bound. This is a designed sensitivity check. The [historical replay](https://github.com/Csabesz1130/graft.sh/blob/48a57b8664620b052a422e4cfd7881eae0d95e84/docs/h3-history.json)
still found 1,492 timestamp errors and findings for currency, invalid cents and unallocated credit
in each older release. See [the complete limits](https://github.com/Csabesz1130/graft.sh/blob/48a57b8664620b052a422e4cfd7881eae0d95e84/POLICY_SPEC.md#where-we-lost). No general SMT
proof about arbitrary programs or unbounded traces is claimed.

## Earlier development observations · 13 December 2026

The following are historical limits on the earlier work. They remain in force for those measurements.

| Claim supported in this checkout | Evidence | Limit |
|---|---|---|
| A shared account can reject the second of two oversized requests | A private PostgreSQL race held $200 from two $200 proposals under a $250 cap | One two-worker demonstration, no deployment claim |
| An uncertain request can survive a retry without a second dispatch | The lost-reply SQLite example produced one provider record, blocked closure and reconciled the same transaction | Synthetic provider, no universal exactly-once claim |
| Splitting a payment can evade a per-call guard | The interval solver and Z3 independently returned 5,001 and 20,000 cents against 25,000 | Two calls, integer amounts, other prerequisites satisfied |
| Approval can depend on previous orders | Concurrent $6,000 proposals triggered review when the combined total crossed $10,000 | One synthetic purchase plan |
| Evidence can be checked in two runtimes | Python and Node accepted the same historical vector and pinned batch root | The signatures attest to adapter records, not independent settlement |
| Source bytes can be linked to an action | The Steiner demonstration verified the fixture and rejected a one-bit policy-version change | Local trust file and synthetic order |
| The existing certificates yield a matched comparison | Inkling resolved 17/24, Mini 21/24, both 14/24, paired two-sided p = 0.34375 | Development observations only |

The [historical baseline](https://github.com/Csabesz1130/graft.sh/blob/48a57b8664620b052a422e4cfd7881eae0d95e84/docs/h1-baseline.json) belongs to an earlier revision. Its five CI successes,
351 trainer passes, 120,900 synthetic calls and 17,520 rejected single-bit changes do not validate the
new checkout. There is no new blind estimate, measured cost advantage, production guarantee, compliance
determination, realized saving or performance result. The $2.20 compute demonstration uses fictional
microdollars. No paid model request ran.
