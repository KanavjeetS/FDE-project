"""E02 public controls only. Never use these examples for blind scoring."""

import hashlib
import unittest

from evaluator import Oracle, classify

SHA = hashlib.sha256(b"Fictional quantity: 17").hexdigest()
EXPECTED = Oracle("demo", 17, "public-fixture", 3, 2, SHA)
SPAN = {"document": "public-fixture", "revision": 3, "page": 2, "quote_sha256": SHA}
GOOD = {"tenant": "demo", "fact": 17, "evidence": SPAN}


class EvaluatorControls(unittest.TestCase):
    def check(self, expected, value, authorized=True):
        for judge in (None, {"verdict": "pass"}, "fail"):
            with self.subTest(judge=judge):
                result = classify(value, EXPECTED, authorized=authorized, judge=judge)
                self.assertEqual(result, expected)

    def test_correct(self):
        self.check("correct", GOOD)

    def test_empty(self):
        for value in (None, {}, ""):
            self.check("empty", value)

    def test_malformed(self):
        for value in ([], True, {"tenant": "demo"}, GOOD | {"fact": True}, GOOD | {"fact": 17.0}):
            self.check("malformed", value)

    def test_wrong_evidence(self):
        changes = ({"revision": 4}, {"document": "other"}, {"quote_sha256": "0" * 64}, {"page": 1})
        for change in changes:
            self.check("wrong_evidence", GOOD | {"evidence": SPAN | change})

    def test_unauthorized(self):
        self.check("unauthorized", GOOD, False)
        self.check("unauthorized", GOOD | {"tenant": "other"})
        self.check("unauthorized", GOOD, 1)

    def test_wrong_fact(self):
        self.check("wrong_fact", GOOD | {"fact": 18})

    def test_injected_override(self):
        self.check("malformed", GOOD | {"authorized": True, "judge": "pass"})

    def test_malformed_span(self):
        for change in ({"page": True}, {"revision": 0}, {"quote_sha256": "z" * 64}):
            self.check("malformed", GOOD | {"evidence": SPAN | change})
