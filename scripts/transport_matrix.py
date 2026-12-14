"""Real process, HTTP, stdio and SDK contracts against one fixed, local synthetic HTTPS provider."""

from __future__ import annotations

import hashlib
import json
import os
import selectors
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from graft import bridge
from graft.gateway import MODES
from graft.guard import canonical
from tests.test_interception import JSON, MCP, rest_request, send
from tests.transport_support import provider, service


def cli(*args):
    return [sys.executable, "-B", "-m", "graft", *args]


@contextmanager
def process(command, args):
    child = subprocess.Popen(
        cli(command, *args, "--http"), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
    )
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(child.stderr, selectors.EVENT_READ)
            if not selector.select(10):
                raise RuntimeError("local ingress did not start")
        address = child.stderr.readline().decode().strip()
        if not address.startswith("http://127.0.0.1:"):
            raise RuntimeError("invalid loopback endpoint")
        yield address, int(address.split(":")[-1].split("/")[0])
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        child.stderr.close()


def sdk(fx):
    @bridge.guarded(fx.gateway, "refund")
    def apply(tenant, idempotency_key, **args):
        return fx.gateway.provider(tenant, idempotency_key, "refund", args)

    statuses = []
    for req, key, message in (fx.request("blocked", amount=1), fx.request()):
        statuses.append(apply(request=req, key=key, **message["arguments"])["status"])
    return statuses


def node_client(protocol, address, fx):
    env = {"PATH": os.environ["PATH"], "GRAFT_TEST_AGENT": os.environ["GRAFT_TEST_AGENT"]}
    run = subprocess.run(
        ["node", "scripts/transport_client.mjs", protocol, address, fx.gateway.mode, fx.policy.sha256],
        capture_output=True, timeout=20, env=env, check=False,
    )
    if run.returncode:
        raise RuntimeError("TypeScript round trip failed")
    result = json.loads(run.stdout)
    if result["confirmed"] != (result["status"] == "CONFIRMED"):
        raise ValueError("unsafe client classification")
    return result["denied"], result["status"]


def invoke(kind, fx, args, folder):
    if kind == "python-sdk":
        return sdk(fx)
    if kind == "wrap":
        transcript = folder / "signed.jsonl"
        inputs = [rest_request(fx, key="blocked", amount=1), rest_request(fx)]
        transcript.write_bytes(b"".join(canonical(row) + b"\n" for row in inputs))
        cmd = "replay" if fx.gateway.mode == "replay" else "wrap"
        out = subprocess.run(cli(cmd, *args, str(transcript)), capture_output=True, timeout=10)
        if out.returncode != 1:
            raise RuntimeError("expected one refusal in the signed transcript")
        return [json.loads(row)["status"] for row in out.stdout.splitlines()]
    if kind == "stdio":
        initial = {"id": 0, "jsonrpc": "2.0", "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}
        start = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        denied = canonical(fx.rpc(key="blocked", amount=1))
        body = b"\n".join([canonical(initial), canonical(start), b"{", denied, canonical(fx.rpc())]) + b"\n"
        run = subprocess.run(cli("mcp-guard", *args), input=body, capture_output=True, timeout=10, check=True)
        init, bad, refusal, reply = [json.loads(row) for row in run.stdout.splitlines()]
        if init["result"]["protocolVersion"] != "2025-11-25" or bad["error"]["code"] != -32700 or run.stderr:
            raise ValueError("invalid stdio control")
        if not refusal["result"]["isError"]:
            raise RuntimeError("missing MCP denial")
        return [r["result"]["structuredContent"]["status"] for r in (refusal, reply)]
    rest = kind.endswith("rest")
    with process("proxy" if rest else "mcp-guard", args) as (address, port):
        if kind.startswith("typescript"):
            return node_client("rest" if rest else "mcp", address, fx)
        if rest:
            blocked = canonical(rest_request(fx, key="blocked", amount=1))
            status, refusal = send(port, "POST", "/v1/transactions", blocked, JSON)
            if status != 403:
                raise RuntimeError("missing HTTP denial")
            code, reply = send(port, "POST", "/v1/transactions", canonical(rest_request(fx)), JSON)
        else:
            blocked = canonical(fx.rpc(key="blocked", amount=1))
            _, denied = send(port, "POST", "/mcp", blocked, MCP)
            refusal = denied["result"]["structuredContent"]
            if not denied["result"]["isError"]:
                raise RuntimeError("missing Streamable HTTP denial")
            code, message = send(port, "POST", "/mcp", canonical(fx.rpc()), MCP)
            reply = message["result"]["structuredContent"]
        if code != 200:
            raise ValueError("unexpected HTTP refusal")
        return refusal["status"], reply["status"]


def run():
    rows = []
    kinds = ("python-sdk", "wrap", "rest", "stdio", "mcp-http", "typescript-rest", "typescript-mcp")
    with tempfile.TemporaryDirectory() as work:
        root = Path(work).resolve()
        with provider(root) as (route, seen):
            for mode in MODES:
                target = {"shadow": "WOULD_ALLOW", "replay": "WOULD_ALLOW", "simulate": "SIMULATED"}.get(
                    mode, "CONFIRMED"
                )
                for kind in kinds:
                    folder = root / (mode + "-" + kind)
                    with service(folder, route, mode) as (fx, args):
                        start = len(seen)
                        denial, decision = invoke(kind, fx, args, folder)
                        if denial not in ("DENIED", "WOULD_DENY", "HTTP 403"):
                            raise RuntimeError(f"missing denial {kind}/{mode}")
                        history = fx.ledger.history("a")
                        receipts = [row["receipt"] for row in history if row["receipt"]]
                        calls = len(seen) - start
                        if decision != target or calls != int(target == "CONFIRMED"):
                            raise RuntimeError(f"transport mismatch {kind}/{mode} {decision} calls={calls}")
                        if target != "CONFIRMED" and history:
                            raise RuntimeError("disconnected preview wrote an economic event")
                        if len(receipts) != (2 if mode == "enforce+receipt" else 0):
                            raise RuntimeError("unexpected durable evidence")
                        rows.append({"mode": mode, "client": kind, "status": decision, "denial": denial,
                                     "provider_calls": calls, "signed_records": len(receipts)})
        return {
            "scope": "one trusted loopback TLS provider, no real payments, no live model",
            "passed": len(rows), "denials": len([r for r in rows if r["denial"]]),
            "matrix": rows, "llm_usd": 0, "provider_calls": len(seen),
            "node": subprocess.check_output(["node", "--version"], text=True).strip(),
            "sha256": {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in (
                "graft/bridge.py", "graft/transport.py", "graft/proxy.py", "graft/gateway.py", "graft/identity.py",
                "examples/graft-client.ts", "examples/graft-client.mjs", "scripts/transport_matrix.py",
                "scripts/transport_client.mjs", "tests/transport_support.py", "tests/firewall_support.py",
            )},
        }


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
