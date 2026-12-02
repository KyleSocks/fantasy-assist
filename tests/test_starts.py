"""Recent goalie starts (src/inseason/starts.py), worked by hand."""
from __future__ import annotations

import sqlite3

import pytest

from src.inseason import starts, xg
from src.inseason.model import Line


def _db(games):
    """``games``: [(game id, date, AAA starter, BBB starter, AAA relief)].
    AAA = team 1, BBB = team 2; each side takes two shots, and the relief
    goalie (if any) faces a later shot."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(xg.SCHEMA)
    conn.execute("CREATE TABLE schedule (game_id INTEGER PRIMARY KEY, season_id INTEGER,"
                 " game_date TEXT, home_abbrev TEXT, away_abbrev TEXT, game_type INTEGER)")
    conn.execute("CREATE TABLE teams (abbrev TEXT PRIMARY KEY, team_id INTEGER)")
    conn.executemany("INSERT INTO teams VALUES (?,?)", [("AAA", 1), ("BBB", 2)])
    rows = []
    for gid, d, a_g, b_g, a_relief in games:
        conn.execute("INSERT INTO schedule VALUES (?, 20262027, ?, 'AAA', 'BBB', 2)", (gid, d))
        # BBB (2) shoots on AAA's goalie; AAA (1) on BBB's
        rows += [(gid, 1, 1, 50, 2, 902, a_g), (gid, 2, 1, 900, 1, 901, b_g),
                 (gid, 3, 2, 30, 2, 902, a_relief or a_g), (gid, 4, 1, 60, 1, 901, b_g)]
    # the earliest shot AAA faces is event 1 (period 1, 50 s); a relief
    # goalie only appears on the period-2 shot
    conn.executemany(f"INSERT INTO shots VALUES ({','.join('?' * 18)})", [
        (gid, ev, per, sec, team, shooter, goalie, "shot-on-goal", "wrist", 0, 0, 20.0, 5.0,
         0, 0, "ev", 0, 0) for gid, ev, per, sec, team, shooter, goalie in rows])
    return conn


def test_starters_by_first_shot_newest_first():
    conn = _db([(1, "2026-11-01", 30, 40, None), (2, "2026-11-03", 31, 40, None),
                (3, "2026-11-05", 30, 41, 31)])
    s = starts.load_starters(conn, 20262027)
    assert [g for _d, _gid, g in s["AAA"]] == [30, 31, 30]     # relief in game 3 doesn't count
    assert [g for _d, _gid, g in s["BBB"]] == [41, 40, 40]


def test_recent_share_mixes_into_start_share():
    """AAA's last 5: goalie 31 started 4. Season blend .7 for goalie 30;
    recent 1/5 = .2; w .5 -> .45. Goalie 31: .3 blend, recent .8 -> .55."""
    games = [(i, f"2026-11-{i:02d}", 30 if i == 1 else 31, 40, None) for i in range(1, 6)]
    conn = _db(games)
    a = Line(30, "A", "G", "AAA", 10, {}, {}, {}, start_share=0.7)
    b = Line(31, "B", "G", "AAA", 10, {}, {}, {}, start_share=0.3)
    lines = {30: a, 31: b}
    cfg = {"start_share_recent": {"recent_games": 10, "recent_weight": 0.5, "min_games": 5}}
    starts.apply(lines, starts.load_starters(conn, 20262027), cfg)
    assert a.start_share == pytest.approx(0.45) and b.start_share == pytest.approx(0.55)
    assert a.extra["starts_recent"] == {"games": 5, "starts": 1, "share": 0.2,
                                        "before": 0.7, "after": pytest.approx(0.45)}
    # too few stored games, or weight 0: untouched
    a2 = Line(30, "A", "G", "AAA", 10, {}, {}, {}, start_share=0.7)
    starts.apply({30: a2}, starts.load_starters(conn, 20262027),
                 {"start_share_recent": {"min_games": 6}})
    assert a2.start_share == 0.7
    starts.apply({30: a2}, starts.load_starters(conn, 20262027),
                 {"start_share_recent": {"recent_weight": 0}})
    assert a2.start_share == 0.7 and "starts_recent" not in a2.extra
