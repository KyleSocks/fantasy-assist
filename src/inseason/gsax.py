"""Goalie save % split into the shots his team allows and his own skill.

A goalie's save % is two things: how dangerous the shots he faces are (his
defence, mostly stable) and how many more or fewer of them he stops than
expected (his skill, noisy). Blending raw save % mixes them, so a goalie
behind a team that gives up a lot of high-danger chances reads as a bad
goalie, and one behind a tight defence as a good one.

From every unblocked, non-empty-net shot stored by xg.py (with the goalie
in net), this season:

  his numbers       SOG faced, goals allowed, xGA (xG of every unblocked
                    shot he faced, scaled so the league's xGA = its goals)
  teams             a shot's defending team is the other team in the game;
                    team ids map to abbrevs by the shooters' current teams
  GSAx              xGA - goals allowed; per shot on goal it is exactly his
                    save % minus his expected save % (1 - xGA / SOG)
  team quality      the team's expected save % from here: 1 - (league xGA
                    per SOG x k + team xGA) / (k + team SOG),
                    k = ``goalie_team_xsv_k_shots`` (all the team's goalies)
  history           with past seasons stored (history.py), prior skill =
                    (projection's skill x ``goalie_hist_k_shots`` + past
                    GSAx) / (k + past SOG)
  skill             GSAx per SOG from here: (prior skill x k + GSAx) /
                    (k + SOG), k = ``goalie_gsax_k_shots``; prior skill = his
                    preseason save % minus the goalies' average preseason
                    save % (weighted by shots faced), so it centres on zero
                    even when the projections sit above or below this
                    season's league level
  save %            team quality + skill + (official league save % - play-
                    by-play league save %: the two count shots a little
                    differently); saves and goals against follow from it
                    (model.py: shots against per start x save %)
  shootout          left out (period 5)

``extra["gsax"]`` carries it all, with the plain blended save % it replaced.
Goalies with no stored shots keep the plain blend.
"""
from __future__ import annotations

import sqlite3

import numpy as np

from . import xg as xg_mod


def load(conn: sqlite3.Connection, season: int) -> tuple[dict, dict, dict]:
    """({goalie: totals}, {team abbrev: totals}, league totals); totals =
    {"sog", "ga", "xga"} over this season's stored shots."""
    try:
        c = xg_mod.coefs(conn)
        rows = list(conn.execute(
            "SELECT s.game_id, s.team_id, s.goalie, s.dist, s.angle, s.rebound, s.rush,"
            " s.strength, s.shot_type, s.is_goal, s.kind, s.shooter"
            " FROM shots s JOIN schedule g ON g.game_id = s.game_id"
            " WHERE g.season_id=? AND s.empty_net = 0 AND s.kind != 'blocked-shot'"
            " AND s.dist IS NOT NULL AND s.goalie IS NOT NULL AND s.period < 5", (season,)))
        abbrev = team_abbrevs(conn, ((r[1], r[11]) for r in rows))
    except sqlite3.OperationalError:
        return {}, {}, {}
    if not rows:
        return {}, {}, {}
    rows = [r[:11] for r in rows]
    teams_in: dict[int, set] = {}
    for gid, tid, *_ in rows:
        teams_in.setdefault(gid, set()).add(tid)
    b = np.array([c[n] for n in xg_mod.NAMES])
    X = np.array([xg_mod.features(*r[3:9]) for r in rows])
    p = 1 / (1 + np.exp(-(X @ b)))
    goalies: dict[int, dict] = {}
    teams: dict[str, dict] = {}
    league = {"sog": 0, "ga": 0, "xga": 0.0}

    def add(d, on_goal, goal, x):
        d["sog"] += on_goal
        d["ga"] += goal
        d["xga"] += x

    for (gid, tid, goalie, *_r, goal, kind), x in zip(rows, p):
        on_goal = kind in ("shot-on-goal", "goal")
        x = float(x)
        add(goalies.setdefault(goalie, {"sog": 0, "ga": 0, "xga": 0.0}), on_goal, goal, x)
        add(league, on_goal, goal, x)
        other = teams_in[gid] - {tid}
        if len(other) == 1:
            t = abbrev.get(next(iter(other)))
            if t:
                add(teams.setdefault(t, {"sog": 0, "ga": 0, "xga": 0.0}), on_goal, goal, x)
    # calibrate: league xGA = league goals, so GSAx is measured against
    # the league's actual finishing (the xG fit can run a little high or
    # low on these shots) and stays on the same footing as his preseason
    # save % vs the league's
    c = league["ga"] / league["xga"] if league["xga"] else 1.0
    for d in (*goalies.values(), *teams.values(), league):
        d["xga"] *= c
    league["calibration"] = c
    # the league's official save % (stats API): the scale save % projections
    # and preseason priors are on
    try:
        sv, sa = conn.execute("SELECT SUM(saves), SUM(shots_against) FROM goalie_current"
                              " WHERE season_id=?", (season,)).fetchone()
        if sa:
            league["official_sv"] = sv / sa
    except sqlite3.OperationalError:
        pass
    return goalies, teams, league


def team_abbrevs(conn: sqlite3.Connection, pairs) -> dict[int, str]:
    """{team id: abbrev} from (shooting team id, shooter) pairs: the teams
    table when it has ids, otherwise each id's most common current team
    among its shooters."""
    try:
        known = {t: a for t, a in conn.execute("SELECT team_id, abbrev FROM teams")
                 if t is not None}
    except sqlite3.OperationalError:
        known = {}
    try:
        cur = dict(conn.execute("SELECT player_id, current_team_abbrev FROM players"))
    except sqlite3.OperationalError:
        cur = {}
    votes: dict[int, dict[str, int]] = {}
    for tid, shooter in pairs:
        a = cur.get(shooter)
        if a:
            v = votes.setdefault(tid, {})
            v[a] = v.get(a, 0) + 1
    out = {t: max(v, key=v.get) for t, v in votes.items()}
    out.update(known)
    return out


def split(g: dict, team: dict | None, league: dict, prior_sv: float, cfg: dict,
          hist: dict | None = None) -> dict | None:
    """The save % split for one goalie (module docstring), or None."""
    if not g.get("sog") or not league.get("sog"):
        return None
    k_team = cfg.get("goalie_team_xsv_k_shots", 750)
    k_skill = cfg.get("goalie_gsax_k_shots", 2000)
    lg_sv = 1 - league["ga"] / league["sog"]
    lg_xrate = league["xga"] / league["sog"]
    # play-by-play shots on goal and the official shots-against count a bit
    # differently; projections are on the official scale, so the split is
    # shifted by the league's difference and his preseason skill is
    # measured against the official league save %
    official = league.get("official_sv", lg_sv)
    offset = official - lg_sv
    t = team or {"sog": 0, "xga": 0.0}
    team_xsv = 1 - (lg_xrate * k_team + t["xga"]) / (k_team + t["sog"])
    gsax = g["xga"] - g["ga"]
    # preseason skill: his projection against the goalies' average
    # projection (the projections can sit above or below this season's
    # league level as a group; that level comes from ``official``)
    prior_skill = proj_skill = prior_sv - league.get("prior_mean", official)
    if hist and hist.get("sog"):
        # his past seasons' GSAx per shot (history.py), with
        # ``goalie_hist_k_shots`` of the projection's view mixed in
        kh = cfg.get("goalie_hist_k_shots", 1500)
        prior_skill = (proj_skill * kh + hist["xga"] - hist["ga"]) / (kh + hist["sog"])
    skill = (prior_skill * k_skill + gsax) / (k_skill + g["sog"])
    sv = min(0.95, max(0.85, team_xsv + offset + skill))
    return {"sog": g["sog"], "ga": g["ga"], "xga": g["xga"], "gsax": gsax,
            "sv": 1 - g["ga"] / g["sog"], "xsv": 1 - g["xga"] / g["sog"],
            "team_sog": t["sog"], "team_xsv": team_xsv,
            "league_sv": lg_sv, "league_xsv": 1 - lg_xrate,
            "official_sv": official, "offset": offset,
            "prior_mean": league.get("prior_mean"),
            "prior_skill": prior_skill, "proj_skill": proj_skill,
            "hist": hist if hist and hist.get("sog") else None,
            "skill": skill, "save_pct": sv}


def apply(lines: dict, goalies: dict, teams: dict, league: dict, cfg: dict,
          hist: dict | None = None) -> None:
    """Replace each goalie's blended save % with the split (and redo saves
    and goals against); attach ``extra["gsax"]``."""
    if not cfg.get("goalie_gsax", True):
        return
    # the goalies' average preseason save %, weighted by shots faced
    num = den = 0.0
    for pid, g in goalies.items():
        ln = lines.get(pid)
        if ln is not None and ln.is_goalie and ln.prior.get("save_pct") and g.get("sog"):
            num += ln.prior["save_pct"] * g["sog"]
            den += g["sog"]
    if den:
        league = dict(league, prior_mean=num / den)
    for pid, g in goalies.items():
        ln = lines.get(pid)
        if ln is None or not ln.is_goalie:
            continue
        s = split(g, teams.get(ln.team or ""), league,
                  ln.prior.get("save_pct") or ln.blended.get("save_pct") or 0.9, cfg,
                  (hist or {}).get(pid))
        if s is None:
            continue
        b = ln.blended
        s["blend_save_pct"] = b.get("save_pct")
        ln.extra["gsax"] = s
        b["save_pct"] = s["save_pct"]
        if b.get("shots_against") is not None:
            b["saves"] = b["shots_against"] * b["save_pct"]
            b["goals_against"] = b["shots_against"] * (1 - b["save_pct"])
