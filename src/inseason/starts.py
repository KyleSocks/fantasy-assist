"""Goalie start share that reacts to the last few games.

The season blend (model.py: preseason share and season starts, k =
``start_share_k_games``) is slow to see a 1A/1B shift, a hot backup taking
the net, or a starter coming back. The play-by-play shows who started
every game -- the goalie in net for his team's first shot faced -- so:

  recent share   his starts in his team's last ``recent_games`` games
                 (stored play-by-play) / those games
  start share    (1 - w) x season blend + w x recent share,
                 w = ``recent_weight``, once his team has at least
                 ``min_games`` games stored

``extra["starts_recent"]`` has the window and the share before and after.
``start_share_recent: {recent_weight: 0}`` turns it off.
"""
from __future__ import annotations

import sqlite3

from .gsax import team_abbrevs


def load_starters(conn: sqlite3.Connection, season: int) -> dict[str, list[tuple[str, int, int]]]:
    """{team abbrev: [(game date, game id, starting goalie)], newest first}."""
    try:
        rows = list(conn.execute(
            "SELECT s.game_id, g.game_date, s.team_id, s.goalie, s.period, s.sec, s.shooter"
            " FROM shots s JOIN schedule g ON g.game_id = s.game_id"
            " WHERE g.season_id=? AND g.game_type=2 AND s.period < 5", (season,)))
    except sqlite3.OperationalError:
        return {}
    if not rows:
        return {}
    abbrev = team_abbrevs(conn, ((r[2], r[6]) for r in rows))
    teams_in: dict[int, set] = {}
    for gid, _d, tid, *_ in rows:
        teams_in.setdefault(gid, set()).add(tid)
    first: dict[tuple[int, int], tuple] = {}      # (game, defending team id) -> (per, sec, goalie, date)
    for gid, d, tid, goalie, per, sec, _sh in rows:
        if goalie is None:
            continue
        other = teams_in[gid] - {tid}
        if len(other) != 1:
            continue
        key = (gid, next(iter(other)))
        if key not in first or (per, sec) < first[key][:2]:
            first[key] = (per, sec, goalie, d)
    out: dict[str, list] = {}
    for (gid, tid), (_p, _s, goalie, d) in first.items():
        t = abbrev.get(tid)
        if t:
            out.setdefault(t, []).append((d, gid, goalie))
    for v in out.values():
        v.sort(reverse=True)
    return out


def apply(lines: dict, starters: dict[str, list], cfg: dict) -> None:
    scfg = cfg.get("start_share_recent") or {}
    n = scfg.get("recent_games", 10)
    w = scfg.get("recent_weight", 0.5)
    need = scfg.get("min_games", 5)
    if w <= 0:
        return
    for pid, ln in lines.items():
        if not ln.is_goalie:
            continue
        games = starters.get(ln.team or "", [])[:n]
        if len(games) < need:
            continue
        mine = sum(1 for _d, _g, goalie in games if goalie == pid)
        recent = mine / len(games)
        before = ln.start_share
        ln.start_share = min(1.0, (1 - w) * before + w * recent)
        ln.extra["starts_recent"] = {"games": len(games), "starts": mine, "share": recent,
                                     "before": before, "after": ln.start_share}
