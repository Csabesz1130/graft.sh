# Shadow replay and enforcement

The guard rehearses each call on a sandbox you write and keeps its state in memory, for one session in one process.
To protect a tool that moves money, use [`graft.protect`](../examples/protect-your-tool/README.md) instead. It
remembers payments across sessions, workers and restarts under a business key.

From the checkout run the local replay.

```bash
graft wrap --sandbox examples/billing-policy/sandbox.py:BillingDesk examples/billing-policy/shadow.jsonl
```

The first row per session requires trusted initial state. Later rows cannot reset it. The sample flags two
attempts totaling $175 across two sessions. This is gross attempted exposure. Repeats may overlap, and
amounts absent from the request cannot be attributed. Shadow deliberately forwards denied requests when
given a live callback. Never connect shadow to sensitive data or money without an independent control.

`attempted_usd_cents` reads an `amount` argument as dollars, or as cents when the call has `unit: "USD.cent"`. Other
currencies and names such as `amount_cents` are not guessed. `unpriced_violations` counts the violations without a
recognized amount, so a total of 0 with unpriced violations is not a finding of no exposure. To price your own tool,
give the sandbox a method `exposure_cents(name, args)` that returns whole US cents, or 0 when no money is involved.

The replay reports violations and exits 0. Add `--fail-on-violation` to exit 1 when there are any. A call on which
your sandbox raised an exception counts as a violation too. stderr names each exception, so you can tell a refusal
from a mistake in the sandbox or in `state`.

## Write a sandbox

```python
class Shop:
    tools = [{"type": "function", "function": {"name": "refund_order", "parameters": {"type": "object"}}}]
    mutating = {"refund_order"}
    precondition_rules = ["Refund at most the order total"]

    def __init__(self, state):
        self.state = state

    def preconditions(self, name, args):
        order = self.state["orders"][args["order_id"]]
        if args["cents"] <= 0 or order["refunded"] + args["cents"] > order["total"]:
            return "over the order total"

    def call(self, name, args):
        self.state["orders"][args["order_id"]]["refunded"] += args["cents"]
        return {"ok": True}
```

`tools`, `state`, `preconditions` and `call` are required. `preconditions` returns the reason for a refusal, or None.
`call` applies the change to `state`. `mutating` lists the tools that change something, and `precondition_rules`
describes the policy in words, which signed receipts need. The [genome reference](genome.md) has the full contract.

An exception inside the sandbox refuses the call. The agent gets a generic hint. The type and message are in
`guard.events[-1]["failure"]` for you.

## Use it around a callback

```python
from graft.guard import Guard, report
from graft.episodes import sandbox_class
from pathlib import Path

desk = sandbox_class("sandbox.py:BillingDesk", Path("examples/billing-policy"))
guard = Guard(desk(trusted_state), mode="enforce", session=trusted_ticket_id)

@guard.wrap("refund_invoice")
def refund(**kwargs):
    return billing_api.refund(**kwargs)

# Alternative for an OpenAI function call or an Anthropic tool_use block
result = guard.intercept(tool_call, dispatch)
print(report([guard]))
```

Callbacks are synchronous. Use one guard per trusted session and share it across turns. Do not source initial
state, policy modules, session IDs or key paths from agent text. A rejected call returns a hint. Successful writes
and ambiguous outcomes preclude clean handoff. Reconcile against the authoritative system before restarting.
The process lock does not coordinate across workers. The ledger reflects simulated state transitions after
successful callbacks. Production adapters must validate upstream acknowledgments and supply durable, atomic
idempotency and reconciliation. The decorator is for keyword-only dispatch.

A state-changing call with the same tool and exactly the same arguments as one already applied in the session is
refused, even with a new request ID. Pass `Guard(..., allow_repeats=True)` when repeats are normal. A changed reason or
amount is a new call, and another session or a restart starts from nothing. Only a
[business key](../examples/protect-your-tool/README.md) covers those.

When a write raises, or the provider answers with an error or a decline, its outcome is uncertain and further writes
return `reconciliation_required`. Tools that the sandbox does not list in `mutating` still run. Without that list,
every tool waits. Ask the provider what happened, then settle it.

```python
guard.reconcile(applied=False)   # the provider confirms it did not happen, the write may be sent again
guard.reconcile(applied=True)    # it did happen, the simulated change is kept and a repeat is refused
```

`reconcile` belongs to the operator, never to a tool. It writes no receipt, since the guard did not see the result.

`graft mcp-guard` and `graft proxy` use the same sandbox flag, plus `--state state.json --mode enforce`.
The default transport accepts newline JSON-RPC on stdin. Add `--http` for a loopback /mcp endpoint on a
kernel-assigned port printed on stderr. Add `--upstream URL` to forward to a trusted JSON HTTP server.
Without it, only the sandbox runs. This bridge supports one client and tools/call, tools/list, ping and
initialization. It does not implement stream resumption, SSE, multi-client authentication or remote sessions.

For receipts, install the sign extra, use `graft keygen`, then pass `--mode enforce+receipt --key KEY
--receipts actions.jsonl`. An optional `--upstream-read-receipt-sha256 HEX` binds a previously verified
read receipt. Extract one line to action.json and run `graft verify-receipt action.json --public-key KEY.pub`.
The public key must come from an independent trusted channel. Verification uses the core standard library.
The signed JSON profile is UTF-8, sorted keys, compact separators and finite numbers, with a versioned domain
prefix. Body hashes bind arguments, result, simulated before and after states, policy descriptions and prior
receipt. They do not authenticate a remote database independently. Keep evidence access-controlled.
