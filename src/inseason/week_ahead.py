"""The week ahead: your roster and every NHL team over one fantasy week,
laid out as grids (GET /api/inseason/week-ahead).

  nights     each date: NHL games, off-night or not, and your lineup that
             night -- who starts, who sits, which seats sit empty
  mine       your players x dates: opponent, home/away, how easy the
             opponent is, start / bench / out, his value that night
  teams      all 32 teams x dates: opponent, ease, back-to-backs, games,
             off-night games, and "fit": games on nights you have an empty
             seat he could take (by position group), so a team you can
             stream from stands out
  adds       free agents ranked by what they'd add to your lineup this week
             (filling your empty seats; their team, their nights)

Ease is the opponent's goals-allowed factor (1.0 = league average; above
is a leakier team, easier for a skater). For a goalie, the opponent's
goals-for factor, inverted, so higher is easier for him too.
"""
from __future__ import annotations

import datetime

from .build import GROUPS, LABEL
from .roster import PlayerList, dates_from
from .teams import _Sim, league_slots


def week_dates(today: datetime.date, which: str = "auto",
               cutoff_hour: int = 19, now: datetime.datetime | None = None) -> list[str]:
    """Mon-Sun of the fantasy week. ``which``: "this" (the rest of the
    current week, from the next night whose lineup is open), "next", or
    "auto" -- next week from Saturday night on, else this week."""
    now = now or datetime.datetime.now()
    mon = today - datetime.timedelta(days=today.weekday())
    late = today.weekday() == 6 or (today.weekday() == 5 and now.hour >= cutoff_hour)
    if which == "next" or (which == "auto" and late):
        mon += datetime.timedelta(days=7)
        return dates_from(mon.isoformat(), 7)
    first = today if now.hour < cutoff_hour else today + datetime.timedelta(days=1)
    first = max(first, mon)
    sun = mon + datetime.timedelta(days=6)
    return dates_from(first.isoformat(), (sun - first).days + 1)


def ease(ctx, opp: str, goalie: bool = False) -> float:
    f = ctx.factors.get(opp) or {}
    if goalie:
        gf = f.get("gf", 1.0)
        return 1.0 / gf if gf else 1.0
    return f.get("ga", 1.0)


def _group(elig) -> list[str]:
    return [g for g, ps in GROUPS.items() if set(elig) & set(ps)]


def build(ctx, roster: dict[int, set[str]], out_until: dict[int, str],
          dates: list[str], fas: PlayerList | None = None,
          ir: set[int] | None = None, top_adds: int = 12) -> dict:
    slots = league_slots(ctx)
    sim = _Sim(ctx, dates, slots, out_until=out_until)
    off_max = ctx.icfg["off_night_max_games"]
    ir = ir or set()
    end = dates[-1]

    def where(team, d):
        g = ctx.team_games(team, d, d)
        if not g:
            return None
        opp = g[0][1]
        home = any(day == d and h == team and a == opp for day, h, a in ctx.games)
        return opp, home

    # ── your lineup, night by night
    nights, starts = [], {}
    open_groups: dict[str, set[str]] = {}         # date -> groups with an empty seat
    for d in dates:
        total, assign = sim.night(roster, d)
        playing = [p for p in roster if sim.games(p).get(d, 0) > 0]
        used: dict[str, int] = {}
        for s in assign.values():
            used[s] = used.get(s, 0) + 1
        empty = {s: n - used.get(s, 0) for s, n in slots.items() if n - used.get(s, 0) > 0}
        og = {g for g, ps in GROUPS.items() if any(empty.get(x) for x in ps)}
        if empty.get("Util"):
            og |= {"C", "W", "D"}
        open_groups[d] = og
        for p in assign:
            starts[p] = starts.get(p, 0) + 1
        n = ctx.games_on(d)
        nights.append({
            "date": d, "nhl_games": n, "off_night": n <= off_max,
            "playing": len(playing), "starting": len(assign), "value": total,
            "empty": empty, "bench": [ctx.lines[p].name for p in playing if p not in assign]})

    # ── your players x dates
    mine = []
    for p, elig in roster.items():
        ln = ctx.lines[p]
        g = sim.games(p)
        cells = []
        for d in dates:
            w = where(ln.team, d)
            if not w:
                cells.append(None)
                continue
            _, assign = sim.night(roster, d)
            state = ("out" if out_until.get(p, "") > d else
                     "start" if p in assign else "bench")
            cells.append({"opp": w[0], "home": w[1], "ease": ease(ctx, w[0], ln.is_goalie),
                          "state": state, "value": g.get(d, 0.0), "slot": assign.get(p)})
        mine.append({"id": p, "name": ln.name, "team": ln.team, "elig": sorted(elig),
                     "ir": p in ir, "out_until": out_until.get(p) if out_until.get(p, "") > dates[0] else None,
                     "games": sum(1 for c in cells if c), "starts": starts.get(p, 0),
                     "value": sum(c["value"] for c in cells if c and c["state"] == "start"),
                     "cells": cells})
    order = {"C": 0, "LW": 1, "RW": 1, "D": 2, "G": 3}
    mine.sort(key=lambda r: (min(order.get(e, 9) for e in r["elig"]), -r["value"]))

    # ── every team x dates
    teams = []
    for t in sorted({t for _, h, a in ctx.games for t in (h, a)}):
        cells, b2b, fit = [], 0, {g: 0 for g in GROUPS}
        prev = False
        for d in dates:
            w = where(t, d)
            if not w:
                cells.append(None)
                prev = False
                continue
            day_before = (datetime.date.fromisoformat(d) - datetime.timedelta(days=1)).isoformat()
            is_b2b = prev or bool(ctx.team_games(t, day_before, day_before))
            b2b += is_b2b
            prev = True
            for g in open_groups[d]:
                fit[g] += 1
            cells.append({"opp": w[0], "home": w[1], "ease": ease(ctx, w[0]),
                          "off": ctx.games_on(d) <= off_max, "b2b": is_b2b})
        games = [c for c in cells if c]
        if not games:
            continue
        teams.append({"team": t, "games": len(games),
                      "off_nights": sum(1 for c in games if c["off"]), "b2b": b2b,
                      "ease": sum(c["ease"] for c in games) / len(games),
                      "fit": {LABEL[g]: n for g, n in fit.items()}, "cells": cells})
    teams.sort(key=lambda r: (-r["games"], -r["off_nights"], -r["ease"], r["team"]))

    # ── free agents by what they'd add to this week's lineup
    adds = []
    if fas is not None:
        base = sim.total(roster)
        for p, elig in fas.active.items():
            if p not in ctx.lines or fas.available_from.get(p, dates[0]) > end:
                continue
            gs = sim.games(p)
            if not gs:
                continue
            gain = sim.total({**roster, p: elig}) - base
            if gain <= 0.05:
                continue
            ln = ctx.lines[p]
            nights_filled = [d for d in gs if set(_group(elig)) & open_groups[d]]
            adds.append({"id": p, "name": ln.name, "team": ln.team, "elig": sorted(elig),
                         "games": len(gs), "gain": gain, "fills": len(nights_filled),
                         "waiver_until": fas.available_from.get(p)})
        adds.sort(key=lambda a: -a["gain"])
        adds = adds[:top_adds]

    return {
        "dates": dates, "nights": nights, "mine": mine, "teams": teams, "adds": adds,
        "summary": {
            "games": sum(r["games"] for r in mine if not r["ir"] or not r["out_until"]),
            "starts": sum(n["starting"] for n in nights),
            "value": sum(n["value"] for n in nights),
            "empty": sum(sum(n["empty"].values()) for n in nights),
            "empty_by_pos": {s: sum(n["empty"].get(s, 0) for n in nights) for s in slots},
            "seats": sum(slots.values()) * len(dates),
        },
    }
