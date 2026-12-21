"""What every source adapter provides."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime

from ..fetch import Fetcher, FormatError
from ..model import DaySchedule


@dataclass
class Result:
    """Schedules by day, plus the raw text responses they were read from (kept in history).

    ``raw`` maps a short name (``active.json``, ``post-1234.txt``) to the text. Images are
    never kept; their URL and SHA-256 go into ``images`` instead.
    """

    schedules: dict[date, DaySchedule] = field(default_factory=dict)
    raw: dict[str, str] = field(default_factory=dict)
    images: dict[str, str] = field(default_factory=dict)  # URL -> sha256


class Source(ABC):
    """One place an operator publishes its schedule."""

    #: Hosts this source may contact; the fetcher refuses anything else.
    hosts: frozenset[str] = frozenset()

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def fetch(self, http: Fetcher, now: datetime) -> Result:
        """Today's and tomorrow's schedules. Raises FetchError when the source can't be read."""


def fail(message: str):
    raise FormatError(message)
