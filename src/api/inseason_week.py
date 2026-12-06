"""The week ahead (src/inseason/week_ahead.py), on the /api/inseason router:

GET /api/inseason/week-ahead?league=&week=auto|this|next
"""
from __future__ import annotations

import datetime
import json
import os

from fastapi import HTTPException, Query

from src.api import inseason as ins
from src.api.inseason import LeagueName

_CACHE: dict = {}


@ins.router.get("/week-ahead")
def get_week_ahead(league: LeagueName = None,
                   week: str = Query("auto", pattern="^(auto|this|next)$")) -> dict:
    from src.inseason.roster import parse_list
    from src.inseason.teams import _roster_text, trade_roster
    from src.inseason.week_ahead import build, week_dates

    ctx = ins._ctx(league)
    folder = ins._dir(ctx)
    today = datetime.date.fromisoformat(ins._today())
    dates = week_dates(today, week, int(ctx.icfg.get("tonight_cutoff_hour", 19)))
    paths = [folder / ins.LEAGUE_FILE, folder / ins.FA_FILE, folder / ins.ROSTER_FILE]
    key = (ctx.league.name, tuple(dates), ins._gen(ctx),
           *(os.path.getmtime(p) if p.exists() else 0 for p in paths))
    if key in _CACHE:
        return _CACHE[key]
    start = dates[0]
    ir: set[int] = set()
    if paths[0].exists():
        data = json.loads(paths[0].read_text(encoding="utf-8"))
        players = data["teams"][str(data["my_team_id"])]["players"]
        roster, out_until = trade_roster(ctx, players, start)
        ir = set(parse_list(ctx, _roster_text(players)).inactive)
    else:
        pl = parse_list(ctx, ins._read(ins.ROSTER_FILE, ctx))
        if not pl.active and not pl.inactive:
            raise HTTPException(400, "no roster: press Refresh data")
        roster, out_until = {**pl.active, **pl.inactive}, {}
        ir = set(pl.inactive)
    fas = parse_list(ctx, ins._read(ins.FA_FILE, ctx))
    out = build(ctx, roster, out_until, dates, fas=fas, ir=ir)
    first = datetime.date.fromisoformat(dates[0])
    monday = lambda d: d - datetime.timedelta(days=d.weekday())  # noqa: E731
    out.update(as_of=ctx.as_of, unit="fpts" if ctx.scorer.points else "z",
               week="next" if monday(first) > monday(today) else "this")
    if len(_CACHE) > 10:
        _CACHE.clear()
    _CACHE[key] = out
    return out
