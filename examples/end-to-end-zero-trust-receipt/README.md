# A read receipt bound to one authorized refund

From the checkout run the self-contained fixture with Python 3.11 or later.

```bash
PYTHONPATH=. python examples/end-to-end-zero-trust-receipt/chain.py --tamper
```

The example needs no credentials or third-party verification packages. The two artifacts are an account and
a policy. The read signer commits to their SHA-256 digests and complete byte ranges in a Steiner
`stnr-receipt-v1` tree. Only after verification does the guard refund order A. The receipt binds the exact
serialized read receipt, the tool, arguments, state transition, response and policy. The auditor replays the
same preconditions and mutation on the authenticated input and compares the resulting state and hashes.

The fixture uses the [Steiner specification](https://github.com/Csabesz1130/steiner-sh/blob/a6cb5d31e1cf5dec64be9f1dfac8d97fa1068928/docs/SPEC.md).
The independent verifier at that revision accepted its signature, leaves and Merkle root. The example creates
the compatible read receipt locally. It does not contact a running vault. The tokens field is illustrative.

Treat fixture/trust.json as a separately authenticated trust anchor. The exhaustive test flips one bit at a
time across the six untrusted files. It checks the byte manifest before signature verification. Additional unit
tests rehash changed files and exercise signature and replay checks. Replacement of the trust anchor or of
the verifier itself is outside this guarantee. No external settlement or absence of other reads is asserted.

To generate a new fixture install the sign extra, use `--generate NEW_FOLDER`, then use
`--folder NEW_FOLDER --trust NEW_FOLDER/trust.json`. Both signing keys are ephemeral. Keep the public trust
file separate from untrusted evidence before verification.
