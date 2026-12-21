"""Volynoblenergo: a PNG schedule from the inneti API at api-voe-poweron.inneti.net.

    GET /api/options?option_key[]=pw_gpv_image_today&option_key[]=pw_gpv_image_tomorrow
        -> {"hydra:member": [{"option_key": "pw_gpv_image_today", "value": "/media/2026/10/x_GPV.png"}, ...]}
    GET /api/archive_gpv_graphs?dateGraph[after]=2026-10-17
        -> {"hydra:member": [{"id": 618, "dateGraph": "2026-10-18T00:00:00+00:00",
                              "imageUrl": {"contentUrl": "/media/2026/10/x_GPV.png",
                                           "uploadTimestamp": "2026-10-17T19:12:27+00:00"}}]}

The options name the images on show ("" when none). The "today" key can already hold
tomorrow's image late in the evening, so the day comes from the archive entry with the same
path (``dateGraph`` is Kyiv midnight labelled UTC), never from the key.

The PNG is 1750×2250: two grids (00–12 and 12–24), each a header row and 12 rows for groups
1.1–6.2, each row 24 half-hour cells separated by white lines. Light grey-blue (#b9c8d7) is
power on, dark blue (#446e9b) is off. The grid is located from the white lines and checked
against the expected shape and colours before any cell is read; a cell of any other colour
makes its group unknown.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any

from PIL import Image

from ..fetch import Fetcher, FormatError
from ..model import KYIV, OFF, ON, STANDARD_GROUPS, DaySchedule
from .base import Result, Source, fail

BASE_URL = "https://api-voe-poweron.inneti.net"
OPTION_KEYS = ("pw_gpv_image_today", "pw_gpv_image_tomorrow")
OPTIONS_URL = f"{BASE_URL}/api/options?" + "&".join(f"option_key[]={k}" for k in OPTION_KEYS)
ARCHIVE_URL = f"{BASE_URL}/api/archive_gpv_graphs"
HEADERS = {"Accept": "application/ld+json"}
MAX_MEMBERS = 100
MAX_IMAGE_BYTES = 3 * 1024 * 1024
_PATH_RE = re.compile(r"/[A-Za-z0-9_.-][A-Za-z0-9_./-]{0,299}")

SIZE = (1750, 2250)
COLUMNS = 24
ON_COLOR = (185, 200, 215)
OFF_COLOR = (68, 110, 155)
TOLERANCE = 24
INK_LEVEL = 236  # luminance below this is table; above is white page and lines
EDGE = 3  # pixels in from a cell's left edge, clear of centred header text
INSET = 6  # pixels trimmed from each side of a cell before reading its colour

Span = tuple[int, int]


# ---------------- API ----------------

def _members(payload: Any, what: str) -> list:
    members = payload.get("hydra:member") if isinstance(payload, dict) else payload
    if not isinstance(members, list) or len(members) > MAX_MEMBERS:
        fail(f"Volyn: {what} response has no list")
    return members


def parse_options(payload: Any) -> list[str]:
    """Paths of the images on show, today's key first."""
    values = {
        m["option_key"]: m.get("value")
        for m in _members(payload, "options")
        if isinstance(m, dict) and m.get("option_key") in OPTION_KEYS
    }
    if not values:
        fail("Volyn: no schedule image options")
    paths = []
    for key in OPTION_KEYS:
        value = values.get(key)
        if value in (None, ""):
            continue
        if not isinstance(value, str) or not _PATH_RE.fullmatch(value) or ".." in value:
            fail(f"Volyn: {key} is not a plain path")
        paths.append(value)
    return paths


def _moment(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=KYIV)


def parse_archive(payload: Any) -> dict[str, tuple[int, date, datetime | None]]:
    """Archived images by path: (archive id, day it is for, upload time)."""
    versions = {}
    for m in _members(payload, "archive"):
        if not isinstance(m, dict) or not isinstance(image := m.get("imageUrl"), dict):
            continue
        path, number, graph = image.get("contentUrl"), m.get("id"), _moment(m.get("dateGraph"))
        if not isinstance(path, str) or not isinstance(number, int) or graph is None:
            continue
        # Kyiv midnight, whether labelled UTC (as now) or given in real UTC: the same day in Kyiv.
        uploaded = _moment(image.get("uploadTimestamp"))
        versions[path] = (number, graph.astimezone(KYIV).date(), uploaded and uploaded.astimezone(KYIV))
    return versions


# ---------------- image ----------------

def _runs(flags: Sequence[bool]) -> list[Span]:
    spans, start = [], None
    for i, flag in enumerate([*flags, False]):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            spans.append((start, i))
            start = None
    return spans


def _even(spans: Sequence[Span], what: str) -> None:
    sizes = [b - a for a, b in spans]
    gaps = [spans[i + 1][0] - spans[i][1] for i in range(len(spans) - 1)]
    if min(sizes) < 30 or max(sizes) - min(sizes) > 4 or any(g > 8 for g in gaps):
        fail(f"Volyn: uneven {what} in the schedule grid")


def _near(color: Sequence[int], reference: tuple[int, int, int]) -> bool:
    return all(abs(a - b) <= TOLERANCE for a, b in zip(color[:3], reference))


def decode(png: bytes) -> Image.Image:
    if len(png) > MAX_IMAGE_BYTES or not png.startswith(b"\x89PNG\r\n\x1a\n"):
        fail("Volyn: not a PNG of the expected size")
    try:
        with Image.open(io.BytesIO(png), formats=["PNG"]) as im:
            if im.size != SIZE:
                fail(f"Volyn: image is {im.size[0]}×{im.size[1]}, expected {SIZE[0]}×{SIZE[1]}")
            return im.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise FormatError(f"Volyn: unreadable PNG ({type(e).__name__})") from None


def locate_grid(image: Image.Image) -> tuple[list[Span], list[list[Span]]]:
    """The 24 time columns, and for each half of the day the 12 group rows."""
    width, height = image.size
    ink = image.convert("L").point(lambda v: 1 if v < INK_LEVEL else 0).tobytes()

    counts = [sum(ink[x::width]) for x in range(width)]
    columns = _runs([c > max(counts) // 2 for c in counts])
    if len(columns) != COLUMNS + 2:  # "Черга", "Підчерга", then the time columns
        fail(f"Volyn: expected {COLUMNS + 2} table columns, found {len(columns)}")
    label, columns = columns[1], columns[2:]
    _even(columns, "columns")

    xs = [label[0] + EDGE] + [left + EDGE for left, _ in columns]
    bands = _runs([all(ink[y * width + x] for x in xs) for y in range(height)])
    rows_per_grid = 1 + len(STANDARD_GROUPS)
    if len(bands) != 2 * rows_per_grid:
        fail(f"Volyn: expected two grids of {rows_per_grid} rows, found {len(bands)} rows")
    halves = []
    for grid in (bands[:rows_per_grid], bands[rows_per_grid:]):
        header, rows = grid[0], grid[1:]
        _even(rows, "rows")
        if rows[0][0] - header[1] > 8:
            fail("Volyn: header row is apart from the grid")
        middle = (header[0] + header[1]) // 2
        labels_ok = all(_near(image.getpixel((label[0] + EDGE, (a + b) // 2)), ON_COLOR) for a, b in rows)
        header_ok = all(_near(image.getpixel((left + EDGE, middle)), OFF_COLOR) for left, _ in columns)
        if not (labels_ok and header_ok):
            fail("Volyn: the schedule grid has unexpected colours")
        halves.append(rows)
    return columns, halves


def _cell(image: Image.Image, column: Span, row: Span) -> int | None:
    box = (column[0] + INSET, row[0] + INSET, column[1] - INSET, row[1] - INSET)
    colors = image.crop(box).getcolors(16)
    if not colors:
        return None
    count, color = max(colors)
    if count < 0.9 * (box[2] - box[0]) * (box[3] - box[1]):
        return None
    if _near(color, ON_COLOR):
        return ON
    if _near(color, OFF_COLOR):
        return OFF
    return None


def parse_image(png: bytes, day: date, updated_at: datetime | None = None) -> DaySchedule:
    image = decode(png)
    columns, halves = locate_grid(image)
    schedule = DaySchedule(day, updated_at)
    for i, group in enumerate(STANDARD_GROUPS):
        cells = [_cell(image, column, rows[i]) for rows in halves for column in columns]
        if None in cells:
            schedule.unknown.add(group)
        else:
            schedule.groups[group] = cells
    return schedule


class Volyn(Source):
    hosts = frozenset({"api-voe-poweron.inneti.net"})
    name = "inneti API (PNG)"

    def fetch(self, http: Fetcher, now: datetime) -> Result:
        options = http.get(OPTIONS_URL, headers=HEADERS).json()
        paths = parse_options(options)
        result = Result(raw={"options.json": json.dumps(options, ensure_ascii=False)})
        if not paths:
            return result
        today = now.astimezone(KYIV).date()
        archive = http.get(
            ARCHIVE_URL, params={"dateGraph[after]": (today - timedelta(days=1)).isoformat()}, headers=HEADERS
        ).json()
        result.raw["archive.json"] = json.dumps(archive, ensure_ascii=False)
        versions = parse_archive(archive)

        latest: dict[date, tuple[str, int, datetime | None]] = {}
        for path in paths:
            if (version := versions.get(path)) is None:
                continue  # an older day's image still on show, or not archived yet
            number, day, uploaded = version
            if today <= day <= today + timedelta(days=1) and (day not in latest or latest[day][1] < number):
                latest[day] = (path, number, uploaded)
        for day, (path, _, uploaded) in sorted(latest.items()):
            png = http.get(BASE_URL + path).body
            result.images[BASE_URL + path] = hashlib.sha256(png).hexdigest()
            result.schedules[day] = parse_image(png, day, uploaded)
        return result
