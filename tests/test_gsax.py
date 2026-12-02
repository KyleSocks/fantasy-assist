"""Goalie save % split (src/inseason/gsax.py), worked by hand."""
from __future__ import annotations

import sqlite3

import pytest

from src.inseason import gsax, xg
from src.inseason.model import Line

LEAGUE = {"sog": 1000, "ga": 100, "xga": 95.0}
TEAM = {"sog": 400, "ga": 50, "xga": 48.0}
G = {"sog": 300, "ga": 30, "xga": 36.0}


def test_split_hand_worked():
    """League .900 save %, .095 xG per SOG. Team allows .12 xG per SOG over
    400, k 1500: expected save % 1 - (.095 x 1500 + 48) / 1900 = .899737.
    Goalie: .900 on shots worth .880 -> GSAx +6; prior .905 = +.005 skill;
    (.005 x 2000 + 6) / 2300 = .0069565. Save % = .906694."""
    s = gsax.split(G, TEAM, LEAGUE, 0.905, {"goalie_team_xsv_k_shots": 1500})
    assert s["gsax"] == 6 and s["sv"] == pytest.approx(0.9) and s["xsv"] == pytest.approx(0.88)
    assert s["team_xsv"] == pytest.approx(0.899737, abs=1e-6)
    assert s["prior_skill"] == pytest.approx(0.005)
    assert s["skill"] == pytest.approx(0.0069565, abs=1e-7)
    assert s["save_pct"] == pytest.approx(0.906694, abs=1e-6)
    assert gsax.split({"sog": 0, "ga": 0, "xga": 0}, TEAM, LEAGUE, 0.9, {}) is None


def test_split_no_team_data_uses_league():
    s = gsax.split(G, None, LEAGUE, 0.900, {"goalie_team_xsv_k_shots": 1500})
    assert s["team_xsv"] == pytest.approx(0.905)


def test_apply_replaces_save_pct_and_redoes_saves_and_ga():
    ln = Line(30, "Goalie", "G", "BBB", 10, {"save_pct": 0.905}, {},
              {"save_pct": 0.901, "shots_against": 28.0, "saves": 25.228, "goals_against": 2.772,
               "wins": 0.5, "shutouts": 0.05})
    lines = {30: ln}
    # the only goalie: his projection is the average, so prior skill 0;
    # skill = 6 / 2300 = .0026087 -> .899737 + .0026087 = .902346
    gsax.apply(lines, {30: G}, {"BBB": TEAM}, LEAGUE, {"goalie_team_xsv_k_shots": 1500})
    b = ln.blended
    assert b["save_pct"] == pytest.approx(0.902346, abs=1e-6)
    assert b["saves"] == pytest.approx(28 * 0.902346, abs=1e-4)
    assert b["goals_against"] == pytest.approx(28 * (1 - 0.902346), abs=1e-4)
    assert ln.extra["gsax"]["blend_save_pct"] == 0.901
    # switched off: untouched
    ln2 = Line(30, "Goalie", "G", "BBB", 10, {"save_pct": 0.905}, {}, {"save_pct": 0.901})
    gsax.apply({30: ln2}, {30: G}, {"BBB": TEAM}, LEAGUE, {"goalie_gsax": False})
    assert ln2.blended["save_pct"] == 0.901 and "gsax" not in ln2.extra


def _db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(xg.SCHEMA)
    conn.execute("CREATE TABLE schedule (game_id INTEGER PRIMARY KEY, season_id INTEGER,"
                 " game_date TEXT, home_abbrev TEXT, away_abbrev TEXT, game_type INTEGER)")
    conn.execute("CREATE TABLE teams (abbrev TEXT PRIMARY KEY, team_id INTEGER)")
    conn.executemany("INSERT INTO teams VALUES (?,?)", [("AAA", 1), ("BBB", 2)])
    conn.execute("INSERT INTO schedule VALUES (7, 20262027, '2026-11-01', 'AAA', 'BBB', 2)")
    return conn


def shot(ev, team, goalie, kind, goal=0, dist=20.0, empty=0):
    # game, event, period, sec, team, shooter, goalie, kind, type, x, y,
    # dist, angle, rebound, rush, strength, empty_net, is_goal
    return (7, ev, 1, 100 + ev, team, 900 + team, goalie, kind, "wrist", 0, 0,
            dist, 10.0, 0, 0, "ev", empty, goal)


def test_load_by_goalie_team_and_league():
    """AAA (1) shoots on BBB's goalie 30: a goal, a save, a miss, a block
    (left out) and an empty-netter (left out). BBB (2) shoots once on
    AAA's goalie 40. xG per unblocked shot = the model's prob."""
    conn = _db()
    conn.executemany(f"INSERT INTO shots VALUES ({','.join('?' * 18)})", [
        shot(1, 1, 30, "goal", 1), shot(2, 1, 30, "shot-on-goal"),
        shot(3, 1, 30, "missed-shot", dist=40.0), shot(4, 1, 30, "blocked-shot"),
        shot(5, 1, 30, "goal", 1, empty=1), shot(6, 2, 40, "shot-on-goal")])
    x20 = xg.prob(dict(xg.DEFAULT), 20.0, 10.0, 0, 0, "ev", "wrist")
    x40 = xg.prob(dict(xg.DEFAULT), 40.0, 10.0, 0, 0, "ev", "wrist")
    goalies, teams, league = gsax.load(conn, 20262027)
    # calibrated: league xGA scaled to league goals (1)
    c = 1 / (3 * x20 + x40)
    assert league["calibration"] == pytest.approx(c) and league["xga"] == pytest.approx(1.0)
    assert goalies[30]["sog"] == 2 and goalies[30]["ga"] == 1
    assert goalies[30]["xga"] == pytest.approx((2 * x20 + x40) * c)
    assert teams["BBB"] == goalies[30] and teams["AAA"]["sog"] == 1
    assert league["sog"] == 3
    assert gsax.load(sqlite3.connect(":memory:"), 20262027) == ({}, {}, {})


def test_team_ids_from_shooters_when_teams_table_has_none():
    """The teams table only has abbrevs (rosters.py): team ids come from the
    shooters' current teams, by majority."""
    conn = _db()
    conn.execute("UPDATE teams SET team_id = NULL")
    conn.execute("CREATE TABLE players (player_id INTEGER PRIMARY KEY, current_team_abbrev TEXT)")
    conn.executemany("INSERT INTO players VALUES (?,?)", [(901, "AAA"), (902, "BBB")])
    conn.executemany(f"INSERT INTO shots VALUES ({','.join('?' * 18)})", [
        shot(1, 1, 30, "goal", 1), shot(2, 1, 30, "shot-on-goal"), shot(6, 2, 40, "shot-on-goal")])
    goalies, teams, league = gsax.load(conn, 20262027)
    assert teams["BBB"]["sog"] == 2 and teams["AAA"]["sog"] == 1


def test_official_scale_offset():
    """Official league save % .910 vs .900 on play-by-play shots: +.010
    offset, and his preseason .905 is -.005 against the official league.
    Team .899737 (as above) + .010 + (-.005 x 2000 + 6)/2300 = -.0017391
    -> .907998."""
    lg = dict(LEAGUE, official_sv=0.910)
    s = gsax.split(G, TEAM, lg, 0.905, {"goalie_team_xsv_k_shots": 1500})
    assert s["offset"] == pytest.approx(0.010) and s["prior_skill"] == pytest.approx(-0.005)
    assert s["skill"] == pytest.approx(-0.0017391, abs=1e-7)
    assert s["save_pct"] == pytest.approx(0.907998, abs=1e-6)


def test_shootout_and_official_league():
    conn = _db()
    conn.execute("CREATE TABLE goalie_current (player_id INTEGER, season_id INTEGER,"
                 " saves INTEGER, shots_against INTEGER)")
    conn.execute("INSERT INTO goalie_current VALUES (30, 20262027, 905, 1000)")
    so = list(shot(9, 1, 30, "goal", 1))
    so[2] = 5                                           # shootout attempt
    conn.executemany(f"INSERT INTO shots VALUES ({','.join('?' * 18)})",
                     [shot(2, 1, 30, "shot-on-goal"), tuple(so)])
    goalies, _, league = gsax.load(conn, 20262027)
    assert goalies[30]["ga"] == 0 and goalies[30]["sog"] == 1
    assert league["official_sv"] == pytest.approx(0.905)


def test_prior_skill_against_average_projection():
    """Two goalies with projections .910 and .900, 300 and 100 shots: mean
    .9075. The .900 goalie's prior skill is -.0075, not -.005 against an
    official .905."""
    a = Line(30, "A", "G", "BBB", 10, {"save_pct": 0.910}, {}, {"save_pct": 0.9, "shots_against": 28})
    b = Line(31, "B", "G", "BBB", 10, {"save_pct": 0.900}, {}, {"save_pct": 0.9, "shots_against": 28})
    lg = dict(LEAGUE, official_sv=0.905)
    gsax.apply({30: a, 31: b}, {30: G, 31: {"sog": 100, "ga": 10, "xga": 10.0}}, {"BBB": TEAM}, lg, {})
    assert b.extra["gsax"]["prior_mean"] == pytest.approx(0.9075)
    assert b.extra["gsax"]["prior_skill"] == pytest.approx(-0.0075)
    assert a.extra["gsax"]["prior_skill"] == pytest.approx(0.0025)
