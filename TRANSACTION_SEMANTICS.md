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
decision. The caller never resends a mutation automatically on replay. `graft.protect` does
so only if its owner passes `resend_within`, under the first request's idempotency key. A refusal or lookup from
before such a repeat settles nothing. A process that was suspended for 30 seconds between its record and the send no
longer sends.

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
| Crash after dispatch | Dispatch remains charged | Run `Ledger.recover` with an age above the longest provider call and look up the transaction |
| Timeout or malformed acknowledgement | UNKNOWN then RECONCILIATION_REQUIRED retain exposure and block closure | Use `Gateway.reconcile` with authoritative provider lookup |
| Explicit, authenticated non-execution | FAILED releases the claim | Review before proposing a new transaction |
| Confirmation after FAILED | FAILED stays, and a CONFLICT event and record are stored | List with `Ledger.conflicts`, then check for a second payment and correct it with the provider |
| Lost database connection at commit | Commit status may be unknown | Read by the same business key and reconcile before any new action |
| Signing or storage failure | No unrestricted fallback | Restore service, inspect pending claims and reconcile external effects |
| Incompatible policy or amount unit | New writes are refused | Keep the active version on this ledger. Only `graft.protect` can put a higher version in force |

`Ledger.uncertain` commits UNKNOWN and RECONCILIATION_REQUIRED together. `Ledger.recover` puts
abandoned dispatches and older UNKNOWN rows into the same queue. Recovery never performs a provider
mutation or releases funds. An unavailable signer or database can leave a DISPATCHED row charged
until recovery succeeds. Submit a fresh authenticated lookup after service restoration.

A request can still be on its way to the provider while its row says DISPATCHED, and also after a timeout has marked
the row RECONCILIATION_REQUIRED. A lookup at that moment may truthfully find nothing. `Gateway.reconcile` and
`PayGuard.reconcile` therefore refuse to settle a request as FAILED until `min_age` seconds after it was sent,
whatever the row says by then. `Ledger.recover` does not shorten that time. A matching confirmation can settle it at
any age. The default is 120 seconds, and `Ledger.recover` uses the same default. The HTTPS adapter's timeout of at
most 30 seconds applies to each network step, so a slow reply can take longer than the timeout. Raise both values
above the longest time a request to your provider can take.

If a matching confirmation arrives after FAILED, the ledger keeps FAILED and stores the contradiction in its own
commit. The caller gets an error. `Ledger.conflicts(tenant)` returns the transaction, bucket, amount, provider
reference (first 160 characters), proof digest and time. `Ledger.history` shows a `CONFLICT` event. The
record is not part of the signed chain. The amount is missing from the cumulative total, and a new request may
already have used the released claim. Nothing is corrected automatically.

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

## Contract checks

The [ledger tests](tests/test_ledger.py) cover atomic reservation, recovery after an uncertain
dispatch and duplicate submissions. [Workflow tests](tests/test_obligations.py) cover incomplete
effects. The standalone product workflow creates a separate, temporary PostgreSQL cluster using
[scripts/postgres-v2.sh](scripts/postgres-v2.sh) to exercise the SQL contracts.
