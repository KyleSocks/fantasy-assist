"""Game-by-game stats for one player this season, and weekly totals.

Fetched on demand from api-web: the player's game log
(/v1/player/{id}/game-log/{season}/2) gives G, A, SOG, PPP, SHP and TOI
(goalies: starts, decision, SA, GA, shutouts); hits and blocks come from
each game's boxscore. Regular season only.

The stats REST per-game reports used before stopped accepting a playerId
filter in Dec 2026 (400 "Unsupported request (GAME_OR_PLAYER_ID)").
"""
from __future__ import annotations

import datetime

LOG_URL = "https://api-web.nhle.com/v1/player/{pid}/game-log/{season}/2"
BOX_URL = "https://api-web.nhle.com/v1/gamecenter/{gid}/boxscore"

SKATER_FIELDS = {"goals": "goals", "assists": "assists", "shots": "shots",
                 "pp_points": "powerPlayPoints",
                 "sh_points": "shorthandedPoints"}
REALTIME_FIELDS = {"hits": "hits", "blocks": "blockedShots"}
GOALIE_FIELDS = ("games_started", "wins", "saves", "shots_against",
                 "goals_against", "shutouts")

# Finished games never change: gameId -> {playerId: {hits, blocks}}.
_BOX_CACHE: dict[int, dict[int, dict]] = {}


def _toi_sec(toi) -> float | None:
    if not toi or ":" not in str(toi):
        return None
    m, s = str(toi).split(":", 1)
    return float(int(m) * 60 + int(s))


def _game(row: dict) -> dict:
    return {"game_id": row.get("gameId"),
            "date": str(row.get("gameDate") or "")[:10],
            "opp": row.get("opponentAbbrev"),
            "home": row.get("homeRoadFlag") == "H",
            "toi": _toi_sec(row.get("toi"))}


def _box_lines(fetcher, gid: int) -> dict[int, dict]:
    if gid in _BOX_CACHE:
        return _BOX_CACHE[gid]
    try:
        box = fetcher.get_json(BOX_URL.format(gid=gid))
    except Exception:                       # chart still draws without them
        return {}
    out: dict[int, dict] = {}
    for side in (box.get("playerByGameStats") or {}).values():
        for group in ("forwards", "defense"):
            for p in side.get(group) or []:
                out[p.get("playerId")] = {
                    k: float(p.get(f) or 0) for k, f in REALTIME_FIELDS.items()}
    if box.get("gameState") in ("OFF", "FINAL"):
        _BOX_CACHE[gid] = out
    return out


def _goalie_stats(r: dict) -> dict[str, float]:
    sa = float(r.get("shotsAgainst") or 0)
    ga = float(r.get("goalsAgainst") or 0)
    return {"games_started": float(r.get("gamesStarted") or 0),
            "wins": 1.0 if r.get("decision") == "W" else 0.0,
            "saves": sa - ga, "shots_against": sa, "goals_against": ga,
            "shutouts": float(r.get("shutouts") or 0)}


def fetch_games(fetcher, pid: int, season: int, goalie: bool) -> list[dict]:
    """[{game_id, date, opp, home, toi, stats: {...}}] oldest first."""
    body = fetcher.get_json(LOG_URL.format(pid=int(pid), season=season))
    rows = (body or {}).get("gameLog") or []
    games = []
    for r in rows:
        if goalie:
            stats = _goalie_stats(r)
        else:
            stats = {k: float(r.get(f) or 0) for k, f in SKATER_FIELDS.items()}
            extra = _box_lines(fetcher, r.get("gameId")).get(int(pid), {})
            stats.update({k: float(extra.get(k) or 0) for k in REALTIME_FIELDS})
        games.append(dict(_game(r), stats=stats))
    return sorted((g for g in games if g["date"]), key=lambda g: g["date"])


def scoring_stats(stats: dict[str, float], goalie: bool) -> dict[str, float]:
    """A game's stats in the shape the scorer takes (goalies: save %)."""
    if not goalie:
        return stats
    sa = stats.get("shots_against", 0.0)
    return dict(stats, save_pct=stats.get("saves", 0.0) / sa if sa else 0.0)


def week_start(date: str) -> str:
    """Monday of the fantasy week (Mon-Sun) a date falls in."""
    d = datetime.date.fromisoformat(date)
    return (d - datetime.timedelta(days=d.weekday())).isoformat()


def weekly(games: list[dict]) -> list[dict]:
    """Weekly totals, oldest first: [{week, games, value, stats}]. Each game
    needs a ``value``. Weeks between the first and last game in which he
    did not play are included with 0 games, so a gap shows as a gap."""
    if not games:
        return []
    by: dict[str, dict] = {}
    for g in games:
        w = by.setdefault(week_start(g["date"]),
                          {"games": 0, "value": 0.0, "stats": {}})
        w["games"] += 1
        w["value"] += g["value"]
        for k, v in g["stats"].items():
            w["stats"][k] = w["stats"].get(k, 0.0) + v
    out = []
    d = datetime.date.fromisoformat(min(by))
    last = datetime.date.fromisoformat(max(by))
    while d <= last:
        k = d.isoformat()
        out.append(dict(by.get(k, {"games": 0, "value": 0.0, "stats": {}}),
                        week=k))
        d += datetime.timedelta(days=7)
    return out
