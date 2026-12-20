"""Gate 9 G9.11: gate summary. Every check G9.1 to G9.11 maps to at least one test in this suite.

`make gate9` runs this directory. The live AWS checks (G9.5, G9.8) sit behind CT_GATE9_STAGING=1
and otherwise report SKIP with the reason "NOT RUN: owner chose no AWS deploy (ADR-24)".
"""

from __future__ import annotations

import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
GATE_CHECKS = {f"G9.{n}" for n in range(1, 12)}
TOKEN = re.compile(r"\bG9\.(\d+)\b")
OPEN_REASON = "NOT RUN: owner chose no AWS deploy (ADR-24)"


def test_g911_every_gate9_check_has_a_test() -> None:
    """G9.11: each of G9.1 to G9.11 is named by at least one test_gate9_*.py module."""
    mapped: set[str] = set()
    for path in HERE.glob("test_gate9_*.py"):
        mapped |= {f"G9.{m.group(1)}" for m in TOKEN.finditer(path.read_text(encoding="utf-8"))}
    missing = sorted(GATE_CHECKS - mapped, key=lambda s: int(s.split(".")[1]))
    assert missing == [], f"gate checks with no test: {missing}"


def test_g911_track_b_is_open_with_reason_not_faked() -> None:
    """G9.11: Track B checks skip unless CT_GATE9_STAGING=1 and carry the OPEN reason text."""
    text = (HERE / "test_gate9_track_b.py").read_text(encoding="utf-8")
    assert OPEN_REASON in text
    assert 'os.environ.get("CT_GATE9_STAGING") == "1"' in text
    assert text.count("@live_only") == 3
