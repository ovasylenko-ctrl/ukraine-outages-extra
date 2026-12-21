import io
import json
from datetime import date, datetime
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from outages.fetch import FetchError, FormatError, Response
from outages.model import KYIV, MAYBE, OFF, ON, STANDARD_GROUPS, off_spans
from outages.sources import kirovohrad, mykolaiv, volyn

FIXTURES = Path(__file__).parent / "fixtures"
OCT17, OCT18 = date(2026, 10, 17), date(2026, 10, 18)


def fixture(name: str):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return json.loads(text) if name.endswith(".json") else text


class FakeHttp:
    """Answers GETs from a {url substring: body} map."""

    def __init__(self, routes: dict[str, bytes | str | dict | list]) -> None:
        self.routes = routes
        self.urls: list[str] = []

    def get(self, url, *, headers=None, params=None):
        self.urls.append(url)
        for part, body in self.routes.items():
            if part in url:
                if isinstance(body, (dict, list)):
                    body = json.dumps(body)
                if isinstance(body, str):
                    body = body.encode()
                return Response(url, 200, body)
        raise FetchError(f"GET {url}: HTTP 404")


# ---------------- Mykolaiv ----------------

def mykolaiv_parse(active):
    return mykolaiv.parse(fixture("mykolaiv_queues.json"), fixture("mykolaiv_series.json"), active)


def test_mykolaiv_fixture():
    s = mykolaiv_parse(fixture("mykolaiv_active.json"))[OCT17]
    assert sorted(s.groups) == sorted(STANDARD_GROUPS) and not s.unknown
    cells = s.groups["1.1"]
    # 10:00–10:30 possible, 10:30–12:00 off, 12:00–12:30 possible
    assert cells[20] == MAYBE and cells[21:24] == [OFF, OFF, OFF] and cells[24] == MAYBE
    assert off_spans(cells) == [["10:30", "12:00"]]
    assert mykolaiv_parse([]) == {}


def _active(*cells):
    return [{"from": "2026-10-17T21:00:00.000000Z", "series": [
        {"time_series_id": slot, "outage_queue_id": 14, "type": kind} for slot, kind in cells
    ]}]  # fmt: skip


def test_mykolaiv_possible_outage_gives_way():
    s = mykolaiv_parse(_active((1, "POSSIBLE_OUTAGE"), (1, "ENABLE"), (2, "POSSIBLE_OUTAGE"), (3, "SURE_OFF")))[OCT18]
    assert s.groups["1.1"][:3] == [ON, MAYBE, OFF]


def test_mykolaiv_unknown_type_makes_group_unknown():
    s = mykolaiv_parse(_active((1, "SOMETHING_NEW")))[OCT18]
    assert s.unknown == {"1.1"} and "1.1" not in s.groups and len(s.groups) == 11


@pytest.mark.parametrize("active", [{"a": 1}, ["x"], [{"from": "nonsense", "series": []}]])
def test_mykolaiv_malformed(active):
    with pytest.raises(FormatError):
        mykolaiv_parse(active)


def test_mykolaiv_fetch_keeps_today_and_tomorrow():
    http = FakeHttp({
        "by-type/3": fixture("mykolaiv_queues.json"),
        "time-series": fixture("mykolaiv_series.json"),
        "active": fixture("mykolaiv_active.json"),
    })  # fmt: skip
    result = mykolaiv.Mykolaiv().fetch(http, datetime(2026, 10, 17, 9, tzinfo=KYIV))
    assert list(result.schedules) == [OCT17] and "active.json" in result.raw
    assert mykolaiv.Mykolaiv().fetch(http, datetime(2026, 10, 19, 9, tzinfo=KYIV)).schedules == {}


# ---------------- Kirovohrad ----------------

PUBLISHED = datetime(2026, 10, 17, 9, 52, tzinfo=KYIV)
HEAD = 'За розпорядженням НЕК "Укренерго" 17.10.2026 буде діяти наступний графік:\n'


def test_kirovohrad_fixture():
    schedules, texts = kirovohrad.parse_channel(fixture("kirovohrad_tg.html"))
    assert list(schedules) == [date(2026, 4, 11), date(2026, 4, 13), date(2026, 6, 30), OCT17]
    s = schedules[OCT17]  # eight posts that day: the 18:51 correction wins
    assert s.updated_at == datetime(2026, 10, 17, 18, 51, 24, tzinfo=KYIV)
    assert off_spans(s.groups["1.1"]) == [["12:00", "14:00"], ["20:00", "22:00"]]
    assert off_spans(s.groups["6.1"]) == [["11:00", "12:00"], ["14:30", "16:00"]]
    assert "Черга 1.1" in texts[OCT17]
    june = schedules[date(2026, 6, 30)]  # summer format "17-18"; a forecast in between is skipped
    assert off_spans(june.groups["1.1"]) == [["17:00", "18:00"]] and off_spans(june.groups["1.2"]) == []
    assert not any(OFF in c for c in schedules[date(2026, 4, 13)].groups.values())  # cancelled


def test_kirovohrad_posts():
    s = kirovohrad.parse_post(HEAD + "Черга 1.1: 12:00-14:00\nЧерга 4.1: 22:00-24:00", PUBLISHED)
    assert off_spans(s.groups["1.1"]) == [["12:00", "14:00"]] and off_spans(s.groups["4.1"]) == [["22:00", "24:00"]]
    assert off_spans(s.groups["6.2"]) == [] and len(s.groups) == 12  # left out: no outages
    s = kirovohrad.parse_post(HEAD + "Черга 2.1: з обіду\nЧерга 2.2: 18-16\nЧерга 3.1:\nЧерга 3.2: -", PUBLISHED)
    assert s.unknown == {"2.1", "2.2", "3.1"} and off_spans(s.groups["3.2"]) == []
    assert kirovohrad.parse_post("Штормове попередження\nЧерга 1.1: 10-12", PUBLISHED) is None
    forecast = 'Прогнозовано за розпорядженням НЕК "Укренерго" 17.10.2026 буде діяти\nЧерга 1.1: 16-18'
    assert kirovohrad.parse_post(forecast, PUBLISHED) is None
    assert kirovohrad.parse_post('"Укренерго" 31.02.2026 буде діяти\nЧерга 1.1: 10-12', PUBLISHED) is None
    assert kirovohrad.parse_post(HEAD + "Без черг", PUBLISHED).unknown == set(STANDARD_GROUPS)


def test_kirovohrad_day_first_wording():
    text = 'На 17.10.2026 за розпорядженням НЕК "Укренерго" внесено зміни до графіка станом на 12:32 17.10.2026\nЧерга 5.2: 09:30-11'
    s = kirovohrad.parse_post(text, PUBLISHED)
    assert s.day == OCT17 and off_spans(s.groups["5.2"]) == [["09:30", "11:00"]]


def _channel(*posts):
    items = "".join(
        f'<div class="tgme_widget_message js-widget_message" data-post="Chan/{n}">'
        f'<div class="tgme_widget_message_text js-message_text">{text}</div>'
        f'<a><time datetime="{when}"></time></a></div>'
        for n, when, text in posts
    )
    return f'<section class="tgme_channel_history">{items}</section>'


def test_kirovohrad_fetch_fails_when_today_unreadable():
    post = 'Графік на 17.10.2026 від "Укренерго" (нове формулювання)<br/>Черга 1.1: 10-12'
    http = FakeHttp({"/s/": _channel((5, "2026-10-17T06:00:00+00:00", post))})
    with pytest.raises(FetchError):
        kirovohrad.Kirovohrad("SvitloKropyvnytskyiMisto").fetch(http, datetime(2026, 10, 17, 12, tzinfo=KYIV))


def test_kirovohrad_fetch_and_hostile_pages():
    good = (1, "2026-10-17T06:00:00+00:00", HEAD.replace("\n", "<br/>") + "Черга 1.1: 22:00-24:00")
    http = FakeHttp({"/s/": _channel(good, ("1" * 5000, "2026-10-17T07:00:00+00:00", "x"))})
    result = kirovohrad.Kirovohrad("SvitloKropyvnytskyiMisto").fetch(http, datetime(2026, 10, 17, 12, tzinfo=KYIV))
    assert list(result.schedules) == [OCT17] and list(result.raw) == ["post-2026-10-17.txt"]
    with pytest.raises(FormatError):
        kirovohrad.parse_channel("<html><body>Just a moment...</body></html>")
    with pytest.raises(ValueError):
        kirovohrad.Kirovohrad("../evil")


# ---------------- Volyn ----------------

V_ON, V_OFF = (185, 200, 215), (68, 110, 155)


def volyn_png(off=(), other=(), shift=(0, 0), size=(1750, 2250)) -> bytes:
    """A synthetic image in the operator's layout; ``off``/``other``: (group index, cell 0–47)."""
    dx, dy = shift
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)

    def box(x0, y0, x1, y1, color):
        draw.rectangle((x0 + dx, y0 + dy, x1 - 1 + dx, y1 - 1 + dy), fill=color)

    box(960, 25, 1730, 185, V_OFF)  # summary table above, not part of the grid
    columns = [(176 + 65 * k, 238 + 65 * k) for k in range(24)]
    for half, top in enumerate((350, 1241)):
        for x0, x1 in [(15, 80), (83, 173), *columns]:
            box(x0, top, x1, top + 67, V_OFF)
            box(x0 + 20, top + 20, x1 - 20, top + 40, "white")  # header text
        rows = [(top + 70 + 60 * r, top + 127 + 60 * r) for r in range(12)]
        for q in range(6):
            box(15, rows[2 * q][0], 80, rows[2 * q + 1][1], V_ON)  # merged "Черга" cell
        for r, (y0, y1) in enumerate(rows):
            box(83, y0, 173, y1, V_ON)
            for k, (x0, x1) in enumerate(columns):
                cell = 24 * half + k
                color = V_OFF if (r, cell) in off else (255, 220, 0) if (r, cell) in other else V_ON
                box(x0, y0, x1, y1, color)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


@pytest.mark.parametrize("shift", [(0, 0), (6, -9)])
def test_volyn_image(shift):
    off = {(0, c) for c in range(20, 28)} | {(5, 0), (11, 46), (11, 47)}
    s = volyn.parse_image(volyn_png(off, shift=shift), OCT18)
    assert sorted(s.groups) == sorted(STANDARD_GROUPS) and not s.unknown
    assert off_spans(s.groups["1.1"]) == [["10:00", "14:00"]]  # across both grids
    assert off_spans(s.groups["3.2"]) == [["00:00", "00:30"]]
    assert off_spans(s.groups["6.2"]) == [["23:00", "24:00"]]


def test_volyn_unknown_colour():
    s = volyn.parse_image(volyn_png(other={(2, 30)}), OCT18)
    assert s.unknown == {"2.1"} and len(s.groups) == 11


@pytest.mark.parametrize("png", [b"not a png", volyn_png(size=(1750, 2251))])
def test_volyn_rejects_other_images(png):
    with pytest.raises(FormatError):
        volyn.parse_image(png, OCT18)


def test_volyn_options_and_archive():
    assert volyn.parse_options(fixture("volyn_options.json")) == ["/media/2026/10/6ad3c89bb9049_GPV.png"]
    versions = volyn.parse_archive(fixture("volyn_archive.json"))
    number, day, uploaded = versions["/media/2026/10/6ad3c89bb9049_GPV.png"]
    assert number == 618 and day == OCT18  # shown under the "today" key on 17.10 at 22:12
    with pytest.raises(FormatError):
        volyn.parse_options({"hydra:member": [{"option_key": "pw_gpv_image_today", "value": "https://evil/x.png"}]})


def test_volyn_fetch():
    png = volyn_png({(0, 0)})
    http = FakeHttp({
        "/api/options": fixture("volyn_options.json"),
        "/api/archive_gpv_graphs": fixture("volyn_archive.json"),
        "/media/2026/10/6ad3c89bb9049_GPV.png": png,
    })  # fmt: skip
    result = volyn.Volyn().fetch(http, datetime(2026, 10, 17, 23, tzinfo=KYIV))
    assert list(result.schedules) == [OCT18] and off_spans(result.schedules[OCT18].groups["1.1"]) == [["00:00", "00:30"]]
    assert list(result.images.values())[0] and "options.json" in result.raw
