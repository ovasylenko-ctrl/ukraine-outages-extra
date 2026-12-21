"""The result table: one CSV per month, a row per region, group and date, a column per hour.

    region,group,date,h00,...,h23
    Mykolaiv,3.2,2026-12-21,0,0,0,0,0,0,0,1,1,1,3,0,...

Hour codes: 0 on, 1 off the whole hour, 2 off the first half, 3 off the second half.
A row is replaced when the operator changes that day's schedule. Groups that could not be
read get no row (never a row of zeros).
"""

from __future__ import annotations

import csv
import io
from datetime import date
from pathlib import Path

from ..model import DaySchedule, group_key, hour_codes

HOURS = [f"h{h:02d}" for h in range(24)]
HEADER = ["region", "group", "date", *HOURS]

Key = tuple[str, str, str]  # region, group, date


def month_path(root: Path, day: date) -> Path:
    return root / f"{day:%Y-%m}.csv"


def read_month(path: Path) -> dict[Key, list[int]]:
    rows: dict[Key, list[int]] = {}
    if not path.exists():
        return rows
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            rows[(row["region"], row["group"], row["date"])] = [int(row[h]) for h in HOURS]
    return rows


def write_month(path: Path, rows: dict[Key, list[int]]) -> None:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    for key in sorted(rows, key=lambda k: (k[2], k[0], group_key(k[1]))):
        writer.writerow([*key, *rows[key]])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(out.getvalue(), encoding="utf-8")


def update(root: Path, region: str, schedules: dict[date, DaySchedule]) -> int:
    """Write the readable groups of ``schedules``; returns how many rows changed."""
    changed = 0
    by_month: dict[Path, list[DaySchedule]] = {}
    for day, schedule in schedules.items():
        by_month.setdefault(month_path(root, day), []).append(schedule)
    for path, days in by_month.items():
        rows = read_month(path)
        before = dict(rows)
        for schedule in days:
            for group, cells in schedule.groups.items():
                rows[(region, group, schedule.day.isoformat())] = hour_codes(cells)
        if rows != before:
            changed += sum(1 for k, v in rows.items() if before.get(k) != v)
            write_month(path, rows)
    return changed
