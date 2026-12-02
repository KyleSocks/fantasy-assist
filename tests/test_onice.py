"""On-ice 5v5 shots / goals / xG (src/inseason/onice.py) and their use in
the on-ice assist adjustment, worked out by hand on the shift-chart fixture
from test_lines_luck (A: line 1 = 1, 2, 3 + pair 11, 12; line 2 = 4, 5, 6 +
pair 13, 14; B the same with 21.. / 31..)."""
from __future__ import annotations

import sqlite3

import pytest

from src.inseason import advanced, onice, xg
from src.inseason.model import Line
from tests.test_lines_luck import POS, game

C = dict(xg.DEFAULT)
X20 = xg.prob(C, 20.0, 10.0, 0, 0, "ev", "wrist")
X40 = xg.prob(C, 40.0, 30.0, 0, 0, "ev", "slap")


def shot(per, t_in, shooter, kind="shot-on-goal", goal=0, dist=20.0, ang=10.0,
         stype="wrist", empty=0, strength="ev"):
    return (per, (per - 1) * 1200 + t_in, shooter, kind, goal, dist, ang, 0, 0,
            strength, stype, empty)


SHOTS = [
    shot(1, 300, 1),                                       # A line 1, on goal
    shot(1, 600, 1, "goal", 1),                            # on the change: line 1 (t-1)
    shot(1, 900, 24, "missed-shot", dist=40.0, ang=30.0, stype="slap"),   # B line 2, unblocked
    shot(1, 950, 4, "blocked-shot", dist=None, ang=None),  # blocked: not counted
    shot(2, 60, 1),                                        # A power play: not 5v5
    shot(2, 700, 4, empty=1),                              # empty net: left out
    shot(2, 700, 999),                                     # shooter not in the chart
]


def test_tally_hand_worked():
    """Line 1 (1, 2, 3, 11, 12) was on for the 300 s shot and the goal at
    600 (credited to the second before: their shift ends at 600, line 2's
    starts there). Line 2 of B (24, 25, 26, 33, 34) missed at 900 against
    A's line 2. Seconds as in test_game_units_hand_worked."""
    r = onice.tally(game(), POS, SHOTS, C)
    sec, sf, ff, gf, xgf, sa, fa, ga, xga = r[(1, 1)]
    assert sec == 980 and (sf, ff, gf) == (2, 2, 1) and xgf == pytest.approx(2 * X20)
    assert (sa, fa, ga, xga) == (0, 0, 0, 0)
    assert r[(1, 11)][:4] == [980, 2, 2, 1] and r[(11, 1)][3] == 1
    # B's pair 1 was on for both A shots
    assert r[(31, 31)][5:8] == [2, 2, 1] and r[(31, 31)][8] == pytest.approx(2 * X20)
    # A line 2 against B's miss: an unblocked attempt, not on goal
    assert r[(4, 4)][5:8] == [0, 1, 0] and r[(4, 4)][8] == pytest.approx(X40)
    assert r[(4, 4)][1:5] == [0, 0, 0, 0]                  # blocked / empty net / PP
    assert (24, 13) not in r                               # opponents aren't mates
    assert r[(24, 26)][2] == 1 and r[(24, 26)][4] == pytest.approx(X40)
    # never on together
    assert (1, 4) not in r


def _db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(xg.SCHEMA)
    conn.execute("CREATE TABLE schedule (game_id INTEGER PRIMARY KEY, season_id INTEGER,"
                 " game_date TEXT, home_abbrev TEXT, away_abbrev TEXT, game_type INTEGER)")
    conn.execute("CREATE TABLE players (player_id INTEGER PRIMARY KEY, position TEXT)")
    conn.executemany("INSERT INTO players VALUES (?,?)", POS.items())
    return conn


def _store_shots(conn, gid):
    conn.executemany(f"INSERT INTO shots VALUES ({','.join('?' * 18)})", [
        (gid, i, s[0], s[1], 1, s[2], None, s[3], s[10], 0, 0, s[5], s[6], s[7], s[8],
         s[9], s[11], s[4]) for i, s in enumerate(SHOTS)])
    conn.execute("INSERT INTO shots_done VALUES (?)", (gid,))


class _Fake:
    def __init__(self):
        self.urls = []

    def get_json(self, url):
        self.urls.append(url)
        return {"data": game()}


def test_store_needs_play_by_play_then_backfills_and_loads():
    conn = _db()
    conn.executemany("INSERT INTO schedule VALUES (?,?,?,?,?,2)", [
        (g, 20262027, f"2026-11-{g:02d}", "A", "B") for g in (1, 2, 3)])
    assert onice.store_game(conn, 1, game(), POS) == 0     # no shots yet
    for g in (1, 2):
        _store_shots(conn, g)
    f = _Fake()
    # games 1 and 2 have play-by-play; 3 doesn't. Newest first.
    assert onice.ingest_onice(conn, f, 20262027, "2026-11-10") == {"onice_games": 2}
    assert [u.rsplit("=", 1)[1] for u in f.urls] == ["2", "1"]
    assert onice.ingest_onice(conn, f, 20262027, "2026-11-10") == {"onice_games": 0}
    t = onice.load_onice(conn, 20262027)
    assert t[1]["sec"] == 1960 and t[1]["sf"] == 4 and t[1]["gf"] == 2
    s = onice.summary(t[1])
    # 4 shots in 1960 s = 7.3469 per 60; no xG against -> 100%
    assert s["sf60"] == pytest.approx(4 / 1960 * 3600) and s["xgf_pct"] == 1.0
    assert s["gf_pct"] == 1.0 and s["minutes"] == pytest.approx(1960 / 60)


CFG = {"onice_shots_per_60": 28, "onice_sh_pct_k_shots": {"F": 1000, "D": 2000},
       "onice_min_tracked_sec": 1200}


def line(pid=1, pos="C"):
    return Line(pid, "P", pos, "AAA", 20, {}, {}, {"goals": 0.3, "assists": 0.5,
                                                   "shots": 2.5, "pp_points": 0.2})


def test_onice_assists_uses_tracked_shots():
    """300 5v5 minutes. Tracked: 70 shots in 7200 s = 35 per 60 -> S = 175
    (league fallback would be 140). Regressed (.08 x 1000 + .12 x 175)/1175
    = .0859574; expected 10 x .0859574/.12 = 7.16312; (7.16312 - 10)/60 =
    -.047281. Under the minimum tracked time, the fallback is used."""
    a = {"gp": 20, "toi_5v5_pg": 900, "onice_sh_pct": 0.12, "assists_5v5": 10}
    o = advanced.onice_assists(line(), a, 0.08, CFG, 40, None, {"sec": 7200, "sf": 70})
    assert o["shots_basis"] == "tracked" and o["shots_per60"] == pytest.approx(35)
    assert o["shots"] == pytest.approx(175)
    assert o["delta_pg"] == pytest.approx(-0.047281, abs=1e-6)
    thin = advanced.onice_assists(line(), a, 0.08, CFG, 40, None, {"sec": 600, "sf": 9})
    assert thin["shots_basis"] == "league" and thin["shots"] == pytest.approx(140)


def test_apply_attaches_onice_xg():
    lines = {1: line(1), 3: Line(3, "G", "G", "AAA", 5, {}, {}, {})}
    tracked = {1: {"sec": 3600, "sf": 30, "ff": 40, "gf": 3, "xgf": 2.5,
                   "sa": 25, "fa": 35, "ga": 2, "xga": 1.5},
               3: {"sec": 3600, "sf": 0, "ff": 0, "gf": 0, "xgf": 0,
                   "sa": 0, "fa": 0, "ga": 0, "xga": 0}}
    advanced.apply(lines, {}, CFG, {}, None, tracked)
    x = lines[1].extra["onice_xg"]
    assert x["xgf60"] == 2.5 and x["xga60"] == 1.5 and x["xgf_pct"] == pytest.approx(2.5 / 4)
    assert "onice_xg" not in lines[3].extra                # goalie


def test_deployment_tallies_inline_when_shots_are_in():
    """Shots run first in the refresh, so a new shift chart is tallied in
    the same fetch; the backfill step then has nothing left to do."""
    from src.inseason import lines
    conn = _db()
    lines.ensure_schema(conn)
    conn.executemany("INSERT INTO schedule VALUES (?,?,?,?,?,2)", [
        (g, 20262027, f"2026-11-{g:02d}", "A", "B") for g in (1, 2)])
    for g in (1, 2):
        _store_shots(conn, g)
    f = _Fake()
    assert lines.ingest_deployment(conn, f, 20262027, "2026-11-05")["onice_inline_games"] == 2
    f.urls.clear()
    assert onice.ingest_onice(conn, f, 20262027, "2026-11-05") == {"onice_games": 0}
    assert f.urls == []
