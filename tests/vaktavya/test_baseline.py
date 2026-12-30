"""Test receipt invariants and input refusal without any operational services."""

import tempfile
import unittest
from pathlib import Path

from replay import BOOKS, stage, verify


class AdmissionTests(unittest.TestCase):
    def test_unknown_bytes_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / next(iter(BOOKS))
            first.parent.mkdir(parents=True)
            first.write_bytes(b"not the approved workbook")
            with self.assertRaises(ValueError):
                stage(root, root / "books")
            self.assertEqual(list((root / "books").iterdir()), [])

    def test_missing_placement_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                stage(Path(tmp), Path(tmp) / "books")

    def test_symlink_escape_rejected_before_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fixtures"
            first = root / next(iter(BOOKS))
            first.parent.mkdir(parents=True)
            first.symlink_to(Path(__file__).resolve())
            with self.assertRaisesRegex(ValueError, "outside approved root"):
                stage(root, root / "books")

    def test_missing_verdict_rejected(self):
        with self.assertRaises((KeyError, ValueError)):
            verify("main", {"exits": [0, 0, 1]})

    def test_clean_exit_does_not_mask_expected_failure(self):
        with self.assertRaisesRegex(ValueError, "exit"):
            verify("main", {"exits": [0, 0, 0]})
