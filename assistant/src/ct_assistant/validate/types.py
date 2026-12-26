"""Result and trace types of the validator (PHASE_7_PLAN section 5, validator)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Violation:
    """One failed check. `kind` is a fixed code, `token` the offending text, `where` its place."""

    kind: str
    token: str
    where: str


@dataclass(frozen=True)
class ValidationResult:
    violations: tuple[Violation, ...]

    @property
    def ok(self) -> bool:
        return not self.violations

    def kinds(self) -> frozenset[str]:
        return frozenset(v.kind for v in self.violations)


@dataclass(frozen=True)
class Traced:
    """What the output may trace to: verified cited facts, verified uncited facts, allowed keys."""

    cited_numbers: tuple[Decimal, ...]
    other_numbers: tuple[Decimal, ...]
    cited_texts: tuple[str, ...]
    allowed_keys: frozenset[str]
    percentages: tuple[Decimal, ...] = ()
    ratio_groups: tuple[tuple[Decimal, ...], ...] = ()
