"""Plain data structures shared by the scheduling algorithms.

The algorithms never import Flask or SQLAlchemy: the service layer converts database
records into these immutable values, which keeps every algorithm unit-testable and
deterministic.
"""
from dataclasses import dataclass, field
from typing import FrozenSet, Optional, Tuple


@dataclass(frozen=True)
class ExamSpec:
    id: int
    code: str                      # subject code, used for deterministic tie-breaking
    name: str
    duration: int                  # minutes
    students: FrozenSet[int] = field(default_factory=frozenset)
    locked_slot: Optional[int] = None
    subject_id: Optional[int] = None
    department_id: Optional[int] = None


@dataclass(frozen=True)
class SlotSpec:
    id: int
    order: int                     # chronological position (0 = first slot)
    day: int                       # date as an ordinal (date.toordinal())
    start: int                     # minutes after midnight
    end: int

    @property
    def length(self):
        return self.end - self.start


@dataclass(frozen=True)
class RoomSpec:
    id: int
    number: str
    capacity: int                  # physical capacity
    rows: int
    cols: int
    floor: int = 0
    building: str = ""


@dataclass(frozen=True)
class StudentSpec:
    id: int
    usn: str
    group: Tuple[str, str] = ("", "")   # (department code, section) used for branch separation


@dataclass(frozen=True)
class FacultySpec:
    id: int
    code: str
    name: str
    max_duties: int
    active: bool = True
    department_id: Optional[int] = None
    subject_ids: FrozenSet[int] = field(default_factory=frozenset)
