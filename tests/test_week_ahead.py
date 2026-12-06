"""The week ahead grid (src/inseason/week_ahead.py, GET /week-ahead)."""
import datetime
import json

import pytest

from src.inseason.week_ahead import week_dates
from tests.test_inseason import db  # noqa: F401  (pytest fixture)
from tests.test_inseason_gui_api import _client
from tests.test_inseason_teams import LEAGUE


def at(y, m, d, h):
    return datetime.datetime(y, m, d, h)


@pytest.mark.parametrize("now, which, first, n", [
    (at(2026, 12, 6, 10), "auto", "2026-12-07", 7),   # Sunday: next week
    (at(2026, 12, 5, 21), "auto", "2026-12-07", 7),   # Saturday night: next week
    (at(2026, 12, 5, 10), "auto", "2026-12-05", 2),   # Saturday morning: Sat + Sun
    (at(2026, 12, 2, 22), "this", "2026-12-03", 4),   # Wed night: Thu..Sun
    (at(2026, 12, 2, 10), "next", "2026-12-07", 7),
])
def test_week_dates(now, which, first, n):
    d = week_dates(now.date(), which, 19, now)
    assert d[0] == first and len(d) == n
    assert datetime.date.fromisoformat(d[-1]).weekday() == 6     # always ends Sunday


def test_week_ahead_grid(db, tmp_path, monkeypatch):  # noqa: F811
    """Week of Mon Nov 2: BBB-CCC Nov 2, AAA @ BBB Nov 3, CCC-BBB Nov 4."""
    from src.api import inseason as ins
    c = _client(db, tmp_path, monkeypatch)
    monkeypatch.setattr(ins, "_today", lambda: "2026-11-01")     # a Sunday
    (tmp_path / "league_rosters.json").write_text(json.dumps(dict(LEAGUE, my_team_id=1)))
    (tmp_path / "fa.txt").write_text("Strong Center | BBB | C\n")
    r = c.get("/api/inseason/week-ahead?league=t").json()
    assert r["week"] == "next" and r["dates"][0] == "2026-11-02" and len(r["dates"]) == 7
    n2 = r["nights"][0]
    assert n2["nhl_games"] == 1 and n2["off_night"]
    # each of my players: one cell per date, a game only on his team's nights
    dee = next(p for p in r["mine"] if p["name"] == "Dee Man")          # BBB
    assert [bool(x) for x in dee["cells"][:3]] == [True, True, True]
    assert dee["cells"][1]["opp"] == "AAA" and dee["cells"][1]["home"] is True
    assert dee["games"] == 3 and dee["cells"][0]["state"] in ("start", "bench")
    # team grid: BBB plays 3, back-to-backs Nov 3 and Nov 4
    bbb = next(t for t in r["teams"] if t["team"] == "BBB")
    assert bbb["games"] == 3 and bbb["b2b"] == 2 and r["teams"][0]["team"] == "BBB"
    # the free agent C fills an empty seat: he's a ranked add
    assert [a["name"] for a in r["adds"]] == ["Strong Center"] and r["adds"][0]["gain"] > 0
    s = r["summary"]
    assert s["starts"] == sum(n["starting"] for n in r["nights"])
    assert s["empty"] == sum(sum(n["empty"].values()) for n in r["nights"])
    assert c.get("/api/inseason/week-ahead?league=t&week=bogus").status_code == 422
