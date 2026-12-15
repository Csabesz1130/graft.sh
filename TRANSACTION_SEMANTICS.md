# Transaction semantics

The consistency unit is a tenant. SQLite on a local disk uses WAL mode, `BEGIN IMMEDIATE` and
`synchronous=FULL` on every connection. A new file is created with mode 0600. Reconnects open
the pinned file in read/write mode and refuse a missing or replaced database. Use
`Database(path, create=False)` to require an existing file across process restarts. Store the database
and its WAL in a private directory on stable local storage. Do not copy a live SQLite file alone.
Use SQLite online backup and test restoration before admitting traffic. PostgreSQL uses a fresh READ COMMITTED transaction with a locked tenant row and a ten-second
lock timeout. A blocked worker observes the winner's committed state before computing its own allowance.
This deliberately serializes even unrelated accounts within one tenant. Every participant must use this
protocol against one authoritative database.

```text
PROPOSED ─┬─ DENIED
          └─ VALIDATED → RESERVED ─┬─ CANCELLED or EXPIRED
                                   └─ DISPATCHED ─┬─ CONFIRMED or FAILED
                                                  └─ UNKNOWN → RECONCILIATION_REQUIRED
                                                        └─────────────┴─ CONFIRMED or FAILED
```

PROPOSED and VALIDATED are durable history entries in a single transaction that ends in DENIED,
RESERVED or DISPATCHED. No external service sees an intermediate state. A failed write rolls back
the entire transition, including counters and pending claims. Only an unclaimed RESERVED transaction
can expire automatically. Cancellation uses a version check and is legal only before dispatch.

The durable dispatch record is an authorization to try once. A crash immediately after commit may
leave a record for which no request reached the provider. The gateway commits dispatch intent, the
obligation claim and the signed authorization before calling the adapter. A duplicate receives the stored
decision. The caller never resends a mutation automatically on replay.

For each tenant, policy ID and trusted account, the charged amount sums held reservations, dispatched
requests, uncertain requests and confirmed transactions in the active window. A zero window retains
all confirmations. Otherwise the window is open at its left boundary and closed at its right boundary.
Confirmation time conservatively starts the window. An unresolved transaction never ages out.
The cap check and insert share the database transaction. A clock regression fails closed.

A business key is unique for the tenant. Its fingerprint binds the action, arguments, trusted subject,
service, policy, account budget, amount and signing mode. Agent and session can change on handoff.
A retry never transfers the right to execute again. New keys cannot discharge an already claimed
entitlement. Explicit expected revisions reject stale writes. Budget revisions count mutations.
A reader must still recompute exposure because time alone can change the total.

## Read and payment checks under the lock

An IFC-enabled operation commits to the complete bound read and authority context in
addition to the upstream hash. A handoff can retrieve an earlier disposition using
the same committed intent. It cannot replace the read context on the same business
key. The [read broker](docs/ifc.md) records the latest session snapshot before
exposing its content. A fresh reservation checks signature validity, freshness,
monotone coverage, tenant partition, egress and human proof under the tenant lock.
A verified tainted snapshot remains recorded even on IFC denial. No reservation,
obligation claim or signed dispatch is created for that denial.

For a rule with extra rolling or lifetime caps, all exposure queries are in the same
transaction. They include unresolved holds regardless of age. [PayGuard](docs/payguard.md)
has its own tenant-wide minute budget plus a cross-vendor lifetime task cap. It checks
the mandate and amount, pending purchases, historical price, available shared budgets
and the directed counterparty graph before inserting the payment metadata and dispatch.
A second call using a previously dispatched business key cannot submit a second credential.
A failed or ambiguous reply uses `PayGuard.reconcile` and an independent lookup. The
provider remains responsible for ensuring that a single submitted credential cannot
itself settle more than once.

## Recovery

| Failure | Durable behavior | Operator action |
|---|---|---|
| Before dispatch | A reserved amount remains held until TTL | Expire under lock or cancel with the current version |
| Crash after dispatch | Dispatch remains charged | Run `Ledger.recover` with a conservative age and look up the transaction |
| Timeout or malformed acknowledgement | UNKNOWN then RECONCILIATION_REQUIRED retain exposure and block closure | Use `Gateway.reconcile` with authoritative provider lookup |
| Explicit, authenticated non-execution | FAILED releases the claim | Review before proposing a new transaction |
| Lost database connection at commit | Commit status may be unknown | Read by the same business key and reconcile before any new action |
| Signing or storage failure | No unrestricted fallback | Restore service, inspect pending claims and reconcile external effects |
| Incompatible policy or amount unit | New writes are refused | Drain old obligations and plan explicit migration under exclusive control |

`Ledger.uncertain` commits UNKNOWN and RECONCILIATION_REQUIRED together. `Ledger.recover` puts
abandoned dispatches and older UNKNOWN rows into the same queue. Recovery never performs a provider
mutation or releases funds. An unavailable signer or database can leave a DISPATCHED row charged
until recovery succeeds. Submit a fresh authenticated lookup after service restoration.

A provider acknowledgement must match the transaction, integer amount, outcome and nonempty reference.
Positive acknowledgements must satisfy the policy postconditions. A provider adapter is responsible for
authentication, account binding, idempotency, exact settlement and authoritative negative evidence.
Do not interpret a timeout or eventually consistent absence as a terminal negative. External exactly-once
execution requires provider guarantees. No background dispatcher or automatic reconciliation daemon is installed.

## Obligations and routing

The [obligation state machine](graft/obligations.py) keeps a case open until every declared effect
and prerequisite is assessed. Missing items start unassessed. The originating service must supply
the canonical system-of-record line in `entitlement_ids` whenever an invoice can appear on multiple
tickets. Otherwise the resource ID serves as the line ID. A second ticket cannot claim the same
registered line under the same tenant, policy, account and obligation. Changing a real-world
identifier outside that contract is a trusted integration error.

| Transition | Required evidence or authority |
| --- | --- |
| unassessed → eligible or ineligible | Authenticated administrator, quantity and reason |
| eligible → offered, deferred, escalated or unresolved | Reviewer and reason |
| deferred, escalated or unresolved → eligible | Deliberate reviewer decision |
| eligible or offered → claimed | Exclusive reservation for the exact quantity |
| claimed → uncertain | Lost reply or invalid provider record, exposure retained |
| claimed or uncertain → eligible | Authoritative non-execution on that transaction |
| claimed or uncertain → executed | Matching provider confirmation |
| executed → verified | Independent reviewer and the same confirmed SQL proof digest |
| ineligible → waived | Zero quantity with independent review |
| external eligible prerequisite → verified | Independent attestation, never usable for a managed payout |

Closure needs zero pending transactions and no obligations outside verified or waived.
No-obligation cases require an explicit review reason. A process crash can leave a claim in
claimed state while the transaction requires lookup. The inspection response includes the underlying
transaction states. Both the pending ID and the incomplete claim block closure. The gateway stores
hashes of review notes, actor identifiers and provider replies in the obligation history.
No action can reopen an already closed case through the review API.

The cascade [meter](graft/cascade.py) reserves integer microdollars against a tenant and session
before each attempt. A failed attempt can incur a charge. An explicit retry receives a fresh ID
and links to the original failed call exactly once. Unknown charges retain the maximum and freeze
new allocations at both levels. Other admitted attempts can still settle. A trusted lookup must
match the original dispatch key, provide a reference and establish a valid charge within the quote.
An apparent overrun stays frozen pending investigation. The adapter has to enforce the quote.
A local hold alone cannot bound the bill from a provider that ignores its contract.

[Fourteen workflow cases](docs/h6-workflows.json) passed on each SQL backend. They include
a two-agent compensation race where the cap alone would have allowed both calls, and concurrent
$1.20 quotes against a shared $2.20 pool. Run `python -B -m scripts.contract_summary
tests.test_obligations scripts.workflow_postgres` on an isolated test instance.

The [six-strategy replay](docs/h6-routes.json) used eight trusted signal patterns and three
independent allowances per strategy. The 144 rows use fixed synthetic charges. All 18 uncertain
rows routed to reconciliation. The adapter replies were deliberately unresolved. These counts
measure accounting and routing behavior only. There was no paid model request, model-quality
comparison or measured economic saving. Reproduce with `python -B -m scripts.cascade_matrix`.

## H2 acceptance

Run the following on an isolated checkout after the host resource check. Install the
`verification` extra into a private environment, set `TMPDIR` inside `.graft-scratch` and set
`GRAFT_DISPOSABLE_POSTGRES` only to a disposable instance. The PostgreSQL runner creates and
drops a private schema for each test. Omit `--postgres` for the SQLite-only run.

```sh
nice -n 10 python -B -m scripts.ledger_contract --postgres
nice -n 10 python -B -m scripts.ledger_stateful --target 50000
```

[SQL contract](docs/h2-contract.json) · [Hypothesis counters](docs/h2-stateful.json)

| Scenario | SQLite 3.45.1 | PostgreSQL 16.16 |
| --- | --- | --- |
| Two $200 calls under $250 | 1 reserved, 1 denied | 1 reserved, 1 denied |
| Ten synchronized $50 callers | 5 reserved, 5 denied | 5 reserved, 5 denied |
| Client exits after RESERVED | $200 held, $0 at TTL | $200 held, $0 at TTL |
| Lost reply then retry | 1 dispatch, lookup required | 1 dispatch, lookup required |
| Mutated key arguments | Rejected | Rejected |
| Confirmation at rolling boundary | Aged out at 30 s | Aged out at 30 s |
| Cross-agent retry | Same charge | Same charge |
| Connection dropped during confirmation | DISPATCHED retained | DISPATCHED retained |
| Identical customer and business key | Independent tenants | Independent tenants |
| Retry of CONFIRMED | Stored answer | Stored answer |

The full contract passed 19 SQLite tests and 17 PostgreSQL tests. Additional checks include stale
writes, explicit non-execution evidence, clock regression, a dropped reservation and a deterministic
trace. SQLite also passed a WAL configuration and file-loss test and a live backup/restore check.
PostgreSQL ran over a private Unix socket. Ten synchronized I/O clients competed on a two-core runner.

A separate Hypothesis state machine compared SQLite rows and exposure against an independent
integer book after every step. Across 754 traces it checked 60,082 committed transitions with zero
mismatches. The count excludes 29,279 proposals, 25,439 validation entries, 3,840 denials,
3,812 replays and 3,464 attempts to mutate arguments. It includes expiry and uncertainty transitions.
The finite two-client model also checked nine amount pairs and found a counterexample in a deliberately
broken implementation that ignored prior reservations.

This is single-primary evidence. It does not cover split brain, an untrusted database administrator,
replication lag, storage firmware failure or a provider lying about settlement. Restoring a historical
copy requires fencing stale writers and reconciling all external activity since the backup.
