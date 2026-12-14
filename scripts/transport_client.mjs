// Called by the synthetic transport matrix. No credential or signed request is written to stdout.
import assert from "node:assert/strict";
import {mcpClient, restClient, governed, GraftResponseError} from "../examples/graft-client.mjs";

const [protocol, url, mode, policy] = process.argv.slice(2);
const secret = Buffer.from(process.env.GRAFT_TEST_AGENT, "hex");
const credentials = {kid: "agent", audience: "desk", policy, mode, secret};
const args = {amount: 20000, resource: "r", unit: "USD.cent"};
try {
  assert.throws(() => restClient("https://other.invalid/v1/transactions", {...credentials, mode: "replay"}));
  assert.throws(() => mcpClient("http://other.invalid/mcp", credentials));
  const disallow = governed(async () => { throw new Error("must not send"); }, credentials);
  await assert.rejects(disallow("refund", {...args, tenant: "malicious"}, "k"), TypeError);
  const mismatch = governed(async () => ({jsonrpc: "2.0", id: "wrong", result: {}}), credentials);
  await assert.rejects(mismatch("refund", args, "k"));
  const invoke = (protocol === "rest" ? restClient : mcpClient)(url, credentials);
  let denied;
  try {
    const refusal = await invoke("refund", {...args, amount: 1}, "blocked");
    assert.equal(refusal.confirmed, false);
    assert.ok(["DENIED", "WOULD_DENY"].includes(refusal.status));
    denied = refusal.status;
  } catch (error) {
    if (!(error instanceof GraftResponseError) || error.httpStatus !== 403 || protocol !== "rest") throw error;
    denied = "HTTP 403";
  }
  const first = await invoke("refund", args, "key");
  const second = await invoke("refund", args, "key");
  assert.equal(first.status, second.status);
  if (first.confirmed) {
    assert.equal(first.tx, second.tx);
    assert.equal(second.replay, true);
  }
  process.stdout.write(JSON.stringify({denied, status: first.status, confirmed: first.confirmed, replay: second.replay}));
} catch {
  process.stderr.write("client contract failed\n");
  process.exitCode = 1;
}
