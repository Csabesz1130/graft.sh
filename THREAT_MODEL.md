# Trust boundaries

```text
Untrusted model output, documents and tool descriptions
                         |
                         v
Authenticated service adapter -> normalized proposal + business key
                         |
                 MAC and nonce check <--- pinned service registry
                         |
                 Tenant write lock   <--- admin facts and independent approval
                         |
               decision and signed intent
                         |
                  trusted provider  ---> external system of record
                         |
           confirmed, negative or unresolved
                         |
       signed result, lookup and obligation review ---> offline auditor
```

## Identity and trust

| Principal | Source of authority | Checks |
| --- | --- | --- |
| Human requester | Service registry after the application authenticates its user | Opaque human ID, account membership, approval subject |
| Proposing agent | Frozen registry entry | Scoped action and role, new nonce for handoff |
| Service executor | Registered service and credential | HMAC, audience, expiry, revocation, per-minute allowance |
| Tenant | Credential registry and provisioned account | Tenant row lock, owned resource, account allowlist |
| Policy authority | Pinned grant for the tenant, application and revision | Digest, validity interval, publisher and committed revision |
| Human approver | Separate approval credential | Distinct human, exact proposal, executor identity, account, current record and expiry |

The service signs only after resolving its authenticated requester. Do not expose service credentials
to models, tool text or browsers. The untrusted call can choose a registered tool, resource, amount
and unit. Extra fields, role overrides and duplicate JSON members fail closed. Untrusted identifiers
do not establish ownership. Two tenants may use the same local resource ID. A service still needs
an explicit grant for that tenant, the action and the resource's actual account.

### Request authentication

The service signs compact, sorted-key, UTF-8 JSON with HMAC-SHA256. The input is an array containing
`graft-request/2`, key ID, nonce, Unix time, audience, operation scope and the SHA-256 digest of
the payload. An execution payload commits to the policy digest, business key, tool, exact arguments,
mode and optional upstream read digest. A signed preview cannot be promoted to enforcement.
Use distinct random secrets of at least 32 bytes, fresh nonces with at least 128 random bits, and
a never-reassigned key ID. The server checks a 60-second tolerance either side of database time,
per-tenant nonces, key revocation and per-key minute counts in the write transaction.

The trusted publisher signs a `PolicyGrant` with Ed25519 over the bytes `graft policy grant v1`,
an LF and the canonical grant. The gateway must obtain its publisher key independently of the
document it verifies. SDK applications may pin the equivalent grant directly from a trusted registry.
The database pins the first accepted authority, version and digest for a policy name. Changing
that record requires an explicit migration, and no tool for it ships. An expired or stale worker cannot silently
replace it.

Provisioning, execution, approval and review credentials are separate. A human cannot approve their
own proposal. Approval hashes the proposal and requester and stores the approved executor subject
and the current resource commitment. A new agent, changed facts, expired approval, revoked
credential or changed request invalidates that decision. An execution retry can read an existing
answer after an authorized handoff. It cannot dispatch again. A denial is terminal for that key.
Obtain approval for the exact proposed key before submission. A new proposal after a denial needs
a fresh key and a new authorization. Never use a fresh key to recover a missing response.

### Read evidence and payment authority

Three decisions are independent. The service authenticates an operation. The requester
can give fresh, action-bound consent after a risky read. A business policy can still
require an independent approver. A requester’s step-up cannot satisfy that separate
approval requirement, waive the tenant boundary, change the destination allowlist or
increase any budget.

[IFC](docs/ifc.md) pins a trusted read service and, where used, a separate label
authority. The service must record every read before the worker gets the bytes.
It assigns the session, policy, human and tenant outside model control. Treat a gap in
coverage as a deployment failure. A cryptographic proof of observed ranges cannot
establish that a service included every possible data source. Use exact destinations.
A resource ID representing a shipping address must resolve to an immutable version of
the reviewed address. Mutable data behind an unchanged identifier defeats that binding.

[PayGuard](docs/payguard.md) also trusts a catalog, an authenticating caller adapter,
a constrained wallet and an independent settlement adapter. The caller cannot supply
its own counterparty or task identity. The same economic purchase needs the same ID
on every retry. A party that controls a second wallet or a hidden counterparty alias
can escape the observed graph. Escalate unresolved charges to lookup and require an
authoritative negative before releasing them. No network effect can be inferred from
an authorization alone.

[Hardening](docs/symgrad.md) depends on the accuracy of operator-reviewed history.
A solver can perfectly separate mislabeled examples. Treat a generated patch and
training file as offline proposals. Review the merged policy, test representative
histories and obtain a fresh pinned grant before enabling it.

### Interception

Shadow records attempted exposure without dispatching. Offline replay and simulation run on
disposable SQLite backups. They never accept an upstream callback or a network database.
The legacy Python sandbox guard has separate semantics and can forward in shadow mode. Load
only trusted Python sandbox code. Keep external providers disconnected for offline pilots.

[Identity and isolation tests](tests/test_principals.py) exercise signed grants, expiry,
revocation, account and tenant isolation, separate approvers, cross-mode substitution, concurrent
nonce use, offline isolation and handoffs. They use ephemeral keys and synthetic roles.

See [transport and failure behavior](docs/interception.md) for mode semantics, API shapes and
the boundary between local metadata and authenticated operations. Deployment requires separate
access controls for the local process, its configuration, provider endpoint and database.

### Receipt chains

Signatures and links protect the records inside a chain and their order. They do not show where the chain ends:
whoever holds the file can cut records off the end, and the rest still verifies. Only a Merkle root or a signed
checkpoint obtained independently of the file reveals that. Without one, `graft verify-chain` reports
`completeness: unchecked`, and `--require-anchor` turns that into a failure. An older checkpoint verifies the older,
shorter chain it was made for, so compare its size and timestamp with the newest one you know of.

## Residual risk

The code trusts the host clock, identity issuer, policy publisher, provider adapter, reviewer and
database administrator. It does not independently authenticate human identity, implement OIDC
discovery, establish settlement, protect against a malicious database operator or automatically rotate
custody keys. A restored database requires rollback detection and reconciliation with external evidence.
Nonce retention, key validity at signing time, credential recovery and safe multi-region failover need
operational design. Protect low-entropy digests against inference and do not ingest private records.
