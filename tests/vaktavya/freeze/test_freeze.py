"""Always supply the original public schema path via VE_M1_SCHEMA, never a private corpus."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from custody import prepare
from receipt import HANDOFF, decode, encode, sha, verify
from rehearsal import build, token

HERE = Path(__file__).resolve().parent
SCHEMA = Path(os.environ["VE_M1_SCHEMA"])


class SnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        build(cls.root, SCHEMA)
        cls.saved = {p: p.read_bytes() for p in cls.root.rglob("*") if p.is_file()}

    def tearDown(self):
        for p in self.root.iterdir():
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p)
            else:
                p.unlink()
        (self.root / "objects").mkdir()
        for p, raw in self.saved.items():
            p.write_bytes(raw)

    def change(self, name, mutator):
        path = self.root / name
        rows = [decode(line) for line in path.read_bytes().splitlines()]
        mutator(rows)
        raw = b"\n".join(map(encode, rows))
        path.write_bytes(raw)
        manifest = self.root / "manifest.json"
        meta = decode(manifest.read_bytes())
        meta["artifacts"][name] = sha(raw)
        manifest.write_bytes(encode(meta))

    def rejected(self, reason):
        with self.assertRaisesRegex(ValueError, reason):
            prepare(self.root, "rehearsal")

    def test_no_rehearsal_promotion(self):
        with self.assertRaisesRegex(ValueError, "snapshot purpose"):
            prepare(self.root, "custody")

    def test_counts_and_no_private_output(self):
        raw = prepare(self.root, "rehearsal")
        row = decode(raw)
        self.assertEqual(sum(row["primary"].values()), 300)
        self.assertEqual(sum(row["marginal"].values()), 301)
        self.assertEqual(row["negative_cases"], 100)
        self.assertEqual(row["cohorts"]["development"], 120)
        self.assertEqual(row["cohorts"]["validation"], 60)
        self.assertEqual(row["datasets"], 2)
        self.assertEqual(row["seeds"], 3)
        for value in (b"sample-", b"synthetic", b"mock", b"fake-a", b"PUBLIC TEST", b"family-"):
            self.assertNotIn(value, raw)

    def test_too_few_validation_cases(self):
        for name in ("gold.jsonl", "groups.jsonl"):
            self.change(name, lambda rows: rows.pop(120))
        self.rejected("census bounds")

    def test_too_few_judge_cases(self):
        for name in ("gold.jsonl", "groups.jsonl"):
            self.change(name, lambda rows: rows.pop())
        self.rejected("judge total")

    def test_duplicate_query(self):
        self.change("gold.jsonl", lambda r: r[1].update(query="  " + r[0]["query"].lower() + " "))
        self.rejected("duplicate case or question")

    def test_duplicate_id(self):
        for name in ("gold.jsonl", "groups.jsonl"):
            self.change(name, lambda r: r[1].update(case_id=r[0]["case_id"]))
        self.rejected("duplicate case or question")

    def test_duplicate_labels(self):
        self.change("groups.jsonl", lambda r: r[180]["lanes"].append("acl"))
        self.rejected("repeated label")

    def test_development_leakage(self):
        self.change("gold.jsonl", lambda r: r[120].update(source_family_id=" Family-DeVelopment "))
        self.rejected("partition leakage")

    def test_secondary_family_leakage(self):
        self.change("groups.jsonl", lambda r: r[180].update(related_families=["family-validation"]))
        self.rejected("partition leakage")

    def test_judge_leakage(self):
        family = "family-judge_calibration"
        self.change("gold.jsonl", lambda r: r[-1].update(source_family_id=family))
        self.rejected("partition leakage")

    def test_customer_leakage(self):
        self.change("groups.jsonl", lambda r: r[180].update(entity_clusters=[token("validation")]))
        self.rejected("partition leakage")

    def test_question_leakage(self):
        group = token("sample-blind_release-0")
        self.change("groups.jsonl", lambda r: r[-1].update(question_cluster=group))
        self.rejected("partition leakage")

    def test_labeler_alias(self):
        self.change("gold.jsonl", lambda r: r[0].update(labeler_ids=["fake-a", " Fake-A "]))
        self.rejected("duplicate rater")

    def test_unpaired(self):
        self.change("groups.jsonl", lambda r: r.pop(3))
        self.rejected("unpaired metadata")

    def test_lane_shortfall(self):
        self.change("groups.jsonl", lambda r: r[230].update(primary="acl", lanes=["acl"]))
        self.rejected("census bounds")

    def test_negatives_shortfall(self):
        self.change("groups.jsonl", lambda r: r[180].update(negatives=[]))
        self.rejected("negative count")

    def test_too_few_seeds(self):
        def collapse(rows):
            for row in rows:
                row["seed"] = token("seed-0")

        self.change("groups.jsonl", collapse)
        self.rejected("lineage count")

    def test_changed_source_bytes(self):
        next((self.root / "objects").iterdir()).write_bytes(b"wrong")
        self.rejected("source bytes")

    def test_undeclared_source(self):
        (self.root / "objects" / "extra").write_bytes(b"extra")
        self.rejected("unexpected source object")

    def test_missing_lineage(self):
        self.change("groups.jsonl", lambda r: r[0].update(dataset=token("unknown")))
        self.rejected("unregistered lineage")

    def test_missing_seed(self):
        self.change("groups.jsonl", lambda r: r[0].update(seed=token("unknown")))
        self.rejected("unregistered lineage")

    def test_changed_file(self):
        (self.root / "oracle.bin").write_bytes(b"altered")
        self.rejected("artifact drift")

    def test_missing_file(self):
        (self.root / "locations.json").unlink()
        self.rejected("snapshot membership")

    def test_extra_input(self):
        (self.root / "unexpected.json").write_bytes(b"unknown")
        self.rejected("snapshot membership")

    def test_schema_changed(self):
        (self.root / "gold.schema.json").write_bytes(b"{}")
        self.rejected("untrusted schema")

    def test_symbolic_link(self):
        path = self.root / "oracle.bin"
        path.unlink()
        path.symlink_to(SCHEMA.resolve())
        with self.assertRaises(OSError):
            prepare(self.root, "rehearsal")

    def test_bad_clock_and_redaction(self):
        self.change("gold.jsonl", lambda r: r[0].update(as_of="PRIVATE-CANARY"))
        cmd = [sys.executable, "-B", str(HERE / "custody.py"), str(self.root)]
        result = subprocess.run(cmd, capture_output=True, timeout=20, check=False)  # noqa: S603
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"Snapshot rejected. No commitment. Review privately.\n")


class PublicVerifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            build(Path(tmp), SCHEMA)
            cls.raw = prepare(Path(tmp), "rehearsal")
        cls.signer = Ed25519PrivateKey.generate()
        cls.key = cls.signer.public_key().public_bytes_raw()
        cls.signature = cls.signer.sign(cls.raw)

    def check(self, raw, signature, **overrides):
        params = {
            "trusted_key_hash": sha(self.key),
            "trusted_receipt_hash": sha(raw),
            "purpose": "rehearsal",
            "key": self.key,
        }
        verify(raw, signature, **(params | overrides))

    def signed_reject(self, raw):
        with self.assertRaises(ValueError):
            self.check(raw, self.signer.sign(raw))

    def test_verified(self):
        self.check(self.raw, self.signature)

    def test_invalid_signature(self):
        with self.assertRaises(InvalidSignature):
            self.check(self.raw, bytes(64))

    def test_missing_signature(self):
        with self.assertRaises(ValueError):
            self.check(self.raw, b"")

    def test_wrong_key(self):
        other = Ed25519PrivateKey.generate()
        with self.assertRaises(ValueError):
            self.check(self.raw, other.sign(self.raw), key=other.public_key().public_bytes_raw())

    def test_alternate_signed_commitment(self):
        raw = encode(decode(self.raw) | {"commitment": token("other")})
        with self.assertRaises(ValueError):
            self.check(raw, self.signer.sign(raw), trusted_receipt_hash=sha(self.raw))

    def test_wrong_purpose(self):
        with self.assertRaises(ValueError):
            self.check(self.raw, self.signature, purpose="custody")

    def test_exponent_overflow(self):
        with self.assertRaises(ValueError):
            decode(b'{"value":1e999}')

    def test_noncanonical_signed(self):
        self.signed_reject(self.raw + b"\n")

    def test_duplicate_member(self):
        self.signed_reject(b'{"purpose":"rehearsal",' + self.raw[1:])

    def test_bad_public_shape(self):
        for raw in [b"", b"{", self.raw + b" " * 8200]:
            self.signed_reject(raw)

    def test_invalid_fields(self):
        for change in [
            {"protocol": "v0"},
            {"handoff": sha(HANDOFF.encode())},
            {"created_utc": "not-a-date"},
            {"created_utc": "2999-01-01T00:00:00Z"},
            {"release_credit": True},
            {"query": "hidden"},
            {"datasets": True},
            {"negative_cases": -1},
            {"seeds": 2},
            {"datasets": 1},
            {"negative_cases": 301},
        ]:
            with self.subTest(field=list(change)):
                self.signed_reject(encode(decode(self.raw) | change))

    def test_impossible_lanes(self):
        for group, name, value in [
            ("primary", "acl", 41),
            ("marginal", "acl", 301),
            ("negative_lanes", "tenant", True),
            ("cohorts", "development", 119),
            ("cohorts", "blind_release", 299),
        ]:
            row = json.loads(self.raw)
            row[group][name] = value
            self.signed_reject(encode(row))
