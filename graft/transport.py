"""Small bounded loopback transports. No URL routing or client-directed forwarding."""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from graft.bridge import MAX_REQUEST, PROTOCOLS


class LocalServer(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = False

    def __init__(self, handler):
        self._active = threading.BoundedSemaphore(2)
        super().__init__(("127.0.0.1", 0), handler)

    def process_request(self, request, client_address):
        self._active.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._active.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._active.release()

    def handle_error(self, request, client_address):
        pass  # No request or exception text on the diagnostics channel.


def http_server(handle, *, decoder=json.loads, protocol="legacy"):
    """Serve the JSON option of stateless MCP Streamable HTTP, or a REST transaction resource."""
    if protocol not in ("legacy", "mcp", "rest"):
        raise ValueError("invalid ingress")
    path = "/v1/transactions" if protocol == "rest" else "/mcp"

    class Handler(BaseHTTPRequestHandler):
        timeout = 5
        server_version = "Graft"
        sys_version = ""

        def log_message(self, *args):
            pass

        def respond(self, status, value=None):
            data = b"" if value is None else json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
            self.close_connection = True
            self.send_response(status)
            if data:
                self.send_header("Content-Type", "application/json")
            if status == 405:
                self.send_header("Allow", "POST")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            if data:
                self.wfile.write(data)

        def allowed(self):
            expected = [f"127.0.0.1:{self.server.server_port}"]
            if self.headers.get_all("Origin") or self.headers.get_all("Host") != expected:
                self.respond(403)
                return False
            if self.path != path:
                self.respond(404)
                return False
            if protocol == "mcp":
                versions = self.headers.get_all("MCP-Protocol-Version", [])
                if len(versions) > 1 or (versions and versions[0] not in PROTOCOLS):
                    self.respond(400)
                    return False
            return True

        def do_GET(self):
            if self.allowed():
                self.respond(405)

        do_DELETE = do_OPTIONS = do_PUT = do_PATCH = do_GET

        def do_POST(self):
            if not self.allowed():
                return
            lengths = self.headers.get_all("Content-Length", [])
            if (
                len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]{0,8}", lengths[0])
                or self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Encoding")
            ):
                return self.respond(400)
            if protocol != "legacy" and (
                len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"
            ):
                return self.respond(415)
            if protocol == "mcp":
                accepted = {
                    value.split(";")[0].strip().lower()
                    for header in self.headers.get_all("Accept", []) for value in header.split(",")
                }
                if not {"application/json", "text/event-stream"} <= accepted:
                    return self.respond(406)
            size = int(lengths[0])
            if size > MAX_REQUEST:
                return self.respond(413)
            try:
                raw = self.rfile.read(size)
                if len(raw) != size:
                    return self.respond(400)
                message = decoder(raw.decode("utf-8"))
                if not isinstance(message, dict):
                    return self.respond(400)
                result = handle(message)
                if protocol == "rest":
                    return self.respond(*result)
                if protocol == "mcp" and "id" not in message and result is not None:
                    return self.respond(400, result)
                return self.respond(202 if result is None else 200, result)
            except (ValueError, KeyError, TypeError, RecursionError):
                return self.respond(400)
            except Exception:
                return self.respond(503, {"status": "UNAVAILABLE", "reason": "reconcile_before_retry"})

    return LocalServer(Handler)
