"""Loopback-only, single-user Studio. Every simulation uses a fresh synthetic ledger."""

from __future__ import annotations

import asyncio
from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.resources import files
from importlib.util import find_spec

from graft.guard import canonical
from graft.policy import compile_policy, difference, strict_json
from graft.showcase import PACKS, isolated
from graft.simulation import check

STATIC = files("graft").joinpath("web")
ASSETS = {
    "/": ("observatory.html", "text/html"),
    "/observatory.css": ("observatory.css", "text/css"),
    "/observatory.js": ("observatory.js", "text/javascript"),
    "/studio": ("index.html", "text/html"),
    "/pilot": ("pilot.html", "text/html"),
    "/pilot.js": ("pilot.js", "text/javascript"),
    "/pilot.css": ("pilot.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/app.css": ("app.css", "text/css"),
}
ROUTES = {
    "/observatory": {"mode"}, "/simulate": {"scenario", "source"}, "/recovery": {"scenario", "fault"},
    "/verify": {"chain", "trust", "tenant", "root"},
}
SECURITY = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; object-src 'none'; "
                               "base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def run(path, data):
    if type(data) is not dict or set(data) != ROUTES[path] or any(type(v) is not str for v in data.values()):
        raise ValueError("unexpected fields")
    if path == "/verify":
        from graft import evidence

        chain = evidence.decode(data["chain"].encode())
        trust = evidence.Trust.parse(data["trust"].encode())
        valid = evidence.verify_chain(chain, trust, data["tenant"], root=data["root"], require_confirmed=True)
        return {"valid": valid, "confirmed_records": len(chain) if valid else 0}
    if path == "/observatory":
        from graft.observatory import simulate
        return simulate(data["mode"])
    name = data["scenario"]
    if path == "/recovery":
        if data["fault"] not in ("race", "lost-reply"):
            raise ValueError("unknown fault")
        report = isolated(name, scenario=data["fault"])
    else:
        spec = strict_json(data["source"])
        original = compile_policy(PACKS[name].spec(name))
        delta = difference(original, compile_policy(spec))
        report = dict(isolated(name, spec), diff=delta)
    if not check(dict(report, mode=data.get("fault", "standard"))):
        raise ValueError("the simulation did not match its signed evidence")
    return report


def local(headers, port):
    host = f"127.0.0.1:{port}"
    return (
        headers.get_all("Host") == [host]
        and headers.get_all("Origin", ["http://" + host]) == ["http://" + host]
        and headers.get_all("Sec-Fetch-Site", ["none"]) in (["none"], ["same-origin"])
    )


def asset(path):
    if path == "/packs":
        return {k: {"title": v.title, "policy": v.spec(k)} for k, v in PACKS.items()}, "application/json", 200
    if path == "/capabilities":
        return {"z3": find_spec("z3") is not None}, "application/json", 200
    if path not in ASSETS:
        return {"error": "Unknown asset."}, "application/json", 404
    name, mime = ASSETS[path]
    return STATIC.joinpath(name).read_bytes(), mime, 200


def request_size(headers):
    sizes = headers.get_all("Content-Length", [])
    if ("Transfer-Encoding" in headers or len(sizes) != 1 or not sizes[0].isascii()
            or not sizes[0].isdecimal() or len(sizes[0]) > 10):
        raise ValueError("expected a single content length")
    return int(sizes[0])


def post(path, raw):
    try:
        return run(path, strict_json(raw.decode("utf-8"))), 200
    except (ValueError, KeyError, TypeError, RecursionError, AttributeError, PermissionError):
        return {"error": "Check the selected scenario and the policy fields."}, 400
    except Exception:
        return {"error": "Simulation unavailable. Check the local dependencies."}, 503


async def app(scope, receive, send):
    """ASGI HTTP entry point for a single-user loopback server without a forwarding proxy."""
    if scope["type"] != "http":
        raise ValueError("HTTP only")
    headers = Message()
    for key, value in scope["headers"]:
        headers[key.decode("ascii")] = value.decode("latin1")
    server, client = scope.get("server"), scope.get("client")
    path = scope["path"]
    value, mime, status = {"error": "Local requests only."}, "application/json", 403
    if (server and client and server[0] == client[0] == "127.0.0.1" and scope.get("scheme", "http") == "http"
            and local(headers, server[1])):
        if scope["method"] == "GET":
            value, mime, status = asset(path)
        elif (scope["method"] == "POST" and path in ROUTES and headers.get_content_type() == "application/json"
              and len(headers.get_all("Content-Type", [])) == 1):
            try:
                n = request_size(headers)
                if not 0 < n <= 32768:
                    value, status = {"error": "Send between 1 and 32768 bytes."}, 413
                else:
                    raw = bytearray()
                    while True:
                        event = await receive()
                        if event["type"] == "http.disconnect":
                            return
                        chunk = event.get("body", b"")
                        if event["type"] != "http.request" or len(raw) + len(chunk) > n:
                            raise ValueError("unexpected request")
                        raw.extend(chunk)
                        if not event.get("more_body"):
                            break
                    if len(raw) != n:
                        raise ValueError("truncated request")
                    value, status = await asyncio.to_thread(post, path, raw)
            except ValueError:
                value, status = {"error": "Invalid request framing."}, 400
    body = value if isinstance(value, bytes) else canonical(value)
    outgoing = {**SECURITY, "Content-Type": mime + "; charset=utf-8", "Content-Length": str(len(body))}
    await send({"type": "http.response.start", "status": status,
                "headers": [(k.lower().encode(), v.encode()) for k, v in outgoing.items()]})
    await send({"type": "http.response.body", "body": body})


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def ok(self):
        return local(self.headers, self.server.server_port)

    def send(self, value, mime="application/json", status=200):
        # Canonical field order is preserved when the workbench exports a signed chain.
        data = value if isinstance(value, bytes) else canonical(value)
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        for key, content in SECURITY.items():
            self.send_header(key, content)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.ok():
            return self.send({"error": "Local requests only."}, status=403)
        self.send(*asset(self.path))

    def do_POST(self):
        if (not self.ok() or self.path not in ROUTES or self.headers.get_content_type() != "application/json"
                or len(self.headers.get_all("Content-Type", [])) != 1):
            return self.send({"error": "Use local JSON requests only."}, status=403)
        try:
            n = request_size(self.headers)
            if not 0 < n <= 32768:
                return self.send({"error": "Send between 1 and 32768 bytes."}, status=413)
            raw = self.rfile.read(n)
            if len(raw) != n:
                raise ValueError("truncated request")
        except ValueError:
            return self.send({"error": "Invalid request framing."}, status=400)
        result, status = post(self.path, raw)
        self.send(result, status=status)


def serve(view="/"):
    from graft import signing

    signing._crypto()
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}{view}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0
