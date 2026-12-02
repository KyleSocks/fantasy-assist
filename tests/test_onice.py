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


# ── D without his key forwards ─────────────────────────────────────────

def _d(pid=11, team="COL"):
    return Line(pid, "Dee", "D", team, 20, {}, {"assists": 0.5}, {"assists": 0.5})


def _f(pid=1, team="COL", name="Fwd", pts=0.6):
    return Line(pid, name, "C", team, 20, {}, {}, {"goals": 0.0, "assists": pts})


COLS_ = onice.COLS


def _pairs(together=False):
    """D 11: 36,000 s 5v5 (10 h), 30 xGF. Forward 1: 24,000 s together
    (2/3), 24 xGF -> without him 12,000 s, 6 xGF. Forward 3 (the star by
    points): 12,000 s (1/3), 13 xGF -> without 24,000 s, 17 xGF. Forward 2:
    6,000 s (1/6), below the cut. ``together``: forwards 1 and 3 share a
    line (10,000 s of 3's 12,000)."""
    z = dict.fromkeys(COLS_, 0)
    p = {11: {11: {**z, "sec": 36000, "xgf": 30.0, "xga": 20.0},
              1: {**z, "sec": 24000, "xgf": 24.0, "xga": 12.0},
              3: {**z, "sec": 12000, "xgf": 13.0, "xga": 6.0},
              2: {**z, "sec": 6000, "xgf": 3.0, "xga": 3.0},
              12: {**z, "sec": 30000, "xgf": 25.0, "xga": 18.0}},   # his D partner
         1: {1: {**z, "sec": 40000}, 3: {**z, "sec": 10000 if together else 1000}},
         3: {3: {**z, "sec": 12000}, 1: {**z, "sec": 10000 if together else 1000}}}
    return p


def _lines():
    return {11: _d(), 1: _f(1, name="Wing", pts=0.6), 3: _f(3, name="Star", pts=1.4),
            2: _f(2, name="Other", pts=0.3)}


CFG_S = {"star_min_share": 0.3, "star_k_sec": 1800, "star_cut_top": 2}


def test_with_without_and_key_forwards():
    p = _pairs()
    ww = onice.with_without(p[11][11], p[11][1])
    # all: 30/10 h = 3.0; with: 24/6.667 h = 3.6; without: 6/3.333 h = 1.8
    assert ww["xgf60_all"] == pytest.approx(3.0) and ww["xgf60_with"] == pytest.approx(3.6)
    assert ww["xgf60_without"] == pytest.approx(1.8) and ww["sec_without"] == 12000
    pos = {11: "D", 12: "D", 1: "C", 2: "L", 3: "C"}
    q = {1: 0.6, 3: 1.4, 2: 0.3}
    # the star (more points) first even with less time; partner D and the
    # 1/6 forward left out
    assert onice.key_forwards(11, p[11], pos, 0.3, q) == [(3, pytest.approx(1 / 3)),
                                                          (1, pytest.approx(2 / 3))]
    assert onice.key_forwards(11, p[11], pos, 0.5, q) == [(1, pytest.approx(2 / 3))]


def test_one_key_forward_out():
    """Wing (1) out: f = 1.8/3.0 = .6; 24,000 s with, 12,000 apart -> T =
    24000 x 12000 / 36000 = 8,000; k = 1,800 -> f' = 1 - .4 x 8000/9800 =
    .673469. 5v5 share 6 of 10 = .6. Change = .5 x .6 x -.326531 = -.097959."""
    roles = {1: {"team": "COL", "date": "2026-11-20"},      # missed the 11-24 game
             3: {"team": "COL", "date": "2026-11-24"},
             11: {"team": "COL", "date": "2026-11-24"}}
    lines = _lines()
    onice.apply_star_out(lines, _pairs(), roles, {11: {"assists_5v5": 6}}, CFG_S)
    st = lines[11].extra["stars"]
    assert [s["name"] for s in st] == ["Star", "Wing"] and [s["out"] for s in st] == [False, True]
    cut = lines[11].extra["star_cut"]
    assert cut["out"] == ["Wing"] and cut["factor"] == pytest.approx(0.673469, abs=1e-6)
    assert cut["delta_pg"] == pytest.approx(-0.097959, abs=1e-6)
    assert lines[11].blended["assists"] == pytest.approx(0.402041, abs=1e-6)
    # he's back: splits still there, no cut
    roles[1]["date"] = "2026-11-24"
    lines = _lines()
    onice.apply_star_out(lines, _pairs(), roles, {11: {"assists_5v5": 6}}, CFG_S)
    assert "star_cut" not in lines[11].extra and lines[11].blended["assists"] == 0.5
    # traded away counts as out
    roles[1]["team"] = "SJS"
    lines = _lines()
    onice.apply_star_out(lines, _pairs(), roles, {}, CFG_S)
    assert lines[11].extra["star_cut"]["out"] == ["Wing"]


def test_two_out_separate_lines_multiply_linemates_count_once():
    """Star (3) without: 17 xGF / 24,000 s = 2.55 a 60 -> f = .85; 12,000
    with, 24,000 apart -> T = 8,000 -> f' = 1 - .15 x 8000/9800 = .877551.
    Wing f' = .673469. Separate lines: .673469 x .877551 = .591004. Same
    line: the bigger drop alone, .673469."""
    roles = {1: {"team": "COL", "date": "2026-11-20"}, 3: {"team": "COL", "date": "2026-11-20"},
             11: {"team": "COL", "date": "2026-11-24"}}
    lines = _lines()
    onice.apply_star_out(lines, _pairs(), roles, {}, CFG_S)
    cut = lines[11].extra["star_cut"]
    assert set(cut["out"]) == {"Star", "Wing"}
    assert cut["factor"] == pytest.approx(0.673469 * 0.877551, abs=1e-6)
    lines = _lines()
    onice.apply_star_out(lines, _pairs(together=True), roles, {}, CFG_S)
    assert lines[11].extra["star_cut"]["factor"] == pytest.approx(0.673469, abs=1e-6)


def test_star_load_pairs_from_db():
    conn = _db()
    conn.execute("INSERT INTO schedule VALUES (1, 20262027, '2026-11-01', 'A', 'B', 2)")
    _store_shots(conn, 1)
    onice.store_game(conn, 1, game(), POS)
    p = onice.load_pairs(conn, 20262027)
    assert p[1][1]["sec"] == 980 and p[1][11]["sec"] == 980 and 4 not in p[1]


def test_rank_d_stars_lists_key_forwards(capsys):
    from types import SimpleNamespace
    from src.inseason import rank_d
    lines = _lines()
    onice.apply_star_out(lines, _pairs(), {}, {}, CFG_S)
    ctx = SimpleNamespace(lines=lines, scorer=SimpleNamespace(per_game={11: 4.0}))
    assert rank_d.stars(ctx, 10) == 0
    out = capsys.readouterr().out
    star_row = next(r for r in out.splitlines() if "Star" in r)
    wing_row = next(r for r in out.splitlines() if "Wing" in r)
    assert "Dee" in star_row and "Dee" not in wing_row and " 33%" in star_row
    assert "3.60  1.80" in wing_row and "Other" not in out


def test_rank_forwards_columns(capsys):
    from types import SimpleNamespace
    from src.inseason import rank_d
    ln = Line(5, "Sniper", "C", "EDM", 20, {}, {"goals": 0.6, "shots": 3.0},
              {"goals": 0.45, "shots": 3.2})
    ln.extra["xg"] = {"ixg": 7.0, "goals": 12, "sog": 60, "attempts": 90, "quality": 0.11}
    ctx = SimpleNamespace(lines={5: ln, 11: _d()},
                          scorer=SimpleNamespace(per_game={5: 5.0, 11: 4.0}))
    assert rank_d.forwards(ctx, lambda ln: "", 10) == 0
    out = capsys.readouterr().out
    row = next(r for r in out.splitlines() if "Sniper" in r)
    # 0.60 now, 0.45 projected; 20.0% shooting vs 11.0% from shot quality;
    # 7 ixG / 20 games = .35
    assert "0.60 0.45" in row and "20.0% 11.0%" in row and "0.35 3.20" in row
    assert "Dee" not in out


def test_out_longer_than_stored_games():
    """The star has no stored game at all while his team has some (out for
    longer than the stored window, like MacKinnon): he's out. Same with no
    stored games for anyone (nothing to go on): not out."""
    roles = {1: {"team": "COL", "date": "2026-11-24"}, 11: {"team": "COL", "date": "2026-11-24"}}
    lines = _lines()
    onice.apply_star_out(lines, _pairs(), roles, {}, CFG_S)
    st = {s["name"]: s["out"] for s in lines[11].extra["stars"]}
    assert st == {"Star": True, "Wing": False}
    assert lines[11].extra["star_cut"]["out"] == ["Star"]
    lines = _lines()
    onice.apply_star_out(lines, _pairs(), {}, {}, CFG_S)
    assert "star_cut" not in lines[11].extra
    assert onice.is_out(3, "COL", {}, {"COL": "2026-11-24"}, "SJS") is True


def test_out_when_role_is_only_ice_time_windows():
    """load_roles also makes entries from the ice-time windows (no date,
    no team) for players with no stored game: still out."""
    roles = {3: {"line": None, "pp": None, "mates": [], "games": 0, "change": None,
                 "season_toi": 1200.0},
             1: {"team": "COL", "date": "2026-11-24"}, 11: {"team": "COL", "date": "2026-11-24"}}
    lines = _lines()
    onice.apply_star_out(lines, _pairs(), roles, {}, CFG_S)
    assert lines[11].extra["star_cut"]["out"] == ["Star"]


def test_small_with_sample_counts_less_and_only_top_forwards_cut():
    """Same 1.8 vs 3.0 gap (f = .6) but only 1,200 s together and 34,800
    apart: T = 1200 x 34800 / 36000 = 1,160 -> f' = 1 - .4 x 1160/2960 =
    .843243 (the old apart-only weight would give .6 x ...: 1 - .4 x
    34800/36600 = .619672). And with star_cut_top 1 only the Star counts:
    Wing out -> listed, no cut."""
    ww = {"xgf60_all": 3.0, "xgf60_without": 1.8, "sec_with": 1200, "sec_without": 34800}
    assert onice.regressed_factor(ww, 1800)[1] == pytest.approx(0.843243, abs=1e-6)
    roles = {1: {"team": "COL", "date": "2026-11-20"}, 3: {"team": "COL", "date": "2026-11-24"},
             11: {"team": "COL", "date": "2026-11-24"}}
    lines = _lines()
    onice.apply_star_out(lines, _pairs(), roles, {}, {**CFG_S, "star_cut_top": 1})
    st = {s["name"]: (s["out"], s["counts"]) for s in lines[11].extra["stars"]}
    assert st == {"Star": (False, True), "Wing": (True, False)}
    assert "star_cut" not in lines[11].extra


def test_forwards_get_key_linemates_too():
    """A winger (21) whose centre (3, the star) is out: same split and cut
    as a D; star_forwards false leaves forwards alone."""
    z = dict.fromkeys(COLS_, 0)
    pairs = {21: {21: {**z, "sec": 36000, "xgf": 30.0}, 3: {**z, "sec": 24000, "xgf": 24.0},
                  11: {**z, "sec": 20000, "xgf": 18.0}}}          # a D: not a key forward
    roles = {3: {"team": "COL", "date": "2026-11-20"}, 21: {"team": "COL", "date": "2026-11-24"}}
    w = Line(21, "Winger", "L", "COL", 20, {}, {"assists": 0.5}, {"assists": 0.5})
    lines = {21: w, 3: _f(3, name="Star", pts=1.4), 11: _d()}
    onice.apply_star_out(lines, pairs, roles, {21: {"assists_5v5": 6}}, CFG_S)
    assert [s["name"] for s in w.extra["stars"]] == ["Star"]
    assert w.extra["star_cut"]["factor"] == pytest.approx(0.673469, abs=1e-6)
    w2 = Line(21, "Winger", "L", "COL", 20, {}, {"assists": 0.5}, {"assists": 0.5})
    lines = {21: w2, 3: _f(3, name="Star", pts=1.4), 11: _d()}
    onice.apply_star_out(lines, pairs, roles, {}, {**CFG_S, "star_forwards": False})
    assert "stars" not in w2.extra and w2.blended["assists"] == 0.5


def test_rank_goalies(capsys):
    from types import SimpleNamespace
    from src.inseason import gsax, rank_d
    ln = Line(30, "Goalie", "G", "BBB", 10, {"save_pct": 0.905}, {},
              {"save_pct": 0.901, "shots_against": 28.0}, start_share=0.6)
    gsax.apply({30: ln}, {30: {"sog": 300, "ga": 30, "xga": 36.0}},
               {"BBB": {"sog": 400, "ga": 50, "xga": 48.0}}, {"sog": 1000, "ga": 100, "xga": 95.0},
               {"goalie_team_xsv_k_shots": 1500})
    ctx = SimpleNamespace(lines={30: ln}, scorer=SimpleNamespace(per_game={30: 3.0}))
    assert rank_d.goalies(ctx, 5) == 0
    row = next(r for r in capsys.readouterr().out.splitlines() if "Goalie" in r and "BBB" in r)
    assert "0.900 0.880  +6.0" in row and "0.900  +0.70" in row and "0.907 0.901" in row


def test_linemate_out_never_raises_by_default():
    """'Better without him' (xGF/60 3.6 without vs 3.0 overall): capped at
    1.0, so no positive cut; star_max_factor 1.5 lets it through."""
    ww = {"xgf60_all": 3.0, "xgf60_without": 3.6, "sec_with": 24000, "sec_without": 12000}
    assert onice.regressed_factor(ww, 1800, 1.0)[1] == 1.0
    assert onice.regressed_factor(ww, 1800, 1.5)[1] == pytest.approx(1 + 0.2 * 8000 / 9800)
