"""Paths of the feature SQL, decision tables and config files (editable install)."""

import re
from pathlib import Path
from typing import Final

LOGIC_ROOT: Final = Path(__file__).resolve().parents[2]
FEATURES_DIR = LOGIC_ROOT / "features"
RULES_DIR = LOGIC_ROOT / "rules"
CONFIG_DIR = LOGIC_ROOT / "config"

_SQL_NAME: Final = re.compile(r"[a-z0-9_]+\.sql")


def read_sql(name: str) -> str:
    if not _SQL_NAME.fullmatch(name):
        raise ValueError(f"not a feature SQL file name: {name!r}")
    return (FEATURES_DIR / name).read_text(encoding="utf-8")
