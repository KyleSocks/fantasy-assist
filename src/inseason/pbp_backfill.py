"""Play-by-play backfill: assists for this season's stored games, then the
past three seasons' games.

Two things need play-by-play the app didn't keep before:

  goal assists    first and second assist on every goal (assists.py: second
                  assists are the noisiest points); games stored before this
                  existed are refetched
  past seasons    shots and assists for every regular-season game of the
                  past ``HIST_SEASONS`` seasons, for finishing talent
                  (finishing.py) and goalies' GSAx history (gsax.py).
                  Game ids follow the NHL pattern YYYY02NNNN; each stored
                  game goes in ``hist_games`` with its season and date (the
                  schedule table holds only this season). Ids with no game
                  go in ``pbp_skip`` so they aren't asked for again

``ingest_backfill`` (a refresh step) does ``pbp_backfill_per_refresh`` games
a refresh, this season's first, newest first; running this module does as
many as you ask for in one go:

    python -m src.inseason.pbp_backfill --games 4000
"""
from __future__ import annotations

import argparse
import sqlite3
import sys

from . import xg as xg_mod
from .advanced import HIST_SEASONS, past_seasons

GAMES_PER_SEASON = 1312


def _season_ids(season: int) -> list[int]:
    year = season // 10000
    return [year * 1_000_000 + 20_000 + n for n in range(GAMES_PER_SEASON, 0, -1)]


def todo(conn: sqlite3.Connection, season: int, as_of: str) -> list[tuple[int, int | None]]:
    """[(game id, past season or None for this season)] still to fetch."""
    conn.executescript(xg_mod.SCHEMA)
    cur = [(g, None) for (g,) in conn.execute(
        "SELECT d.game_id FROM shots_done d JOIN schedule s ON s.game_id = d.game_id"
        " WHERE s.season_id=? AND s.game_date < ?"
        " AND d.game_id NOT IN (SELECT game_id FROM assists_done)"
        " ORDER BY s.game_date DESC, s.game_id DESC", (season, as_of))]
    done = {g for (g,) in conn.execute("SELECT game_id FROM shots_done")}
    done |= {g for (g,) in conn.execute("SELECT game_id FROM pbp_skip")}
    past = [(g, s) for s in past_seasons(season, HIST_SEASONS) for g in _season_ids(s)
            if g not in done]
    return cur + past


def run(conn: sqlite3.Connection, fetcher, season: int, as_of: str, limit: int) -> dict:
    jobs = todo(conn, season, as_of)[:limit]
    cur = past = skipped = 0
    for gid, s in jobs:
        data = fetcher.get_json(xg_mod.PBP_URL.format(gid=gid))
        ok = isinstance(data, dict) and data.get("plays") and data.get("gameType") == 2 \
            and data.get("gameState") in ("OFF", "FINAL")
        if not ok:
            if s is not None:
                conn.execute("INSERT OR REPLACE INTO pbp_skip VALUES (?)", (gid,))
                skipped += 1
            continue
        xg_mod.store_game(conn, gid, data)
        if s is None:
            cur += 1
        else:
            conn.execute("INSERT OR REPLACE INTO hist_games VALUES (?,?,?)",
                         (gid, s, data.get("gameDate")))
            past += 1
    out = {"pbp_assist_games": cur, "pbp_hist_games": past, "pbp_skipped": skipped}
    if past:
        out.update(xg_mod.refit(conn, as_of))
    return out


def ingest_backfill(conn: sqlite3.Connection, fetcher, season: int, as_of: str) -> dict:
    from .model import load_inseason_config
    limit = int(load_inseason_config().get("pbp_backfill_per_refresh", 200))
    return run(conn, fetcher, season, as_of, limit)


def main(argv: list[str] | None = None) -> int:
    import datetime

    from src.ingest.ingest import current_season_id
    from src.ingest.models import Fetcher, init_db
    from src.paths import DEFAULT_DB_ARG
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=DEFAULT_DB_ARG)
    ap.add_argument("--games", type=int, default=4000, help="games to fetch this run")
    ap.add_argument("--batch", type=int, default=100, help="commit every N games")
    a = ap.parse_args(argv)
    season, as_of = current_season_id(), datetime.date.today().isoformat()
    fetcher = Fetcher()
    conn = init_db(a.db)
    total: dict[str, int] = {}
    try:
        left = a.games
        while left > 0:
            n = min(a.batch, left)
            r = run(conn, fetcher, season, as_of, n)
            conn.commit()
            for k, v in r.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool) and k.startswith("pbp"):
                    total[k] = total.get(k, 0) + v
            got = r["pbp_assist_games"] + r["pbp_hist_games"] + r["pbp_skipped"]
            print(f"  {r}", flush=True)
            if got == 0:
                break
            left -= n
    finally:
        conn.close()
        fetcher.close()
    print("total:", total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
