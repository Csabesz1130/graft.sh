"""Closed input shapes, server boundaries and real loopback transport regressions."""

from __future__ import annotations

import http.client
import importlib.util
import json
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from graft import bridge
from graft.guard import canonical
from graft.policy import strict_json
from graft.transport import http_server
from tests.firewall_support import Fixture
from tests.transport_support import provider, serve, service

JSON = {"Content-Type": "application/json"}
MCP = {**JSON, "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": bridge.PROTOCOLS[0]}


def send(port, method, path, body=b"", headers=None):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request(method, path, body, headers or {})
        response = client.getresponse()
        data = response.read()
        return response.status, json.loads(data) if data else None
    finally:
        client.close()


def rest_request(fx, **kw):
    req, key, message = fx.request(**kw)
    return {**message, "auth": asdict(req), "key": key}


class Interception(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fx = Fixture(self.root / "control.sqlite")
        self.fx.provision()

    def test_strict_http_envelope(self):
        server = http_server(lambda row: bridge.rest(self.fx.gateway, row), decoder=strict_json, protocol="rest")
        path = "/v1/transactions"
        body = canonical(rest_request(self.fx))
        with serve(server) as port:
            for headers, target, request, status in (
                ({**JSON, "Origin": "https://other.invalid"}, path, body, 403),
                ({**JSON, "Host": "other.invalid"}, path, body, 403),
                ({**JSON, "Transfer-Encoding": "chunked"}, path, body, 400),
                ({}, path, body, 415),
                (JSON, "/wrong", body, 404),
                (JSON, path, b'{"a":1,"a":2}', 400),
                (JSON, path, b'[]', 400),
                (JSON, path, b'{"amount":NaN}', 400),
                (JSON, path, b'{}', 400),
                (JSON, path, b'{"tool":"refund","auth":{},"arguments":{},"key":"x"}', 400),
            ):
                with self.subTest(status=status, target=target):
                    self.assertEqual(send(port, "POST", target, request, headers)[0], status)
            self.assertFalse(self.fx.log)
            self.assertEqual(send(port, "POST", path, body, JSON)[1]["status"], "CONFIRMED")
            self.assertEqual(send(port, "POST", path, body, JSON)[0], 403)
            self.assertEqual(len(self.fx.log), 1)

    def test_streamable_http_and_version(self):
        server = http_server(lambda row: bridge.rpc(self.fx.gateway, row), decoder=strict_json, protocol="mcp")
        init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
        start = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        with serve(server) as port:
            self.assertEqual(send(port, "GET", "/mcp")[0], 405)
            self.assertEqual(send(port, "DELETE", "/mcp", headers={"Origin": "null"})[0], 403)
            self.assertEqual(send(port, "POST", "/mcp", canonical(init), JSON)[0], 406)
            bad = {**MCP, "MCP-Protocol-Version": "unknown"}
            self.assertEqual(send(port, "POST", "/mcp", canonical(init), bad)[0], 400)
            status, reply = send(port, "POST", "/mcp", canonical(init), MCP)
            self.assertEqual((status, reply["result"]["protocolVersion"]), (200, "2025-03-26"))
            self.assertEqual(send(port, "POST", "/mcp", canonical(start), MCP), (202, None))
            self.assertEqual(send(port, "POST", "/mcp", canonical([init]), MCP)[0], 400)
            self.assertIn("error", send(port, "POST", "/mcp", canonical(dict(init, method="unknown")), MCP)[1])
            status, reply = send(port, "POST", "/mcp", canonical(self.fx.rpc()), MCP)
            self.assertEqual((status, reply["result"]["structuredContent"]["status"]), (200, "CONFIRMED"))

    def test_provider_is_pinned(self):
        for endpoint in ("http://127.0.0.1/", "https://name@service", "https://service?x", "https://service/#other"):
            with self.assertRaises(ValueError):
                bridge.rest_provider(endpoint)

    def test_wrapper_cannot_fall_back(self):
        called = []

        @bridge.guarded(self.fx.gateway, "refund")
        def apply(tenant, idempotency_key, **args):
            called.append(idempotency_key)
            return self.fx.apply(tenant, idempotency_key, "refund", args)

        req, key, message = self.fx.request(amount=1)
        self.assertEqual(apply(request=req, key=key, **message["arguments"])["status"], "DENIED")
        self.assertFalse(called)
        req, key, message = self.fx.request("next")
        self.assertEqual(apply(request=req, key=key, **message["arguments"])["status"], "CONFIRMED")
        self.assertEqual(len(called), 1)

    def test_next_step_matches_the_decision(self):
        def ask(key, **kw):
            code, result = bridge.rest(self.fx.gateway, rest_request(self.fx, key=key, **kw))
            return code, result["status"], result["next"].split(".")[0]

        self.fx.provision("unpaid", paid=False)
        self.assertEqual(ask("a", resource="unpaid"), (403, "DENIED", "This request is refused"))
        self.assertEqual(ask("b", amount=1), (403, "DENIED", "Review the outstanding obligation"))
        self.fx.gateway.provider = lambda tenant, tx, tool, args: {
            "transaction": tx, "amount": args["amount"], "outcome": "not_applied", "authoritative": True,
            "reference": "refused",
        }
        self.assertEqual(ask("c"), (403, "FAILED", "The provider did not apply it"))
        self.fx.gateway.provider = lambda *_: None
        pending = "Reconcile the current request before proposing another"
        self.assertEqual(ask("d"), (409, "RECONCILIATION_REQUIRED", pending))
        self.assertEqual(ask("e"), (403, "DENIED", pending), "the case is still held by the earlier request")

    def test_forged_mcp_metadata(self):
        for name in ("tenant", "service", "approver", "agent"):
            row = self.fx.rpc()
            row["params"]["_meta"]["graft"][name] = "spoof"
            self.assertIn("error", bridge.rpc(self.fx.gateway, row))
            self.assertEqual(bridge.rest(self.fx.gateway, {**rest_request(self.fx), name: "spoof"})[0], 400)
        self.assertFalse(self.fx.log)

    def test_shadow_statistics(self):
        self.fx.gateway = self.fx.install("shadow")
        good = bridge.rest(self.fx.gateway, rest_request(self.fx))[1]
        bad = bridge.rest(self.fx.gateway, rest_request(self.fx, key="smaller", amount=100))[1]
        self.assertEqual([good["status"], bad["status"]], ["WOULD_ALLOW", "WOULD_DENY"])
        with self.fx.ledger.atomic("a") as (sql, _):
            stats = sql.one("SELECT payload FROM graft_fact WHERE tenant='a' AND namespace='shadow'")
        self.assertEqual(json.loads(stats["payload"])["exposure"], 100)
        self.assertFalse(self.fx.log)

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_https_timeout_and_duplicate_suppression(self):
        with (
            provider(self.root, delay=1.2) as (route, calls),
            service(self.root / "live", route, "enforce") as (fx, _),
        ):
            for _ in range(2):
                code, result = bridge.rest(fx.gateway, rest_request(fx))
                self.assertEqual((code, result["status"]), (409, "RECONCILIATION_REQUIRED"))
            self.assertEqual(len(calls), 1)

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_https_no_redirects(self):
        with (
            provider(self.root, status=302) as (route, calls),
            service(self.root / "live", route, "enforce") as (fx, _),
        ):
            code, result = bridge.rest(fx.gateway, rest_request(fx))
            self.assertEqual((code, result["status"]), (409, "RECONCILIATION_REQUIRED"))
            self.assertEqual(len(calls), 1)
