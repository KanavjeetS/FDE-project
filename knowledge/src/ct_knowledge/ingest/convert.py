"""Converted text cache (PHASE_8_PLAN section 2 step 2, task 8.6).

Docling converts each PDF and image once. The output is kept on disk under the SHA-256 of the
original bytes and the suffix, so a rerun with the same scans converts nothing. A changed scan has
new bytes, so it converts again and nothing else does.
"""

from __future__ import annotations

from pathlib import Path

from ct_dataplane.connectors.documents import Converter
from ct_dataplane.envelope import sha256_hex


class CachingConverter:
    """Wraps a Converter with a file cache keyed by the content hash and the suffix."""

    def __init__(self, inner: Converter, cache_dir: Path) -> None:
        self._inner = inner
        self._dir = cache_dir

    def to_text(self, data: bytes, suffix: str) -> str:
        key = sha256_hex(suffix.encode("utf-8") + b"\0" + data)
        path = self._dir / f"{key}.txt"
        if path.is_file():
            return path.read_text(encoding="utf-8")
        text = self._inner.to_text(data, suffix)
        self._dir.mkdir(parents=True, exist_ok=True)
        staging = path.with_suffix(".partial")
        staging.write_text(text, encoding="utf-8")
        staging.replace(path)
        return text
