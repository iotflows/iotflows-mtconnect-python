"""Minimal MTConnect XML reading, for the few observation types we use."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import List, Optional

TYPES = ("Execution", "ControllerMode", "PartCount", "Program", "ProgramComment")

# Agent query that returns only the data items above
PATH = (
    '//DataItem[@type="EXECUTION" or @type="CONTROLLER_MODE" or @type="PART_COUNT"'
    ' or @type="PROGRAM" or @type="PROGRAM_COMMENT"]'
)


@dataclass(frozen=True)
class Header:
    instance_id: Optional[str]
    next_sequence: int
    last_sequence: int


@dataclass(frozen=True)
class Observation:
    device: Optional[str]
    type: str
    data_item_id: Optional[str]
    sub_type: Optional[str]
    sequence: int
    timestamp: Optional[str]
    value: str


def parse_header(xml: str) -> Optional[Header]:
    """The response header, or None if the response is an MTConnectError (e.g. OUT_OF_RANGE)."""
    root = ET.fromstring(xml)
    header = next((e for e in root.iter() if _name(e) == "Header"), None)
    if _name(root) == "MTConnectError" or header is None:
        return None
    next_sequence = _int(header.get("nextSequence"))
    if not next_sequence:
        return None
    return Header(
        instance_id=header.get("instanceId"),
        next_sequence=next_sequence,
        last_sequence=_int(header.get("lastSequence")),
    )


def parse_observations(xml: str) -> List[Observation]:
    """All observations of TYPES, across devices, in the order they happened."""
    observations = []
    for stream in ET.fromstring(xml).iter():
        if _name(stream) != "DeviceStream":
            continue
        device = stream.get("name")
        for element in stream.iter():
            type_ = _name(element)
            if type_ not in TYPES:
                continue
            observations.append(
                Observation(
                    device=device,
                    type=type_,
                    data_item_id=element.get("dataItemId"),
                    sub_type=element.get("subType"),
                    sequence=_int(element.get("sequence")),
                    timestamp=element.get("timestamp"),
                    value=(element.text or "").strip(),
                )
            )
    return sorted(observations, key=lambda o: o.sequence)


def _name(element: ET.Element) -> str:
    """Tag name without its namespace."""
    return element.tag.rsplit("}", 1)[-1]


def _int(value: Optional[str]) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
