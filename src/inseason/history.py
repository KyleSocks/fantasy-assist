"""Past seasons' play-by-play (pbp_backfill.py): shooters' finishing talent
and goalies' goals saved above expected.

From every unblocked, non-empty-net, non-shootout shot of the past
``HIST_SEASONS`` seasons stored so far, with xG from the current model and
each season calibrated so its xG adds up to its goals; seasons weighted
``history_weights`` (3/2/1, last season first) so a player in decline is
judged mostly on his recent ones:

  shooters   goals and individual xG -> finishing = (G + k) / (ixG + k),
             k = ``finishing_k_xg``: how much better or worse than the
             shots' quality he converts, shrunk toward 1. Used in xg.apply:
             his xG per shot this season x finishing is the shot-quality
             part of the shooting % the projection starts from
  goalies    shots on goal, goals against and xGA faced -> GSAx history;
             gsax.split mixes it into his preseason skill
"""
from __future__ import annotations

import sqlite3

import numpy as np

from . import xg as xg_mod
from .advanced import HIST_SEASONS, past_seasons


def load(conn: sqlite3.Connection, season: int,
         weights: list[float] | None = None) -> tuple[dict, dict]:
    """({shooter: {"goals", "ixg", "sog"}}, {goalie: {"sog", "ga", "xga"}}),
    each season's numbers weighted by ``weights`` (most recent first,
    scaled so last season counts in full): a player in decline is judged
    mostly on his recent seasons."""
    seasons = past_seasons(season, HIST_SEASONS)
    w = list(weights or [3, 2, 1]) + [0] * HIST_SEASONS
    top = max(w[:HIST_SEASONS]) or 1
    sw = {s: w[i] / top for i, s in enumerate(seasons)}
    try:
        c = xg_mod.coefs(conn)
        rows = list(conn.execute(
            "SELECT h.season_id, s.shooter, s.goalie, s.dist, s.angle, s.rebound, s.rush,"
            " s.strength, s.shot_type, s.is_goal, s.kind"
            " FROM shots s JOIN hist_games h ON h.game_id = s.game_id"
            f" WHERE h.season_id IN ({','.join('?' * len(seasons))})"
            " AND s.empty_net = 0 AND s.kind != 'blocked-shot' AND s.dist IS NOT NULL"
            " AND s.period < 5", seasons))
    except sqlite3.OperationalError:
        return {}, {}
    if not rows:
        return {}, {}
    b = np.array([c[n] for n in xg_mod.NAMES])
    X = np.array([xg_mod.features(*r[3:9]) for r in rows])
    p = 1 / (1 + np.exp(-(X @ b)))
    # per-season calibration: that season's xG adds up to its goals
    xs: dict[int, float] = {}
    gs: dict[int, int] = {}
    for r, x in zip(rows, p):
        xs[r[0]] = xs.get(r[0], 0.0) + float(x)
        gs[r[0]] = gs.get(r[0], 0) + r[9]
    cal = {s: (gs[s] / xs[s] if xs[s] else 1.0) for s in xs}
    shooters: dict[int, dict] = {}
    goalies: dict[int, dict] = {}
    for (s, shooter, goalie, *_f, goal, kind), x in zip(rows, p):
        k = sw[s]
        if not k:
            continue
        x = float(x) * cal[s] * k
        on_goal = kind in ("shot-on-goal", "goal")
        if shooter:
            o = shooters.setdefault(shooter, {"goals": 0.0, "ixg": 0.0, "sog": 0.0})
            o["goals"] += goal * k
            o["ixg"] += x
            o["sog"] += on_goal * k
        if goalie:
            o = goalies.setdefault(goalie, {"sog": 0.0, "ga": 0.0, "xga": 0.0})
            o["sog"] += on_goal * k
            o["ga"] += goal * k
            o["xga"] += x
    return shooters, goalies


def finishing(shooters: dict[int, dict], k: float) -> dict[int, dict]:
    """{pid: {"factor", "goals", "ixg"}}: (G + k) / (ixG + k)."""
    return {pid: {"factor": (o["goals"] + k) / (o["ixg"] + k), "goals": o["goals"],
                  "ixg": o["ixg"]}
            for pid, o in shooters.items() if k > 0}
