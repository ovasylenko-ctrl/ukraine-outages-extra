import json
from datetime import date, datetime

import pytest

from outages import run as runner
from outages.fetch import Fetcher, FetchError
from outages.model import KYIV, MAYBE, OFF, ON, STANDARD_GROUPS, DaySchedule, cells_from_intervals, empty_cells, hour_codes, off_spans
from outages.registry import Region
from outages.sources.base import Result, Source
from outages.store import history, svitlobot, table

DEC21 = date(2026, 12, 21)
NOW = datetime(2026, 12, 21, 11, 17, tzinfo=KYIV)


def test_cells_and_hour_codes():
    # 07:00–10:30 off, 17:30–19:30 off, 21:00–22:00 possible
    cells = cells_from_intervals([(420, 630, OFF), (1050, 1170, OFF), (1260, 1320, MAYBE)])
    codes = hour_codes(cells)
    assert codes[6:11] == [0, 1, 1, 1, 2] and codes[17:20] == [3, 1, 2] and codes[21] == 0
    assert off_spans(cells) == [["07:00", "10:30"], ["17:30", "19:30"]]
    # an interval covering 15 of a cell's 30 minutes counts; 14 does not
    assert hour_codes(cells_from_intervals([(15, 30, OFF)]))[0] == 2
    assert hour_codes(cells_from_intervals([(16, 30, OFF)]))[0] == 0
    # possible never overrides definite
    assert cells_from_intervals([(0, 30, OFF), (0, 60, MAYBE)])[:2] == [OFF, MAYBE]
    with pytest.raises(ValueError):
        hour_codes([ON] * 47)


def test_fetcher_allows_only_source_hosts():
    http = Fetcher(frozenset({"off.energy.mk.ua"}))
    assert http.allowed("https://off.energy.mk.ua/api/x")
    for url in ["http://off.energy.mk.ua/", "https://off.energy.mk.ua:8443/", "https://evil.example/", "file:///etc/passwd"]:
        assert not http.allowed(url)
    with pytest.raises(FetchError):
        http.get("https://evil.example/")


def _schedule(day=DEC21, off=(), unknown=()):
    cells = {g: empty_cells() for g in STANDARD_GROUPS if g not in unknown}
    for group, cell in off:
        cells[group][cell] = OFF
    return DaySchedule(day, NOW, cells, set(unknown))


def test_table_rows(tmp_path):
    assert table.update(tmp_path, "Mykolaiv", {DEC21: _schedule(off=[("1.1", 14), ("1.1", 15), ("1.2", 1)], unknown=["6.2"])}) == 11
    text = (tmp_path / "2026-12.csv").read_text()
    lines = text.splitlines()
    assert lines[0] == "region,group,date," + ",".join(f"h{h:02d}" for h in range(24))
    assert lines[1] == "Mykolaiv,1.1,2026-12-21," + ",".join("1" if h == 7 else "0" for h in range(24))
    assert lines[2].startswith("Mykolaiv,1.2,2026-12-21,3,0,")
    assert not any(",6.2," in line for line in lines)  # unreadable: no row
    # an unchanged schedule rewrites nothing; a change replaces only that row
    assert table.update(tmp_path, "Mykolaiv", {DEC21: _schedule(off=[("1.1", 14), ("1.1", 15), ("1.2", 1)], unknown=["6.2"])}) == 0
    assert table.update(tmp_path, "Mykolaiv", {DEC21: _schedule(off=[("1.2", 1)], unknown=["6.2"])}) == 1


def test_history_logs_only_new_versions(tmp_path):
    result = Result({DEC21: _schedule(off=[("1.1", 3)])}, raw={"active.json": "{}"})
    assert history.record(tmp_path, "mykolaiv", "API", result, NOW) == [DEC21]
    assert history.record(tmp_path, "mykolaiv", "API", result, NOW.replace(hour=12)) == []
    changed = Result({DEC21: _schedule(off=[("1.1", 4)])}, raw={"active.json": "{}"}, images={"https://x/a.png": "ab"})
    assert history.record(tmp_path, "mykolaiv", "API", changed, NOW.replace(hour=13)) == [DEC21]
    lines = (tmp_path / "log/mykolaiv/2026-12.jsonl").read_text().splitlines()
    assert len(lines) == 2
    entry = json.loads(lines[1])
    assert entry["groups"]["1.1"][4] == "1" and entry["images"] == {"https://x/a.png": "ab"}
    assert (tmp_path / entry["raw"] / "active.json.gz").exists()


def test_svitlobot_files(tmp_path):
    entries = svitlobot.export_region(tmp_path, "mykolaiv", "Миколаївська область", {DEC21: _schedule(off=[("1.1", 14), ("1.1", 15)])}, NOW)
    svitlobot.write_index(tmp_path, {"mykolaiv": entries})
    data = json.loads((tmp_path / "mykolaiv/1.1.json").read_text())
    assert data["days"] == [{"date": "2026-12-21", "weekday": "Понеділок", "slots": [0] * 7 + [1] + [0] * 16, "outages": [["07:00", "08:00"]]}]
    index = json.loads((tmp_path / "index.json").read_text())
    assert len(index["groups"]) == 12 and index["groups"][0]["file"] == "mykolaiv/1.1.json"


class _Fake(Source):
    hosts = frozenset()

    def __init__(self, name, outcome):
        self._name, self.outcome = name, outcome

    @property
    def name(self):
        return self._name

    def fetch(self, http, now):
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def test_run_falls_back_and_fills_no_post_days(tmp_path):
    good = Result({DEC21: _schedule(off=[("2.1", 0)])})
    regions = [
        Region("a", "Alpha", "А", "op", (_Fake("main", FetchError("down")), _Fake("backup", good))),
        Region("b", "Beta", "Б", "op", (_Fake("main", Result()),), no_post_means_no_outages=True),
        Region("c", "Gamma", "В", "op", (_Fake("main", RuntimeError("bug")),)),
    ]
    assert runner.run(tmp_path / "history", tmp_path / "data", regions, NOW) == 0
    rows = table.read_month(tmp_path / "history/table/2026-12.csv")
    assert rows[("Alpha", "2.1", "2026-12-21")][0] == 2
    assert all(v == [0] * 24 for k, v in rows.items() if k[0] == "Beta") and len([k for k in rows if k[0] == "Beta"]) == 12
    assert not any(k[0] == "Gamma" for k in rows)
    status = json.loads((tmp_path / "history/status.json").read_text())
    assert status["a"]["source"] == "backup" and "down" in status["a"]["last_error"]
    assert "c" in status and "last_success_at" not in status["c"]
    assert runner.run(tmp_path / "h2", None, regions[2:], NOW) == 1
