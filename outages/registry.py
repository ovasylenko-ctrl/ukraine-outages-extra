"""Regions we collect, each with its sources in order: the first is the main one, the rest are
fallbacks tried only when the previous one fails."""

from __future__ import annotations

from dataclasses import dataclass

from .sources.base import Source
from .sources.kirovohrad import Kirovohrad
from .sources.mykolaiv import Mykolaiv
from .sources.volyn import Volyn


@dataclass(frozen=True)
class Region:
    slug: str  # file and folder name
    name: str  # English name, as written in the result table
    name_uk: str  # Ukrainian name, as written in the Svitlobot files
    operator: str
    sources: tuple[Source, ...]
    #: The operator posts a schedule only for days it applies: no post for today means no
    #: outages for anyone, written as such. A post that comes later replaces it.
    no_post_means_no_outages: bool = False


REGIONS: tuple[Region, ...] = (
    Region(
        "kirovohrad", "Kirovohrad", "Кіровоградська область", "Kirovohradoblenergo",
        (Kirovohrad("SvitloKropyvnytskyiMisto"), Kirovohrad("SvitloOleksandriyskohoRaionu")),
        no_post_means_no_outages=True,
    ),
    Region("mykolaiv", "Mykolaiv", "Миколаївська область", "Mykolaivoblenergo", (Mykolaiv(),)),
    Region("volyn", "Volyn", "Волинська область", "Volynoblenergo", (Volyn(),)),
)  # fmt: skip

REGIONS_BY_SLUG = {r.slug: r for r in REGIONS}
