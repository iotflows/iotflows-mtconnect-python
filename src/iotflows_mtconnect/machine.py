"""Tracks one MTConnect device: its execution state and the parts it makes."""

from __future__ import annotations

import math
from typing import Dict, Iterable, Optional

from .mtxml import Observation

IGNORED_SUBTYPES = {
    "PartCount": ("TARGET", "REMAINING", "BAD", "ABORTED", "FAILED"),
    "Program": ("ACTIVE", "SCHEDULE"),  # prefer MAIN / no subType
    "ProgramComment": ("ACTIVE",),
}


class Machine:
    def __init__(self, name: str, *, automatic_only: bool = False) -> None:
        self.name = name
        self.automatic_only = automatic_only
        self.data_items: Dict[str, str] = {}  # type -> the dataItemId we follow
        self.execution: Optional[str] = None  # raw MTConnect value, e.g. ACTIVE, READY
        self.mode: Optional[str] = None
        self.part_count: Optional[int] = None
        self.program_name: Optional[str] = None
        self.program_comment: Optional[str] = None

    def select_data_items(self, observations: Iterable[Observation]) -> None:
        """Follow the first data item of each type in a /current snapshot, skipping unwanted subTypes."""
        self.data_items = {}
        for o in observations:
            if o.device != self.name or o.type in self.data_items:
                continue
            if o.sub_type not in IGNORED_SUBTYPES.get(o.type, ()):
                self.data_items[o.type] = o.data_item_id

    @property
    def state(self) -> str:
        """RUNNING, STOPPED or UNKNOWN."""
        if self.execution is None or self.execution == "UNAVAILABLE":
            return "UNKNOWN"
        running = self.execution == "ACTIVE" and (not self.automatic_only or self.mode == "AUTOMATIC")
        return "RUNNING" if running else "STOPPED"

    @property
    def program(self) -> Optional[str]:
        """"program - comment", or None if neither is known."""
        return " - ".join(p for p in (self.program_name, self.program_comment) if p) or None

    def apply(self, o: Observation, live: bool) -> int:
        """Apply one observation and return how many parts it completed.

        `live` is False for /current snapshots, where a PROGRAM_COMPLETED may be old news.
        """
        if self.data_items.get(o.type) != o.data_item_id:
            return 0

        if o.type == "Program":
            self.program_name = o.value
        elif o.type == "ProgramComment":
            self.program_comment = o.value
        elif o.type == "ControllerMode":
            self.mode = o.value
        elif o.type == "Execution":
            # No part counter: a completed program counts as one part
            completed = (
                live
                and "PartCount" not in self.data_items
                and o.value == "PROGRAM_COMPLETED"
                and self.execution != "PROGRAM_COMPLETED"
            )
            self.execution = o.value
            return 1 if completed else 0
        elif o.type == "PartCount":
            count = _integer(o.value)
            if count is None:  # UNAVAILABLE
                return 0
            previous, self.part_count = self.part_count, count
            if previous is None or count == previous:
                return 0
            # Counter went down: it was reset, so everything since the reset is new
            return count - previous if count > previous else count
        return 0


def _integer(value: str) -> Optional[int]:
    try:
        number = float(value)
    except ValueError:
        return None
    return int(number) if math.isfinite(number) and number.is_integer() else None
