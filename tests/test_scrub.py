"""graft scrub: pattern-based redaction with stable placeholders, inside nested and JSON-encoded strings."""
import json
import tempfile
import unittest
from pathlib import Path

from graft.scrub import Scrubber
from tests.support import graft

CARD = "4111 1111 1111 1111"          # a test card number: passes the Luhn check
SECRETS = ["sk-proj-" + "a1B2" * 6, "AKIA" + "ABCDEFGHIJ234567", "ghp_" + "x9" * 18, "xoxb-1234567890-abcdef"]


class Patterns(unittest.TestCase):
    def test_each_kind(self):
        s = Scrubber()
        text = (f"jane.doe@example.co.uk, +44 20 7946 0958, (415) 555-0199, card {CARD}, "
                f"IBAN DE89 3704 0044 0532 0130 00, SSN 123-45-6789, 10.0.0.12, 2001:db8::7, "
                f"Authorization: Bearer abcdefghijklmnop0123456789, {' '.join(SECRETS)}")
        out = s.text(text)
        for kind in ("EMAIL", "PHONE", "CARD", "IBAN", "SSN", "IPV4", "IPV6", "SECRET"):
            self.assertIn(f"<{kind}_1>", out)
        self.assertIn("Bearer <SECRET_", out, "the word Bearer stays, the token goes")
        for original in ("jane.doe", "7946", "4111", "DE89", "123-45-6789", "10.0.0.12", "2001:db8", *SECRETS):
            self.assertNotIn(original, out)
        self.assertEqual(s.summary()["replaced"]["SECRET"], 5)

    def test_more_secret_formats(self):
        # every value here is made up, in the shape of the real thing
        aws_id, aws_secret = "AKIA" + "FAKEFAKEFAKE2345", "wJalrXUtnFEMI/K7MDENG/bPxRfiCY" + "FAKEKEY000"
        pem = ("-----BEGIN RSA PRIVATE KEY-----\nMIIEfakeFAKEfakeFAKE\nZmFrZSBrZXk=\n"
               "-----END RSA PRIVATE KEY-----")
        samples = {
            "stripe live": ("key sk_live_" + "51FakeFakeFake00000000xyz", "sk_live_"),
            "stripe restricted": ("rk_live_" + "51FakeFakeFake00000000xyz", "rk_live_"),
            "stripe test": ("sk_test_" + "4eC39HqLyjWDfakefakefake", "sk_test_"),
            "stripe webhook": ("whsec_" + "FakeFakeFakeFake0000", "whsec_"),
            "hugging face": ("token hf_" + "FakeFakeFakeFakeFakeFakeFake000000", "hf_"),
            "google": ("AIza" + "SyFake-Fake_FakeFakeFakeFake0000000", "AIza"),
            "jwt": ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmYWtlLXVzZXIifQ.ZmFrZS1zaWduYXR1cmUtZmFrZQ", "eyJ"),
            "basic": ("Authorization: Basic ZmFrZXVzZXI6ZmFrZXBhc3M=", "ZmFrZXVzZXI6"),
            "bearer": ("Authorization: Bearer FakeFakeFake0000.fake", "FakeFakeFake0000"),
            "pem": (f"key:\n{pem}\nend", "MIIEfake"),
            "aws pair": (f"{aws_id} {aws_secret}", "wJalrXUtnFEMI"),
            "aws named": (f"aws_secret_access_key={aws_secret}", "wJalrXUtnFEMI"),
            "api_key=": ("api_key=fakefake0123 and more", "fakefake0123"),
            "apikey:": ("apikey: fakefake0456", "fakefake0456"),
            "password": ("db password=Hunter2fake", "Hunter2fake"),
            "json-ish": ('"client_secret": "fakeSecret789"', "fakeSecret789"),
        }
        for label, (text, original) in samples.items():
            with self.subTest(label):
                s = Scrubber()
                out = s.text(text)
                self.assertNotIn(original, out)
                self.assertIn("<SECRET_", out)
        self.assertEqual(Scrubber().text(pem), "<SECRET_1>", "the whole PEM block goes")
        self.assertIn("Basic <SECRET_1>", Scrubber().text("Authorization: Basic ZmFrZXVzZXI6ZmFrZXBhc3M="))

    def test_secret_fields_in_json(self):
        s = Scrubber()
        row = {"headers": {"x-api-key": "9f8e7d6cfakefake", "Authorization": "Token fake0000"},
               "args": json.dumps({"stripe_secret_key": "anything-at-all", "password": 123456}),
               "api_key_id": "kept", "max_tokens": 1000, "secret_question": "kept", "has_password": True}
        out = s.value(row)
        self.assertEqual(out["headers"], {"x-api-key": "<SECRET_1>", "Authorization": "<SECRET_2>"})
        self.assertEqual(json.loads(out["args"]), {"stripe_secret_key": "<SECRET_3>", "password": "<SECRET_4>"})
        self.assertEqual((out["api_key_id"], out["max_tokens"], out["secret_question"], out["has_password"]),
                         ("kept", 1000, "kept", True))
        self.assertEqual(s.value(out), out, "scrubbing again changes nothing")

    def test_secret_lookalikes_are_left_alone(self):
        text = ("Basic subscription, Basic plan renews, max_tokens=1000, secret: true, the password is required, "
                "sk_live is a prefix, hf_ alone, AIza short")
        self.assertEqual(Scrubber().text(text), text)

    def test_leaves_ordinary_numbers_alone(self):
        s = Scrubber()
        text = ("Order 12345678 for $1,234.56 on 2026-11-02 at 12:30:45, item 4111111111111112, "
                "qty 3, zip 94107, version 1.2.3, ticket #A-10023, ratio 3:2:1, ssn-like 000-12-3456")
        self.assertEqual(s.text(text), text)
        self.assertEqual(s.summary()["replaced"], {})

    def test_same_value_same_placeholder(self):
        s = Scrubber()
        self.assertEqual(s.text("a@b.io and c@d.io and a@b.io"), "<EMAIL_1> and <EMAIL_2> and <EMAIL_1>")
        self.assertEqual(s.text(f"{CARD} {CARD.replace(' ', '')}"), "<CARD_1> <CARD_1>")
        self.assertEqual(s.summary()["distinct"], {"EMAIL": 2, "CARD": 1})

    def test_salt_is_stable_across_runs(self):
        first, second, other = Scrubber("pepper"), Scrubber("pepper"), Scrubber("salt")
        second.text("e@f.io")      # seen first in the second run: a numbered placeholder would differ
        self.assertEqual(first.text("x c@d.io"), second.text("x c@d.io"))
        self.assertRegex(first.text("a@b.io"), r"^<EMAIL_[0-9a-f]{8}>$")
        self.assertNotEqual(Scrubber("pepper").text("a@b.io"), other.text("a@b.io"))

    def test_nested_and_json_encoded(self):
        s = Scrubber()
        row = {"messages": [{"role": "user", "content": "I am bob@corp.com"},
                            {"role": "assistant", "tool_calls": [{"function": {
                                "name": "email", "arguments": json.dumps({"to": "bob@corp.com", "n": 4})}}]},
                            {"role": "tool", "content": json.dumps([{"ip": "192.168.0.9"}])}],
               "count": 3, "ok": True, "none": None}
        out = s.value(row)
        self.assertEqual(out["messages"][0]["content"], "I am <EMAIL_1>")
        self.assertEqual(json.loads(out["messages"][1]["tool_calls"][0]["function"]["arguments"]),
                         {"to": "<EMAIL_1>", "n": 4})
        self.assertEqual(json.loads(out["messages"][2]["content"]), [{"ip": "<IPV4_1>"}])
        self.assertEqual((out["count"], out["ok"], out["none"]), (3, True, None))
        untouched = json.dumps({"order": "A1"})
        self.assertEqual(s.text(untouched), untouched, "an encoded string with nothing found is kept byte for byte")


class Review(unittest.TestCase):
    """Findings from review: values followed by more of the same characters, numbers, line separators, speed."""

    def test_card_or_iban_followed_by_more_digits_or_capitals(self):
        shapes = {
            "Card: 4111 1111 1111 1111 12/27 CVV 123": "Card: <CARD_1> 12/27 CVV 123",
            "card 4111 1111 1111 1111 123": "card <CARD_1> 123",
            "Card: 5500 0000 0000 0004 05/27": "Card: <CARD_1> 05/27",
            "card 4111 1111 1111 1111 12 26": "card <CARD_1> 12 26",
            "x 1234 4111 1111 1111 1111 y": "x 1234 <CARD_1> y",
            "IBAN DE89 3704 0044 0532 0130 00 EUR": "IBAN <IBAN_1> EUR",
            "transfer to GB82 WEST 1234 5698 7654 32 TODAY": "transfer to <IBAN_1> TODAY",
            "GB82WEST12345698765432 GBP": "<IBAN_1> GBP",
            "IBAN DE89370400440532013000 REF 12345": "IBAN <IBAN_1> REF 12345",
        }
        for text, want in shapes.items():
            self.assertEqual(Scrubber().text(text), want, text)
        self.assertEqual(Scrubber().text('{"iban": "DE89 3704 0044 0532 0130 00 OK"}'), '{"iban": "<IBAN_1> OK"}')

    def test_card_stored_as_a_json_number(self):
        s = Scrubber()
        row = {"n": 5500005555555559, "id": 12345678, "ok": True,
               "tool": json.dumps({"card_number": 4111111111111111})}
        out = json.loads(s.lines(json.dumps(row)))
        self.assertEqual(out["n"], "<CARD_1>")
        self.assertEqual(out["id"], 12345678)
        self.assertIs(out["ok"], True)
        self.assertEqual(json.loads(out["tool"]), {"card_number": "<CARD_2>"})

    def test_span_times_and_ids_are_not_cards(self):
        """A 19-digit startTimeUnixNano passes the Luhn check about one time in ten; scrubbed as a card, the
        importer would order that span last and drop the conversation."""
        from graft import importer, scrub
        from tests.test_import import semconv_spans
        times = {"s1": "1733693045123456008", "s3": "1733693045123456508", "s2": "1733693045123457008"}
        self.assertTrue(scrub._card(times["s1"]), "the fixture is Luhn-valid")
        lines = []
        for span in semconv_spans():
            sid = span["span_id"]
            span = {k: v for k, v in span.items() if k not in ("trace_id", "span_id", "start_time")}
            span.update(traceId="5b8efff798038103d269b633813fc60c", spanId="1234567812345670",
                        startTimeUnixNano=times[sid], endTimeUnixNano=int(times[sid]) + 5)
            lines.append(json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}))
        text = "\n".join(lines) + "\n"
        scrubbed = Scrubber().lines(text)
        self.assertNotIn("<CARD", scrubbed)
        self.assertEqual([json.loads(line) for line in scrubbed.splitlines()], [json.loads(line) for line in lines])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scrubbed.jsonl"
            path.write_text(scrubbed, encoding="utf-8")
            cases, skipped, _ = importer.import_file(path, "otel", {"cancel_order"}, set(), {})
        self.assertEqual((len(cases), skipped), (1, {}))
        # an email in such a field is still found: only numbers and digit or hex strings are left alone
        self.assertEqual(Scrubber().value({"spanId": "a@b.io", "startTimeUnixNano": 4111111111111111}),
                         {"spanId": "<EMAIL_1>", "startTimeUnixNano": 4111111111111111})

    def test_unicode_line_separators_stay_on_one_line(self):
        from graft import importer
        rows = [{"messages": [{"role": "user", "content": "a\u2028b\u2029c\x85d a@b.io"}]}, {"n": 1}]
        out = Scrubber().lines("".join(json.dumps(r) + "\n" for r in rows))
        self.assertEqual(out.count("\n"), 2)
        self.assertEqual(len(out.splitlines()), 2, "no raw separator left for splitlines() to break on")
        again = Scrubber().lines(out)
        self.assertEqual(json.loads(again.split("\n")[0])["messages"][0]["content"], "a\u2028b\u2029c\x85d <EMAIL_1>")
        with tempfile.TemporaryDirectory() as tmp:     # raw separators in an input file are read, too
            path = Path(tmp) / "raw.jsonl"
            path.write_text(json.dumps(rows[0], ensure_ascii=False) + "\n", encoding="utf-8")
            self.assertEqual(len(importer._lines(path)), 1)

    def test_long_word_runs_are_linear(self):
        import time
        blob = "ab12" * 50_000          # 200k characters with no separator
        started = time.monotonic()
        Scrubber().text(blob)
        self.assertLess(time.monotonic() - started, 3.0)


class Command(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "export.jsonl"
        self.source.write_text(json.dumps({"messages": [{"role": "user", "content": "mail a@b.io, card " + CARD}]})
                               + "\n\n" + json.dumps({"messages": [{"role": "user", "content": "a@b.io again"}]})
                               + "\n", encoding="utf-8")

    def test_writes_a_new_file_and_counts(self):
        code, out, err = graft("scrub", "export.jsonl", "--out", "clean.jsonl", cwd=self.root)
        self.assertEqual(code, 0, err)
        clean = (self.root / "clean.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("a@b.io", clean)
        self.assertIn("<EMAIL_1> again", clean)
        self.assertIn("email   2 replaced (1 distinct)", out)
        self.assertNotIn("a@b.io", out + err)
        self.assertIn("a@b.io", self.source.read_text(encoding="utf-8"), "the input is not touched")
        code, _, err = graft("scrub", "export.jsonl", "--out", "clean.jsonl", cwd=self.root)
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)

    def test_in_place_and_json(self):
        code, out, _ = graft("scrub", "export.jsonl", "--in-place", "--json", cwd=self.root)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["replaced"], {"EMAIL": 2, "CARD": 1})
        self.assertNotIn("a@b.io", self.source.read_text(encoding="utf-8"))
        self.assertEqual([p.name for p in self.root.iterdir()], ["export.jsonl"], "no temporary file left")

    def test_bad_line_names_the_line_not_the_content(self):
        self.source.write_text("{\"a\": 1}\nsecret a@b.io not json\n", encoding="utf-8")
        code, out, err = graft("scrub", "export.jsonl", "--out", "clean.jsonl", cwd=self.root)
        self.assertEqual(code, 1)
        self.assertIn("export.jsonl:2", err)
        self.assertNotIn("a@b.io", out + err)
        self.assertFalse((self.root / "clean.jsonl").exists())

    def test_in_place_keeps_the_mode_and_missing_folder_is_an_error(self):
        import os
        os.chmod(self.source, 0o644)
        self.assertEqual(graft("scrub", "export.jsonl", "--in-place", cwd=self.root)[0], 0)
        self.assertEqual(self.source.stat().st_mode & 0o777, 0o644)
        code, out, err = graft("scrub", "export.jsonl", "--out", "nodir/x.jsonl", cwd=self.root)
        self.assertEqual(code, 1)
        self.assertIn("no such folder", err)
        self.assertNotIn("Traceback", err)

    def test_in_place_on_a_symlink_scrubs_the_file_it_points_to(self):
        (self.root / "a").mkdir()
        link = self.root / "a" / "link.jsonl"
        link.symlink_to("../export.jsonl")
        code, out, err = graft("scrub", "a/link.jsonl", "--in-place", cwd=self.root)
        self.assertEqual(code, 0, err)
        self.assertTrue(link.is_symlink(), "the link stays a link")
        self.assertNotIn("a@b.io", self.source.read_text(encoding="utf-8"))
        self.assertNotIn("1111", self.source.read_text(encoding="utf-8"))

    def test_needs_out_or_in_place(self):
        self.assertEqual(graft("scrub", "export.jsonl", cwd=self.root)[0], 2)


if __name__ == "__main__":
    unittest.main()
