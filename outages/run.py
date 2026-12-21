"""Collect outage schedules from every region's sources and store them.

    python -m outages --history history                  # result table + version log
    python -m outages --history history --svitlobot data  # also the Svitlobot-format files
    python -m outages --region mykolaiv ...               # only some regions

Exit code 1 when no region could be fetched.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .fetch import Fetcher, FetchError, new_session
from .model import STANDARD_GROUPS, DaySchedule, empty_cells, now_kyiv
from .registry import REGIONS, Region
from .sources.base import Result
from .store import history, svitlobot, table

log = logging.getLogger("outages")


@dataclass
class Outcome:
    source: str | None  # the source that answered, None if none did
    result: Result
    errors: list[str]


def fetch_region(region: Region, now: datetime, session) -> Outcome:
    """The first source with schedules wins; the rest are fallbacks."""
    errors: list[str] = []
    answered: tuple[str, Result] | None = None
    for source in region.sources:
        try:
            result = source.fetch(Fetcher(source.hosts, session), now)
        except FetchError as e:
            errors.append(f"{source.name}: {e}")
            log.warning("%s: %s failed: %s", region.slug, source.name, e)
            continue
        except Exception as e:  # a parser bug in one region must not stop the others
            errors.append(f"{source.name}: crashed: {type(e).__name__}: {e}")
            log.exception("%s: %s crashed", region.slug, source.name)
            continue
        log.info("%s: %s -> %d day(s)", region.slug, source.name, len(result.schedules))
        if result.schedules:
            return Outcome(source.name, result, errors)
        answered = answered or (source.name, result)
    if answered is None:
        return Outcome(None, Result(), errors)
    name, result = answered
    if region.no_post_means_no_outages:
        today = now.date()
        log.info("%s: nothing posted for today, writing it as no outages", region.slug)
        result.schedules = {today: DaySchedule(today, None, {g: empty_cells() for g in STANDARD_GROUPS})}
    return Outcome(name, result, errors)


def run(history_root: Path, svitlobot_out: Path | None, regions: list[Region], now: datetime | None = None) -> int:
    now = now or now_kyiv()
    session = new_session()
    ok = 0
    fresh_index: dict[str, list[dict]] = {}
    status: dict[str, dict] = {}
    status_path = history_root / "status.json"
    old_status = svitlobot.read_json(status_path) or {}

    for region in regions:
        outcome = fetch_region(region, now, session)
        previous = old_status.get(region.slug, {})
        if outcome.source is None:
            status[region.slug] = {**previous, "last_error": "; ".join(outcome.errors), "last_error_at": _ts(now)}
            continue
        ok += 1
        schedules = outcome.result.schedules
        logged = history.record(history_root, region.slug, outcome.source, outcome.result, now)
        rows = table.update(history_root / "table", region.name, schedules)
        log.info("%s: %d new version(s), %d table row(s) changed", region.slug, len(logged), rows)
        if svitlobot_out is not None:
            fresh_index[region.slug] = svitlobot.export_region(svitlobot_out, region.slug, region.name_uk, schedules, now)
        status[region.slug] = {
            "source": outcome.source,
            "last_success_at": _ts(now),
            "days": [d.isoformat() for d in sorted(schedules)],
            "unknown_groups": {d.isoformat(): sorted(s.unknown) for d, s in schedules.items() if s.unknown},
            **({"last_error": "; ".join(outcome.errors), "last_error_at": _ts(now)} if outcome.errors else {}),
        }

    if svitlobot_out is not None and fresh_index:
        svitlobot.write_index(svitlobot_out, fresh_index)
    merged_status = {**old_status, **status}
    if merged_status != old_status:
        history_root.mkdir(parents=True, exist_ok=True)
        status_path.write_text(json.dumps(merged_status, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    log.info("%d of %d regions fetched", ok, len(regions))
    return 0 if ok else 1


def _ts(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--history", type=Path, default=Path("history"), help="result table, version log, raw text")
    parser.add_argument("--svitlobot", type=Path, default=None, help="also write Svitlobot-format files here")
    parser.add_argument("--region", action="append", choices=[r.slug for r in REGIONS], help="only these regions")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    regions = [r for r in REGIONS if not args.region or r.slug in args.region]
    sys.exit(run(args.history, args.svitlobot, regions))
