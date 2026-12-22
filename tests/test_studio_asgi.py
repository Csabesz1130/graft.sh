"""Exercise the local Studio HTTP contract in-process without opening sockets."""

import asyncio
import importlib.util
import json
import unittest

from graft.studio import app

HOST = "127.0.0.1:12345"
ORIGIN = "http://127.0.0.1:12345"
SERVER = ("127.0.0.1", 12345)
CLIENT = ("127.0.0.1", 54321)
MAX_CONTENT_LENGTH = 32768


def compact(value):
    return json.dumps(value, separators=(",", ":"))


class StudioASGITests(unittest.IsolatedAsyncioTestCase):
    async def asgi(self, method, path, body=None, *, origin=ORIGIN, host=HOST,
                   content_type="application/json"):
        if body is None:
            payload = b""
        elif isinstance(body, str):
            payload = body.encode("utf-8")
        else:
            payload = body

        headers = [
            (b"host", host.encode("ascii")),
            (b"origin", origin.encode("ascii")),
            (b"sec-fetch-site", b"same-origin"),
        ]
        if method == "POST":
            headers.append((b"content-type", content_type.encode("ascii")))
            headers.append((b"content-length", str(len(payload)).encode("ascii")))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": CLIENT,
            "server": SERVER,
        }

        request_sent = False

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": payload, "more_body": False}
            return {"type": "http.disconnect"}

        status = None
        response_headers = []
        chunks = []

        async def send(message):
            nonlocal status, response_headers
            kind = message["type"]
            if kind == "http.response.start":
                status = message["status"]
                response_headers = [
                    (key.decode("latin-1").lower(), value.decode("latin-1"))
                    for key, value in message.get("headers", [])
                ]
            elif kind == "http.response.body":
                chunks.append(message.get("body", b""))

        await asyncio.wait_for(app(scope, receive, send), timeout=10)
        return status, response_headers, b"".join(chunks)

    @staticmethod
    def header(headers, name):
        for key, value in headers:
            if key == name:
                return value
        return None

    async def recovery_race(self):
        body = compact({"scenario": "billing", "fault": "race"})
        status, headers, raw = await self.asgi("POST", "/recovery", body)
        self.assertEqual(status, 200)
        content_type = self.header(headers, "content-type")
        self.assertIsNotNone(content_type)
        self.assertTrue(content_type.startswith("application/json"), content_type)
        result = json.loads(raw.decode("utf-8"))
        self.assertIn("evidence", result)
        return result

    async def test_get_studio(self):
        status, headers, raw = await self.asgi("GET", "/studio")
        self.assertEqual(status, 200)
        content_type = self.header(headers, "content-type")
        self.assertIsNotNone(content_type)
        self.assertTrue(content_type.startswith("text/html"), content_type)
        text = raw.decode("utf-8")
        self.assertIn("Graft", text)
        self.assertIn("Studio", text)

    async def test_get_packs(self):
        status, headers, raw = await self.asgi("GET", "/packs")
        self.assertEqual(status, 200)
        content_type = self.header(headers, "content-type")
        self.assertIsNotNone(content_type)
        self.assertTrue(content_type.startswith("application/json"), content_type)
        packs = json.loads(raw.decode("utf-8"))
        self.assertIn("billing", packs)
        billing = packs["billing"]
        self.assertIsInstance(billing, dict)
        self.assertIsInstance(billing.get("title"), str)
        self.assertIsInstance(billing.get("policy"), dict)

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    async def test_recovery_billing_race(self):
        result = await self.recovery_race()
        evidence = result["evidence"]
        self.assertIs(evidence.get("valid"), True)
        self.assertIsInstance(evidence.get("receipts"), list)
        self.assertTrue(evidence["receipts"])
        self.assertIn("trust", evidence)
        self.assertTrue(evidence["trust"])
        self.assertIsInstance(evidence.get("root"), str)
        self.assertTrue(evidence["root"])
        self.assertIsInstance(result.get("tenant"), str)

    async def test_recovery_cross_origin_rejected(self):
        body = compact({"scenario": "billing", "fault": "race"})
        for origin in ("http://evil.example", "http://127.0.0.1:54321"):
            with self.subTest(origin=origin):
                status, headers, raw = await self.asgi(
                    "POST", "/recovery", body, origin=origin
                )
                self.assertEqual(status, 403)
                error = json.loads(raw.decode("utf-8"))
                self.assertIn("error", error)

    async def test_recovery_duplicate_json_rejected(self):
        body = '{"scenario":"billing","scenario":"billing","fault":"race"}'
        status, headers, raw = await self.asgi("POST", "/recovery", body)
        self.assertEqual(status, 400)
        error = json.loads(raw.decode("utf-8"))
        self.assertIn("error", error)

    async def test_recovery_body_over_limit_rejected(self):
        prefix = b'{"scenario":"billing","fault":"race","pad":"'
        suffix = b'"}'
        body = prefix + b"x" * (MAX_CONTENT_LENGTH + 1 - len(prefix) - len(suffix)) + suffix
        self.assertEqual(len(body), 32769)
        status, headers, raw = await self.asgi("POST", "/recovery", body)
        self.assertEqual(status, 413)
        error = json.loads(raw.decode("utf-8"))
        self.assertIn("error", error)

    async def test_recovery_body_at_limit_not_rejected_by_size(self):
        prefix = b'{"scenario":"billing","fault":"race","pad":"'
        suffix = b'"}'
        body = prefix + b"x" * (MAX_CONTENT_LENGTH - len(prefix) - len(suffix)) + suffix
        self.assertEqual(len(body), 32768)
        status, headers, raw = await self.asgi("POST", "/recovery", body)
        self.assertNotEqual(status, 413)

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    async def test_verify_valid_and_altered_root(self):
        recovery = await self.recovery_race()
        evidence = recovery["evidence"]
        chain = json.dumps(evidence["receipts"], sort_keys=True, separators=(",", ":"))
        trust = json.dumps(evidence["trust"], sort_keys=True, separators=(",", ":"))
        root = evidence["root"]
        tenant = recovery["tenant"]
        self.assertIsInstance(chain, str)
        self.assertIsInstance(trust, str)
        self.assertIsInstance(root, str)
        self.assertIsInstance(tenant, str)
        self.assertTrue(root)

        payload = {"chain": chain, "trust": trust, "root": root, "tenant": tenant}
        for value in payload.values():
            self.assertIsInstance(value, str)

        status, headers, raw = await self.asgi("POST", "/verify", compact(payload))
        self.assertEqual(status, 200)
        content_type = self.header(headers, "content-type")
        self.assertIsNotNone(content_type)
        self.assertTrue(content_type.startswith("application/json"), content_type)
        result = json.loads(raw.decode("utf-8"))
        self.assertIs(result.get("valid"), True)

        altered_root = ("0" if root[0] != "0" else "1") + root[1:]
        self.assertNotEqual(altered_root, root)
        altered = dict(payload, root=altered_root)
        status, headers, raw = await self.asgi("POST", "/verify", compact(altered))
        self.assertEqual(status, 200)
        result = json.loads(raw.decode("utf-8"))
        self.assertIs(result.get("valid"), False)


if __name__ == "__main__":
    unittest.main()
