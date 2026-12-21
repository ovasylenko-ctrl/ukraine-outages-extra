"""Mykolaivoblenergo: the JSON API at off.energy.mk.ua.

    GET /api/outage-queue/by-type/3  -> [{"id": 14, "name": "1.1"}, ...]   hourly-schedule (ГПВ) queues
    GET /api/schedule/time-series    -> [{"id": 1, "start": "00:00:00", "end": "00:30:00"}, ...]
    GET /api/v2/schedule/active      -> [{"from": "2026-10-16T21:00:00Z", "series": [
                                           {"time_series_id": 22, "outage_queue_id": 14, "type": "OFF"}]}]

One item of ``active`` is one day (``from`` is Kyiv midnight in UTC). Cell types:
``OFF`` and ``SURE_OFF`` are outages; ``PROBABLY_OFF`` and ``POSSIBLE_OUTAGE`` are possible
outages; ``ENABLE`` is power on. ``POSSIBLE_OUTAGE`` (since 17.12.2026) counts only where the
slot has no other cell, as on the operator's site. Queues not in ``by-type/3`` (emergency
schedules and the like) are skipped. A cell of unknown type or slot makes its group unknown.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any

from ..fetch import Fetcher
from ..model import KYIV, MAYBE, OFF, ON, DaySchedule, cells_from_intervals
from .base import Result, Source, fail

BASE_URL = "https://off.energy.mk.ua/api"
MAX_ITEMS = 5000
TYPES = {"OFF": OFF, "SURE_OFF": OFF, "PROBABLY_OFF": MAYBE, "POSSIBLE_OUTAGE": MAYBE, "ENABLE": ON}
WEAK = "POSSIBLE_OUTAGE"
_TIME_RE = re.compile(r"(\d{2}):(\d{2})(?::\d{2})?")
_GROUP_RE = re.compile(r"\d\.\d")


def _list(value: Any, what: str) -> list:
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        fail(f"Mykolaiv: {what} is not a list")
    return value


def _minutes(text: Any) -> int | None:
    m = _TIME_RE.fullmatch(str(text))
    return int(m[1]) * 60 + int(m[2]) if m else None


def parse(queues: Any, series: Any, active: Any) -> dict[date, DaySchedule]:
    groups = {
        q["id"]: q["name"]
        for q in _list(queues, "queues")
        if isinstance(q, dict) and isinstance(q.get("name"), str) and _GROUP_RE.fullmatch(q["name"])
    }
    slots: dict[int, tuple[int, int]] = {}
    for s in _list(series, "time series"):
        if isinstance(s, dict):
            start, end = _minutes(s.get("start")), _minutes(s.get("end"))
            if start is not None and end is not None:
                slots[s.get("id")] = (start, end if end > start else 24 * 60)
    if not groups or not slots:
        fail("Mykolaiv: no queues or time slots")

    names = sorted(set(groups.values()))
    schedules: dict[date, DaySchedule] = {}
    for item in _list(active, "active schedules"):
        if not isinstance(item, dict):
            fail("Mykolaiv: schedule is not an object")
        try:
            day = datetime.fromisoformat(str(item.get("from")).replace("Z", "+00:00")).astimezone(KYIV).date()
        except (ValueError, OverflowError):
            fail("Mykolaiv: schedule has no valid 'from'")
        strong: dict[str, list[tuple[int, int, int]]] = {g: [] for g in names}
        weak: dict[str, list[tuple[int, int, int]]] = {g: [] for g in names}
        taken: set[tuple[str, int]] = set()
        unknown: set[str] = set()
        for cell in _list(item.get("series"), "series"):
            if not isinstance(cell, dict):
                fail("Mykolaiv: series cell is not an object")
            queue_id, slot_id, kind = cell.get("outage_queue_id"), cell.get("time_series_id"), cell.get("type")
            if (group := groups.get(queue_id)) is None:
                continue
            if slot_id not in slots or kind not in TYPES:
                unknown.add(group)
                continue
            start, end = slots[slot_id]
            if kind == WEAK:
                weak[group].append((slot_id, start, end))
            else:
                taken.add((group, slot_id))
                if TYPES[kind] != ON:
                    strong[group].append((start, end, TYPES[kind]))
        schedule = DaySchedule(day, unknown=unknown)
        for g in names:
            if g in unknown:
                continue
            intervals = strong[g] + [(s, e, MAYBE) for slot_id, s, e in weak[g] if (g, slot_id) not in taken]
            schedule.groups[g] = cells_from_intervals(intervals)
        schedules[day] = schedule
    return dict(sorted(schedules.items()))


class Mykolaiv(Source):
    hosts = frozenset({"off.energy.mk.ua"})
    name = "off.energy.mk.ua API"

    def fetch(self, http: Fetcher, now: datetime) -> Result:
        headers = {"Accept": "application/json"}
        queues = http.get(f"{BASE_URL}/outage-queue/by-type/3", headers=headers)
        series = http.get(f"{BASE_URL}/schedule/time-series", headers=headers)
        active = http.get(f"{BASE_URL}/v2/schedule/active", headers=headers)
        schedules = parse(queues.json(), series.json(), active.json())
        today = now.astimezone(KYIV).date()
        schedules = {d: s for d, s in schedules.items() if today <= d <= today + timedelta(days=1)}
        raw = {"active.json": json.dumps(active.json(), ensure_ascii=False, separators=(",", ":"))}
        return Result(schedules, raw)
