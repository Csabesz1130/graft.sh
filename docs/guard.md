# Shadow replay and enforcement

From the checkout run the local replay.

```bash
graft wrap --sandbox examples/saas-billing-ops/sandbox.py:BillingDesk examples/saas-billing-ops/shadow.jsonl
```

The first row per session requires trusted initial state. Later rows cannot reset it. The sample flags two
attempts totaling $175 across two sessions. This is gross attempted exposure. Repeats may overlap, and
amounts absent from the request cannot be attributed. Shadow deliberately forwards denied requests when
given a live callback. Never connect shadow to sensitive data or money without an independent control.

```python
from graft.guard import Guard, report
from graft.episodes import sandbox_class
from pathlib import Path

desk = sandbox_class("sandbox.py:BillingDesk", Path("examples/saas-billing-ops"))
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
