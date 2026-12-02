"""Play-by-play backfill, second-assist luck, finishing talent and goalie
GSAx history (pbp_backfill.py, assists.py, history.py), worked by hand."""
from __future__ import annotations

import math
import sqlite3

import pytest

from src.inseason import assists, gsax, history, pbp_backfill, xg
from src.inseason.model import Line

C = dict(xg.DEFAULT)
# play() puts shots 3.5 ft off centre, 20 ft (x 69) or 40 ft (x 49) out
X20 = xg.prob(C, math.hypot(20, 3.5), math.degrees(math.atan(3.5 / 20)), 0, 0, "ev", "wrist")
X40 = xg.prob(C, math.hypot(40, 3.5), math.degrees(math.atan(3.5 / 40)), 0, 0, "ev", "wrist")


def pbp(gid, plays, gtype=2, state="OFF", date="2025-11-01"):
    return {"id": gid, "gameType": gtype, "gameState": state, "gameDate": date,
            "homeTeam": {"id": 1}, "awayTeam": {"id": 2}, "plays": plays}


def play(ev, kind, team, shooter, goalie=30, x=69.0, a1=None, a2=None, per=1, t="05:00"):
    d = {"eventOwnerTeamId": team, "xCoord": x, "yCoord": 3.5, "goalieInNetId": goalie,
         "shotType": "wrist"}
    if kind == "goal":
        d.update(scoringPlayerId=shooter, assist1PlayerId=a1, assist2PlayerId=a2)
    else:
        d["shootingPlayerId"] = shooter
    return {"eventId": ev, "typeDescKey": kind, "periodDescriptor": {"number": per},
            "timeInPeriod": t, "situationCode": "1551", "homeTeamDefendingSide": "left",
            "details": d}


def _db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(xg.SCHEMA)
    conn.execute("CREATE TABLE schedule (game_id INTEGER PRIMARY KEY, season_id INTEGER,"
                 " game_date TEXT, home_abbrev TEXT, away_abbrev TEXT, game_type INTEGER)")
    return conn


def test_parse_assists_and_store():
    g = pbp(7, [play(1, "goal", 1, 11, a1=12, a2=13), play(2, "shot-on-goal", 2, 21),
                play(3, "goal", 2, 21, a1=22)])
    rows = xg.parse_assists(g)
    assert [(r[3], r[4], r[5]) for r in rows] == [(11, 12, 13), (21, 22, None)]
    conn = _db()
    xg.store_game(conn, 7, g)
    assert conn.execute("SELECT COUNT(*) FROM shots WHERE game_id=7").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM goal_assists").fetchone()[0] == 2
    assert conn.execute("SELECT 1 FROM assists_done WHERE game_id=7").fetchone()


class _Fetch:
    def __init__(self, games):
        self.games, self.urls = games, []

    def get_json(self, url):
        gid = int(url.split("/")[-2])
        self.urls.append(gid)
        return self.games.get(gid)


def test_backfill_this_season_first_then_past_newest_first():
    """This season's game 2026020005 has shots but no assists: refetched
    first. Then 2025-26 from its last id down; 2025021312 has no data
    (skipped for good), 2025021311 is stored with its season."""
    conn = _db()
    conn.execute("INSERT INTO schedule VALUES (2026020005, 20262027, '2026-11-01', 'A', 'B', 2)")
    conn.execute("INSERT INTO shots_done VALUES (2026020005)")
    f = _Fetch({2026020005: pbp(2026020005, [play(1, "goal", 1, 11, a1=12)], date="2026-11-01"),
                2025021311: pbp(2025021311, [play(1, "shot-on-goal", 1, 11)], date="2026-04-16")})
    r = pbp_backfill.run(conn, f, 20262027, "2026-12-01", 3)
    assert f.urls == [2026020005, 2025021312, 2025021311]
    assert r["pbp_assist_games"] == 1 and r["pbp_hist_games"] == 1 and r["pbp_skipped"] == 1
    assert conn.execute("SELECT season_id, game_date FROM hist_games").fetchall() == [
        (20252026, "2026-04-16")]
    f.urls.clear()
    pbp_backfill.run(conn, f, 20262027, "2026-12-01", 1)
    assert f.urls == [2025021310]                 # nothing asked twice


def _line(pid, pos, assists_pg, gp=40):
    return Line(pid, "P", pos, "AAA", gp, {}, {"assists": assists_pg}, {"assists": 0.5})


def test_second_assist_luck():
    """F: player 1 10 A1 + 10 A2, player 2 20 + 5 -> league F ratio 15/30
    = .5. k 15. Player 1: A2' = 10 x (10 + 7.5)/25 = 7.0 -> -3 assists,
    / (30 + 40) = -.042857 a game. Player 2: 20 x 12.5/35 = 7.142857 ->
    +2.142857 -> +.030612. D player 3 alone (4 + 8, ratio 2): 4 x 38/19 =
    8 -> no change."""
    lines = {1: _line(1, "C", 0.5), 2: _line(2, "L", 0.625), 3: _line(3, "D", 0.3)}
    counts = {1: {"a1": 10, "a2": 10}, 2: {"a1": 20, "a2": 5}, 3: {"a1": 4, "a2": 8}}
    assists.apply(lines, counts, {"advanced": {"a2_k": 15}}, 30)
    assert lines[1].extra["a2"]["expected_a2"] == pytest.approx(7.0)
    assert lines[1].extra["a2"]["delta_pg"] == pytest.approx(-0.042857, abs=1e-6)
    assert lines[1].blended["assists"] == pytest.approx(0.5 - 0.042857, abs=1e-6)
    assert lines[2].extra["a2"]["delta_pg"] == pytest.approx(0.030612, abs=1e-6)
    assert lines[3].extra["a2"]["change"] == pytest.approx(0.0)


def test_second_assist_scaled_to_full_season():
    """Only half his games have assist data: 5 + 5 of his 20 official ->
    scale 2. F ratio (5 + 0)/(5 + 10) = 1/3; A2' = 5 x (5 + 5)/20 = 2.5
    -> (2.5 - 5) x 2 = -5."""
    lines = {1: _line(1, "C", 0.5), 2: _line(2, "C", 0.5)}
    counts = {1: {"a1": 5, "a2": 5}, 2: {"a1": 10, "a2": 0}}
    assists.apply(lines, counts, {"advanced": {"a2_k": 15}}, 30)
    a = lines[1].extra["a2"]
    assert a["league_ratio"] == pytest.approx(1 / 3) and a["scale"] == pytest.approx(2.0)
    assert a["expected_a2"] == pytest.approx(2.5) and a["change"] == pytest.approx(-5.0)


def test_load_assists_from_db():
    conn = _db()
    conn.execute("INSERT INTO schedule VALUES (7, 20262027, '2026-11-01', 'A', 'B', 2)")
    xg.store_game(conn, 7, pbp(7, [play(1, "goal", 1, 11, a1=12, a2=13),
                                   play(2, "goal", 1, 12, a1=13)]))
    assert assists.load(conn, 20262027) == {12: {"a1": 1, "a2": 0}, 13: {"a1": 1, "a2": 1}}


def test_history_finishing_and_goalie_gsax():
    """2025-26: shooter 11 two shots from 20 ft (one goal), shooter 12 one
    from 40 ft, all on goalie 30. Calibration c = 1 / (2 x20 + x40), so
    league xG = 1 goal. Shooter 11: G 1, ixG 2 x20 c; finishing k 40 =
    41 / (ixG + 40). Goalie: 3 SOG, 1 GA, xGA 1 -> GSAx 0."""
    conn = _db()
    # minutes apart so none count as rebounds
    g = pbp(2025021000, [play(1, "goal", 1, 11, a1=12), play(2, "shot-on-goal", 1, 11, t="08:00"),
                         play(3, "shot-on-goal", 1, 12, x=49.0, t="11:00")])
    xg.store_game(conn, 2025021000, g)
    conn.execute("INSERT INTO hist_games VALUES (2025021000, 20252026, '2026-03-01')")
    shooters, goalies = history.load(conn, 20262027)
    c = 1 / (2 * X20 + X40)
    assert shooters[11]["goals"] == 1 and shooters[11]["ixg"] == pytest.approx(2 * X20 * c)
    assert goalies[30] == {"sog": 3, "ga": 1, "xga": pytest.approx(1.0)}
    fin = history.finishing(shooters, 40)
    assert fin[11]["factor"] == pytest.approx(41 / (2 * X20 * c + 40))
    # a season outside the window isn't used
    conn.execute("UPDATE hist_games SET season_id = 20212022")
    assert history.load(conn, 20262027) == ({}, {})


def test_finishing_scales_shot_quality():
    """xg.apply: quality = ixG / SOG x finishing; prior = (prior SH% x 150
    + quality x SOG)/(150 + SOG). 10 ixG on 100 SOG = .10, finishing 1.2
    -> .12; prior .10: (15 + 12)/250 = .108."""
    ln = Line(1, "P", "C", "AAA", 20, {}, {"goals": 0.5, "shots": 5.0},
              {"goals": 0.5, "shots": 5.0})
    ln.extra["sh_pct"] = {"prior": 0.10}
    xg.apply({1: ln}, {1: {"ixg": 10.0, "goals": 10, "sog": 100, "attempts": 140}},
             {"xg_k_shots": 150}, 375, {1: {"factor": 1.2, "goals": 30, "ixg": 25.0}})
    assert ln.extra["xg"]["quality"] == pytest.approx(0.12)
    assert ln.extra["sh_pct"]["xg_prior"] == pytest.approx(0.108)
    assert ln.extra["xg"]["finishing"]["factor"] == 1.2


def test_goalie_history_into_prior_skill():
    """Projection skill +.005; past seasons 1500 SOG at +15 GSAx (+.01 a
    shot), k 1500: prior skill = (.005 x 1500 + 15)/3000 = .0075."""
    lg = {"sog": 1000, "ga": 100, "xga": 95.0, "prior_mean": 0.900}
    g = {"sog": 300, "ga": 30, "xga": 36.0}
    s = gsax.split(g, None, lg, 0.905, {"goalie_hist_k_shots": 1500},
                   {"sog": 1500, "ga": 135, "xga": 150.0})
    assert s["proj_skill"] == pytest.approx(0.005) and s["prior_skill"] == pytest.approx(0.0075)
    assert gsax.split(g, None, lg, 0.905, {})["prior_skill"] == pytest.approx(0.005)
