# Graft Studio

Studio runs locally using synthetic requests, an in-memory provider and a fresh ledger for each simulation. The installed Graft package includes all three views and their assets. You can use them offline without an account, API key, model or source checkout.

To install from a checkout, run these commands from its root in an activated virtual environment.

```sh
python3 -m pip install '.[studio]'
graft studio
```

Open the printed `http://127.0.0.1` address on the same machine. Leave the terminal open while you explore. Press Ctrl-C to stop the server. Keep it on loopback. Studio assumes a single trusted local user.

## Trace a decision

In **Observatory**, select a step to inspect its evidence. Use the arrow keys to move through the trace. Compare these scenarios.

| Scenario | What to check |
| --- | --- |
| Clean read | One confirmed dispatch. Compare the upstream digest on the signed authorization and execution records. |
| Flip one bit | A damaged read signature stops the request before reservation. |
| Inject email | The signature verifies. The untrusted context blocks the write. Select the information flow decision and choose **Try signed step-up** to inspect what a separate approval changes. |
| Cross-tenant | Input from another tenant blocks the write. |
| Payment, Price jump and Timeout | Compare a permitted payment, a price spike blocked before dispatch and an uncertain result that requires reconciliation. These x402 exercises use the Z3 solver included in the Studio extra. |

**Save trace** exports a local JSON file. On a confirmed decision, open the verification panel to save the chain and the public test keys. Run the displayed command from the directory containing both downloads. Keep the chain in its original byte format.

## Try competing refunds

Use `graft studio --view pilot` to step through a shared $250 refund limit. For editable policies, start `graft studio --view refunds` or open **Policy lab** from the Observatory. Choose **Recovery** and compare racing workers with a lost reply. Recovery always starts with the selected scenario's original policy. A lost reply leaves the transaction unresolved until the provider lookup confirms its outcome.

You can also run the exercises and verify an export entirely from the command line.

```sh
work=$(mktemp -d)
graft simulate billing --experiment race
graft simulate billing --experiment lost-reply --export "$work/proof"
graft verify-chain "$work/proof/chain.json" --trust "$work/proof/trust.json" \
  --tenant acme --root "$(cat "$work/proof/root.txt")" --confirmed
```

Each exercise uses temporary signing keys. The included keys and root let you check the consistency of a synthetic run. For an independent audit, obtain trusted keys and the expected root through a separate authenticated channel. For comparisons against labelled decisions, see [Policy audit](policy-audit.md).
