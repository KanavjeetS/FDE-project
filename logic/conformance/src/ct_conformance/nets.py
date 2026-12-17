"""Reference Petri nets of the four flows (Phase 4, task 4.16; PHASE_4_PLAN sections 7.1 and L28).

Each flow is a single sequence of visible transitions: po_create, GR (goods receipt), invoice and
clear, in the order the flow's documentation prescribes. The nets are hand-built teaching
material, not a discovered model. pm4py is imported here and in lab.py only (AGPL boundary).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from pm4py.objects.petri_net.obj import Marking, PetriNet
from pm4py.objects.petri_net.utils import petri_utils

FLOWS: Final[tuple[str, ...]] = (
    "THREE_WAY_INV_AFTER_GR",
    "THREE_WAY_INV_BEFORE_GR",
    "TWO_WAY",
    "CONSIGNMENT",
)
SEQUENCES: Final[dict[str, tuple[str, ...]]] = {
    "THREE_WAY_INV_AFTER_GR": ("po_create", "GR", "invoice", "clear"),
    "THREE_WAY_INV_BEFORE_GR": ("po_create", "invoice", "GR", "clear"),
    "TWO_WAY": ("po_create", "invoice", "clear"),
    "CONSIGNMENT": ("po_create", "GR"),
}


@dataclass(frozen=True)
class NetModel:
    """A Petri net with its initial and final marking."""

    net: PetriNet
    initial: Marking
    final: Marking


def sequence_net(name: str, labels: Sequence[str]) -> NetModel:
    """A net that fires the labels once each, in order: p0 -> t0 -> p1 -> ... -> pn."""
    if not labels:
        raise ValueError("a flow needs at least one step")
    net = PetriNet(name)
    places = [PetriNet.Place(f"{name}:p{index}") for index in range(len(labels) + 1)]
    for place in places:
        net.places.add(place)
    for index, label in enumerate(labels):
        transition = PetriNet.Transition(f"{name}:t{index}", label)
        net.transitions.add(transition)
        # add_arc_from_to registers the arc on both nodes; a bare PetriNet.Arc does not.
        petri_utils.add_arc_from_to(places[index], transition, net)
        petri_utils.add_arc_from_to(transition, places[index + 1], net)
    return NetModel(net=net, initial=Marking({places[0]: 1}), final=Marking({places[-1]: 1}))


def flow_net(flow: str) -> NetModel:
    """The reference net of one flow. An unknown flow is refused, naming it."""
    if flow not in SEQUENCES:
        raise ValueError(f"unknown flow {flow!r}")
    return sequence_net(flow, SEQUENCES[flow])


__all__ = ["FLOWS", "SEQUENCES", "NetModel", "flow_net", "sequence_net"]
