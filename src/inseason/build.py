"""Roster build check: is a team's positional mix sound, and how to fix it.

Run every team's best nightly lineup over the window (teams._Sim, injured
players count nothing until they're back) and count, per position:

  empty   -- seat-nights at that position left empty (nobody eligible played)
  benched -- games by players eligible there that sat on the bench

A position is THIN when its seats sit empty clearly more often than the
league's average for that position, and CROWDED when clearly more of its
games are benched than the league average. Comparing with the league (the
same slots, the same daily-lineup reality) is what makes "too many" mean
something: every daily-league roster benches some games and leaves some
seats empty.

Fixes for your team, each scored by actually re-running the lineups:

  free agents -- drop someone who isn't protected (roster.drop_protection:
                 never cut a hold for a light week) and add a free agent;
                 gain over the window
  trades      -- 1-for-1 with teams whose build mirrors yours (crowded where
                 you're thin, or thin where you're crowded): give a player
                 eligible at your crowded spot, get one at your thin spot.
                 Both sides scored rest of season through the playoffs
                 (teams.RosLineup), so you see who wins and by how much.
"""
from __future__ import annotations

from src.inseason.roster import PlayerList, dates_from, drop_protection
from src.inseason.teams import (
    RosLineup,
    _Sim,
    close_call,
    league_slots,
    trade_roster,
)

POSITIONS = ("C", "LW", "RW", "D", "G")


def composition(sim: _Sim, roster: dict[int, set[str]],
                out_until: dict[int, str] | None = None) -> dict:
    """Per-position counts for one roster over ``sim.dates``."""
    out_until = out_until or {}
    nights = len(sim.dates)
    end = sim.dates[-1] if sim.dates else ""
    seats = {p: sim.slots.get(p, 0) for p in POSITIONS}
    empty = {s: 0 for s in sim.slots}
    benched = {p: 0 for p in POSITIONS}
    bench_value = {p: 0.0 for p in POSITIONS}
    playing = {p: 0 for p in POSITIONS}
    for d in sim.dates:
        _, assign = sim.night(roster, d)
        used: dict[str, int] = {}
        for s in assign.values():
            used[s] = used.get(s, 0) + 1
        for s, n in sim.slots.items():
            empty[s] += n - used.get(s, 0)
        for p, elig in roster.items():
            v = sim.games(p).get(d, 0.0)
            if v <= 0:
                continue
            pos = [x for x in POSITIONS if x in elig]
            for x in pos:
                playing[x] += 1
            if p not in assign:
                for x in pos:
                    benched[x] += 1
                    bench_value[x] += v / len(pos)
    rostered = {p: 0 for p in POSITIONS}
    only = {p: 0 for p in POSITIONS}
    share = {p: 0.0 for p in POSITIONS}     # a C/RW counts half at each
    hurt = {p: 0 for p in POSITIONS}
    for p, elig in roster.items():
        pos = [x for x in POSITIONS if x in elig]
        out = out_until.get(p, "") > end    # out for the whole window
        for x in pos:
            if out:
                hurt[x] += 1
            else:
                rostered[x] += 1
                share[x] += 1 / len(pos)
                if len(pos) == 1:
                    only[x] += 1
    return {
        "nights": nights,
        "positions": {p: {
            "seats": seats[p], "rostered": rostered[p], "only": only[p],
            "injured": hurt[p],
            "per_seat": share[p] / seats[p] if seats[p] else 0.0,
            "playing_per_night": playing[p] / nights if nights else 0.0,
            "empty": empty.get(p, 0),
            "empty_rate": empty.get(p, 0) / (seats[p] * nights) if seats[p] and nights else 0.0,
            "benched": benched[p], "bench_value": bench_value[p],
        } for p in POSITIONS if seats[p] or rostered[p]},
        "util_empty": empty.get("Util", 0),
    }


def judge(comp: dict, league_avg: dict | None, icfg: dict) -> dict:
    """Add ``verdict`` (ok / thin / crowded) and the league averages to each
    position in ``comp``; returns the summary."""
    thin_margin = icfg.get("build_thin_margin", 0.10)
    crowd_margin = icfg.get("build_crowd_margin", 0.25)   # benched games a night
    seat_margin = icfg.get("build_seat_margin", 0.5)      # extra players per seat
    nights = comp["nights"] or 1
    thin, crowded = [], []
    for p, r in comp["positions"].items():
        avg = (league_avg or {}).get(p)
        r["league_empty_rate"] = avg["empty_rate"] if avg else None
        r["league_benched"] = avg["benched"] if avg else None
        r["league_per_seat"] = avg["per_seat"] if avg else None
        base_empty = avg["empty_rate"] if avg else 0.20
        base_bench = avg["benched"] if avg else 0.35 * nights
        if r["seats"] and r["empty"] >= 3 and r["empty_rate"] >= base_empty + thin_margin:
            r["verdict"] = "thin"
            thin.append(p)
        elif ((r["benched"] >= 4 and r["benched"] >= base_bench + crowd_margin * nights)
              or (avg and r["seats"] and r["per_seat"] >= avg["per_seat"] + seat_margin)):
            r["verdict"] = "crowded"
            crowded.append(p)
        else:
            r["verdict"] = "ok"
    if thin and crowded:
        text = (f"Malformed: crowded at {', '.join(crowded)} while {', '.join(thin)} "
                f"seats sit empty. Move a {crowded[0]} for a {thin[0]}.")
    elif thin:
        text = f"Thin at {', '.join(thin)}: those seats sit empty more than the league's."
    elif crowded:
        text = (f"Crowded at {', '.join(crowded)}: more players there than the league "
                "carries for those seats, and no hole elsewhere to show for it yet.")
    else:
        text = "Balanced: no position is clearly thin or crowded next to the league."
    return {"thin": thin, "crowded": crowded, "text": text,
            "malformed": bool(thin and crowded)}


def _who(ctx, p: int, elig: set[str]) -> dict:
    ln = ctx.lines[p]
    return {"id": p, "name": ln.name, "team": ln.team, "elig": sorted(elig),
            "per_game": ctx.scorer.per_game.get(p, 0.0)}


def free_agent_fixes(ctx, sim: _Sim, roster: dict[int, set[str]],
                     fas: PlayerList, start: str, summary: dict,
                     out_until: dict[int, str], limit: int = 8,
                     per_pos: int = 12) -> list[dict]:
    """Best drop/add swaps by window lineup gain. Adds: the top free agents
    (by per-game value) at your thin positions, plus the best overall;
    drops: anyone not protected and not hurt."""
    end = sim.dates[-1]
    pool = {**fas.active}
    def top(pos=None, n=per_pos):
        c = [p for p, e in pool.items() if p in ctx.lines and (pos is None or pos in e)
             and fas.available_from.get(p, start) <= end]
        return sorted(c, key=lambda p: -ctx.scorer.per_game.get(p, 0.0))[:n]
    adds = set(top(n=per_pos))
    for pos in summary["thin"]:
        adds |= set(top(pos))
    drops: list[int | None] = [p for p in roster if out_until.get(p, "") <= start
                               and drop_protection(ctx, p, start) is None]
    # an open roster spot (active + bench, IR doesn't count): add, no drop
    size = sum(n for k, n in ctx.league.roster_slots.items() if k not in ("IR", "IR+"))
    if sum(1 for p in roster if out_until.get(p, "") <= start) < size:
        drops.append(None)
    out = []
    for d in drops:
        for a in adds:
            nights = set(sim.games(a)) | (set(sim.games(d)) if d else set())
            after = {p: e for p, e in roster.items() if p != d}
            after[a] = pool[a]
            gain = sim.total(after, nights) - sim.total(roster, nights)
            if gain <= 0.05:
                continue
            out.append({"drop": _who(ctx, d, roster[d]) if d else None,
                        "add": _who(ctx, a, pool[a]),
                        "gain": gain, "waiver_until": fas.available_from.get(a),
                        "fills": [x for x in summary["thin"] if x in pool[a]],
                        "frees": [x for x in summary["crowded"] if d and x in roster[d]]})
    # one line per add (his best drop), fixes first
    best: dict[int, dict] = {}
    for f in sorted(out, key=lambda f: -f["gain"]):
        best.setdefault(f["add"]["id"], f)
    return sorted(best.values(), key=lambda f: (not f["fills"], -f["gain"]))[:limit]


def trade_fixes(ctx, rosters: dict[int, dict[int, set[str]]], names: dict[int, str],
                summaries: dict[int, dict], me: int, start: str,
                out_until: dict[int, str], limit: int = 10,
                per_side: int = 5) -> list[dict]:
    """1-for-1 trades with teams whose build mirrors yours."""
    mine = summaries[me]
    if not mine["thin"] and not mine["crowded"]:
        return []
    my_roster = rosters[me]
    me_sim = RosLineup(ctx, my_roster, start, out_until)

    def ranked(roster, positions, n):
        c = [p for p, e in roster.items() if e & set(positions)]
        return sorted(c, key=lambda p: -ctx.scorer.per_game.get(p, 0.0))[:n]

    out = []
    for tid, theirs in rosters.items():
        if tid == me:
            continue
        s = summaries[tid]
        if not ((set(mine["thin"]) & set(s["crowded"]))
                or (set(mine["crowded"]) & set(s["thin"]))):
            continue
        # get someone at your thin spot (else anywhere you aren't crowded),
        # give someone from your crowded spot (else anywhere you aren't thin)
        gets = ranked(theirs, mine["thin"] or
                      [p for p in POSITIONS if p not in mine["crowded"]], per_side)
        gives = ranked(my_roster, mine["crowded"] or
                       [p for p in POSITIONS if p not in mine["thin"]], per_side)
        if not gets or not gives:
            continue
        them_sim = RosLineup(ctx, theirs, start, out_until)
        for g in gives:
            for t in gets:
                mg = me_sim.gain({g}, {t: theirs[t]})
                if mg <= 0.05:
                    continue
                tg = them_sim.gain({t}, {g: my_roster[g]})
                moved = me_sim.loss_without(g) + them_sim.loss_without(t)
                out.append({
                    "partner_id": tid, "partner": names.get(tid, f"Team {tid}"),
                    "give": _who(ctx, g, my_roster[g]), "get": _who(ctx, t, theirs[t]),
                    "my_gain": mg, "their_gain": tg, "mutual": tg > 0.05,
                    "close": close_call(mg - tg, moved),
                    "fills": [x for x in mine["thin"] if x in theirs[t]],
                    "frees": [x for x in mine["crowded"] if x in my_roster[g]],
                    "get_out_until": out_until.get(t)})
    # a deal they'd clearly lose isn't one they'll take: keep the mutual
    # ones and the close calls
    out = [t for t in out if t["mutual"] or t["close"]]
    out.sort(key=lambda t: (not t["mutual"],
                            -(min(t["my_gain"], t["their_gain"]) if t["mutual"]
                              else t["my_gain"])))
    return out[:limit]


def build_report(ctx, league: dict | None, team: int | None, start: str,
                 days: int, my_roster: dict[int, set[str]] | None = None,
                 fas: PlayerList | None = None) -> dict:
    """The build check for ``team`` (None = yours). ``league``: the stored
    league_rosters.json (None if not pulled: no league baseline, no trades;
    ``my_roster`` is used instead)."""
    dates = dates_from(start, days)
    slots = league_slots(ctx)
    rosters: dict[int, dict[int, set[str]]] = {}
    names: dict[int, str] = {}
    out_until: dict[int, str] = {}
    me = None
    if league:
        me = int(league["my_team_id"])
        for tid, t in league["teams"].items():
            rosters[int(tid)], ou = trade_roster(ctx, t["players"], start)
            out_until.update(ou)
            names[int(tid)] = t.get("name") or f"Team {tid}"
    else:
        me = 0
        rosters[0] = dict(my_roster or {})
        names[0] = "Your team"
    team = me if team is None else team
    if team not in rosters:
        raise KeyError(team)
    sim = _Sim(ctx, dates, slots, out_until=out_until)
    comps = {tid: composition(sim, r, out_until) for tid, r in rosters.items()}
    avg = None
    if len(comps) > 1:
        avg = {}
        for p in POSITIONS:
            rows = [c["positions"][p] for c in comps.values() if p in c["positions"]]
            if rows:
                avg[p] = {"empty_rate": sum(r["empty_rate"] for r in rows) / len(rows),
                          "benched": sum(r["benched"] for r in rows) / len(rows),
                          "per_seat": sum(r["per_seat"] for r in rows) / len(rows)}
    summaries = {tid: judge(c, avg, ctx.icfg) for tid, c in comps.items()}
    out = {"team": {"id": team, "name": names[team], "mine": team == me},
           "dates": dates, "slots": slots, **comps[team], "summary": summaries[team],
           "league": [{"id": tid, "name": names[tid], "mine": tid == me,
                       "thin": s["thin"], "crowded": s["crowded"]}
                      for tid, s in sorted(summaries.items(), key=lambda kv: names[kv[0]].lower())]
           if league else [],
           "free_agent_fixes": [], "trade_fixes": []}
    if team == me:
        if fas is not None:
            out["free_agent_fixes"] = free_agent_fixes(
                ctx, sim, rosters[me], fas, start, summaries[me], out_until)
        if league:
            out["trade_fixes"] = trade_fixes(ctx, rosters, names, summaries, me,
                                             start, out_until)
    return out
