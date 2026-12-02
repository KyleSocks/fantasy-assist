"""Goalie wins: what his team's goals say he should win, and who's in the
other net.

Wins per start were a plain blend of preseason and actual wins. Actual
wins carry a lot of luck (one-goal games, overtime, shootouts), and the
rate ignored the opponent. Now:

  deserved wins   this season's win chance per start from goals, not
                  results: Pythagorean p = GF^x / (GF^x + GA^x), with
                  GF = his team's goals for a game (opponent_factors' gf,
                  regressed, relative to league) and GA = his own goals
                  against a start (relative to the league's per start);
                  x = ``goalie_wins.pyth_exp``
  wins / start    blend(preseason, p x starts, starts, goalie_k_starts.wins):
                  the actual-wins total replaced by the deserved one
  each game       x p(his team vs this opponent) / p(his team vs an average
                  one), each from the teams' gf / ga factors (expected_line);
                  clamped to [``min_factor``, ``max_factor``]

``extra["wins"]`` has actual and deserved wins and the rate before and
after; ``extra["wins_opp"]`` his team's factors for the per-game step.
``goalie_wins.pyth: false`` keeps the plain blend; ``opponent: false``
skips the per-game step.
"""
from __future__ import annotations

from .model import blend


def pyth(gf: float, ga: float, x: float) -> float:
    if gf <= 0 and ga <= 0:
        return 0.5
    return gf ** x / (gf ** x + ga ** x)


def apply(lines: dict, goalies: dict[int, dict], factors: dict[str, dict], cfg: dict) -> None:
    wcfg = cfg.get("goalie_wins") or {}
    x = wcfg.get("pyth_exp", 2.0)
    k = (cfg.get("goalie_k_starts") or {}).get("wins", 20)
    gs_all = sum((r.get("games_started") or 0) for r in goalies.values())
    ga_all = sum((r.get("goals_against") or 0) for r in goalies.values())
    lg_ga = ga_all / gs_all if gs_all else None
    for pid, ln in lines.items():
        if not ln.is_goalie:
            continue
        tf = factors.get(ln.team or "")
        if tf and wcfg.get("opponent", True):
            ln.extra["wins_opp"] = {"team": tf, "x": x,
                                    "lo": wcfg.get("min_factor", 0.6),
                                    "hi": wcfg.get("max_factor", 1.4)}
        if not wcfg.get("pyth", True) or not tf or not lg_ga:
            continue
        r = goalies.get(pid) or {}
        gs = r.get("games_started") or 0
        if not gs:
            continue
        ga_rel = (r.get("goals_against") or 0) / gs / lg_ga
        p = pyth(tf["gf"], ga_rel, x)
        before = ln.blended.get("wins")
        after = blend(ln.prior.get("wins", before or 0.0), p * gs, gs, k)
        ln.extra["wins"] = {"actual": r.get("wins") or 0, "starts": gs, "deserved": p * gs,
                            "p": p, "team_gf": tf["gf"], "ga_rel": ga_rel,
                            "before": before, "after": after}
        ln.blended["wins"] = after


def opponent_factor(w: dict | None, opp: dict | None) -> float:
    """p(his team vs opp) / p(his team vs an average team), clamped;
    ``w`` = extra["wins_opp"]."""
    if not w or not opp:
        return 1.0
    team, x = w["team"], w["x"]
    vs = pyth(team["gf"] * opp["ga"], opp["gf"] * team["ga"], x)
    avg = pyth(team["gf"], team["ga"], x)
    f = vs / avg if avg > 0 else 1.0
    return min(w["hi"], max(w["lo"], f))
