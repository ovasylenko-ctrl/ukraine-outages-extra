"""Common schedule model: every source is turned into 48 half-hour cells per group per day.

All times are Kyiv wall-clock time. A cell is ON, OFF or MAYBE ("possible outage"). The hour
codes of the result table come from pairs of cells:

    0 = power on the whole hour       1 = off the whole hour
    2 = off in the first half (:00–:30) 3 = off in the second half (:30–:00)

Only definite outages (OFF) count in hour codes; MAYBE is written as on.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")

ON, OFF, MAYBE = 0, 1, 2
CELLS = 48  # half hours in a day
DAY_MINUTES = 24 * 60

#: Twelve groups 1.1 … 6.2 used by most operators.
STANDARD_GROUPS = tuple(f"{q}.{s}" for q in range(1, 7) for s in (1, 2))


def now_kyiv() -> datetime:
    return datetime.now(KYIV)


def group_key(group: str) -> tuple:
    """Sort key: 1.1 < 1.2 < 2.1 < 10.1; anything odd goes last in text order."""
    parts = group.split(".")
    if all(p.isdigit() for p in parts):
        return (0, *map(int, parts))
    return (1, group)


@dataclass
class DaySchedule:
    """What an operator published for one day.

    ``groups`` maps a group to its 48 cells. ``unknown`` holds groups the schedule mentions but
    whose hours could not be read: they must never be written as "power on".
    """

    day: date
    updated_at: datetime | None = None
    groups: dict[str, list[int]] = field(default_factory=dict)
    unknown: set[str] = field(default_factory=set)

    def sorted_groups(self) -> list[str]:
        return sorted(self.groups, key=group_key)


def empty_cells() -> list[int]:
    return [ON] * CELLS


def cells_from_intervals(intervals: Iterable[tuple[int, int, int]]) -> list[int]:
    """Cells from (start minute, end minute, state) intervals within one day.

    A cell takes an interval's state when the interval covers at least 15 of its 30 minutes.
    OFF wins over MAYBE where both cover a cell.
    """
    cells = empty_cells()
    for start, end, state in intervals:
        start, end = max(0, start), min(DAY_MINUTES, end)
        for i in range(CELLS):
            lo, hi = i * 30, i * 30 + 30
            if min(end, hi) - max(start, lo) >= 15:
                if state == OFF or cells[i] == ON:
                    cells[i] = state
    return cells


def hour_codes(cells: Sequence[int]) -> list[int]:
    """24 hour codes (0–3) from 48 cells; MAYBE counts as on."""
    if len(cells) != CELLS:
        raise ValueError(f"expected {CELLS} cells, got {len(cells)}")
    codes = []
    for h in range(24):
        first, second = cells[2 * h] == OFF, cells[2 * h + 1] == OFF
        codes.append(1 if first and second else 2 if first else 3 if second else 0)
    return codes


def off_spans(cells: Sequence[int]) -> list[list[str]]:
    """[["02:00", "07:30"], ...]: definite outages as HH:MM spans (24:00 is midnight)."""
    spans, start = [], None
    for i, state in enumerate([*cells, ON]):
        if state == OFF and start is None:
            start = i
        elif state != OFF and start is not None:
            spans.append([hhmm(start * 30), hhmm(i * 30)])
            start = None
    return spans


def hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def cells_text(cells: Sequence[int]) -> str:
    """Compact form for storage: 48 characters of 0, 1, 2."""
    return "".join(str(c) for c in cells)
