"""Loopback-only, single-user Studio. Simulations use a fresh synthetic ledger; the test store keeps one."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from importlib.util import find_spec
from threading import Lock

from graft.guard import canonical
from graft.policy import compile_policy, difference, strict_json
from graft.showcase import PACKS, isolated
from graft.simulation import check

# Requests are read in parallel so an idle connection cannot block the page. The work stays one at a time.
WORK = Lock()
STATIC = files("graft").joinpath("web")
ASSETS = {
    "/": ("observatory.html", "text/html"),
    "/observatory.css": ("observatory.css", "text/css"),
    "/observatory.js": ("observatory.js", "text/javascript"),
    "/studio": ("index.html", "text/html"),
    "/pilot": ("pilot.html", "text/html"),
    "/pilot.js": ("pilot.js", "text/javascript"),
    "/pilot.css": ("pilot.css", "text/css"),
    "/store": ("store.html", "text/html"),
    "/store.js": ("store.js", "text/javascript"),
    "/store.css": ("store.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/app.css": ("app.css", "text/css"),
}
ROUTES = {"/observatory": {"mode"}, "/simulate": {"scenario", "source"}, "/recovery": {"scenario", "fault"},
          "/store": {"action", "value"}}


def run(path, data, server=None):
    if type(data) is not dict or set(data) != ROUTES[path] or any(type(v) is not str for v in data.values()):
        raise ValueError("unexpected fields")
    if path == "/observatory":
        from graft.observatory import simulate
        return simulate(data["mode"])
    if path == "/store":
        from graft.store import Store
        # Unlike the simulations, the shop remembers its orders until the server stops or the page resets it.
        if data["action"] == "reset" or not hasattr(server, "store"):
            server.store = Store()
        return server.store.call("view" if data["action"] == "reset" else data["action"], data["value"])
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


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def ok(self):
        host = f"127.0.0.1:{self.server.server_port}"
        return (
            self.headers.get_all("Host") == [host]
            and self.headers.get_all("Origin", ["http://" + host]) == ["http://" + host]
            and self.headers.get("Sec-Fetch-Site") in (None, "none", "same-origin")
        )

    def send(self, value, mime="application/json", status=200):
        # Canonical field order is preserved when the workbench exports a signed chain.
        data = value if isinstance(value, bytes) else canonical(value)
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; object-src 'none'; "
                         "base-uri 'none'; form-action 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.ok():
            return self.send({"error": "Local requests only."}, status=403)
        if self.path == "/packs":
            return self.send({k: {"title": v.title, "policy": v.spec(k)} for k, v in PACKS.items()})
        if self.path == "/capabilities":
            return self.send({"z3": find_spec("z3") is not None})
        if self.path not in ASSETS:
            return self.send({"error": "Unknown asset."}, status=404)
        name, mime = ASSETS[self.path]
        self.send(STATIC.joinpath(name).read_bytes(), mime)

    def do_POST(self):
        if not self.ok() or self.path not in ROUTES or self.headers.get_content_type() != "application/json":
            return self.send({"error": "Use local JSON requests only."}, status=403)
        try:
            sizes = self.headers.get_all("Content-Length", [])
            if "Transfer-Encoding" in self.headers or len(sizes) != 1 or not sizes[0].isdecimal():
                raise ValueError("expected a single content length")
            n = int(sizes[0])
            if not 0 < n <= 32768:
                return self.send({"error": "Send between 1 and 32768 bytes."}, status=413)
            raw = self.rfile.read(n)
            if len(raw) != n:
                raise ValueError("truncated request")
            data = strict_json(raw.decode("utf-8"))
            with WORK:
                result = run(self.path, data, self.server)
        except (ValueError, KeyError, TypeError, RecursionError, AttributeError, PermissionError):
            return self.send({"error": "Check the selected scenario and the policy fields."}, status=400)
        except Exception:
            return self.send({"error": "Simulation unavailable. Check the local dependencies."}, status=503)
        self.send(result)


def local(handler=Handler):
    return ThreadingHTTPServer(("127.0.0.1", 0), handler)


def serve(view="/"):
    from graft import signing

    signing._crypto()
    with local() as server:
        print(f"http://127.0.0.1:{server.server_port}{view}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0
