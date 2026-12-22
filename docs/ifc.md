# Guard a write with Steiner read evidence

A refund can be inside the dollar cap and still be unsafe. For example, an
email could persuade an agent to refund $180 from an account with $250
available. With `money_out` registered on that tool and the email marked
`UNTRUSTED_EXTERNAL`, the transaction records `PROPOSED → DENIED`. The
reason is `DENIED_TAINTED_CONTEXT`. Quota and the customer's entitlement
remain available. The next proposal needs a fresh business key and, for
this tainted session, a human signature covering the exact operation.

## Deploy the boundary

Use the IFC extra for signing and hybrid verification. The application
server controls the tool registry, identity, read session, public keys,
scope, destinations and business key. Load those from authenticated records.
Keep signing keys in their respective reader, label publisher and human
approval services. An agent should have no route to call a provider directly.

```python
from graft.gateway import Gateway
from graft.ifc import Gate, ReadTrust, Sink

trust = ReadTrust(
    reader=reader_public_bytes,
    corpus_sha256=expected_corpus,
    scope_policy_sha256=expected_scope,
    pq_public=ml_dsa_65_public_bytes,
    max_age=300,
)
gate = Gate(
    trust, tenant="store", human="customer", session=authenticated_session,
    sinks={
        "refund": Sink("money_out"),
        "change_address": Sink("account_admin"),
        "notify": Sink("external_egress", "third_party_email"),
        "ticket": Sink("external_egress", "domain", "desk.example"),
    },
    user_key=customer_public_bytes,
    approved_domains=frozenset({"desk.example"}),
)
bound = gate.bind(receipt_bytes, leaves_bytes)
read = bound.observe(authority.ledger, policy_sha256=policy.sha256)
gateway = Gateway(authority, policy, provider, mode="enforce+receipt", ifc=bound)
message = {"tool": "refund", "arguments": {
    "resource": "order-17", "amount": 18000, "unit": "USD.cent",
}}
proposal = gateway.intent(business_key, message)
# Authenticate this exact proposal with the service credential for execute/refund.
request = authenticate_service_request(proposal)
decision = gateway.call(request, business_key, message)
```

This example assumes the operator has already configured the authority,
provisioned the resource and installed the policy. `authenticate_service_request`
stands for your own service. It resolves the user and signs the proposal with
`graft.identity.sign_request`. [`graft/protect.py`](../graft/protect.py) does each of
these steps in one process, without IFC. Supply a separate bound
snapshot to each worker handling a session. The gateway's existing
`resource`, `amount`, `unit` argument schema stays closed. If a resource
represents an address change, bind its identifier to an immutable record
of the intended change. A custom adapter with additional fields must use
the same full canonical arguments for the human signature, IFC check,
reservation and provider call.

**Publish each cumulative snapshot before disclosing its content.** The
read broker calls `observe` before releasing bytes to write-capable agents.
It pins the policy and advances the session's durable read history under
the tenant lock. Keep session IDs unique and controlled by that broker.
New observations must retain prior spans, partitions, untrusted hashes
and the corpus identity. They cannot lower confidentiality, raise
integrity, regress the snapshot clock or move the last tainted read into
the past. Reusing an earlier snapshot after an update then fails with
`DENIED_READ_ROLLBACK`. A receipt cannot reveal reads omitted by the
broker, observations in unrelated sessions or activity outside that broker.

Constructing an enforcing gateway with `ifc=bound` also installs the
tenant's IFC policy pin. Do this before serving requests for that policy.
A second worker running this version without IFC then denies fresh writes
under the same tenant and policy. The pin covers reader, optional PQ and
label keys, scope, age limit, routes and approved domains. Per-human pins
cover step-up keys and aggregation authority. Changing a pin requires a
controlled policy migration. Session IDs, read bytes and approval tokens
are outside these policy pins. A deployment using only `upstream=` records
a commitment and has no read authorization boundary until IFC is activated.
Upgrade all workers and require IFC for every route that can reach the same
provider. The ledger's low-level adapter and SQL interfaces are trusted.

## What the receipt establishes

`verify_read` verifies an exact `stnr-receipt-v1` or `stnr-receipt-v2` envelope and its complete
sidecar. In version 2 each range also has a level: only its name was shown, an excerpt, or its text. Every
level counts as a read. It rebuilds the [RFC 6962 tree](https://www.rfc-editor.org/rfc/rfc6962#section-2.1)
over sorted, distinct ranges. Each leaf binds the raw artifact SHA-256
and two big-endian byte offsets with Steiner's domain prefix. The signed
counts must show that every citation was verified and in scope.
The configured corpus and scope digest must match exactly. Passing
`scope_policy_sha256=None` explicitly accepts only an unscoped receipt.
The parser accepts up to 4,096 ranges, 1 MiB per evidence document and
integers in the interoperable 53-bit unsigned range. Missing and malformed evidence
fails verification. The ledger checks time and previously observed reads during
`Bound.observe` and `Bound.check`. Expired, future-dated or regressing snapshots
fail closed at those boundaries.

* Classical receipts require a pinned Ed25519 public key. Verification
  restores the Rust field order before checking the compact JSON signature.
* Pinning the 1,952-byte ML-DSA-65 public key requires both signatures,
  the native IFC summary and the same two public keys in the signed
  Steiner envelope. Both algorithms cover the same bytes. An unavailable
  [ML-DSA verifier](https://cryptography.io/en/47.0.0/hazmat/primitives/asymmetric/mldsa/)
  or an unpinned additional signature causes rejection.
* The native `session_ifc_summary` must match the revealed Merkle root.
  It carries maximum confidentiality, minimum integrity, distinct tenant
  IDs and untrusted artifact digests. The reader is trusted to apply the
  correct labels. Every listed untrusted digest must appear in the leaves.

### Legacy Steiner receipts

The 0.2.0 binary can emit a signed read with no native summary. For that
case, require a **separate trusted publisher** that knows the artifact
labels and can account for every occurrence of identical content across
partitions. A model-supplied classification has no authority.

```python
from graft.ifc import Label, ReadTrust, sign_labels

labels = sign_labels(label_private_key, receipt_bytes, {
    email_sha256: Label("PUBLIC", "UNTRUSTED_EXTERNAL", "store"),
    case_sha256: Label("CONFIDENTIAL", "VERIFIED_USER", "store"),
})
trust = ReadTrust(
    reader_public_bytes, expected_corpus, expected_scope,
    label_authority=label_public_bytes,
)
# Construct Gate with this trust, then pass labels to gate.bind.
```

The publisher signs the receipt's exact byte hash and the complete set of
labels. A digest can map to a list of labels for identical bytes observed
in more than one tenant. Missing or extra digests are rejected. Supply a
fourth `Label` argument with the last observed Unix second for that label
only if the publisher has a trusted clock and read log. Otherwise Graft
conservatively uses receipt creation time. If native and separately
attested labels are both required, their joins must agree. Legacy labels
add a trust dependency and confer no post-quantum protection.

## Decisions and human step-up

| Observation | Result before reservation |
| --- | --- |
| Unlisted tool or wrong human or tenant | Reject |
| Any foreign tenant | Reject unless the authenticated aggregator has multiple source tenants including the target |
| `CONFIDENTIAL` or `SECRET_REDACTED` reaching a public webhook, third-party email or unapproved domain | Reject even with human approval |
| Untrusted input followed by `money_out`, `external_egress`, `account_admin` or `code_merge` | Require post-read step-up |
| Untrusted input followed by an explicitly registered internal `low_risk` action | Proceed to the other policy checks unless an additional step-up rule applies |

A domain allowance is an exact lower-case host match. Neither suffixes nor
wildcards grant access. Register the real final destination and disallow
provider redirects or caller-selected secondary recipients. The adapter
is responsible for that routing guarantee. When a registered adapter
handles multiple vendors, pass the exact merchant from the signed arguments
as `destination_domain=` to `bound.check`. The merchant must match any
fixed route and must be approved for a confidential session, including
money transfers. The gateway rechecks the read, time, session history
and signature in the same tenant transaction
that validates the quota and claims the entitlement. The authenticated
proposal commits to the complete IFC binding. Signed write evidence links
the receipt bytes directly and commits to the IFC binding through the
state digest. A successful step-up leaves all other policy and independent
review requirements in force.

A human service can issue a single-action Ed25519 mandate after displaying
the full authenticated proposal. This is a Graft-specific intent profile
inspired by AP2. It does not implement a general AP2 wallet.

```python
from graft.ifc import sign_step_up

proof = sign_step_up(
    customer_private_key, tenant=gate.tenant, human=gate.human, session=gate.session,
    tool="refund", key=new_business_key, arguments=message["arguments"],
    policy_sha256=policy.sha256, upstream=bound.upstream, issued_at=now, expires=now + 90,
)
approved = gate.bind(receipt_bytes, leaves_bytes, step_up=proof)
```

Include the same `labels=` when using a label publisher. Use the resulting
binding for the new gateway and authenticate its new proposal. Issuance
must be strictly later than the last untrusted read and no later than
ledger time. Expiry is exclusive. A changed tool, subject, session,
business key, arguments digest, policy or read receipt invalidates the
mandate. A repeated request for the same business key and binding returns
the existing decision without dispatching again.

Alternatively enroll a `WebAuthn(public, credential_id, rp_id)` on the
gate. This narrow [WebAuthn assertion profile](https://www.w3.org/TR/webauthn-3/#sctn-verifying-assertion)
requires an independently enrolled single-device Ed25519 credential.
The server issues `bound.challenge(ledger, tool=..., key=..., arguments=...,
policy_sha256=...)` after the taint. Decode the returned base64url challenge
into bytes for the browser. The approval service displays that operation
and requests user verification. Pass the following UTF-8 JSON projection
as `step_up=`, with all byte strings encoded using unpadded base64url.

```json
{
  "type": "public-key",
  "id": "<credential ID>",
  "response": {
    "authenticatorData": "<authenticator data>",
    "clientDataJSON": "<original client bytes>",
    "signature": "<assertion signature>"
  }
}
```

The verifier requires exact HTTPS origin and relying-party hash, user
presence and verification flags, a single-use operation-bound challenge
and a progressing signature counter when supported. This profile rejects
backup credentials, cross-origin assertions and extension data. Enrollment,
origin ownership and the association between credentials and humans remain
the relying party's responsibility.

Run the focused checks with
`python -B -m unittest tests.test_ifc tests.test_ifc_receipt`.
