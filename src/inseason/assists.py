"""Second-assist luck.

A first assist is usually a real pass into a chance; a second assist is
often two passes back and says much less about the player. Points built on
second assists don't hold up, so a skater's second assists are regressed
toward what his first assists would normally bring:

  counts      first (A1) and second (A2) assists this season, from the
              play-by-play goal events (xg.store_game; games with assist
              data only)
  league      R = league A2 / A1 for his position group (F or D: D get
              more second assists)
  expected    A2' = A1 x (A2 + R x k) / (A1 + k), k = ``a2_k`` first assists
              of league ratio mixed in
  change      (A2' - A2), scaled up to his full season if only some of his
              games have assist data (official assists / play-by-play
              assists), into the assists blend at weight 1 / (K + games),
              K = skater_k_games.assists

``extra["a2"]`` carries the counts and the change. ``a2_k: 0`` turns it off.
"""
from __future__ import annotations

import sqlite3


def load(conn: sqlite3.Connection, season: int) -> dict[int, dict]:
    """{pid: {"a1", "a2"}} over this season's games with assist data."""
    try:
        rows = list(conn.execute(
            "SELECT a.a1, a.a2 FROM goal_assists a JOIN schedule s ON s.game_id = a.game_id"
            " WHERE s.season_id=? AND a.period < 5", (season,)))
    except sqlite3.OperationalError:
        return {}
    out: dict[int, dict] = {}
    for a1, a2 in rows:
        if a1:
            out.setdefault(a1, {"a1": 0, "a2": 0})["a1"] += 1
        if a2:
            out.setdefault(a2, {"a1": 0, "a2": 0})["a2"] += 1
    return out


def league_ratios(counts: dict[int, dict], lines: dict) -> dict[str, float]:
    tot = {"F": [0, 0], "D": [0, 0]}
    for pid, c in counts.items():
        ln = lines.get(pid)
        if ln is None or ln.is_goalie:
            continue
        t = tot["D" if ln.position == "D" else "F"]
        t[0] += c["a1"]
        t[1] += c["a2"]
    return {g: (a2 / a1 if a1 else 0.0) for g, (a1, a2) in tot.items()}


def apply(lines: dict, counts: dict[int, dict], cfg: dict, k_assists: float) -> None:
    k = (cfg.get("advanced") or {}).get("a2_k", 15)
    if not k or not counts:
        return
    ratios = league_ratios(counts, lines)
    for pid, c in counts.items():
        ln = lines.get(pid)
        if ln is None or ln.is_goalie or not ln.gp:
            continue
        a1, a2 = c["a1"], c["a2"]
        if not a1 and not a2:
            continue
        r = ratios["D" if ln.position == "D" else "F"]
        expected = a1 * (a2 + r * k) / (a1 + k)
        official = (ln.observed.get("assists") or 0) * ln.gp
        scale = official / (a1 + a2) if a1 + a2 else 1.0
        change = (expected - a2) * scale
        delta = change / (k_assists + ln.gp)
        ln.extra["a2"] = {"a1": a1, "a2": a2, "league_ratio": r, "expected_a2": expected,
                          "scale": scale, "change": change, "delta_pg": delta}
        ln.blended["assists"] = max(0.0, (ln.blended.get("assists") or 0) + delta)
