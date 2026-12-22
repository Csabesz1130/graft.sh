# Graft Studio

Studio runs locally using synthetic requests, an in-memory provider and a fresh ledger for each simulation. The installed Graft package includes all four views and their assets. You can use them offline without an account, API key, model or source checkout.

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

## Let an agent shop within a limit

`graft studio --view store` opens a test shop with three roles: a customer who approves a maximum price, a shop
that changes its price, and a visiting agent that tries to buy.

![A test shop stops an agent order at $79 because the customer approved $50, and the signed record checks out](assets/agent-store.png)

1. Approve up to $50, change the price to $79, then run the agent. Graft refuses the order before any charge.
2. Open the record. It holds the customer's signed approval, the exact terms and the shop's signed refusal.
3. Edit an amount in the record, or add a field, and check it again. The check fails.
4. Put the price back to $48 and run the agent again. It places one order, which uses up the approval.

Each order's signed terms name the approval behind it, and the shop's ledger charges at most one order per approval.
The approval itself carries no single-use limit. That rule belongs to the shop. If the payment provider gives no
clear answer, the record says UNKNOWN instead of STOPPED, because the customer may have been charged.

The page registers `view_product` and `place_order` through [WebMCP](https://developer.chrome.com/docs/ai/webmcp/imperative-api),
the experimental browser API for page tools. In Chrome started with `--enable-features=WebMCP`, the built-in agent
finds and calls them through that API. Elsewhere it calls the same functions directly. The agent is a fixed script
with no model behind it.

`place_order` takes no price or limit. The server reads its own price and checks the approval, so an agent
that uses the tool cannot change the terms. This demo has no sign-in and keeps the customer's test key on the
server. A page script or a browser agent that can click could therefore approve an order itself. In a real shop, put approval on a separate
authenticated device that the agent cannot operate.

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
