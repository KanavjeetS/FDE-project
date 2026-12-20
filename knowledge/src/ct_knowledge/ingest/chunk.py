"""Chunking (PHASE_8_PLAN section 2 step 2, task 8.3): about 400 tokens, 15 percent overlap.

A token here is a word or a punctuation mark, which is close enough for sizing windows. Prose is
cut on token boundaries and the original text is kept between the boundaries. Table rows (csv and
xlsx records) are never split: each record is one chunk.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from ct_dataplane.dedup import facts

TARGET_TOKENS: Final = 400
OVERLAP_SHARE: Final = 0.15
_TOKEN: Final = re.compile(r"\w+|[^\w\s]")


@dataclass(frozen=True)
class Chunk:
    """One chunk: its position, its text, and the numbers and dates it states (D12 guard)."""

    ord: int
    text: str
    numbers_sig: str


def numbers_sig(text: str) -> str:
    """The numbers and dates of a text, sorted and space-separated. Empty when there are none."""
    return " ".join(sorted(facts(text)))


def _chunk(position: int, text: str) -> Chunk:
    stripped = text.strip()
    return Chunk(ord=position, text=stripped, numbers_sig=numbers_sig(stripped))


def chunk_text(
    text: str, *, target: int = TARGET_TOKENS, overlap: float = OVERLAP_SHARE
) -> list[Chunk]:
    """Windows of `target` tokens; each starts `target - overlap` tokens after the previous one."""
    if target < 1 or not 0 <= overlap < 1:
        raise ValueError("target must be positive and overlap must be in [0, 1)")
    tokens = list(_TOKEN.finditer(text))
    if not tokens:
        return []
    step = max(1, target - round(target * overlap))
    chunks: list[Chunk] = []
    start = 0
    while True:
        end = min(start + target, len(tokens))
        span = text[tokens[start].start() : tokens[end - 1].end()]
        chunks.append(_chunk(len(chunks), span))
        if end == len(tokens):
            return chunks
        start += step


def chunk_records(records: Sequence[str]) -> list[Chunk]:
    """One chunk per table record. Blank records are skipped; ord counts the kept ones."""
    kept = [record for record in records if record.strip()]
    return [_chunk(position, record) for position, record in enumerate(kept)]
