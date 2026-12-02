"""Season-by-season scoring trend: who's sliding, who's climbing.

A blended projection moves slowly by design, so a veteran who has dropped
three years running (Crosby, Ovechkin) still carries some of his old self,
and a young player on a steep climb is a little behind. That matters most
for keepers and trades, so it's shown rather than baked in:

  series      points a game in each of the past ``HIST_SEASONS`` seasons
              (skater_seasons, at least ``min_gp`` games) and this season
              so far (at least ``min_gp_now`` games), oldest first
  declining   age >= ``old_age`` and each of the last two steps down by
              at least ``step`` (8%)
  rising      age <= ``young_age`` and each of the last two steps up by
              at least ``step``

``extra["trend"]``: {"series": [(season label, P/GP)], "age", "state"}.
"""
from __future__ import annotations

import datetime
import sqlite3

from .advanced import HIST_SEASONS, past_seasons


def load(conn: sqlite3.Connection, season: int) -> tuple[dict, dict]:
    """({pid: {season: (gp, points)}}, {pid: birth date})."""
    seasons = past_seasons(season, HIST_SEASONS)
    out: dict[int, dict[int, tuple[int, int]]] = {}
    try:
        for pid, s, gp, pts in conn.execute(
                "SELECT player_id, season_id, gp, points FROM skater_seasons"
                f" WHERE season_id IN ({','.join('?' * len(seasons))})", seasons):
            out.setdefault(pid, {})[s] = (gp or 0, pts or 0)
        born = {p: b for p, b in conn.execute(
            "SELECT player_id, birth_date FROM players WHERE birth_date IS NOT NULL")}
    except sqlite3.OperationalError:
        return {}, {}
    return out, born


def age_on(born: str | None, today: str) -> float | None:
    if not born:
        return None
    try:
        b = datetime.date.fromisoformat(born[:10])
        t = datetime.date.fromisoformat(today[:10])
    except ValueError:
        return None
    return (t - b).days / 365.25


def _label(season: int) -> str:
    return f"{str(season // 10000)[2:]}-{str(season % 10000)[2:]}"


def apply(lines: dict, past: dict, born: dict, season: int, today: str, cfg: dict) -> None:
    tcfg = cfg.get("trend") or {}
    min_gp, min_now = tcfg.get("min_gp", 20), tcfg.get("min_gp_now", 10)
    step, old, young = tcfg.get("step", 0.08), tcfg.get("old_age", 30), tcfg.get("young_age", 25)
    seasons = list(reversed(past_seasons(season, HIST_SEASONS)))      # oldest first
    for pid, ln in lines.items():
        if ln.is_goalie:
            continue
        series = []
        for s in seasons:
            gp, pts = (past.get(pid) or {}).get(s, (0, 0))
            if gp >= min_gp:
                series.append((_label(s), pts / gp))
        if ln.gp >= min_now:
            pg = (ln.observed.get("goals") or 0) + (ln.observed.get("assists") or 0)
            series.append((_label(season), pg))
        if len(series) < 2:
            continue
        age = age_on(born.get(pid), today)
        state = None
        if len(series) >= 3:
            a, b, c = (v for _l, v in series[-3:])
            down = a > 0 and b <= a * (1 - step) and c <= b * (1 - step)
            up = a > 0 and b >= a * (1 + step) and c >= b * (1 + step)
            if down and age is not None and age >= old:
                state = "declining"
            elif up and age is not None and age <= young:
                state = "rising"
        ln.extra["trend"] = {"series": series, "age": age, "state": state}
