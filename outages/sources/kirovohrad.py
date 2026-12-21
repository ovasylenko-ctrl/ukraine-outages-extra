"""Kirovohradoblenergo: schedule text in its official district Telegram channels.

The operator's site answers only past a Cloudflare challenge, which we do not bypass. All 20
official district channels post the same text, so we read the public web preview
``https://t.me/s/<channel>`` (the latest ~20 posts)::

    Зміни на 18:51 17.10.2026 до графіка погодинних відключень
    За розпорядженням НЕК "Укренерго" 17.10.2026 внесено зміни до графіка погодинних відключень (ГПВ):
    Черга 1.1: 12:00-14:00, 20:00-22:00
    Черга 1.2: -
    Черга 6.1: 16-18

Since December 2026 the day can come first: «На 06.12.2026 за розпорядженням НЕК "Укренерго"
внесено зміни …». Rules:

- Each post is the whole schedule for its day: groups it leaves out have no outages.
- The newest post for a day wins (corrections come several times a day).
- «Черга 1.1: -» is no outages; «Черга 1.1:» with nothing after it is unknown.
- A post that names a day but has no readable «Черга» line makes every group unknown.
- «… застосування графіка … скасовано» means no outages that day.
- Forecasts («Попередній прогноз», «Прогнозовано») are not schedules and are skipped.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from html.parser import HTMLParser

from ..fetch import FetchError, Fetcher
from ..model import KYIV, OFF, STANDARD_GROUPS, DaySchedule, cells_from_intervals, empty_cells
from .base import Result, Source, fail

URL = "https://t.me/s/{channel}"
MAX_POST = 5000
MAX_LEAD = timedelta(days=3)
_CHANNEL_RE = re.compile(r"[A-Za-z0-9_]{5,32}")
_DAY_AFTER_RE = re.compile(
    r"Укренерго\W{0,3}\s{0,3}(\d{2})\.(\d{2})\.(\d{4})\s{1,3}(?:буде|внесено|застосування)", re.IGNORECASE
)
_DAY_BEFORE_RE = re.compile(
    r"(\d{2})\.(\d{2})\.(\d{4})\s{1,3}за\s{1,3}розпорядженням\s{1,3}НЕК\W{0,3}\s{0,3}Укренерго\W{0,3}\s{0,3}"
    r"(?:буде|внесено|застосування)",
    re.IGNORECASE,
)
_CANCELLED_RE = re.compile(r"застосування\s{1,3}графіка[^\n]{0,80}скасовано", re.IGNORECASE)
_FORECAST_RE = re.compile(r"прогноз", re.IGNORECASE)
_GROUP_RE = re.compile(r"\W{0,12}Черга\s{1,3}([1-6])\s{0,2}[./]\s{0,2}([12])(?!\d)\s{0,3}[:–—-]?(.{0,300})$", re.IGNORECASE)
_SPAN_RE = re.compile(r"(?<![\d:])(\d{1,2})(?::(\d{2}))?\s{0,3}[-–—]\s{0,3}(\d{1,2})(?::(\d{2}))?(?![\d:])")
_NONE_RE = re.compile(r"\s{0,3}[-–—]\s{0,3}")


# ---------------- the channel page ----------------

class Post:
    def __init__(self, number: int) -> None:
        self.number = number
        self.text: list[str] = []
        self.published: datetime | None = None


class _ChannelParser(HTMLParser):
    """Posts of a t.me/s/ preview: number, text (one line per <br>) and publication time."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.is_channel = False
        self.posts: list[Post] = []
        self._post: Post | None = None
        self._post_depth = 0
        self._text_depth = 0  # >0 while inside the post's text div
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if "tgme_channel_history" in classes:
            self.is_channel = True
        if tag == "br":
            if self._text_depth:
                self._post.text.append("\n")
            return
        if tag in ("img", "meta", "link", "input", "hr", "source", "wbr"):
            return
        self._depth += 1
        if tag == "div" and "tgme_widget_message" in classes and a.get("data-post"):
            number = (a.get("data-post") or "").rpartition("/")[2]
            if number.isascii() and number.isdigit() and len(number) <= 12:
                self._post, self._post_depth = Post(int(number)), self._depth
                self.posts.append(self._post)
        elif self._post and tag == "div" and "tgme_widget_message_text" in classes and not self._post.text:
            if "js-message_reply_text" not in classes:
                self._text_depth = self._depth
        elif self._post and tag == "time" and self._post.published is None:
            try:
                self._post.published = datetime.fromisoformat(a.get("datetime") or "").astimezone(KYIV)
            except (ValueError, OverflowError):
                pass

    def handle_endtag(self, tag: str) -> None:
        if tag in ("br", "img", "meta", "link", "input", "hr", "source", "wbr"):
            return
        if self._text_depth and self._depth == self._text_depth:
            self._text_depth = 0
        if self._post and self._depth == self._post_depth:
            self._post = None
        self._depth -= 1

    def handle_data(self, data: str) -> None:
        if self._text_depth and self._post:
            self._post.text.append(data)


def read_channel(markup: str) -> list[Post]:
    parser = _ChannelParser()
    parser.feed(markup)
    parser.close()
    if not parser.is_channel:
        fail("Kirovohrad: not a Telegram channel preview")
    return [p for p in parser.posts if p.published and p.text]


# ---------------- one post ----------------

def _cells(text: str) -> list[int] | None:
    """Cells from "16-18", "09:30-10:00, 22:00-24:00" or "-" (none); None if unreadable."""
    if _NONE_RE.fullmatch(text):
        return empty_cells()
    intervals = []
    for h1, m1, h2, m2 in _SPAN_RE.findall(text):
        h1, m1, h2, m2 = int(h1), int(m1 or 0), int(h2), int(m2 or 0)
        if h1 > 24 or h2 > 24 or m1 > 59 or m2 > 59:
            return None
        start, end = h1 * 60 + m1, h2 * 60 + m2
        if end == 0:
            end = 24 * 60
        if start >= end or end > 24 * 60:
            return None
        intervals.append((start, end, OFF))
    if not intervals or _SPAN_RE.sub("", text).strip(" ,;.") != "":
        return None
    return cells_from_intervals(intervals)


def parse_post(text: str, published: datetime) -> DaySchedule | None:
    """The schedule a post announces, or None if it is not a schedule (news, forecasts)."""
    text = text[:MAX_POST]
    m = _DAY_AFTER_RE.search(text) or _DAY_BEFORE_RE.search(text)
    if m is None or _FORECAST_RE.search(text):
        return None
    try:
        day = date(int(m[3]), int(m[2]), int(m[1]))
    except ValueError:
        return None
    if abs(day - published.date()) > MAX_LEAD or day == date.max:
        return None
    schedule = DaySchedule(day, published, {g: empty_cells() for g in STANDARD_GROUPS})
    if _CANCELLED_RE.search(text):
        return schedule
    found = False
    for line in text.split("\n"):
        g = _GROUP_RE.match(line.strip())
        if g is None:
            continue
        found = True
        group = f"{g[1]}.{g[2]}"
        cells = _cells(g[3].strip()) if g[3].strip() else None
        if cells is None:
            schedule.groups.pop(group, None)
            schedule.unknown.add(group)
        else:
            schedule.unknown.discard(group)
            schedule.groups[group] = cells
    if not found:
        schedule.groups.clear()
        schedule.unknown = set(STANDARD_GROUPS)
    return schedule


def parse_channel(markup: str) -> tuple[dict[date, DaySchedule], dict[date, str]]:
    """The newest schedule per day, and the text of the post it came from."""
    newest: dict[date, tuple[int, DaySchedule, str]] = {}
    for post in read_channel(markup):
        text = "".join(post.text)
        schedule = parse_post(text, post.published)
        if schedule and (schedule.day not in newest or newest[schedule.day][0] < post.number):
            newest[schedule.day] = (post.number, schedule, text)
    days = sorted(newest)
    return {d: newest[d][1] for d in days}, {d: newest[d][2] for d in days}


class Kirovohrad(Source):
    hosts = frozenset({"t.me"})

    def __init__(self, channel: str) -> None:
        if not _CHANNEL_RE.fullmatch(channel):
            raise ValueError(f"not a Telegram channel name: {channel!r}")
        self.channel = channel

    @property
    def name(self) -> str:
        return f"Telegram {self.channel}"

    def fetch(self, http: Fetcher, now: datetime) -> Result:
        today = now.astimezone(KYIV).date()
        markup = http.get(URL.format(channel=self.channel)).text()
        schedules, texts = parse_channel(markup)
        keep = [d for d in schedules if today <= d <= today + timedelta(days=1)]
        # Today's schedule is on the page but we could not read it: a new wording. Fail loudly
        # instead of reporting "nothing posted", which would be written as a day without outages.
        if today not in keep and today.strftime("%d.%m.%Y") in markup and "Черга" in markup:
            raise FetchError(f"{self.name}: today's schedule is posted but could not be read")
        return Result(
            {d: schedules[d] for d in keep},
            {f"post-{d.isoformat()}.txt": texts[d] for d in keep},
        )
