"""Line-delimited replay and a single-tenant JSON-RPC bridge for MCP tools/call."""

from __future__ import annotations

import json
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from graft import signing
from graft.episodes import sandbox_class
from graft.guard import MODES, Guard, report, verify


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


def http_server(handle):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if (
                self.path != "/mcp"
                or self.headers.get("Origin")
                or self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
            ):
                return self.send_error(403)
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 1048576:
                    return self.send_error(413)
                reply = handle(json.loads(self.rfile.read(size)))
                data = b"" if reply is None else json.dumps(reply).encode()
            except Exception:
                return self.send_error(400)
            self.send_response(200 if data else 202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return HTTPServer(("127.0.0.1", 0), Handler)


def configure(sub):
    for name in ("wrap", "proxy", "mcp-guard"):
        parser = sub.add_parser(name, help="audit JSONL" if name == "wrap" else "serve guarded MCP calls")
        parser.add_argument("--sandbox", required=True, help="trusted file.py:Class")
        parser.add_argument("--mode", choices=MODES, default="shadow")
        parser.add_argument("--key", type=Path)
        parser.add_argument("--upstream-read-receipt-sha256")
        parser.add_argument("--receipts", type=Path)
        if name == "wrap":
            parser.add_argument("transcript", type=Path)
        else:
            parser.add_argument("--state", required=True, type=Path)
            parser.add_argument("--upstream", help="trusted HTTP MCP endpoint (JSON responses)")
            parser.add_argument("--http", action="store_true")
    parser = sub.add_parser("verify-receipt", help="check a signed action against an independently trusted key")
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--public-key", required=True)


def command(args):
    try:
        if args.command == "verify-receipt":
            valid = verify(json.loads(args.receipt.read_bytes()), signing.read_public(args.public_key))
            print(json.dumps({"valid": valid}))
            return int(not valid)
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

        if args.command == "wrap":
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
            request = urllib.request.Request(
                args.upstream,
                json.dumps(message).encode(),
                {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            )
            with urllib.request.urlopen(request, timeout=20) as response:
                return None if response.status == 202 else json.load(response)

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
    except (OSError, ValueError, TypeError, KeyError):
        print("invalid policy input, receipt or upstream response", file=sys.stderr)
        return 2
