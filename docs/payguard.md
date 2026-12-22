# PayGuard

PayGuard is a client-side payment authorization boundary for a trusted service. It compares a signed standing
intent with the charge that would actually be sent to a wallet. It reserves funds in the [durable ledger](../TRANSACTION_SEMANTICS.md)
before calling the wallet. A second challenge or a missing provider confirmation leaves the funds on hold.

The implementation covers bounded protocol profiles. It supplies neither a wallet nor a payment processor.
The examples and tests use synthetic keys, synthetic provider evidence and in-process requests.

## Try a price change

The following example uses `cryptography` and `z3-solver`. The transport examples in
[the wire tests](../tests/test_payguard_wire.py) also use `httpx`.
Run the example in a fresh directory with a writable `.graft-v2-scratch` subdirectory.

```python
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from graft.evidence import Signer
from graft.ledger import Ledger
from graft.payguard import Limits, Mandate, PayGuard, Quote, Subject

now = 1_800_000_000
key = Ed25519PrivateKey.generate()
keys = {"buyer": key.public_key().public_bytes_raw()}
scope = Mandate("demo", "buyer", "research", "data.example", "quotes", "api",
                "USD", 50_000_000, now - 60, now + 600)
intent = scope.signed(key)
actor = Subject("buyer", "worker-a", "research", "purchase-1")
quote = Quote("x402", "https://data.example/quotes", "quotes", "api", "USD", 2_000, "vendor")

def simulated_provider(tx, q):
    return {"transaction": tx, "amount": q.amount, "outcome": "confirmed", "reference": "synthetic-" + tx}

with TemporaryDirectory(dir=".graft-v2-scratch") as tmp:
    ledger = Ledger(Path(tmp) / "payments.sqlite", signer=Signer.ephemeral(), clock=lambda: now)
    guard = PayGuard(ledger, "demo", keys, Limits(per_minute=60_000_000, per_task=60_000_000))
    assert guard.pay(actor, quote, intent, simulated_provider).status == "CONFIRMED"
    next_actor = replace(actor, agent="worker-b", purchase="purchase-2")
    expensive = replace(quote, amount=49_000_000)
    assert guard.pay(next_actor, expensive, intent, simulated_provider).reason == "price_spike"
```

All amounts in `Quote`, `Limits` and `Mandate` are **positive integer millionths** of the settlement currency.
Here the first charge is $0.002. The proposed $49 charge fits under the $50 mandate ceiling and both $60
budgets. The price rule rejects it before the second provider call. Real deployments obtain time from the ledger
and keep the private user key on a separate trusted approval surface.

## Who controls each input

| Input | Trusted source | Enforced binding |
| --- | --- | --- |
| Tenant, budget and keys | Operator registry | The tenant's limits, currency, solver setting, signing mode and enrolled user keys persist across workers. Conflicting replacements are refused, and no migration tool ships. See [Change a live setting](#change-a-live-setting). |
| `Subject(human, agent, task, purchase)` | Authenticated application | The task spans vendors and sub-agents. The purchase ID names one economic operation across retries and handoffs. |
| `Route` | Merchant catalog | Exact HTTPS URL, SKU, product class, settlement currency, counterparty and mechanism-specific destination. The route also fixes any MCP arguments. |
| Signed intent | Trusted user surface | Tenant, human, task, merchant DNS name, SKU, class, currency, maximum per charge and validity interval. |
| Offer | Dedicated merchant transport | Exact terms and route commitment, including any challenge ID, amount and expiration. No choice among multiple offers. |
| Confirmation | Trusted provider lookup or local settlement verifier | Match the ledger transaction, amount and external reference. Verify the destination and actual currency using independently authenticated evidence. |

The trusted service assigns stable, non-aliasing identifiers. In particular, it maps the same counterparty
to the same ID in both payer and payee roles across providers. A different merchant domain may correspond
to that same counterparty. Agents cannot select a wallet, identity, task, fresh purchase ID or callback
through the ASGI request body. The operator must prevent direct access to payment credentials outside the gateway.

Supply a `Ledger` with an [evidence signer](../graft/evidence.py) for separate signed authorization and execution
records. The user signing key must be separate from both evidence keys. The argument digest covers
`dataclasses.asdict(quote)`. The state commitment includes the mandate body digest, task exposure, historical
price, business key commitment and any bound read evidence. The ledger records the digest of provider proof.
Retain the original signed intent and authenticated settlement evidence separately for dispute resolution.

### Relationship to AP2

The signed body uses [AP2 open payment mandate](https://ap2-protocol.org/ap2/payment_mandate/) content with
`vct=mandate.payment.open.1`, one allowed merchant and on-demand recurrence. The required local constraint
`graft.payment.intent/1` binds tenant, human, task, SKU, category, currency and an exact micro-unit ceiling.
For USD, EUR and GBP amounts exactly representable in cents, the body also includes the corresponding
`payment.amount_range`. Sub-cent limits stay in the local constraint with no rounding.

The envelope contains a body and a canonical standard-base64 Ed25519 signature over the bytes
`b"graft payguard open payment intent v1\n" + graft.guard.canonical(body)`. Verification pins the public
key by the authenticated human. It reconstructs the exact supported body and rejects changes, additional
claims and unknown constraints. Valid times satisfy `iat <= now < exp`.

This is a local standing-intent profile. Full [AP2](https://ap2-protocol.org/ap2/specification/) credential
presentation, selective disclosure, key-binding JWTs, closed checkout JWTs, network mandates and dispute
verification remain outside this adapter. In particular, this Ed25519 envelope does not sign a closed
Checkout JWT. A producer that receives AP2 credentials must verify their complete chain independently and
obtain user approval for the local intent through a trusted surface.

## Atomic controls

`Ledger.reserve` holds the tenant lock across the following checks and inserts. SQLite uses an immediate write
transaction and PostgreSQL serializes on the tenant row. Provider I/O starts after commit.

1. Recheck the active authority, mandate scope, expiry and currency. Verify any
   [IFC evidence](ifc.md) and enforce the actual merchant domain. Reject a previously claimed challenge.
2. Refuse a new purchase ID while the same human, merchant and SKU have an unresolved dispatch.
   This conservative lock can delay a legitimate second purchase of the same product.
3. Reject an amount greater than `price_factor` times the lowest price paid at that endpoint. The default factor
   is three. Exact equality passes. Query strings and trailing slashes do not reset the price. MCP tools
   have separate histories, and ACP checkouts share a history by merchant and SKU across session IDs.
   A price enters the history when its payment is confirmed. A failed or unresolved payment leaves no trace there.
   Operators can pre-seed trusted histories with `guard.observe(quote)`, which can only lower the baseline.
   Without history, the first price still faces the signed ceiling and both budgets. A low price that was paid can
   block a later legitimate increase until an operator [sets a new baseline](#change-a-live-setting).
4. Sum every open hold, regardless of age, and all confirmations in `(now - 60, now]` across the tenant.
   Sum the same task's holds and lifetime confirmations across all its vendors and agents. Both proposed
   totals must fit. Z3 independently checks feasibility of the locked integer snapshot against both limits
   in a per-thread context. A timeout, disagreement or unavailable solver cannot authorize payment.
   `Limits(z3=False, ...)` explicitly selects integer-only enforcement for a separate, pinned configuration.
   This check concerns the current snapshot. It proves no property of future merchant responses.
5. Search for a path from payee to payer using a recursive SQL query over held edges and confirmations in
   `(now - cycle_seconds, now]`. Reject any closing edge including self-payment. The default is 300 seconds.
   This detects directed cycles within one registered tenant graph. Hidden aliases, off-ledger transfers and
   independent tenant graphs are outside the model. A legitimate reciprocal payment can also close a cycle.
6. Claim the durable payment row and challenge and move to `DISPATCHED`. The provider callback
   runs only for that fresh dispatch. An exact replay returns the prior decision with `replay=True`.

### Change a live setting

One setting has an operator function. `guard.set_price_baseline(quote)` replaces the price baseline for the quote's
endpoint, up or down, under the tenant lock. It adds a `PRICE_BASELINE` event with the old and new values to
`ledger.history(tenant)` and returns the old value. The event is not signed and does not say who made the change.
Never expose this function to an agent.

No tool ships for the other live changes. `PayGuard` refuses to open a ledger with different limits or a different
key for an enrolled user. The [gateway](../TRANSACTION_SEMANTICS.md) also refuses a new version of a policy the
tenant has already used. Settle these values before you admit traffic. There is no supported way to change them on a
live ledger.

### Bind a Steiner read

Pass a `graft.ifc.Bound` session as `PayGuard(..., ifc=bound)`, with a registered `"pay": Sink("money_out")`.
The requirement is pinned in the same transaction as the payment configuration. A stale worker lacking the
receipt cannot reserve for that policy. As with other IFC integrations, publish the current authenticated
read head before revealing bytes to the worker. Pin the actual domain allowlist for confidential data.

A standing mandate alone cannot override an untrusted read. Use a distinct post-read step-up for tool `pay`,
key `subject.purchase`, arguments `asdict(quote)`, the guard's `policy_sha256` and the bound `upstream` hash.
A changed URL, amount or offer invalidates it. The HTTP client also checks IFC before the uncredentialed
probe. In a tainted session use a previously captured trusted offer and call `client.complete(subject, offer,
intent)` after the human has approved that exact quote. A payment step-up cannot authorize a separate probe.

## HTTP and MCP adapters

Construct `PaymentClient(guard, http, wallet, confirm)` with a dedicated `httpx.AsyncClient`. Use a transport
that verifies the configured peer, disables implicit retries and never records credentials. The client
constructs fresh [HTTPX requests](https://www.python-httpx.org/api/) without ambient headers, cookies or
authentication. It disables redirects, accepts identity encoding, bounds body and payment header sizes,
and rejects duplicate payment headers. Tests inject `httpx.ASGITransport`.

Call `await client.pay(subject, route, intent)`. The client sends an uncredentialed probe, validates the offer,
reserves the charge and invokes `wallet(WalletRequest)`. It sends at most one credentialed request.
An interceptor that already received a response can construct `challenge(route, status, headers, body)` with
unique lowercase header names and the original response bytes. Then use `await client.complete(subject,
offer, intent)`. Use only trusted catalog routes and offers captured from authenticated transports.

| Profile | Challenge and credential | Required evidence |
| --- | --- | --- |
| [x402 v2 HTTP](https://github.com/x402-foundation/x402/blob/main/specs/transports-v2/http.md) | HTTP 402 with base64 `PAYMENT-REQUIRED`, exact requested resource, one EVM `exact` offer, a pinned six-decimal asset, CAIP-2 network and `payTo`. Retry carries `PAYMENT-SIGNATURE`. | Successful `PAYMENT-RESPONSE` with the correct network and transaction hash. Check payer and amount if present. |
| [Stripe MPP charge](https://paymentauth.org/draft-stripe-charge-00) | HTTP 402 with a single `WWW-Authenticate: Payment` challenge, domain realm, Stripe profile and card support. Retry uses `Authorization: Payment` with the challenge and scoped shared payment token. | Successful `Payment-Receipt` with Stripe PaymentIntent reference and UTC timestamp. A supplied challenge ID must match. |
| [ACP checkout](https://www.agenticcommerce.dev/docs/reference/checkout) | Retrieve a 2026-01-30 `ready_for_payment` session. Accept one unit of the registered item, one cart total and a pinned Stripe tokenized card handler. POST to the same session's `/complete` with a scoped token and transaction idempotency key. | Completed checkout, matching session, item and amount, plus a confirmed order reference. |
| [x402 MCP](https://github.com/x402-foundation/x402/blob/main/specs/transports-v2/mcp.md) | A `tools/call` result with matching structured and text error data. Retry with `_meta["x402/payment"]`. | `_meta["x402/payment-response"]` with the x402 settlement fields. |
| [MPP MCP](https://paymentauth.org/draft-payment-transport-mcp-00) | JSON-RPC error `-32042` with one native Stripe challenge. Retry with `_meta["org.paymentauth/credential"]`. | `_meta["org.paymentauth/receipt"]` with matching challenge ID and PaymentIntent reference. |

The wallet receives the frozen quote, route, transaction, offer and permitted times. For x402 it supplies
the EIP-3009 authorization and signature. PayGuard checks its shape, parties, amount, nonce and validity.
The wallet and provider enforce the cryptographic token and chain semantics. Operator enrollment must verify
the six-decimal token and its settlement currency mapping. No live exchange rate or stablecoin parity is inferred.
For Stripe the wallet must restrict the opaque single-use token to this merchant, amount, currency, mode and
expiry. The client cannot inspect an opaque token's limits. Stripe MPP and ACP support USD, EUR and GBP in cents.

A merchant response is only a candidate reference. The independent `confirm(tx, quote, reference)` adapter
must check it against the provider and return an exact confirmation dictionary as in the example.
The client returns `PaymentResult(decision, resource)` with resource bytes only after a fresh confirmation.
The synchronous `guard.pay` interface instead takes a trusted `submit(tx, quote)` adapter performing both
submission and verification. No external credential is stored in the ledger.

`PaymentGateway(client, routes, authenticate)` is an ASGI boundary. The registry maps short product names
to `Route` objects. The callback `authenticate(scope, raw_body)` must authenticate the caller, bind the exact
request and resolve both the `Subject` and the signed intent. Reject authentication failures with
`PermissionError`. The HTTP request is `POST /pay` with `{"product":"registered-name"}`. The MCP endpoint
is `POST /mcp` with a JSON-RPC `tools/call`, the registered name and empty arguments. Both expose the ledger
decision only. Callers cannot inject credentials or override merchant metadata.

## Settlement and recovery

Timeouts, unverified responses, redirects, repeat 402s, duplicate provider references and cancellations after
dispatch retain the charge in `RECONCILIATION_REQUIRED`. This includes conservative cases where the wallet may
have failed before submitting anything. A crash or loss of storage during settlement can leave `DISPATCHED`.
Quiesce the affected worker and run `ledger.recover(tenant, after=...)` for abandoned dispatches. The default age is
120 seconds. Use a longer one if a wallet, merchant and confirmation call can take longer in total.

Use `guard.reconcile(tx, lookup)` with an independent, authoritative lookup keyed by the original transaction.
A positive confirmation consumes the charge. A verified negative requires the matching amount and transaction,
a unique reference, `"outcome": "not_applied"` and `"authoritative": true`. Release a hold only when later
execution is impossible. A negative is refused until `min_age` seconds after the payment was sent, 120 by default,
because a request that timed out can still arrive. A missing lookup keeps the hold. If a confirmation still arrives after `FAILED`,
`ledger.conflicts(tenant)` [lists it](../TRANSACTION_SEMANTICS.md#recovery). A new approved economic operation gets a new
purchase ID. Rotating a transport ID never authorizes another dispatch for the same purchase.
