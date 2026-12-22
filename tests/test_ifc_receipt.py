"""Portable read verification controls for native, hybrid and legacy Steiner evidence."""

import importlib.util
import json
import unittest
from dataclasses import replace

from graft import signing
from graft.guard import canonical
from graft.ifc import Label, Sink, merkle_root, sign_labels, verify_read
from graft.ifc.receipt import ReadTrust, decode, encode
from graft.ifc.synthetic import issue

HAS_SIGN = importlib.util.find_spec("cryptography") is not None
HAS_PQ = HAS_SIGN and importlib.util.find_spec("cryptography.hazmat.primitives.asymmetric.mldsa") is not None


# Issued by a Steiner release build with "receipt self-test". Its input is synthetic and its key was thrown away.
STEINER_V2 = (
    '{"body":{"version":"stnr-receipt-v2","session":"synthetic-refund-5d0ba8bae7d5c2e49bfb875a2cbcc38d1f90c47'
    '69e2f5d449a8be4642fb70dd1","created_unix":1797959015,"corpus_sha256":"e54b6ad1e1e8c5464bb938c749c6697457'
    'a1e432de68ad5bc02cc0e6a19bf44c","scope_policy_sha256":"e767354fd346f8aa8958a3df75f4659526b1bbf2f3f806a4a'
    'da6d86e6a72b25e","revealed":{"leaves":2,"merkle_root":"227e8271813cb8b183be020d36cf1de91777db7726827c4ca'
    '014d7db4ebc3619","levels":[3,3]},"citations":{"checked":2,"verified":2,"out_of_scope":0},"tokens":{"toke'
    'nizer":"cl100k_base","turns":0,"emitted":0,"ledger_prefix":null},"kid":"synthetic-reader","pubkey":"c8ce'
    '4f748d71d6db4b0f178c2c46fb0f12433301b1d8f6cf15bc7f90d3ce9020","session_ifc_summary":{"max_confidentialit'
    'y_seen":"INTERNAL","min_integrity_seen":"UNTRUSTED_EXTERNAL","distinct_tenants_seen":[],"untrusted_artif'
    'act_hashes":["895919839d6cdfba178fecd764313ee16b87d7546b17d7de41f0098110da9ee1","9a0fa5f5e8f693a6a39be4b'
    'c274b41e67e80237368970bbec02e4c58a65488bf"],"merkle_root":"227e8271813cb8b183be020d36cf1de91777db7726827'
    'c4ca014d7db4ebc3619"}},"signature":"o68JZX79WLq1oImPkrGvKjGHSYUBniDpKEGsUndnibQDei2hKT1VPKFbSnVbVdi9Pmtr'
    'eAqaSRdvnTLAy9ksDg"}'
)
STEINER_V2_LEAVES = (
    '[["895919839d6cdfba178fecd764313ee16b87d7546b17d7de41f0098110da9ee1",0,210],["9a0fa5f5e8f693a6a39be4bc27'
    '4b41e67e80237368970bbec02e4c58a65488bf",0,125]]'
)


def flip(signature):
    raw = bytearray(decode(signature))
    raw[-1] ^= 1
    return encode(raw)


class ReadTree(unittest.TestCase):
    def test_five_range_known_answer(self):
        # Computed once with Steiner's independent verify/verify_receipt.py.
        spans = [(f"{i:064x}", i, i + 7) for i in range(5)]
        self.assertEqual(merkle_root(spans), "41f23609c00c8086df3f5012a9ba4d8f3a2eb0cdeb91832e65d793282806e7fa")


@unittest.skipUnless(HAS_SIGN, "install the IFC extra")
class ReadVerifier(unittest.TestCase):
    def setUp(self):
        self.generate = signing._crypto()[0].Ed25519PrivateKey.generate
        self.reader = self.generate()
        self.publisher = self.generate()
        self.reads = [
            {"source": "mail", "integrity": "UNTRUSTED_EXTERNAL", "tenant": "a", "sensitivity": "PUBLIC", "at": -3},
            {"source": "ticket", "integrity": "TRUSTED", "tenant": "b", "sensitivity": "CONFIDENTIAL", "at": -1},
        ]
        self.kw = {
            "tenant": "a", "human": "user", "session": "refund-002", "sinks": {"refund": Sink("money_out")},
            "user_key": None, "now": 200, "reader_key": self.reader, "label_key": self.publisher,
        }
        self.gate, self.raw, self.leaves, self.labels = issue(self.reads, **self.kw)
        self.native = replace(self.gate.trust, label_authority=None)

    def verify(self, **kw):
        args = {"receipt": self.raw, "leaves": self.leaves, "trust": self.native, "session": self.gate.session}
        return verify_read(**{**args, **kw})

    def signed(self, body):
        compact = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
        # The envelope's JSON order can differ from the Rust struct order used for signing.
        return canonical({"body": body, "signature": encode(self.reader.sign(compact))})

    def test_read_lattice_join_and_signed_latest_untrusted_time(self):
        native = self.verify()
        exact = self.verify(trust=self.gate.trust, labels=self.labels)
        self.assertEqual((native.last_untrusted, exact.last_untrusted), (200, 197))
        self.assertEqual(exact.distinct_tenants_seen, ("a", "b"))
        self.assertEqual(exact.max_confidentiality_seen, "CONFIDENTIAL")
        self.assertEqual(exact.min_integrity_seen, "UNTRUSTED_EXTERNAL")
        self.assertEqual(len(exact.spans), 2)
        self.assertEqual(self.verify(receipt=canonical(json.loads(self.raw))).merkle_root, native.merkle_root)

    def test_fail_closed_missing_legacy_labels_and_distinct_partitions_on_same_bytes(self):
        body = json.loads(self.raw)["body"]
        del body["session_ifc_summary"]
        legacy = self.signed(body)
        labels = {row[0]: Label("PUBLIC", "VERIFIED_USER", "a") for row in json.loads(self.leaves)}
        first = next(iter(labels))
        attested = sign_labels(self.publisher, legacy, {**labels, first: [
            labels[first], Label("INTERNAL", "UNTRUSTED_EXTERNAL", "b"),
        ]})
        read = self.verify(receipt=legacy, trust=self.gate.trust, labels=attested)
        self.assertEqual(read.distinct_tenants_seen, ("a", "b"))
        self.assertEqual(read.untrusted_artifact_hashes, (first,))
        self.assertEqual(read.last_untrusted, 200)
        extra = {**labels, "0" * 64: labels[first]}
        for override in (
            {}, {"trust": self.gate.trust}, {"labels": attested}, {"trust": self.gate.trust, "labels": self.labels},
            {"trust": self.gate.trust, "labels": sign_labels(self.generate(), legacy, labels)},
            {"trust": self.gate.trust, "labels": sign_labels(self.publisher, legacy, {first: labels[first]})},
            {"trust": self.gate.trust, "labels": sign_labels(self.publisher, legacy, extra)},
        ):
            with self.assertRaises(ValueError):
                self.verify(receipt=legacy, **override)

    def test_labels_cannot_weaken_a_native_summary_or_backdate_into_the_future(self):
        for label in (Label("PUBLIC", "VERIFIED_USER", "a"), Label("PUBLIC", "UNTRUSTED_EXTERNAL", "a", 201)):
            attested = sign_labels(self.publisher, self.raw, {r[0]: label for r in json.loads(self.leaves)})
            with self.assertRaises(ValueError):
                self.verify(trust=self.gate.trust, labels=attested)

    def test_every_consumer_pin_is_mandatory(self):
        for override in (
            {"session": "other"},
            {"trust": replace(self.native, reader=self.generate().public_key().public_bytes_raw())},
            {"trust": replace(self.native, corpus_sha256="b" * 64)},
            {"trust": replace(self.native, scope_policy_sha256="a" * 64)},
            {"trust": replace(self.native, scope_policy_sha256=None)},
            {"trust": replace(self.native, pq_public=bytes(1952))},
        ):
            with self.assertRaises(ValueError):
                self.verify(**override)
        with self.assertRaises(ValueError):
            replace(self.native, reader=bytes(32))
        with self.assertRaises(ValueError):
            replace(self.native, label_authority=self.native.reader)

    def test_modified_signature_duplicate_field_malformed_json_and_unknown_extensions(self):
        original = json.loads(self.raw)
        for bad in (
            canonical({**original, "signature": flip(original["signature"])}),
            canonical({**original, "signature": original["signature"] + "="}),
            canonical({**original, "pq_sig": None}),
            b'{"signature":"replaced",' + self.raw[1:], b'{"body":3}', b"null", b"{", b"[]" * (1 << 20),
        ):
            with self.assertRaises(ValueError):
                self.verify(receipt=bad)

    def test_merkle_sidecar_rejected_without_sorting_or_repair(self):
        rows = json.loads(self.leaves)
        first = rows[0]
        for altered in (
            rows[::-1], rows[:1], rows + rows, [], [first, first], [[first[0], True, first[2]], rows[1]],
            [[first[0], 0, first[2] + 1], rows[1]], [[first[0], 3, 2], rows[1]], [first, None],
        ):
            with self.assertRaises(ValueError):
                self.verify(leaves=canonical(altered))

    def test_even_a_valid_signature_cannot_mask_incomplete_or_inconsistent_evidence(self):
        for section, field, value in (
            ("citations", "out_of_scope", 1), ("citations", "verified", 1), ("citations", "checked", True),
            ("revealed", "leaves", 1), ("tokens", "emitted", -1), ("tokens", "ledger_prefix", 2**53),
            ("session_ifc_summary", "min_integrity_seen", "VERIFIED_USER"),
            ("session_ifc_summary", "max_confidentiality_seen", "UNKNOWN"),
            ("session_ifc_summary", "untrusted_artifact_hashes", ["e" * 64]),
            ("session_ifc_summary", "distinct_tenants_seen", ["b", "a"]),
            ("session_ifc_summary", "distinct_tenants_seen", ["a", "a"]),
            ("session_ifc_summary", "distinct_tenants_seen", ["a*"]),
            ("session_ifc_summary", "merkle_root", "0" * 64),
        ):
            body = json.loads(self.raw)["body"]
            body[section][field] = value
            with self.subTest(section=section, field=field), self.assertRaises(ValueError):
                self.verify(receipt=self.signed(body))

    def test_a_version_2_receipt_from_steiner(self):
        body = json.loads(STEINER_V2)["body"]
        trust = ReadTrust(bytes.fromhex(body["pubkey"]), body["corpus_sha256"], body["scope_policy_sha256"])
        args = {"leaves": STEINER_V2_LEAVES.encode(), "trust": trust, "session": body["session"]}
        read = self.verify(receipt=STEINER_V2.encode(), **args)
        self.assertEqual(read.merkle_root, body["revealed"]["merkle_root"])
        self.assertEqual((read.min_integrity_seen, len(read.untrusted_artifact_hashes)), ("UNTRUSTED_EXTERNAL", 2))
        with self.assertRaises(ValueError):
            self.verify(receipt=STEINER_V2.replace('"levels":[3,3]', '"levels":[1,3]').encode(), **args)

    def test_version_2_needs_one_level_per_range_and_a_summary(self):
        def attempt(levels=(1, 3), version="stnr-receipt-v2", drop=None):
            body = json.loads(self.raw)["body"]
            body["version"] = version
            if levels is not None:
                body["revealed"]["levels"] = levels if type(levels) is not tuple else list(levels)
            body.pop(drop, None)
            return self.verify(receipt=self.signed(body))

        self.assertEqual(attempt().merkle_root, self.verify().merkle_root)
        for bad in (None, (), (3,), (3, 3, 3), (0, 3), (4, 3), (True, 3), ("3", 3), "33"):
            with self.subTest(levels=bad), self.assertRaises(ValueError):
                attempt(bad)
        for kw in ({"version": "stnr-receipt-v1"}, {"version": "stnr-receipt-v3"}, {"drop": "session_ifc_summary"}):
            with self.subTest(**kw), self.assertRaises(ValueError):
                attempt(**kw)

    @unittest.skipUnless(HAS_PQ, "hybrid verification requires cryptography>=47")
    def test_hybrid_requires_both_pinned_keys_and_both_signatures(self):
        from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

        gate, raw, leaves, _ = issue(self.reads, pq_key=MLDSA65PrivateKey.generate(), **self.kw)
        trust = replace(gate.trust, label_authority=None)
        read = self.verify(receipt=raw, leaves=leaves, trust=trust)
        self.assertEqual(read.merkle_root, self.verify().merkle_root)
        envelope = json.loads(raw)
        for field in ("signature", "pq_sig"):
            altered = canonical({**envelope, field: flip(envelope[field])})
            with self.assertRaises(ValueError):
                self.verify(receipt=altered, trust=trust)
        for pins in (self.native, replace(trust, pq_public=bytes(1952))):
            with self.assertRaises(ValueError):
                self.verify(receipt=raw, trust=pins)
        with self.assertRaises(ValueError):
            self.verify(trust=trust)
