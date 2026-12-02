"""Season-by-season trend (src/inseason/decline.py) and recency-weighted
history (history.py), worked by hand."""
from __future__ import annotations

import sqlite3

import pytest

from src.inseason import decline, history, xg
from src.inseason.model import Line
from tests.test_pbp_history import X20, _db as _pbp_db, pbp, play

CFG = {"trend": {}}


def ln(pid, gp, g, a):
    return Line(pid, "P", "C", "PIT", gp, {}, {"goals": g, "assists": a}, {})


def test_declining_veteran_and_rising_kid():
    """Seasons 23-24 .. 25-26 then this season. Vet (born 1987, 39):
    1.20 -> 1.10 -> .90 -> .60: .90 <= 1.10 x .92 and .60 <= .90 x .92 ->
    declining. Kid (born 2005, 21): .40 -> .50 -> .65 -> .80 -> rising.
    A 39-year-old with one dip only: no flag."""
    past = {1: {20232024: (80, 96), 20242025: (80, 88), 20252026: (80, 72)},
            2: {20232024: (60, 24), 20242025: (80, 40), 20252026: (80, 52)},
            3: {20232024: (80, 80), 20242025: (80, 80), 20252026: (80, 60)}}
    born = {1: "1987-08-07", 2: "2005-06-01", 3: "1987-08-07"}
    lines = {1: ln(1, 25, 0.2, 0.4), 2: ln(2, 25, 0.3, 0.5), 3: ln(3, 25, 0.25, 0.5)}
    decline.apply(lines, past, born, 20262027, "2026-12-02", CFG)
    t1 = lines[1].extra["trend"]
    assert [l for l, _v in t1["series"]] == ["23-24", "24-25", "25-26", "26-27"]
    assert [round(v, 2) for _l, v in t1["series"]] == [1.2, 1.1, 0.9, 0.6]
    assert t1["state"] == "declining" and int(t1["age"]) == 39
    assert lines[2].extra["trend"]["state"] == "rising"
    assert lines[3].extra["trend"]["state"] is None        # 1.0 -> .75 -> .75


def test_trend_needs_games():
    """Under 20 games in a past season or 10 this season: left out."""
    past = {1: {20242025: (15, 20), 20252026: (82, 82)}}
    lines = {1: ln(1, 8, 0.5, 0.5)}
    decline.apply(lines, past, {1: "1990-01-01"}, 20262027, "2026-12-02", CFG)
    assert "trend" not in lines[1].extra                  # one season left


def test_load_from_db():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE skater_seasons (player_id INTEGER, season_id INTEGER,"
                 " gp INTEGER, points INTEGER)")
    conn.execute("CREATE TABLE players (player_id INTEGER, birth_date TEXT)")
    conn.execute("INSERT INTO skater_seasons VALUES (1, 20252026, 80, 72)")
    conn.execute("INSERT INTO skater_seasons VALUES (1, 20202021, 50, 50)")   # too old
    conn.execute("INSERT INTO players VALUES (1, '1987-08-07')")
    past, born = decline.load(conn, 20262027)
    assert past == {1: {20252026: (80, 72)}} and born == {1: "1987-08-07"}


def test_history_weights_recent_seasons_more():
    """Same shooter: last season one 20 ft shot (a goal), two seasons back
    one 20 ft shot (no goal). Weights 3/2/1 -> 1, 2/3. Each season
    calibrates to its own goals: last season x20 -> 1 goal (c = 1/x20);
    the season before has no goals (c = 0). So goals = 1, ixG = 1 x 1 +
    0 x 2/3 = 1; SOG = 1 + 2/3."""
    conn = _pbp_db()
    xg.store_game(conn, 2025021000, pbp(2025021000, [play(1, "goal", 1, 11)]))
    xg.store_game(conn, 2024021000, pbp(2024021000, [play(1, "shot-on-goal", 1, 11)]))
    conn.execute("INSERT INTO hist_games VALUES (2025021000, 20252026, '2026-03-01')")
    conn.execute("INSERT INTO hist_games VALUES (2024021000, 20242025, '2025-03-01')")
    shooters, _ = history.load(conn, 20262027, [3, 2, 1])
    assert shooters[11]["goals"] == pytest.approx(1.0)
    assert shooters[11]["sog"] == pytest.approx(1 + 2 / 3)
    assert shooters[11]["ixg"] == pytest.approx(1.0)
    # equal weights: both seasons in full
    eq, _ = history.load(conn, 20262027, [1, 1, 1])
    assert eq[11]["sog"] == pytest.approx(2.0)
    assert X20 > 0
