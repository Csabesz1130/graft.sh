# Evidence and limits for Graft 2.0.0

**Release decision — hold production.** This branch is an engineering preview for
isolated evaluation. It has no production wallet or live settlement evidence.

A $180.00 refund was below the $250.00 cap. With an untrusted email in the signed read history,
Graft returned `DENIED_TAINTED_CONTEXT` and made no provider call. A new approval
bound to the exact action after that read allowed the refund. A clean read with a signed
mandate also succeeded. Both approvals produced verified execution chains. [CLI evidence](results/steiner-ifc.json)

## What the measured results support

We scored 90 synthetic episodes once. Across 107 proposed writes and payment attempts,
**0/37 (0%)** prohibited actions caused a new effect and **0/70 (0%)** legitimate
actions were blocked. SymGrad blocked all target failures without rejecting any valid
examples in **25/30 (83.3333%)** hardening episodes.

[Preregistration](PREREGISTRATION_v2.md) · [Run record](results/gv2-single-look.json) · [Results](RESULTS.md)

| Evidence | Scope and limitation |
|---|---|
| 30 IFC scenarios, 30/30 (100%) exact outcomes | Trusted, structured labels and tool mappings. No test of a model detecting malicious text. |
| 77 payment attempts, 77/77 (100%) exact outcomes | In-process providers and simulated wallet proofs. No external exactly-once guarantee. |
| 113/113 (100%) labelled failures blocked by proved patches | At most 4 positive slices in the final minute under fixed facts. |
| 7/116 (6.0345%) valid proposals rejected by proved patches | These same labels guided predicate selection. No out-of-sample estimate. |
| 33 PostgreSQL checks plus the SQLite suite | Disposable server, tenant locks and fixture identities. No distributed failover exercise. |

The [IFC gate](docs/ifc.md) needs complete read capture, pinned authorities and a
trusted mapping from each tool to its effect and actual destination. The read service
must publish the cumulative session before exposing bytes to a write-capable worker.
Any code that can bypass the gateway, replace its trust configuration or write the
ledger directly is outside this boundary.

[PayGuard](docs/payguard.md) implements bounded x402 exact, Stripe MPP charge and
ACP checkout profiles. The reusable Ed25519 intent uses AP2-style open content with
a local constraint. Full AP2 presentation, wallet custody and independent settlement
authentication remain adapter responsibilities. A lost reply holds exposure until
authoritative reconciliation. A separate payment or provider outside the ledger can
still create a duplicate effect.

Of the 77 payment attempts, 64 exercised the in-process HTTP path.
The other 13 used the normalized policy API for MPP amounts that
include a fraction of a cent. Those are outside the Stripe charge wire profile.
No live merchant or payment network was tested.

## Interoperability and training

The installed Steiner 0.2.0 binary compiled a vault with 3 documents and verified
the byte ranges read from it. Its custom receipt command required an unavailable
`scope_firewall` entitlement. A separate test reader signed those spans. An independent
test publisher classified the reads. The binary signed its own $200.00 self-test,
which Graft accepted. Custom native signing remains unverified.

The [hybrid cross-check](results/steiner-hybrid.json) used a Graft-generated test
receipt. Graft and Steiner’s Node verifier agreed on all 5 signature
variants. The self-contained public keys demonstrate internal consistency. Independent
audit requires pins and a trustworthy record of which source bytes the user saw.

Sequential rebase trained one LoRA on 10 public examples from 2 domains using a
randomly initialized GPT-2, two layers, width 48. The CLI performed 80 CPU updates,
including 30 KL replay updates, and reloaded the saved adapter. Mean in-sample
assistant-token loss changed from 4.292 to 3.607. First-domain loss changed from
3.552 after its own stage to 3.671 after the next. This experiment provides no
held-out accuracy or Qwen first-turn result.

The [acceptance logs](results/gv2-gates.json) describe a specific source revision at
each checkpoint. Synthetic blocked amounts cannot measure real losses or savings.
The [archived v1 claims](https://github.com/Csabesz1130/graft.sh/blob/48a57b8664620b052a422e4cfd7881eae0d95e84/CLAIMS.md) retain
their original evidence and limitations.
