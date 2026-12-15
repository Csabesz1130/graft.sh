"""Loopback, single-user, synthetic-only policy workbench."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from graft.policy import compile_policy, difference, strict_json
from graft.showcase import PACKS, isolated

STATIC = Path(__file__).with_name("web")
ASSETS = {
    "/": ("index.html", "text/html"),
    "/pilot": ("pilot.html", "text/html"),
    "/pilot.js": ("pilot.js", "text/javascript"),
    "/pilot.css": ("pilot.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/app.css": ("app.css", "text/css"),
}


class Handler(BaseHTTPRequestHandler):
    def ok(self):
        host = f"127.0.0.1:{self.server.server_port}"
        return self.headers.get("Host") == host and self.headers.get("Origin", "http://" + host) == "http://" + host

    def send(self, value, mime="application/json", status=200):
        data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.ok():
            return self.send_error(403)
        if self.path == "/packs":
            return self.send({k: {"title": v.title, "policy": v.spec(k)} for k, v in PACKS.items()})
        if self.path not in ASSETS:
            return self.send_error(404)
        name, mime = ASSETS[self.path]
        self.send((STATIC / name).read_bytes(), mime)

    def do_POST(self):
        if not self.ok() or self.path != "/simulate" or self.headers.get_content_type() != "application/json":
            return self.send_error(403)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 32768:
                return self.send_error(413)
            data = strict_json(self.rfile.read(n))
            name, spec = data["scenario"], strict_json(data["source"])
            original = compile_policy(PACKS[name].spec(name))
            delta = difference(original, compile_policy(spec))
            result = isolated(name, spec)
            self.send(dict(result, diff=delta))
        except (ValueError, KeyError, TypeError, RecursionError, AttributeError):
            self.send(
                {"error": "Check the policy format, scenario ID, tool, unit, facts and integer bounds."}, status=400
            )
        except Exception:
            self.send(
                {"error": "Simulation unavailable. Check the local signing dependency and workspace."}, status=503
            )


def serve():
    from graft import signing

    signing._crypto()
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0
