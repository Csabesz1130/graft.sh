# Steiner × Graft Observatory

The local Studio runs the same signature, information-flow, quota and settlement code
as the library. It uses synthetic inputs, ephemeral keys and a fresh SQLite ledger for
every run. Start it with the following commands from a checkout.

```sh
python -m pip install '.[studio]'
graft studio
```

Open the printed `http://127.0.0.1:<port>/` URL. The server picks an available port,
rejects other hosts and origins, and accepts only predeclared scenarios. Ctrl-C stops
the server. No merchant, identity provider, model or vault is contacted. The **Policy lab**
and **Walkthrough** links open the existing private workbench and the guided demo.

![Injected email stopped before reservation in the installed local Studio](assets/graft-v2-observatory.png)

## Follow one decision

1. Start with **Clean read**. Select a source span to see its exact bytes. The half-open
   offsets refer to the displayed JSON artifact. Its SHA-256 digest and offsets commit to
   the source in the read tree. Inspect the read receipt and the signed human action.
2. Select **Inject email**. The signed receipt still verifies. The external read changes
   the integrity label, so this within-limit refund stops before reservation. **Try signed
   step-up** replays the scenario with an approval for the exact operation after the read.
   A step-up cannot override a tenant mismatch.
3. **Flip one bit** changes a byte in the encoded read signature. Inspect the old and new
   bits. The transaction stops for invalid evidence, and the displayed labels are untrusted.
4. Choose **Payment**, **Price jump** or **Timeout**. Inspect the standing intent, x402
   quote, previous price, limit and ledger events. A lost reply leaves funds reserved.
   The simulator tries the same purchase again and asserts a single provider dispatch.
5. For a confirmed transaction, expand **Verification details**. Save the canonical
   chain and the two public role keys, then use the exact verification command shown
   there. **Save trace** includes the signed read, leaves, label attestation, key material
   limited to public keys, write evidence and simulation parameters. A trace contains
   no reusable private keys. Treat all these keys as self-issued test keys. An auditor
   needs trusted pins obtained independently in a deployment.

## Two live compatibility checks

These commands run in the checkout with the corresponding Steiner files already
installed. Set `TMPDIR` to a new private scratch directory. The scripts use ephemeral
test identities and remove temporary vaults, ledgers and key files on exit. The JSON
output retains the synthetic public proof material. The optional `--probe` tests
whether the installed binary allows signing custom reads in a clean configuration.

```sh
python -m scripts.steiner_ifc --probe --binary /path/to/steiner-linux-x86_64-musl \
  --verifier /path/to/steiner/verify/verify_receipt.py
python -m scripts.steiner_hybrid --node /path/to/node \
  --verifier /path/to/steiner/verify/hybrid.mjs
```

* [CLI and Python results](../results/steiner-ifc.json) separate the binary's signed
  public refund self-test from the custom vault. The binary compiles synthetic documents
  in two partitions, records actual inspected nodes and checks them with deep verification.
  The script compares the complete recorded session with the expected documents and byte
  digests. Both the CLI and the independent Python verifier check the read signatures.
  On this host the binary's custom receipt creation requires a `scope_firewall` entitlement
  that was unavailable. The custom trial therefore uses an independent in-memory test
  reader to sign the verified spans. Labels come from another test identity. Only the
  fixed public self-test was signed by the installed Steiner binary. Its locked fixture
  and signed action are separate from the custom vault.
* Where custom signing is licensed, supply the existing test entitlement via
  `STEINER_ENTITLEMENT` and replace `--probe` with `--native` in the first command. That mode requires
  `steiner receipt create` to emit each custom read. It has no fallback to the fixture
  reader. This path remains to be verified on an entitled host.
* [Hybrid results](../results/steiner-hybrid.json) cover the opposite direction. Graft
  generates a synthetic read with a native IFC summary and both signatures. Steiner's
  independent Node verifier checks the detached signatures. Graft also checks the
  pinned reader, corpus, scope, span commitment and summary, then checks the signed
  timing labels before deciding on the refund. This check requires Node with ML-DSA
  support and the IFC extra. The installed legacy binary did not sign a hybrid receipt.

## Verify the archived public examples

From a checkout with the IFC extra, run `python -m scripts.verify_steiner_samples`.
No external checkout or network connection is needed. The command checks exact read
envelopes, leaf commitments, label and human signatures, rule outcomes, authorization
and execution signatures, and the synthetic provider reference. It evaluates historical
time at the original decision. A tamper case stores the original valid bytes and applies
the declared bit change locally. Each verification uses the public test pins in the
bundle. Real audits require an independently authenticated copy of those pins.

See [IFC trust and freshness](ifc.md) and [payment adapter responsibilities](payguard.md)
before connecting an application. Every provider result here comes from a test adapter.
