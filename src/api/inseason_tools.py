"""Projection sandbox: GET /api/inseason/player/{id}/whatif?pp=&ev=
(src/inseason/sandbox.py)."""
from __future__ import annotations

from typing import Annotated

from fastapi import HTTPException, Query

from src.api import inseason as ins
from src.api.inseason import DateStr, LeagueName

Sec = Annotated[float | None, Query(ge=0, le=3000)]


@ins.router.get("/player/{player_id}/whatif")
def get_whatif(player_id: int, league: LeagueName = None, start: DateStr = None,
               pp: Sec = None, ev: Sec = None) -> dict:
    """His projection at ``pp`` / ``ev`` seconds of ice time a game."""
    from src.inseason.sandbox import whatif
    ctx = ins._ctx(league)
    if player_id not in ctx.lines:
        raise HTTPException(404, f"Unknown player id {player_id}")
    try:
        out = whatif(ctx, player_id, ins._day(start), pp, ev)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"player_id": player_id, "name": ctx.lines[player_id].name,
            "unit": "fpts" if ctx.scorer.points else "value", **out}


_BUILD_CACHE: dict[tuple, dict] = {}


@ins.router.get("/build")
def get_build(start: DateStr = None, days: Annotated[int, Query(ge=3, le=60)] = 21,
              league: LeagueName = None,
              team: Annotated[int | None, Query(ge=0, le=99)] = None) -> dict:
    """Roster build check (src/inseason/build.py): thin / crowded positions
    next to the league, and free-agent and trade fixes for your team."""
    import json
    import os

    from src.inseason.build import build_report
    from src.inseason.roster import parse_list
    ctx = ins._ctx(league)
    path = ins._dir(ctx) / ins.LEAGUE_FILE
    fa_path = ins._dir(ctx) / ins.FA_FILE
    s = ins._day(start)
    mpath = ins._dir(ctx) / ins.MARKET_FILE
    key = (ctx.league.name, str(ins._dir(ctx)), s, days, team, ins._gen(ctx),
           *(os.path.getmtime(p) if p.exists() else 0
             for p in (path, fa_path, ins._dir(ctx) / ins.ROSTER_FILE, mpath)))
    if key in _BUILD_CACHE:
        return _BUILD_CACHE[key]
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    fas = parse_list(ctx, ins._read(ins.FA_FILE, ctx))
    mine = None
    if data is None:
        mine, _ = ins.parse_players(ctx, ins._read(ins.ROSTER_FILE, ctx))
        if not mine:
            raise HTTPException(400, "no roster: press Refresh data")
    try:
        from src.inseason.teams import Market
        mdata = json.loads(mpath.read_text(encoding="utf-8")) if mpath.exists() else None
        market = Market(ctx, mdata["players"]) if mdata else None
        out = build_report(ctx, data, team, s, days, my_roster=mine, fas=fas, market=market)
    except KeyError:
        raise HTTPException(404, f"no team {team} in this league's rosters")
    out.update(as_of=ctx.as_of, unit="fpts" if ctx.scorer.points else "z")
    if len(_BUILD_CACHE) > 20:
        _BUILD_CACHE.clear()
    _BUILD_CACHE[key] = out
    return out


@ins.router.get("/value-diff")
def get_value_diff(name: Annotated[str, Query(min_length=2, max_length=60)],
                   league: LeagueName = None,
                   since: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None) -> dict:
    """Why a player's value moved: his numbers in the snapshot from
    ``since`` (default: the oldest kept) vs the newest."""
    from src.inseason import value_history as vh
    ctx = ins._ctx(league)
    folder = ins._dir(ctx)
    days = vh.days(folder)
    if len(days) < 2:
        raise HTTPException(400, "need two days of snapshots (one is saved per Refresh)")
    old = since if since in days else next((d for d in days if since and d >= since), days[0])
    a, b = vh.load(folder, old), vh.load(folder, days[-1])
    q = name.lower()
    hits = [(p, x["name"]) for p, x in b["players"].items() if q in x["name"].lower()]
    if not hits:
        raise HTTPException(404, f"no player matching '{name}'")
    return {"days": days, "players": [{"id": int(p), "name": n, **vh.diff(a, b, p)}
                                      for p, n in hits[:5]]}
