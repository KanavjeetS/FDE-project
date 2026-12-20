"""Week 3 sample of purchase orders: the types ct_loader.project reads, and nothing else.

Your trainer gives you the sample as data/work/sample.jsonl with its checksum. The code that draws
it is not part of the course, so this module defines only the data types that the projection reads.
Running it prints why it does nothing.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


class SampleError(RuntimeError):
    """A refusal with the exit code the command line returns (2 unless stated)."""

    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class PoRow:
    """One purchase order of the sample. `flow` and `spend` are the stratum."""

    key: str
    document_no: str
    flow: str
    spend: str
    items: int
    created_at: datetime

    @property
    def stratum(self) -> tuple[str, str]:
        return (self.flow, self.spend)


@dataclass(frozen=True)
class ItemFact:
    id: str
    flow: str
    quantity: int | None


@dataclass(frozen=True)
class GrFact:
    key: str
    item_id: str
    event_id: str
    posted_at: datetime
    ts_quality: str
    quantity: int | None


@dataclass(frozen=True)
class InvFact:
    key: str
    item_id: str
    event_id: str
    posted_at: datetime
    ts_quality: str
    status: str
    amount: Decimal


@dataclass(frozen=True)
class PayFact:
    key: str
    invoice_key: str
    event_id: str
    cleared_at: datetime
    ts_quality: str
    amount: Decimal


@dataclass(frozen=True)
class PoFacts:
    """The ontology rows of one purchase order that the window rules read."""

    items: tuple[ItemFact, ...] = ()
    grs: tuple[GrFact, ...] = ()
    invs: tuple[InvFact, ...] = ()
    pays: tuple[PayFact, ...] = ()


def main() -> int:
    print(
        "ct_loader.sample: the sample is provided. Your trainer gives you data/work/sample.jsonl.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
