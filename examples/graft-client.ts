/** Server-only adapters. Authenticate users and choose the business key outside the model. */
import { createHash, createHmac, randomUUID } from "node:crypto";

export type Mode = "shadow" | "enforce" | "enforce+receipt" | "replay" | "simulate" | "approval-required";
export type Arguments = Readonly<{ resource: string; amount: number; unit: string }>;
export interface Credential {
  readonly kid: string;
  readonly secret: Uint8Array;
  readonly audience: string;
  readonly policy: string;
  readonly mode: Mode;
  readonly upstream_read_receipt_sha256?: string;
}
export interface Decision {
  readonly status: string;
  readonly reason?: string;
  readonly tx?: string;
  readonly replay?: boolean;
  readonly dispatched?: boolean;
  readonly confirmed: boolean;
}
interface Envelope {
  auth: { kid: string; nonce: string; timestamp: number; signature: string };
  key: string;
  tool: string;
  arguments: Arguments;
}
export type Send = (message: object) => Promise<unknown>;
type JsonObject = Record<string, unknown>;
type Execute = (tool: string, args: Arguments, key: string) => Promise<Decision>;

const modes = new Set(["shadow", "enforce", "enforce+receipt", "replay", "simulate", "approval-required"]);
const sha = /^[0-9a-f]{64}$/;
function record(x: unknown): x is JsonObject {
  return typeof x === "object" && x !== null && !Array.isArray(x);
}

function canonical(x: unknown): string {
  if (Array.isArray(x)) return "[" + x.map(canonical).join(",") + "]";
  if (record(x))
    return "{" + Object.keys(x).sort().map(k => JSON.stringify(k) + ":" + canonical(x[k])).join(",") + "}";
  if (x !== null && typeof x !== "string" && !Number.isSafeInteger(x)) throw new TypeError("invalid scalar");
  return JSON.stringify(x);
}

function signer(source: Credential): (tool: string, args: Arguments, key: string) => Envelope {
  const {kid, audience, policy, mode} = source;
  const secret = Buffer.from(source.secret);
  const upstream_read_receipt_sha256 = source.upstream_read_receipt_sha256 ?? null;
  if (secret.length < 32 || !modes.has(mode) || !sha.test(policy) ||
      (upstream_read_receipt_sha256 !== null && !sha.test(upstream_read_receipt_sha256)))
    throw new TypeError("invalid service configuration");
  return (tool, args, key) => {
    if (!record(args) || Object.keys(args).sort().join(",") !== "amount,resource,unit")
      throw new TypeError("unexpected transaction fields");
    const values = {amount: args.amount, resource: args.resource, unit: args.unit};
    for (const id of [kid, audience, tool, key, values.resource, values.unit]) {
      if (typeof id !== "string" || !/^[a-zA-Z0-9._:/-]{1,160}$/.test(id)) throw new TypeError("invalid identifier");
    }
    if (!Number.isSafeInteger(values.amount) || values.amount < 1 || values.amount > 1e15)
      throw new TypeError("integer amount required");
    const timestamp = Math.floor(Date.now() / 1000), nonce = randomUUID();
    const proposal = {tool, arguments: values, key, policy, mode, upstream_read_receipt_sha256};
    const hash = createHash("sha256").update(canonical(proposal)).digest("hex");
    const payload = ["graft-request/2", kid, nonce, timestamp, audience, "execute/" + tool, hash];
    const signature = createHmac("sha256", secret).update(canonical(payload)).digest("hex");
    return {auth: {kid, nonce, timestamp, signature}, key, tool, arguments: values};
  };
}

function decision(raw: unknown, mode: Mode): Decision {
  if (!record(raw) || typeof raw.status !== "string") throw new Error("invalid gateway reply");
  const {status} = raw;
  const live = ["enforce", "enforce+receipt", "approval-required"].includes(mode);
  const confirmed = status === "CONFIRMED";
  if (confirmed && (!live || typeof raw.tx !== "string" || !/^[a-f0-9]{32}$/.test(raw.tx) ||
                    raw.dispatched === false || !Number.isSafeInteger(raw.version)))
    throw new Error("untrusted confirmation");
  if (status === "SIMULATED" && (mode !== "simulate" || raw.dispatched !== false))
    throw new Error("invalid simulation reply");
  if (status === "WOULD_ALLOW" && (live || raw.dispatched !== false)) throw new Error("invalid preview reply");
  return Object.freeze({
    status, confirmed, tx: typeof raw.tx === "string" ? raw.tx : undefined,
    reason: typeof raw.reason === "string" ? raw.reason : undefined,
    replay: raw.replay === true, dispatched: typeof raw.dispatched === "boolean" ? raw.dispatched : undefined,
  });
}

/** Inject a trusted MCP sender, including an already initialized stdio subprocess. */
export function governed(send: Send, credential: Credential): Execute {
  const sign = signer(credential), {mode} = credential;
  return async (tool, args, key) => {
    const signed = sign(tool, args, key);
    const id = signed.auth.nonce;
    const message = {
      jsonrpc: "2.0", id, method: "tools/call",
      params: {name: tool, arguments: signed.arguments, _meta: {graft: {auth: signed.auth, key}}},
    };
    const reply = await send(message);
    if (!record(reply) || reply.jsonrpc !== "2.0" || reply.id !== id || reply.error || !record(reply.result))
      throw new Error("MCP outcome unavailable, reconcile before retry");
    const response = decision(reply.result.structuredContent, mode);
    if (reply.result.isError !== !["CONFIRMED", "WOULD_ALLOW", "SIMULATED"].includes(response.status))
      throw new Error("inconsistent MCP response");
    return response;
  };
}

export class GraftResponseError extends Error {
  readonly httpStatus: number;
  constructor(status: number) {
    super("dispatch blocked or uncertain, reconcile before retry");
    this.httpStatus = status;
  }
}

function http(endpoint: string, protocol: "rest" | "mcp", mode: Mode): Send {
  const url = new URL(endpoint);
  const mcp = protocol === "mcp";
  if ((mode === "replay" || mode === "simulate") && url.hostname !== "127.0.0.1")
    throw new TypeError("disconnected modes require a loopback adapter");
  if ((url.protocol !== "https:" && !(url.protocol === "http:" && url.hostname === "127.0.0.1")) ||
      url.username || url.password || url.search || url.hash || url.pathname !== (mcp ? "/mcp" : "/v1/transactions"))
    throw new TypeError("expected a pinned HTTPS or loopback endpoint");
  return async message => {
    const headers: Record<string, string> = {"Content-Type": "application/json", "Accept": "application/json"};
    if (mcp) {
      headers.Accept += ", text/event-stream";
      headers["MCP-Protocol-Version"] = "2025-11-25";
    }
    const response = await fetch(url, {
      method: "POST", headers, body: JSON.stringify(message), redirect: "error", signal: AbortSignal.timeout(15000),
    });
    if (mcp && response.status === 202 && record(message) && message.method === "notifications/initialized")
      return undefined;
    if (!response.ok) throw new GraftResponseError(response.status);
    if (response.headers.get("content-type")?.split(";")[0] !== "application/json" || !response.body)
      throw new Error("dispatch blocked or uncertain, reconcile before retry");
    const reader = response.body.getReader(), chunks: Uint8Array[] = [];
    let size = 0;
    for (;;) {
      const value = await reader.read();
      if (value.done) break;
      size += value.value.byteLength;
      if (size > 65536) {
        await reader.cancel();
        throw new Error("oversized gateway response");
      }
      chunks.push(value.value);
    }
    return JSON.parse(new TextDecoder("utf-8", {fatal: true}).decode(Buffer.concat(chunks)));
  };
}

export function restClient(endpoint: string, credential: Credential): Execute {
  const send = http(endpoint, "rest", credential.mode), sign = signer(credential), {mode} = credential;
  return async (tool, args, key) => decision(await send(sign(tool, args, key)), mode);
}

export function mcpClient(endpoint: string, credential: Credential): Execute {
  const post = http(endpoint, "mcp", credential.mode);
  let ready: Promise<void> | undefined;
  async function initialize(): Promise<void> {
    const id = randomUUID();
    const reply = await post({
      jsonrpc: "2.0", id, method: "initialize",
      params: {protocolVersion: "2025-11-25", capabilities: {}, clientInfo: {name: "graft-client", version: "1"}},
    });
    if (!record(reply) || reply.id !== id || !record(reply.result) || reply.result.protocolVersion !== "2025-11-25")
      throw new Error("could not initialize MCP");
    await post({jsonrpc: "2.0", method: "notifications/initialized"});
  }
  return governed(async message => {
    ready ??= initialize();
    await ready;
    return post(message);
  }, credential);
}
