"""Files in the Svitlobot dataset's shape, read by the Google Apps Script:

    data/index.json              {"groups": [{"region", "region_name", "group", "file", "updated_at"}]}
    data/<region>/<group>.json   {"region", "group", "days": [{"date", "weekday", "slots", "outages"}]}

The same layout and rules as export_missing_regions.py, so switching writers changes nothing
for readers. Slots are the hour codes 0–3; the last KEEP_DAYS days are kept.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from ..model import KYIV, DaySchedule, group_key, hour_codes, off_spans

KEEP_DAYS = 7
WEEKDAYS = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"]
SLOTS = {"0": "світло є", "1": "немає всю годину", "2": "немає перші 30 хв", "3": "немає другі 30 хв"}


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def export_region(out: Path, region: str, region_name: str, schedules: dict[date, DaySchedule], now: datetime) -> list[dict]:
    """Writes one file per group; returns the index entries."""
    today = now.date()
    groups = sorted({g for s in schedules.values() for g in s.groups}, key=group_key)
    entries = []
    for group in groups:
        rel = f"{region}/{group}.json"
        path = out / rel
        old = read_json(path) or {}
        days = {d["date"]: d for d in old.get("days", []) if isinstance(d, dict) and "date" in d}
        changed, source_updated = False, None
        for day, schedule in sorted(schedules.items()):
            if group not in schedule.groups:  # unreadable or not mentioned that day: keep old data
                continue
            cells = schedule.groups[group]
            new_day = {
                "date": day.isoformat(),
                "weekday": WEEKDAYS[day.weekday()],
                "slots": hour_codes(cells),
                "outages": off_spans(cells),
            }
            if days.get(new_day["date"]) != new_day:
                days[new_day["date"]] = new_day
                changed = True
            if schedule.updated_at and (source_updated is None or schedule.updated_at > source_updated):
                source_updated = schedule.updated_at
        cutoff = (today - timedelta(days=KEEP_DAYS)).isoformat()
        kept = [days[d] for d in sorted(days) if d >= cutoff]
        if not kept:
            continue
        data = {
            "region": region,
            "region_name": region_name,
            "group": group,
            "week_start": (today - timedelta(days=today.weekday())).isoformat(),
            "updated_at": now.isoformat(timespec="seconds") if changed else old.get("updated_at"),
            "source_updated_at": (
                source_updated.astimezone(KYIV).isoformat(timespec="seconds") if source_updated else old.get("source_updated_at")
            ),
            "days": kept,
        }
        if data != old:
            write_json(path, data)
        entries.append({"region": region, "region_name": region_name, "group": group, "file": rel, "updated_at": data["updated_at"]})
    return entries


def write_index(out: Path, fresh: dict[str, list[dict]]) -> None:
    """Index of all groups. Regions whose sources were down keep their previous entries."""
    old_index = read_json(out / "index.json") or {}
    entries = {(e["region"], e["group"]): e for e in old_index.get("groups", [])}
    for region, region_entries in fresh.items():
        entries.update({(e["region"], e["group"]): e for e in region_entries})
    index = {
        "source": "https://github.com/ovasylenko-ctrl/ukraine-outages-extra",
        "note": "Schedule data belongs to the distribution system operators",
        "timezone": "Europe/Kyiv",
        "slots": SLOTS,
        "groups": [entries[k] for k in sorted(entries)],
    }
    if index != old_index:
        write_json(out / "index.json", index)
