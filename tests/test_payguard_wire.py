"""In-process payment transport fixtures and bounded wire profiles. No socket or real payment credentials."""

import asyncio
import base64
import unittest
from dataclasses import replace
from datetime import UTC, datetime

from graft import signing
from graft.guard import canonical
from graft.ifc import Sink
from graft.ifc.synthetic import issue
from graft.ledger import IN_FLIGHT_SECONDS
from graft.payguard import PaymentClient, PaymentGateway, Route, challenge, wire
from graft.policy import strict_json
from tests.test_payguard import Fixture

SPT = "spt_synthetic"
PAYEE = "0x" + "1" * 40
ASSET = "0x" + "2" * 40
PAYER = "0x" + "3" * 40
PROFILE = "profile_demo"


def encode(value, url=False):
    data = canonical(value)
    return (base64.urlsafe_b64encode(data).rstrip(b"=") if url else base64.b64encode(data)).decode()


def stamp(now):
    return datetime.fromtimestamp(now, tz=UTC).isoformat().replace("+00:00", "Z")


def route(protocol="x402", *, mcp=False):
    path = "/checkout_sessions/cs_demo" if protocol == "acp" else ("/mcp/" if mcp else "/") + protocol
    recipient = {"x402": PAYEE, "mpp": PROFILE, "acp": "handler_stripe"}[protocol]
    fields = {"network": "eip155:84532", "asset": ASSET, "payer": PAYER} if protocol == "x402" else {}
    if mcp:
        fields.update(tool="lookup", arguments=b'{"title":"blue"}')
    return Route(protocol, "https://shop.example" + path, "blue", "books", "B", recipient, **fields)


def routes():
    return [route("x402"), route("mpp"), route("acp"), route("x402", mcp=True), route("mpp", mcp=True)]


class Protocols(Fixture):
    def setUp(self):
        super().setUp()
        self.cost = "2000"
        self.guard = self.open()
        self.wallet_calls = []
        self.probes = []
        self.submissions = []

    def terms(self, r):
        if r.protocol == "x402":
            url = "mcp://tool/" + r.tool if r.tool else r.url
            options = {"scheme": "exact", "network": r.network, "amount": self.cost, "asset": ASSET,
                       "payTo": PAYEE, "maxTimeoutSeconds": 60, "extra": {"name": "USDC", "version": "2"}}
            return {"x402Version": 2, "resource": {"url": url}, "accepts": [options]}
        if r.protocol == "mpp":
            request = {"amount": "200", "currency": "usd",
                       "methodDetails": {"networkId": PROFILE, "paymentMethodTypes": ["card"]}}
            return {"id": "ch_mcp" if r.tool else "ch_mpp", "realm": "shop.example", "method": "stripe",
                    "intent": "charge", "request": request, "expires": stamp(self.now + 180)}
        handler = {"id": "handler_stripe", "name": "dev.acp.tokenized.card", "psp": "stripe"}
        return {
            "id": "cs_demo", "status": "ready_for_payment", "currency": "usd",
            "protocol": {"version": "2026-01-30"}, "capabilities": {"payment": {"handlers": [handler]}},
            "line_items": [{"id": "li_1", "item": {"id": "blue"}, "quantity": 1}],
            "totals": [{"type": "subtotal", "amount": 199}, {"type": "total", "amount": 200}],
        }

    def probe(self, r, terms=None):
        value = terms or self.terms(r)
        if r.tool:
            result = {"jsonrpc": "2.0", "id": 1}
            if r.protocol == "x402":
                result["result"] = {"isError": True, "structuredContent": value,
                                    "content": [{"type": "text", "text": canonical(value).decode()}]}
            else:
                result["error"] = {"code": -32042, "message": "Payment Required", "data": {"challenges": [value]}}
            return 200, {}, canonical(result)
        if r.protocol == "x402":
            return 402, {"payment-required": encode(value)}, b"{}"
        if r.protocol == "mpp":
            fields = {**value, "request": encode(value["request"], url=True)}
            header = "Payment " + ", ".join(f'{key}="{item}"' for key, item in fields.items())
            return 402, {"www-authenticate": header}, b""
        return 200, {}, canonical(value)

    def success(self, r):
        if r.protocol == "acp":
            order = {"checkout_session_id": "cs_demo", "status": "confirmed", "id": "ord_one"}
            return 200, {}, canonical(dict(self.terms(r), order=order, status="completed"))
        if r.protocol == "x402":
            key = "x402/payment-response"
            receipt = {"success": True, "transaction": "0x" + ("5" if r.tool else "4") * 64,
                       "network": r.network, "payer": PAYER}
            if not r.tool:
                return 200, {"payment-response": encode(receipt)}, b"paid"
        else:
            key = "org.paymentauth/receipt"
            receipt = {"status": "success", "method": "stripe", "timestamp": stamp(self.now),
                       "reference": "pi_mcp" if r.tool else "pi_mpp"}
            if not r.tool:
                return 200, {"payment-receipt": encode(receipt, url=True)}, b"paid"
            receipt["challengeId"] = "ch_mcp"
        result = {"content": [{"type": "text", "text": "paid"}], "_meta": {key: receipt}}
        return 200, {}, canonical({"jsonrpc": "2.0", "id": 2, "result": result})

    def wallet(self, job):
        self.wallet_calls.append(job)
        if job.quote.protocol == "x402":
            return {
                "signature": "0x" + "7" * 130,
                "authorization": {"from": PAYER, "to": PAYEE, "value": str(job.quote.amount),
                                  "validAfter": str(job.issued - 1), "validBefore": str(job.expires),
                                  "nonce": "0x" + "8" * 64},
            }
        return SPT


class WireTests(Protocols, unittest.TestCase):
    def test_denied_probe_remembers_taint_before_any_merchant_io(self):
        generate = signing._crypto()[0].Ed25519PrivateKey.generate
        reader, labeler = generate(), generate()

        def guarded(integrity, when):
            read = {"tenant": "tenant", "source": "mail", "integrity": integrity, "sensitivity": "PUBLIC", "at": 0}
            gate, receipt, leaves, labels = issue(
                [read], tenant="tenant", human="buyer", session="s1", sinks={"pay": Sink("money_out")},
                now=when, user_key=self.key, reader_key=reader, label_key=labeler,
            )
            return self.open(ifc=gate.bind(receipt, leaves, labels=labels))

        earlier = guarded("TRUSTED", self.now - 5)
        tainted = guarded("UNTRUSTED_EXTERNAL", self.now)
        reason = tainted._probe(self.subject, route(), self.envelope).reason
        self.assertEqual(reason, "DENIED_TAINTED_CONTEXT")
        reason = earlier._probe(self.subject, route(), self.envelope).reason
        self.assertEqual(reason, "DENIED_READ_ROLLBACK")
        self.assertFalse(self.ledger.history("tenant"))

    def test_strict_wire_profiles(self):
        for r in routes():
            with self.subTest(protocol=r.protocol, mcp=r.tool):
                offer = challenge(r, *self.probe(r))
                self.assertEqual(offer.quote.amount, 2000 if r.protocol == "x402" else 2_000_000)
                self.assertEqual(offer.quote.merchant, "shop.example")
                self.assertEqual(len(offer.quote.terms_sha256), 64)
                self.assertTrue(wire.receipt(r, offer.quote, *self.success(r)))
        with self.assertRaises(ValueError):
            replace(route(), url="https://shop.example:444/path")
        with self.assertRaises(ValueError):
            replace(route(), network="unexpected")
        with self.assertRaises(ValueError):
            replace(route("acp"), url="https://shop.example/checkout_sessions/cs_demo/complete")
        with self.assertRaises(ValueError):
            replace(route("mpp"), recipient="other")

    def test_x402_rejects_mixed_terms_and_destination_swaps(self):
        r = route()
        for fields in (
            {"scheme": "upto"}, {"amount": True}, {"amount": "1.20"}, {"amount": "00"}, {"asset": PAYER},
            {"payTo": PAYER}, {"network": "eip155:8453"}, {"maxTimeoutSeconds": False}, {"extra": {"fee": 10}},
        ):
            value = self.terms(r)
            value["accepts"][0].update(fields)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                _ = challenge(r, *self.probe(r, value)).quote
        for changes in ({"x402Version": 1}, {"resource": {"url": "https://phish.test"}}, {"accepts": []}):
            with self.assertRaises(ValueError):
                _ = challenge(r, *self.probe(r, dict(self.terms(r), **changes))).quote
        status, headers, _ = self.probe(r)
        for arguments in (
            (status, dict(headers, **{"www-authenticate": "Payment"}), b""),
            (status, headers, canonical(dict(self.terms(r), accepts=[]))),
            (status, {"payment-required": base64.b64encode(b'{"x402Version":2,"x402Version":2}').decode()}, b""),
            (status, {"payment-required": headers["payment-required"] + "\n"}, b""),
        ):
            with self.assertRaises(ValueError):
                challenge(r, *arguments)
        other = route(mcp=True)
        status, headers, raw = self.probe(other)
        message = strict_json(raw)
        message["result"]["content"][0]["text"] = "{}"
        with self.assertRaises(ValueError):
            challenge(other, status, headers, canonical(message))

    def test_mpp_ambiguity_and_merchant_mismatch(self):
        r = route("mpp")
        status, headers, body = self.probe(r)
        auth = headers["www-authenticate"]
        for text in (auth + ', ID="evil"', auth + ",", auth.replace("Payment", "Basic"), auth + ', header="X-Token"'):
            with self.assertRaises(ValueError):
                _ = challenge(r, status, {"www-authenticate": text}, body).quote
        for changes in (
            {"method": "other"}, {"intent": "session"}, {"realm": "shop.example.fake"},
            {"expires": "never"}, {"expires": "2020-01-01"},
        ):
            with self.assertRaises(ValueError):
                _ = challenge(r, *self.probe(r, dict(self.terms(r), **changes))).quote
        for fields in ({"amount": "-200"}, {"currency": "eur"}, {"recipient": "wrong"}, {"amount": 123}):
            value = self.terms(r)
            value["request"].update(fields)
            with self.assertRaises(ValueError):
                _ = challenge(r, *self.probe(r, value)).quote
        value = self.terms(r)
        value["request"]["methodDetails"]["networkId"] = "profile_other"
        with self.assertRaises(ValueError):
            _ = challenge(r, *self.probe(r, value)).quote

    def test_acp_requires_one_known_item_and_exact_total(self):
        r = route("acp")
        terms = self.terms(r)
        line = terms["line_items"][0]
        for fields in (
            {"id": "cs_other"}, {"status": "completed"}, {"currency": "eur"}, {"presentment_currency": "eur"},
            {"line_items": [dict(line, quantity=True)]}, {"line_items": [line, line]},
            {"line_items": [dict(line, item={"id": "red"})]}, {"totals": terms["totals"] * 2},
            {"totals": [{"type": "total", "amount": True}]},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                _ = challenge(r, *self.probe(r, dict(terms, **fields))).quote
        status, fields, body = self.success(r)
        quote = challenge(r, *self.probe(r)).quote
        with self.assertRaises(ValueError):
            wire.receipt(r, quote, status, fields, body.replace(b'"amount":200', b'"amount":201'))

    def test_mcp_receipt_must_match_challenge(self):
        r = route("mpp", mcp=True)
        quote = challenge(r, *self.probe(r)).quote
        status, fields, raw = self.success(r)
        with self.assertRaises(ValueError):
            wire.receipt(r, quote, status, fields, raw.replace(b"ch_mcp", b"other"))


class ClientTests(Protocols, unittest.IsolatedAsyncioTestCase):
    """Real HTTPX request serialization and ASGI processing without an active socket."""

    async def http(self, r, *, on_submit=None, wallet=None, confirm=None):
        import httpx

        async def service(scope, receive, send):
            event = await receive()
            data = event.get("body", b"")
            while event.get("more_body", False):
                event = await receive()
                data += event.get("body", b"")
            headers = dict(scope["headers"])
            if r.tool:
                paid = b'"_meta"' in data
            elif r.protocol == "acp":
                paid = scope["method"] == "POST"
            else:
                paid = b"authorization" in headers or b"payment-signature" in headers
            row = (scope["method"], scope["path"], headers, data)
            if paid:
                self.submissions.append(row)
                status, fields, body = (on_submit or self.success)(r)
            else:
                self.probes.append(row)
                status, fields, body = self.probe(r)
            encoded = [(k.encode(), v.encode()) for k, v in fields.items()]
            await send({"type": "http.response.start", "status": status, "headers": encoded})
            await send({"type": "http.response.body", "body": body})

        transport = httpx.ASGITransport(app=service)
        http = httpx.AsyncClient(transport=transport, headers={"Authorization": "ambient"}, follow_redirects=True)
        self.addAsyncCleanup(http.aclose)
        return PaymentClient(self.guard, http, wallet or self.wallet, confirm or self.proof)

    async def test_native_flows(self):
        for i, r in enumerate(routes()):
            with self.subTest(protocol=r.protocol, tool=r.tool):
                client = await self.http(r)
                result = await client.pay(replace(self.subject, purchase=str(i)), r, self.envelope)
                self.assertEqual(result.decision.status, "CONFIRMED")
                self.assertIsNotNone(result.resource)
                self.assertNotIn(b"authorization", self.probes[-1][2])
                method, path, headers, raw = self.submissions[-1]
                if r.tool:
                    params = strict_json(raw)["params"]
                    key = "x402/payment" if r.protocol == "x402" else "org.paymentauth/credential"
                    self.assertIn(key, params["_meta"])
                    self.assertEqual(params["arguments"], {"title": "blue"})
                elif r.protocol == "x402":
                    payload = strict_json(base64.b64decode(headers[b"payment-signature"]))
                    self.assertEqual(payload["accepted"]["amount"], self.cost)
                    self.assertEqual(payload["payload"]["authorization"]["to"], PAYEE)
                elif r.protocol == "mpp":
                    auth = headers[b"authorization"].decode()
                    self.assertTrue(auth.startswith("Payment "))
                    payment = wire._decode(auth[8:], url=True)
                    self.assertEqual(payment["payload"], {"spt": SPT})
                    self.assertEqual(payment["challenge"]["id"], "ch_mpp")
                else:
                    self.assertEqual((method, path), ("POST", "/checkout_sessions/cs_demo/complete"))
                    self.assertEqual(headers[b"idempotency-key"].decode(), result.decision.tx)
                    self.assertEqual(strict_json(raw)["payment_data"]["handler_id"], "handler_stripe")
        self.assertEqual(len(self.submissions), 5)
        self.verify()
        with self.ledger.atomic("tenant") as (sql, _):
            for table, field in (("graft_tx", "context"), ("graft_fact", "payload"), ("graft_event", "receipt")):
                for row in sql.run(f"SELECT {field} FROM {table}"):
                    self.assertNotIn(SPT, str(row[field]))

    async def test_402_after_submission_never_sends_twice(self):
        def price_jump(r):
            self.cost = "49000000"
            return self.probe(r)

        client = await self.http(route(), on_submit=price_jump)
        first = await client.pay(self.subject, route(), self.envelope)
        second = await client.pay(replace(self.subject, agent="D"), route(), self.envelope)
        self.assertEqual(first.decision.status, "RECONCILIATION_REQUIRED")
        self.assertEqual((second.decision.replay, second.decision.tx), (True, first.decision.tx))
        self.assertEqual(len(self.wallet_calls), 1)
        self.assertEqual(len(self.submissions), 1)
        self.assertIsNone(first.resource)
        self.verify(complete=False)

    async def test_repeat_checkout_does_not_probe_completed_order(self):
        checkout = route("acp")
        client = await self.http(checkout)
        first = await client.pay(self.subject, checkout, self.envelope)
        second = await client.pay(self.subject, checkout, self.envelope)
        other = replace(checkout, url="https://shop.example/checkout_sessions/cs_other")
        changed = await client.pay(self.subject, other, self.envelope)
        self.assertEqual(first.decision.status, "CONFIRMED")
        self.assertEqual((second.decision.replay, second.decision.tx), (True, first.decision.tx))
        self.assertEqual(changed.decision.status, "DENIED")
        self.assertEqual((len(self.probes), len(self.submissions)), (1, 1))

    async def test_bad_intent_cannot_reach_merchant(self):
        client = await self.http(route())
        rejected = await client.pay(self.subject, route(), dict(self.envelope, signature=""))
        self.assertEqual(rejected.decision.reason, "invalid_mandate")
        self.assertFalse(self.probes)
        self.assertFalse(self.submissions)

    async def test_independent_provider_evidence_required(self):
        def wrong(tx, q, ref):
            return self.proof(tx, q, ref + "other")

        client = await self.http(route("mpp"), confirm=wrong)
        result = await client.pay(self.subject, route("mpp"), self.envelope)
        self.assertEqual(result.decision.status, "RECONCILIATION_REQUIRED")
        self.assertIsNone(result.resource)
        self.verify(complete=False)

    async def test_preexisting_low_quote_blocks_wallet(self):
        self.guard.observe(challenge(route(), *self.probe(route())).quote)
        self.cost = "49000000"
        client = await self.http(route())
        result = await client.pay(self.subject, route(), self.envelope)
        self.assertEqual(result.decision.reason, "price_spike")
        self.assertFalse(self.wallet_calls)
        self.assertFalse(self.submissions)

    async def test_redirect_malformed_receipt_and_timeout_all_hold(self):
        def fail(_):
            raise TimeoutError

        for i, callback in enumerate((
            lambda _: (307, {"location": "https://other.example/"}, b""),
            lambda _: (200, {"payment-response": "invalid"}, b""), fail,
        )):
            client = await self.http(route(), on_submit=callback)
            result = await client.pay(replace(self.subject, purchase=str(i)), route(), self.envelope)
            self.assertEqual(result.decision.status, "RECONCILIATION_REQUIRED")
            self.now += IN_FLIGHT_SECONDS
            self.guard.reconcile(result.decision.tx, lambda tx: {
                **self.proof(tx, self.quote), "outcome": "not_applied", "authoritative": True,
            })
        self.assertEqual(len(self.submissions), 3)
        self.assertEqual(len(self.probes), 3)

    async def test_cancellation_keeps_hold(self):
        async def cancel(_):
            raise asyncio.CancelledError

        client = await self.http(route(), wallet=cancel)
        with self.assertRaises(asyncio.CancelledError):
            await client.pay(self.subject, route(), self.envelope)
        self.assertEqual(self.ledger.history("tenant")[-1]["status"], "RECONCILIATION_REQUIRED")
        self.assertFalse(self.submissions)

    async def test_bad_wallet_output_or_expiry_never_leaves_process(self):
        def mismatch(job):
            proof = self.wallet(job)
            proof["authorization"]["to"] = PAYER
            return proof

        def slow(job):
            self.now = job.expires
            return self.wallet(job)

        for i, wallet in enumerate((mismatch, slow)):
            client = await self.http(route(), wallet=wallet)
            result = await client.pay(replace(self.subject, purchase=str(i)), route(), self.envelope)
            self.assertEqual(result.decision.status, "RECONCILIATION_REQUIRED")
            self.now += IN_FLIGHT_SECONDS
            self.guard.reconcile(result.decision.tx, lambda tx: {
                **self.proof(tx, self.quote), "outcome": "not_applied", "authoritative": True,
            })
        self.assertFalse(self.submissions)

    async def test_gateway_only_accepts_registered_products(self):
        import httpx

        async def auth(scope, raw):
            if dict(scope["headers"]).get(b"authorization") != b"operator":
                raise PermissionError
            return self.subject, self.envelope

        client = await self.http(route())
        app = PaymentGateway(client, {"buy": route()}, auth)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://gateway.example") as http:
            self.assertEqual((await http.post("/pay", json={"product": "buy"})).status_code, 403)
            http.headers["Authorization"] = "operator"
            for bad in ({"url": route().url}, {"product": "buy", "amount": 1}, {"product": "absent"}):
                self.assertEqual((await http.post("/pay", json=bad)).status_code, 400)
            invalid = (b'{"jsonrpc":"2.0","id":"\\ud800","method":"tools/call",'
                       b'"params":{"name":"buy","arguments":{}}}')
            self.assertEqual((await http.post("/mcp", content=invalid)).status_code, 400)
            self.assertFalse(self.probes)
            response = await http.post("/pay", json={"product": "buy"})
            self.assertEqual(response.json()["status"], "CONFIRMED")
            call = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "buy", "arguments": {}}, "id": 9}
            reply = await http.post("/mcp", json=call)
            self.assertTrue(reply.json()["result"]["structuredContent"]["replay"])
            call["params"]["_meta"] = {"x402/payment": "untrusted"}
            self.assertEqual((await http.post("/mcp", json=call)).status_code, 400)
        self.assertEqual(len(self.submissions), 1)
