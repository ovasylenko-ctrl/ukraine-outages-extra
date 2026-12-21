"""Every version of every day's schedule, append-only.

    history/log/<region>/<YYYY-MM>.jsonl      one line per new version of a day
    history/raw/<region>/<YYYY-MM-DD>/<HHMMSS>/<name>.gz   the text responses it came from

A line is appended only when a day's groups or unknown groups differ from the last line for
that day. Raw text is saved once per fetch that produced a new version. Images are not kept:
the log records their URL and SHA-256.
"""

from __future__ import annotations

import gzip
import json
import re
from datetime import date, datetime
from pathlib import Path

from ..model import DaySchedule, cells_text, group_key
from ..sources.base import Result

_SAFE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,80}")


def _state(schedule: DaySchedule) -> dict:
    return {
        "groups": {g: cells_text(schedule.groups[g]) for g in schedule.sorted_groups()},
        "unknown": sorted(schedule.unknown, key=group_key),
    }


def _last_states(path: Path) -> dict[str, dict]:
    """The last logged state of each day in one month file."""
    last: dict[str, dict] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entry = json.loads(line)
                last[entry["day"]] = {"groups": entry["groups"], "unknown": entry["unknown"]}
    return last


def record(root: Path, region: str, source: str, result: Result, fetched_at: datetime) -> list[date]:
    """Log the days whose schedule changed; returns those days."""
    changed: list[date] = []
    raw_dir = None
    for day, schedule in sorted(result.schedules.items()):
        path = root / "log" / region / f"{day:%Y-%m}.jsonl"
        state = _state(schedule)
        if _last_states(path).get(day.isoformat()) == state:
            continue
        if raw_dir is None and result.raw:
            raw_dir = root / "raw" / region / f"{fetched_at:%Y-%m-%d}" / f"{fetched_at:%H%M%S}"
            raw_dir.mkdir(parents=True, exist_ok=True)
            for name, text in result.raw.items():
                if _SAFE_NAME.fullmatch(name):
                    (raw_dir / f"{name}.gz").write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))
        entry = {
            "day": day.isoformat(),
            "fetched_at": fetched_at.isoformat(timespec="seconds"),
            "source": source,
            "source_updated_at": schedule.updated_at.isoformat(timespec="seconds") if schedule.updated_at else None,
            **state,
            "images": result.images,
            "raw": raw_dir.relative_to(root).as_posix() if raw_dir else None,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
        changed.append(day)
    return changed
