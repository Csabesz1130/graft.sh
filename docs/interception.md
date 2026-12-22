# Transaction interception

The [threat model](../THREAT_MODEL.md) defines each principal. Run the [transport tests](../tests/test_interception.py) with the verification extra installed.

```sh
python3 -m unittest tests.test_interception
```

[The service fixture](../tests/transport_support.py) creates an independent publisher,
a short-lived HTTPS endpoint, new credentials and an isolated ledger.

To protect one Python function in one process, start with
[protect your own tool](../examples/protect-your-tool/README.md). It creates the principals, the policy grant and the
resource record for you. [`graft/protect.py`](../graft/protect.py) also shows each `Gateway` call in order: `Principal`,
`PolicyGrant.pin`, `Authority`, `provision`, `sign_request` and `call`.

## Provider reply

`Gateway(authority, policy, provider)` calls `provider(tenant, tx, tool, arguments)`. A lookup for
`Gateway.reconcile` is called as `lookup(tenant, tx)` and answers in the same shape.

```python
{"transaction": tx, "amount": 4000, "outcome": "confirmed", "reference": "re_123", "facts": {}}
{"transaction": tx, "amount": 4000, "outcome": "not_applied", "reference": "card_expired", "authoritative": True}
```

The transaction and the integer amount must match the request, `reference` must not be empty, and `facts` must meet
the rule's `postconditions`. Send `authoritative` only when the provider states that it did not and will not act.
Any other reply, an exception or a timeout is recorded as unknown and needs `Gateway.reconcile`. A lookup can settle
an action as not applied only `min_age` seconds after it was sent, 120 by default.

## Mode contract

| Mode | On a valid proposal | Provider | Persistent data |
| --- | --- | --- | --- |
| shadow | WOULD_ALLOW | Disconnected | Nonce, rate and attempted exposure |
| replay | WOULD_ALLOW | Disconnected | Disposable local copy only |
| simulate | SIMULATED | In-process synthetic result | Disposable local copy only |
| enforce | CONFIRMED after matched proof | Fixed HTTPS provider | Decision, hold, outcome |
| enforce+receipt | As above, plus separate Ed25519 evidence | Fixed HTTPS provider | Signed authorization before I/O, signed outcome after |
| approval-required | Requires independent prior approval for the exact key | Fixed HTTPS provider | Approval, hold and outcome |

Shadow evaluates the observed committed state and reports attempted amounts. It does not book
hypothetical mutations across a replay. Simulate applies hypothetical settlements inside a private
copy. Live replay of an idempotency key returns a recorded answer, including a charged uncertain
status when applicable. It never grants a second right to execute. The only confirmation of applied
work here is a **CONFIRMED** provider record. The TypeScript client exposes this as `confirmed`.
A valid earlier confirmation with `replay=true` is the same effect.

## Trusted service file

A service file is operator input and must remain private. `format` is `graft-service/1`.
`database` points to a provisioned SQLite file or a trusted PostgreSQL DSN. The external
adapter must use the same authoritative ledger for every worker. Both offline modes reject
network databases. `audience` names the service. `policy` is the compiled policy's source
object. `grants` contains signed grants from `PolicyGrant.signed`. The independently pinned
publisher public key is passed separately. All tenants served here use that publisher.

Each entry in `credentials` maps a key ID to a `principal` and `secret_env`. An explicit
`GRAFT_` environment variable contains the fresh, hexadecimal service secret. Each principal
requires tenant, human, agent, service, role, scopes, audience, expiry and accounts. Lists become
immutable sets. Issue the smallest account and scope grants necessary. Never include a secret in
a transcript or checked-in configuration. `provider` pins an HTTPS `endpoint` and optionally a
private CA file (`ca_file`), a socket timeout in seconds (`timeout`) and a bearer credential
variable name (`token_env`). An optional `--upstream` must match that endpoint. Redirects fail.
Use separate administrator-only SDK calls for provisioning, approval and reconciliation.

```sh
graft wrap --enterprise service.json --publisher-key publisher.pub --mode shadow signed.jsonl
graft replay --enterprise service.json --publisher-key publisher.pub replay.jsonl
graft proxy --enterprise service.json --publisher-key publisher.pub --mode simulate
graft mcp-guard --enterprise service.json --publisher-key publisher.pub --mode shadow
graft mcp-guard --enterprise service.json --publisher-key publisher.pub --mode shadow --http
```

Signed enforcement additionally requires `--key authorization.pem --execution-key execution.pem`.
The two mode-0600 private keys must differ from each other and the publisher. Signed evidence
is committed with the SQL transition. The service never receives the publisher's private key.
All request signatures bind the mode. Do not copy a shadow transcript into a live execution path.

## Wire contract

The proxy advertises a loopback URL on stderr and accepts a single UTF-8 JSON POST to
`/v1/transactions`. The body has exactly `auth`, `key`, `tool`, and `arguments`. Authentication
is a `Request` from the trusted SDK. Sign the proposal returned by `gateway.intent(key, message)`
with scope `execute/<tool>`. The arguments are exactly resource, amount in integer units, and unit.
The wrap CLI consumes one such object per line, writes one decision per line and returns nonzero
for any refused or uncertain outcome. Treat an interrupted batch as partially processed.

The [MCP Streamable HTTP specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
allows a stateless JSON response at `/mcp`. Send an Accept header with both application/json and
text/event-stream. Unsupported protocol versions return 400, an accepted initialization notification
returns 202, and GET returns 405. This server does not offer SSE or session resumption. MCP stdio
uses newline-delimited JSON-RPC and keeps diagnostics on stderr. Initialize, ping and tool discovery
are local metadata operations. A tool call requires `params._meta.graft` containing exactly `auth`
and `key`. The server validates loopback Host, rejects browser origins, caps messages at 1 MiB,
limits concurrent HTTP workers to two and never takes destinations from client messages.

[TypeScript source](../examples/graft-client.ts) and [Node module](../examples/graft-client.mjs)
expose `restClient`, `mcpClient` and `governed` for a trusted initialized MCP sender. The last
adapter can wrap a local stdio connection. Use only a local sender in disconnected modes. HTTP
wrappers restrict those modes to loopback. TypeScript 5.9.3 compiled this module with strict checking,
ES2022 target and module, Node module resolution and Node 24 types. The runtime depends only on Node.

## Failure behavior

A lost commit response or an HTTP 503 can leave an external action in flight. Inspect the same
business key and [recover](../TRANSACTION_SEMANTICS.md) before any further action. A socket
timeout does not establish that the provider stopped processing the request.

The legacy `--sandbox` mode loads trusted Python code and retains the older guard's behavior.
It does not supply the enterprise authentication, custody or recovery guarantees documented here.
