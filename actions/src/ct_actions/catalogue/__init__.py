"""Action catalogue: one `SPEC` per action type (PHASE_5_PLAN section 3, DESIGN section 7).

`REGISTRY` maps every `ActionType` to its spec. The service (task 5.5) reaches a spec only through
the `ActionSpec` protocol in `ct_actions.ports`, and never through a catalogue module directly.
Each module takes an `ErpPort`, so the catalogue is tested with a hand-written fake and no HTTP.
"""

from collections.abc import Mapping
from typing import Final

from ct_actions.authority import ActionType
from ct_actions.catalogue import (
    approve_po,
    close_query,
    delete_draft_po,
    hold,
    hold_po,
    raise_po,
    release,
    supplier_query,
)
from ct_actions.ports import ActionSpec

_SPECS: Final[tuple[ActionSpec, ...]] = (
    hold.SPEC,
    release.SPEC,
    raise_po.SPEC,
    approve_po.SPEC,
    supplier_query.SPEC,
    delete_draft_po.SPEC,
    hold_po.SPEC,
    close_query.SPEC,
)

REGISTRY: Final[Mapping[ActionType, ActionSpec]] = {spec.action_type: spec for spec in _SPECS}

__all__ = ["REGISTRY"]
