"""Enterprise CLI with isolated legacy sandbox compatibility."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

from graft import bridge, signing
from graft.episodes import sandbox_class
from graft.gateway import MODES
from graft.guard import MODES as SANDBOX_MODES
from graft.guard import Guard, report, verify
from graft.policy import strict_json
from graft.transport import http_server


def rpc(guard, message, upstream=None):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "expected one JSON-RPC 2.0 request"}}
    base = {"jsonrpc": "2.0", "id": message.get("id")}
    method = message.get("method")
    if method == "tools/call":
        params = message["params"]

        def forward():
            response = upstream(message)
            if response.get("id") != message.get("id"):
                raise ValueError("unmatched upstream response")
            return response.get("result", response)

        result = guard.invoke(
            params["name"], params.get("arguments", {}), forward if upstream else None, request_id=message.get("id")
        )
        if isinstance(result, dict) and "content" in result:
            return dict(base, result=result)
        return dict(
            base,
            result={"isError": bool(result.get("error")), "content": [{"type": "text", "text": json.dumps(result)}]},
        )
    if method in ("initialize", "notifications/initialized", "ping", "tools/list"):
        if upstream:
            return upstream(message)
        if method == "notifications/initialized":
            return None
        if method == "initialize":
            return dict(
                base,
                result={
                    "protocolVersion": message.get("params", {}).get("protocolVersion", "2025-03-26"),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "graft", "version": "1"},
                },
            )
        if method == "ping":
            return dict(base, result={})
        tools = []
        for item in guard.box.tools:
            fn = item["function"]
            tools.append(
                {
                    "name": fn["name"],
                    "description": fn.get("description", ""),
                    "inputSchema": fn.get("parameters", {"type": "object", "properties": {}}),
                }
            )
        return dict(base, result={"tools": tools})
    if guard.mode == "shadow" and upstream:
        return upstream(message)
    return dict(base, error={"code": -32601, "message": "unsupported method"})


def configure(sub):
    for name in ("wrap", "replay", "proxy", "mcp-guard"):
        parser = sub.add_parser(name, help={
            "wrap": "intercept signed JSONL transactions or a trusted sandbox transcript",
            "replay": "evaluate offline only", "proxy": "serve the transaction REST API",
            "mcp-guard": "serve MCP on stdio or stateless Streamable HTTP",
        }[name])
        source = parser.add_mutually_exclusive_group(required=True)
        source.add_argument("--sandbox", help="legacy trusted file.py:Class")
        source.add_argument("--enterprise", type=Path, help="trusted service configuration")
        parser.add_argument("--mode", choices=MODES, default="replay" if name == "replay" else "shadow")
        parser.add_argument("--key", type=Path, help="authorization key")
        parser.add_argument("--execution-key", type=Path)
        parser.add_argument("--publisher-key", type=Path, help="independently trusted publisher public key")
        parser.add_argument("--upstream-read-receipt-sha256")
        parser.add_argument("--receipts", type=Path, help="legacy action output (enterprise stores receipts in SQL)")
        parser.add_argument("--upstream", help="fixed HTTPS provider matching the service file, never tool input")
        if name in ("wrap", "replay"):
            parser.add_argument("transcript", type=Path)
            parser.add_argument("--fail-on-violation", action="store_true",
                                help="with --sandbox: exit 1 when a call broke a rule. default: report it and exit 0")
        else:
            parser.add_argument("--state", type=Path)
            parser.add_argument("--http", action="store_true")
    for name in ("verify-receipt", "verify-chain"):
        receipt_arguments(sub.add_parser(name, help="verify signed evidence against independent trust"))


def receipt_arguments(parser):
    parser.add_argument("receipt", type=Path)
    anchors = parser.add_mutually_exclusive_group(required=True)
    anchors.add_argument("--public-key", help="legacy writer or authorization public key")
    anchors.add_argument("--trust", type=Path, help="independently obtained role-key registry")
    parser.add_argument("--execution-public-key")
    parser.add_argument("--tenant")
    parser.add_argument("--root", help="pinned Merkle root")
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--previous-checkpoint-sha256")
    parser.add_argument("--upstream-read-receipt-sha256", "--upstream", dest="upstream")
    parser.add_argument("--authorization", type=Path, help="prepend a separate authorization to this execution")
    parser.add_argument("--statement", action="store_true", help="one signature only, without an execution claim")
    parser.add_argument("--confirmed", action="store_true", help="require every transaction to be confirmed")
    parser.add_argument("--require-anchor", action="store_true",
                        help="exit 1 unless --root or --checkpoint is given: without one, records missing from the "
                             "end of a chain cannot be noticed")


def _verify(args):
    from graft import evidence

    raw = args.receipt.read_bytes()
    options = (args.root, args.upstream, args.checkpoint, args.previous_checkpoint_sha256, args.authorization,
               args.statement, args.confirmed, args.require_anchor)
    if args.public_key and not args.execution_public_key:
        if args.tenant or any(value is not None and value is not False for value in options) or (
            args.command != "verify-receipt"
        ):
            raise ValueError("use a role-key registry or two trusted public keys")
        valid = verify(strict_json(raw), signing.read_public(args.public_key))
        return {"valid": valid, "scope": "legacy_action"}
    if not args.tenant or (args.trust and args.execution_public_key):
        raise ValueError("supply the tenant and independent trust")
    if args.trust:
        trust = evidence.Trust.parse(args.trust.read_bytes())
    else:
        auth_key = signing.read_public(args.public_key)
        trust = evidence.Trust.pair(auth_key, signing.read_public(args.execution_public_key))
    data = evidence.decode(raw)
    if args.statement:
        if (
            args.command != "verify-receipt" or args.authorization or args.confirmed or args.root
            or args.checkpoint or args.previous_checkpoint_sha256 or args.require_anchor
        ):
            raise ValueError("a single statement cannot establish chain properties")
        valid = evidence.verify_statement(data, trust, args.tenant, upstream=args.upstream)
        return {"valid": valid, "scope": "statement"}
    if args.authorization:
        data = [evidence.decode(args.authorization.read_bytes()), data]
    if type(data) is not list:
        raise ValueError("expected a signed chain or --statement")
    anchor = evidence.decode(args.checkpoint.read_bytes()) if args.checkpoint else None
    if args.checkpoint and type(anchor) is not dict:
        raise ValueError("invalid checkpoint")
    valid = evidence.verify_chain(
        data, trust, args.tenant, root=args.root, upstream=args.upstream, checkpoint=anchor,
        require_confirmed=args.confirmed, previous_checkpoint_sha256=args.previous_checkpoint_sha256,
    )
    result = {"valid": valid, "scope": "chain", "records": len(data),
              "root": evidence.merkle(data) if valid else None, "checkpoint_verified": valid and bool(anchor)}
    if not valid:
        return result
    # Signatures and links show that nothing inside the chain was changed. Only an anchor shows where it ends.
    result["completeness"] = "checkpoint" if anchor else "root" if args.root else "unchecked"
    if anchor:
        result["checkpoint"] = {k: anchor["body"][k] for k in ("size", "timestamp")}
    if args.require_anchor and result["completeness"] == "unchecked":
        result.update(valid=False, reason="completeness not checked: give --root or --checkpoint")
    return result


NOTES = {
    "unchecked": "warning: completeness was not checked. Records may be missing from the end of this chain. Pin its "
                 "root (--root) or a checkpoint (--checkpoint) from an independent record.",
    "checkpoint": "note: complete up to this checkpoint only. An older checkpoint verifies an older chain in the same "
                  "way: compare its size and timestamp with the newest one you know of.",
}


def verify_command(args):
    try:
        result = _verify(args)
    except (OSError, ValueError, KeyError, TypeError, RecursionError, AttributeError, signing.SigningError):
        result = {"valid": False, "reason": "invalid evidence or trust input"}
    print(json.dumps(result, sort_keys=True))
    if args.command == "verify-chain" and result["valid"] and result["completeness"] in NOTES:
        print(NOTES[result["completeness"]], file=sys.stderr)
    return int(not result["valid"])


def _line(stream):
    raw = stream.readline(bridge.MAX_REQUEST + 1)
    if not raw:
        return None
    if len(raw) > bridge.MAX_REQUEST:
        raise ValueError("input line too long")
    return raw.decode("utf-8") if isinstance(raw, bytes) else raw


def _enterprise(args):
    if args.receipts or getattr(args, "state", None):
        raise ValueError("incompatible legacy options")
    with bridge.configured(
        args.enterprise, args.mode, publisher=args.publisher_key, key=args.key, execution_key=args.execution_key,
        endpoint=args.upstream, upstream=args.upstream_read_receipt_sha256,
    ) as gateway:
        if args.command in ("wrap", "replay"):
            blocked = seen = 0
            with args.transcript.open("rb") as stream:
                while (line := _line(stream)) is not None:
                    code, response = bridge.rest(gateway, strict_json(line))
                    print(json.dumps(response, sort_keys=True), flush=True)
                    blocked += int(code >= 400)
                    seen += 1
            return int(bool(blocked) or not seen)
        if args.command == "proxy" or args.http:
            protocol = "rest" if args.command == "proxy" else "mcp"

            def handle(message):
                return bridge.rest(gateway, message) if protocol == "rest" else bridge.rpc(gateway, message)

            with http_server(handle, decoder=strict_json, protocol=protocol) as server:
                path = "/v1/transactions" if protocol == "rest" else "/mcp"
                print(f"http://127.0.0.1:{server.server_port}{path}", file=sys.stderr, flush=True)
                server.serve_forever()
            return 0
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        while (line := _line(stream)) is not None:
            try:
                reply = bridge.rpc(gateway, strict_json(line))
            except (ValueError, RecursionError):
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "invalid JSON"}}
            if reply is not None:
                print(json.dumps(reply), flush=True)
    return 0


def _show_failures(guards):
    """A sandbox that raises on every call looks like a finding. Say what it raised, once per tool and error."""
    failures = Counter(f"{e['tool']}: {e['failure']}" for guard in guards for e in guard.events if e["failure"])
    for text, count in failures.most_common(10):
        print(f"note: the sandbox raised an exception on {count} call(s) to {text}", file=sys.stderr)


def command(args):
    try:
        if args.command in ("verify-receipt", "verify-chain"):
            return verify_command(args)
        if args.command == "replay" and (args.mode != "replay" or args.upstream):
            raise ValueError("replay is offline only")
        if args.enterprise:
            if getattr(args, "fail_on_violation", False):    # a refused request already exits 1 there
                raise ValueError("incompatible legacy options")
            return _enterprise(args)
        if args.execution_key or args.publisher_key or (args.command in ("wrap", "replay") and args.upstream):
            raise ValueError("incompatible sandbox options")
        if args.mode == "replay" and args.command in ("wrap", "replay"):
            args.mode = "shadow"
        if args.mode not in SANDBOX_MODES:
            raise ValueError("use the enterprise adapter for this mode")
        if args.command in ("proxy", "mcp-guard") and not args.state:
            raise ValueError("missing initial state")
        factory = sandbox_class(args.sandbox, Path.cwd())
        guards = {}
        if args.mode == "enforce+receipt" and not args.receipts:
            raise ValueError("receipt output required")

        def session(name, state):
            if name not in guards:
                box = factory(state)
                try:
                    guards[name] = Guard(
                        box,
                        session=name,
                        mode=args.mode,
                        key=args.key,
                        upstream_read_receipt_sha256=args.upstream_read_receipt_sha256,
                    )
                except TypeError as exc:    # names the class and the members it lacks, no input
                    print(f"error: {exc}", file=sys.stderr)
                    raise SystemExit(2) from None
            return guards[name]

        def record(guard, previous):
            if len(guard.receipts) > previous:
                with args.receipts.open("a", encoding="utf-8") as file:
                    print(json.dumps(guard.receipts[-1]), file=file)

        if args.command in ("wrap", "replay"):
            with args.transcript.open() as stream:
                for line in stream:
                    row = json.loads(line)
                    guard = session(row["session"], row.get("state"))
                    count = len(guard.receipts)
                    guard.invoke(row["tool"], row["arguments"], request_id=row.get("id"))
                    record(guard, count)
            result = report(guards.values())
            print(json.dumps(result))
            _show_failures(guards.values())
            return int(args.fail_on_violation and bool(result["violations"]))
        guard = session("mcp", json.loads(args.state.read_bytes()))

        def forward(message):
            return bridge.post_json(args.upstream, message)

        def handle(message):
            count = len(guard.receipts)
            result = rpc(guard, message, forward if args.upstream else None)
            record(guard, count)
            return result

        if args.http:
            with http_server(handle) as server:
                print(f"http://127.0.0.1:{server.server_port}/mcp", file=sys.stderr, flush=True)
                server.serve_forever()
        else:
            for line in sys.stdin:
                reply = handle(json.loads(line))
                if reply is not None:
                    print(json.dumps(reply), flush=True)
        return 0
    except Exception:
        # Never print a connection string, authenticator, secret or raw provider response.
        print("invalid policy input, receipt or upstream response", file=sys.stderr)
        return 2
