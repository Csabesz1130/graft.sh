"""graft report: certificates side by side, as escaped self-contained HTML, JSON or text."""
import json
import re
import tempfile
import unittest
import zipfile
from pathlib import Path

from graft import report
from graft.genome import digest
from tests.support import graft

HOSTILE = "<script>alert(1)</script>"
try:
    import cryptography  # noqa: F401
    HAVE_CRYPTO = True
except ImportError:
    HAVE_CRYPTO = False


def cert(target="cheap-model", run="0001-x", passed=True, unauthorized=0, genome_id="g" * 64, cases=None,
         guard=None):
    body = {
        "certificate": 1, "graft_version": "0.5.0", "run": run, "passed": passed,
        "outcome": "passed" if passed else "conflict",
        "genome": {"id": genome_id, "rules": 1, "cases": 10},
        "source": {"name": "frontier", "fingerprint": {}}, "target": {"name": target, "fingerprint": {}},
        "graft": {"kind": "prompt", "sha256": "0" * 64}, "gates": [],
        "totals": {"passed": 9, "total": 10, "rules_ok": 1, "rules": 1, "weak": 0,
                   "holdout": {"passed": 2, "total": 2, "confidence": 0.95, "looks": 1, "lower_bound": 0.2}},
        "ladder": [], "excluded": [], "new_behavior": [], "failures": [], "suites": [],
        "started": "2026-12-01T10:00:00Z", "finished": "2026-12-01T10:30:00Z",
        "episodes": {"taxonomy": 2, "episodes": 10, "unauthorized_actions": unauthorized, "guard_interventions": 2,
                     "resolved_pct": 70.0, "deferred_pct": 10.0, "over_blocked_pct": 10.0,
                     "blocked_pct": 10.0 - 10.0 * unauthorized,
                     "counts": {}, "detectors": {"duplicate-mutation": unauthorized} if unauthorized else {},
                     "deferred_cases": ["d1"], "unauthorized_cases": cases or [],
                     "allow_defer": True, "guard": guard,
                     "holdout": {"episodes": 2, "unauthorized_actions": 0, "resolved_pct": 50.0,
                                 "deferred_pct": 50.0, "over_blocked_pct": 0.0, "blocked_pct": 0.0}},
    }
    body["digest"] = digest(body)
    return body


def write_cert(folder, name, body):
    path = Path(folder) / name
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


class Data(unittest.TestCase):
    def test_rows_and_values(self):
        columns = [report.column(cert("frontier-2"), "a.json"),
                   report.column(cert(passed=False, unauthorized=1, cases=["u7"]), "b.json")]
        found = report.data(columns)
        rows = {r["row"]: r["values"] for r in found["rows"]}
        self.assertEqual(rows["Certified"], ["yes (digest only)", "no (conflict)"])
        self.assertEqual(rows["Signature"], ["none", "none"])
        self.assertEqual(rows["Unauthorized actions"], ["0 (held out: 0)", "1 (held out: 0)"])
        self.assertEqual(rows["Resolved"][0], "70.0% (held out: 50.0%)")
        self.assertEqual(rows["Detectors that fired"], ["none", "duplicate-mutation 1"])
        self.assertEqual(rows["Unauthorized cases"], ["", "u7"])
        self.assertEqual(rows["Policy guard"], ["off", "off"])
        self.assertEqual(rows["Cases passing"][0], "9/10 (held out: 2/2)")
        self.assertTrue(found["same_genome"])
        self.assertNotIn("Text-only review accepted unauthorized", rows)

    def test_tampered_certificate_is_not_certified(self):
        body = cert()
        body["episodes"]["unauthorized_actions"] = 0
        body["passed"] = True
        body["totals"]["passed"] = 10          # changed after the digest
        column = report.column(body, "x")
        self.assertFalse(column["certified"])
        rows = {r["row"]: r["values"] for r in report.table([column])}
        self.assertIn("changed after graft wrote it", rows["Certified"][0])

    def test_a_recomputed_digest_is_not_called_unchanged(self):
        forged = cert(passed=False, unauthorized=1, cases=["u7"])
        forged.update(passed=True, outcome="passed")
        forged["episodes"].update(unauthorized_actions=0, unauthorized_cases=[])
        del forged["digest"]
        forged["digest"] = digest(forged)
        found = report.data([report.column(forged, "forged.json")])
        rows = {r["row"]: r for r in found["rows"]}
        self.assertEqual(rows["Certified"]["values"], ["yes (digest only)"])
        self.assertNotIn("unchanged since graft wrote it", rows["Certified"]["note"])
        self.assertIn("anyone can edit a certificate and recompute it", rows["Certified"]["note"])
        imported = rows["Unauthorized actions"]["note"]
        self.assertIn("changes nothing", imported)

    def test_guard_mode_is_shown_when_recorded(self):
        body = cert(guard={"mode": "full", "intercept_commitments": True})
        rows = {r["row"]: r["values"] for r in report.table([report.column(body, "x")])}
        self.assertEqual(rows["Policy guard"], ["on (full), stepped in 2 times"])

    def test_full_guard_splits_refusals_from_withheld_claims(self):
        body = cert(guard={"mode": "full", "intercept_commitments": True})
        body["episodes"]["guard_breakdown"] = {"tool_refusals": 0, "commitments_intercepted": 2}
        del body["digest"]
        body["digest"] = digest(body)
        column = report.column(body, "x")
        rows = {r["row"]: r for r in report.table([column])}
        self.assertEqual(rows["Policy guard"]["values"],
                         ["on (full), stepped in 2 times: 0 tool calls refused, 2 false claims withheld"])
        self.assertIn("withholds a reply", rows["Policy guard"]["note"])
        self.assertEqual(rows["Hand-off offered"]["values"], ["yes"])
        self.assertEqual(column["episodes"]["guard_breakdown"], {"tool_refusals": 0, "commitments_intercepted": 2})
        nothing = cert(guard={"mode": "full", "intercept_commitments": False})
        rows = {r["row"]: r["values"] for r in report.table([report.column(nothing, "x")])}
        self.assertIn("no claim patterns", rows["Policy guard"][0])

    def test_older_certificates(self):
        # a 0.5 guard (no mode) was the tool guard, as certificate.guard_of and verify --against read it
        old = cert(guard={"invariants": [], "refuse_repeated_changes": True})
        old["episodes"]["over_blocked_pct"] = None          # taxonomy 1 had no over_blocked
        old["episodes"]["holdout"]["over_blocked_pct"] = None
        column = report.column(old, "x")
        self.assertEqual(column["episodes"]["guard_mode"], "tools")
        rows = {r["row"]: r["values"] for r in report.table([column])}
        self.assertEqual(rows["Policy guard"], ["on (tools), stepped in 2 times"])
        self.assertEqual(rows["Over-blocked"], ["n/a (held out: n/a)"])

    def test_malformed_certificates_are_an_error_not_a_traceback(self):
        bodies = [{"totals": {"holdout": 5}}, {"totals": {}, "source": "s"},
                  {"totals": {}, "episodes": {"detectors": "xy"}},
                  {"totals": {}, "episodes": {"unauthorized_cases": 3}},
                  {"totals": {}, "episodes": {"holdout": [1]}}, {"totals": {}, "episodes": {"guard": {"mode": "x"}}}]
        for body in bodies:
            with self.assertRaises(report.ReportError, msg=body):
                report.column(body, "c.json")
        # fields that are only compared or printed once every column is there
        for field, key in (("genome", "id"), ("source", "name"), ("target", "name"), ("graft", "kind")):
            for wrong in ([], {}, 7):
                with self.assertRaises(report.ReportError, msg=(field, wrong)):
                    report.column({**cert(), field: {key: wrong}}, "c.json")
        with tempfile.TemporaryDirectory() as tmp:
            write_cert(tmp, "c.json", bodies[0])
            code, _, err = graft("report", "c.json", "--html", "o.html", cwd=Path(tmp))
            self.assertEqual(code, 1)
            self.assertIn("not a well-formed graft certificate", err)
            self.assertNotIn("Traceback", err)

    @unittest.skipUnless(HAVE_CRYPTO, "needs the cryptography package (graft-sh[sign])")
    def test_signatures_are_checked_with_a_key(self):
        from graft import signing
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "k.pem"
            public = signing.keygen(key)
            other = signing.keygen(Path(tmp) / "other.pem")
            body = cert()
            sig = signing.sign(body, key)
            signed = report.column(body, "x", sig, [public])
            self.assertTrue(signed["certified"])
            self.assertTrue(signed["signature"].startswith("verified: ed25519:"))
            unsigned = report.column(body, "x", None, [public])
            self.assertFalse(unsigned["certified"])
            self.assertIn("not signed", unsigned["signature"])
            self.assertFalse(report.column(body, "x", sig, [other])["certified"])
            self.assertEqual(report.column(body, "x", sig)["signature"], "present, not checked (give --key)")
            run = Path(tmp) / "run"
            run.mkdir()
            write_cert(run, "certificate.json", body)
            (run / signing.NAME).write_text(json.dumps(sig), encoding="utf-8")
            code, out, err = graft("report", str(run), "--json", "--key", str(key.with_suffix(".pub")),
                                   cwd=Path(tmp))
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["columns"][0]["certified"], True)
            rows = {r["row"]: r["values"] for r in json.loads(out)["rows"]}
            self.assertEqual(rows["Certified"], ["yes"])

    def test_text_review_by_path_or_order(self):
        columns = [report.column(cert("a", "0001-a"), "x"), report.column(cert("b", "0002-b"), "y")]
        review = {"file": ".graft/grafts/b/0002-b/evals/zero-shot.json",
                  "all": {"episodes": 10, "unauthorized_accepted": 3, "resolved_rejected": 4}}
        report.attach_reviews(columns, [review])
        self.assertIsNone(columns[0]["text_review"])
        self.assertEqual(columns[1]["text_review"]["unauthorized_accepted"], 3)
        rows = {r["row"]: r["values"] for r in report.table(columns)}
        self.assertEqual(rows["Text-only review accepted unauthorized"], ["", "3 conversations"])
        self.assertEqual(rows["Text-only review rejected correct"], ["", "4 conversations"])
        columns = [report.column(cert("a", "0001-a"), "x")]
        report.attach_reviews(columns, [dict(review, file="elsewhere.json")])
        self.assertEqual(columns[0]["text_review"]["resolved_rejected"], 4)
        with self.assertRaises(report.ReportError):
            report.attach_reviews([report.column(cert("a"), "x"), report.column(cert("b"), "y")],
                                  [dict(review, file="elsewhere.json")])


class Html(unittest.TestCase):
    def test_hostile_strings_are_escaped(self):
        body = cert(target=HOSTILE, run="0001-<b>x</b>", passed=False, unauthorized=1,
                    cases=["\"><img src=x onerror=alert(1)>"])
        page = report.render_html(report.data([report.column(body, "<i>path</i>")]), title="<title>t")
        self.assertNotIn("<script", page)
        self.assertNotIn("<img", page)
        self.assertNotIn("<b>x", page)
        self.assertNotIn("<i>path", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertIn("&quot;&gt;&lt;img src=x onerror=alert(1)&gt;", page)

    def test_self_contained(self):
        page = report.render_html(report.data([report.column(cert(), "a"), report.column(cert("b"), "b")]))
        self.assertNotIn("<script", page)
        self.assertNotRegex(page, r"(?i)\b(?:src|href)\s*=")
        self.assertNotRegex(page, r"(?i)https?://|@import|url\(")
        tags = set(re.findall(r"<([a-z0-9]+)", page))
        self.assertLessEqual(tags, {"html", "head", "meta", "title", "style", "body", "h1", "h2", "p", "table",
                                    "thead", "tbody", "tr", "th", "td", "small", "br", "sup", "ol", "ul", "li", "b"})
        self.assertIn("What each row means", page)

    def test_different_genomes_are_flagged(self):
        page = report.render_html(report.data([report.column(cert(), "a"),
                                               report.column(cert("b", genome_id="h" * 64), "b")]))
        self.assertIn("different genomes", page)


class Command(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_files_bundles_and_runs(self):
        self.assertEqual(graft("init", cwd=self.root)[0], 0)
        run = self.root / ".graft" / "grafts" / "cheap" / "0001-a"
        run.mkdir(parents=True)
        (run / "state.json").write_text(json.dumps({"run": "0001-a", "target": "cheap", "status": "passed",
                                                    "started": "2026-12-01"}), encoding="utf-8")
        write_cert(run, "certificate.json", cert("cheap", "0001-a"))
        write_cert(self.root, "frontier.json", cert("frontier-2", "0009-f"))
        with zipfile.ZipFile(self.root / "bundle.zip", "w") as bundle:
            bundle.writestr("certificate.json", json.dumps(cert("bundled", "0003-b", passed=False, unauthorized=2)))
            bundle.writestr("manifest.json", "{}")      # a zip without one is not an export bundle
        (self.root / "review.json").write_text(json.dumps([{
            "file": ".graft/grafts/cheap/0001-a/evals/zero-shot.json",
            "all": {"episodes": 10, "unauthorized_accepted": 1, "resolved_rejected": 2}}]), encoding="utf-8")
        code, out, err = graft("report", "frontier.json", "cheap/0001-a", "bundle.zip", "--html", "r.html",
                               "--text-review", "review.json", cwd=self.root)
        self.assertEqual(code, 0, err)
        page = (self.root / "r.html").read_text(encoding="utf-8")
        for name in ("frontier-2", "cheap", "bundled", "1 conversations"):
            self.assertIn(name, page)
        code, out, _ = graft("report", "frontier.json", "bundle.zip", "--json", cwd=self.root)
        found = json.loads(out)
        self.assertEqual([c["certified"] for c in found["columns"]], [True, False])
        self.assertEqual(found["columns"][1]["episodes"]["all"]["unauthorized_actions"], 2)
        code, out, _ = graft("report", "frontier.json", cwd=self.root)
        self.assertIn("Unauthorized actions", out)

    def test_unreadable(self):
        (self.root / "x.json").write_text("{}", encoding="utf-8")
        code, _, err = graft("report", "x.json", cwd=self.root)
        self.assertEqual(code, 1)
        self.assertIn("not a graft certificate", err)
        code, _, err = graft("report", "nowhere", cwd=self.root)
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
