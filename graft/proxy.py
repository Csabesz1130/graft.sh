"""Enterprise CLI with isolated legacy sandbox compatibility."""

from __future__ import annotations

import json
import sys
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
        else:
            parser.add_argument("--state", type=Path)
            parser.add_argument("--http", action="store_true")
    parser = sub.add_parser("verify-receipt", help="check a signed action against an independently trusted key")
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--public-key", required=True)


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


def command(args):
    try:
        if args.command == "verify-receipt":
            valid = verify(strict_json(args.receipt.read_bytes()), signing.read_public(args.public_key))
            print(json.dumps({"valid": valid}))
            return int(not valid)
        if args.command == "replay" and (args.mode != "replay" or args.upstream):
            raise ValueError("replay is offline only")
        if args.enterprise:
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
                guards[name] = Guard(
                    factory(state),
                    session=name,
                    mode=args.mode,
                    key=args.key,
                    upstream_read_receipt_sha256=args.upstream_read_receipt_sha256,
                )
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
            print(json.dumps(report(guards.values())))
            return 0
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
