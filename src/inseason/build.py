"""Roster build check: is a team's positional mix sound, and how to fix it.

Run every team's best nightly lineup over the window (teams._Sim, injured
players count nothing until they're back) and count, per position group
(C, LW/RW together, D, G -- see GROUPS):

  empty   -- seat-nights there left empty; "fixable" ones are those on a
             night a free agent eligible there plays (else it's just the
             schedule)
  benched -- games by players eligible there that sat on the bench (a
             multi-group player's game is split, never counted twice)

The window starts tomorrow when asked for today (tonight is already set)
and is at least ``build_min_days`` (14) long: over a few days the empty
seats are mostly your teams' schedule, not your roster.

A position is THIN when its fixable seats sit empty clearly more often than
the league's average, and CROWDED when clearly more of its games are
benched than the league average. Comparing with the league (the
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

from src.inseason.roster import PlayerList, dates_from, drop_protection, lineup_day
from src.inseason.teams import (
    RosLineup,
    _Sim,
    close_call,
    league_slots,
    market_check,
    trade_roster,
)

POSITIONS = ("C", "LW", "RW", "D", "G")
# Positions judged together. Nearly every winger is LW/RW, so which wing
# seat the optimiser leaves empty is arbitrary (it fills LW first): judged
# apart, RW looked empty for every team and LW full. Wings are one group.
GROUPS = {"C": ("C",), "W": ("LW", "RW"), "D": ("D",), "G": ("G",)}
LABEL = {"C": "C", "W": "LW/RW", "D": "D", "G": "G"}


def members(groups) -> set[str]:
    """Yahoo positions in ``groups`` (a thin / crowded list)."""
    return {x for g in groups for x in GROUPS.get(g, (g,))}


def _groups(elig: set[str]) -> list[str]:
    return [g for g, ps in GROUPS.items() if elig & set(ps)]


def fa_nights(sim, fas: PlayerList | None) -> dict[str, set[str]] | None:
    """{group: nights a free agent eligible there has a game} -- the nights
    an empty seat there is a hole you could actually fill."""
    if fas is None:
        return None
    out = {g: set() for g in GROUPS}
    for p, elig in fas.active.items():
        if p not in sim.ctx.lines:
            continue
        avail = fas.available_from.get(p, "")
        nights = [d for d in sim.games(p) if d >= avail]
        for g in _groups(elig):
            out[g].update(nights)
    return out


def composition(sim, roster: dict[int, set[str]],
                out_until: dict[int, str] | None = None,
                fixable: dict[str, set[str]] | None = None) -> dict:
    """Per-group counts for one roster over ``sim.dates``. ``fixable``: the
    nights per group a free agent there plays (fa_nights); an empty seat on
    any other night is the schedule, not the build. None: every night."""
    out_until = out_until or {}
    nights = len(sim.dates)
    end = sim.dates[-1] if sim.dates else ""
    seats = {g: sum(sim.slots.get(x, 0) for x in ps) for g, ps in GROUPS.items()}
    empty = {g: 0 for g in GROUPS}
    empty_fix = {g: 0 for g in GROUPS}
    fix_nights = {g: 0 for g in GROUPS}      # nights a free agent there plays
    util_empty = 0
    benched = {g: 0.0 for g in GROUPS}       # a game counts once, split
    bench_value = {g: 0.0 for g in GROUPS}
    playing = {g: 0.0 for g in GROUPS}
    for d in sim.dates:
        _, assign = sim.night(roster, d)
        used: dict[str, int] = {}
        for s in assign.values():
            used[s] = used.get(s, 0) + 1
        util_empty += sim.slots.get("Util", 0) - used.get("Util", 0)
        for g, ps in GROUPS.items():
            n = sum(sim.slots.get(x, 0) - used.get(x, 0) for x in ps)
            empty[g] += n
            if fixable is None or d in fixable.get(g, ()):
                empty_fix[g] += n
                fix_nights[g] += 1
        for p, elig in roster.items():
            v = sim.games(p).get(d, 0.0)
            if v <= 0:
                continue
            gs = _groups(elig)
            for g in gs:
                playing[g] += 1 / len(gs)
                if p not in assign:
                    benched[g] += 1 / len(gs)
                    bench_value[g] += v / len(gs)
    rostered = {g: 0 for g in GROUPS}
    only = {g: 0 for g in GROUPS}
    share = {g: 0.0 for g in GROUPS}         # a C/LW counts half at each
    hurt = {g: 0 for g in GROUPS}
    for p, elig in roster.items():
        gs = _groups(elig)
        out = out_until.get(p, "") > end     # out for the whole window
        for g in gs:
            if out:
                hurt[g] += 1
            else:
                rostered[g] += 1
                share[g] += 1 / len(gs)
                if len(gs) == 1:
                    only[g] += 1
    seat_nights = lambda g: seats[g] * nights  # noqa: E731
    return {
        "nights": nights,
        "positions": {g: {
            "label": LABEL[g], "seats": seats[g], "rostered": rostered[g],
            "only": only[g], "injured": hurt[g],
            "per_seat": share[g] / seats[g] if seats[g] else 0.0,
            "playing_per_night": playing[g] / nights if nights else 0.0,
            "empty": empty[g],
            "empty_rate": empty[g] / seat_nights(g) if seat_nights(g) else 0.0,
            "empty_fixable": empty_fix[g],
            # share of the seat-nights a free agent could have filled
            "fixable_rate": (empty_fix[g] / (seats[g] * fix_nights[g])
                             if seats[g] and fix_nights[g] else 0.0),
            "benched": benched[g], "bench_value": bench_value[g],
        } for g in GROUPS if seats[g] or rostered[g]},
        "util_empty": util_empty,
    }


def judge(comp: dict, league_avg: dict | None, icfg: dict) -> dict:
    """Add ``verdict`` (ok / thin / crowded) and the league averages to each
    position in ``comp``; returns the summary. Thin is judged on fixable
    empty seats (nights a free agent there plays), so a light schedule
    alone never reads as a thin roster."""
    thin_margin = icfg.get("build_thin_margin", 0.10)
    crowd_margin = icfg.get("build_crowd_margin", 0.25)   # benched games a night
    seat_margin = icfg.get("build_seat_margin", 0.5)      # extra players per seat
    stack_bench = icfg.get("build_stack_bench", 1.0)      # benched games over the league's
    stack_empty = icfg.get("build_stack_empty", 0.05)     # and empty rate over the league's
    nights = comp["nights"] or 1
    thin, crowded, stacked = [], [], []
    for p, r in comp["positions"].items():
        avg = (league_avg or {}).get(p)
        r["league_empty_rate"] = avg["empty_rate"] if avg else None
        r["league_fixable_rate"] = avg.get("fixable_rate") if avg else None
        r["league_benched"] = avg["benched"] if avg else None
        r["league_per_seat"] = avg["per_seat"] if avg else None
        fix = r.get("empty_fixable", r["empty"])
        rate = r.get("fixable_rate", r["empty_rate"])
        base_empty = (avg.get("fixable_rate", avg["empty_rate"]) if avg else 0.20)
        base_bench = avg["benched"] if avg else 0.35 * nights
        if r["seats"] and fix >= 3 and rate >= base_empty + thin_margin:
            r["verdict"] = "thin"
            thin.append(p)
        elif ((r["benched"] >= 4 and r["benched"] >= base_bench + crowd_margin * nights)
              or (avg and r["seats"] and r["per_seat"] >= avg["per_seat"] + seat_margin)):
            r["verdict"] = "crowded"
            crowded.append(p)
        elif (avg and r["benched"] >= avg["benched"] + stack_bench
              and rate >= base_empty + stack_empty):
            # benched AND empty more than the league: not too few or too
            # many players, but ones whose teams play the same nights
            r["verdict"] = "stacked"
            stacked.append(p)
        else:
            r["verdict"] = "ok"
    lab = lambda ps: ", ".join(LABEL.get(p, p) for p in ps)  # noqa: E731
    if thin and crowded:
        text = (f"Malformed: crowded at {lab(crowded)} while {lab(thin)} "
                f"seats sit empty. Move a {lab(crowded[:1])} for a {lab(thin[:1])}.")
    elif thin:
        text = (f"Thin at {lab(thin)}: those seats sit empty on nights a free "
                "agent could fill them, more than the league's.")
    elif crowded:
        text = (f"Crowded at {lab(crowded)}: more players there than the league "
                "carries for those seats, and no hole elsewhere to show for it yet.")
    else:
        text = "Balanced: no position is clearly thin or crowded next to the league."
    if stacked:
        text += (f" Stacked at {lab(stacked)}: benched on some nights and empty on "
                 "others -- players whose teams play the same nights.")
    return {"thin": thin, "crowded": crowded, "stacked": stacked, "text": text,
            "malformed": bool(thin and crowded)}


def same_nights(ctx, sim, roster: dict[int, set[str]], groups) -> dict[str, list[dict]]:
    """For each group in ``groups``: pairs of your players there who play
    together on most of their nights (same NHL team, or schedules that line
    up), the cause of a stacked position."""
    out = {}
    for g in groups:
        ps = [p for p, e in roster.items() if e & members([g])]
        pairs = []
        for i, a in enumerate(ps):
            for b in ps[i + 1:]:
                na, nb = set(sim.games(a)), set(sim.games(b))
                if na and nb and len(na & nb) >= 0.7 * min(len(na), len(nb)):
                    pairs.append({"players": [ctx.lines[a].name, ctx.lines[b].name],
                                  "team": ctx.lines[a].team if ctx.lines[a].team == ctx.lines[b].team else None,
                                  "shared": len(na & nb)})
        out[g] = sorted(pairs, key=lambda x: -x["shared"])
    return out


def _who(ctx, p: int, elig: set[str]) -> dict:
    ln = ctx.lines[p]
    return {"id": p, "name": ln.name, "team": ln.team, "elig": sorted(elig),
            "per_game": ctx.scorer.per_game.get(p, 0.0)}


def free_agent_fixes(ctx, sim: _Sim, roster: dict[int, set[str]],
                     fas: PlayerList, start: str, summary: dict,
                     out_until: dict[int, str], limit: int = 8,
                     per_pos: int = 12, per_drop: int = 3,
                     ir: set[int] | None = None) -> list[dict]:
    """Best drop/add swaps by window lineup gain. Adds: the top free agents
    (by per-game value) at your thin and stacked positions, plus the best
    overall; drops: anyone in an active / bench spot (``ir``: who's in an
    IR spot) who isn't protected or hurt.

    A drop is for good, so a swap that wins the window but loses rest of
    season (add's ROS over replacement below the drop's) is left out.
    ``fills``: the positions whose empty seats the swap fills, with how
    many seat-nights -- where the gain actually comes from."""
    from src.inseason.evaluate import ros_over_replacement
    end = sim.dates[-1]
    pool = {**fas.active}

    def top(pos=None, n=per_pos):
        c = [p for p, e in pool.items() if p in ctx.lines and (pos is None or pos in e)
             and fas.available_from.get(p, start) <= end]
        return sorted(c, key=lambda p: -ctx.scorer.per_game.get(p, 0.0))[:n]
    adds = set(top(n=per_pos))
    for pos in members(summary["thin"] + summary.get("stacked", [])):
        adds |= set(top(pos))
    # dropping a player in an IR spot frees an IR spot, not one a healthy
    # add can go into -- so only players in active / bench spots are drops
    ir = set(ir or ())
    drops: list[int | None] = [p for p in roster if p not in ir
                               and out_until.get(p, "") <= start
                               and drop_protection(ctx, p, start) is None]
    # an open roster spot (active + bench, IR doesn't count): add, no drop.
    # Without the IR-spot list, a hurt player is assumed to be in one.
    size = sum(n for k, n in ctx.league.roster_slots.items() if k not in ("IR", "IR+"))
    # a player back from injury but still in an IR spot needs an active
    # spot too (Yahoo blocks adds until he's activated)
    in_spots = (sum(1 for p in roster if p not in ir or out_until.get(p, "") <= start) if ir
                else sum(1 for p in roster if out_until.get(p, "") <= start))
    if ir and in_spots > size:
        return []                          # make room for him first: activate()
    if in_spots < size:
        drops.append(None)
    ros_memo: dict[int, float] = {}

    def ros(p):
        if p not in ros_memo:
            ros_memo[p] = ros_over_replacement(ctx, p, start)
        return ros_memo[p]
    before = composition(sim, roster, out_until)["positions"]
    out = []
    for d in drops:
        for a in adds:
            nights = set(sim.games(a)) | (set(sim.games(d)) if d else set())
            after = {p: e for p, e in roster.items() if p != d}
            after[a] = pool[a]
            gain = sim.total(after, nights) - sim.total(roster, nights)
            if gain <= 0.05:
                continue
            ros_delta = ros(a) - (ros(d) if d else 0.0)
            if d and ros_delta < 0:
                continue
            now = composition(sim, after, out_until)["positions"]
            fills = [(LABEL[g], before[g]["empty"] - now[g]["empty"]) for g in before
                     if g in now and now[g]["empty"] < before[g]["empty"]]
            out.append({"drop": _who(ctx, d, roster[d]) if d else None,
                        "add": _who(ctx, a, pool[a]),
                        "gain": gain, "ros_delta": ros_delta,
                        "waiver_until": fas.available_from.get(a),
                        "thin": any(pool[a] & members([g]) for g in summary["thin"]),
                        "fills": [lab for lab, _ in sorted(fills, key=lambda x: -x[1])],
                        "filled": dict(fills),             # seat-nights per position
                        "frees": [LABEL[g] for g in summary["crowded"]
                                  if d and roster[d] & members([g])]})
    # one line per add (his best drop), thin fixes first; no drop more than
    # ``per_drop`` times, so the list shows more than one way out
    best: dict[int, dict] = {}
    for f in sorted(out, key=lambda f: -f["gain"]):
        best.setdefault(f["add"]["id"], f)
    picked, per = [], {}
    for f in sorted(best.values(), key=lambda f: (not f["thin"], -f["gain"])):
        k = f["drop"]["id"] if f["drop"] else None
        if per.get(k, 0) < per_drop:
            per[k] = per.get(k, 0) + 1
            picked.append(f)
    return picked[:limit]


def activate(ctx, sim: _Sim, roster: dict[int, set[str]], back: list[int],
             out_until: dict[int, str], start: str, ir: set[int],
             limit: int = 3) -> list[dict]:
    """A player back from injury but still in an IR spot, with the roster
    full: to activate him someone else goes -- or he does. The cheapest
    drops by lineup loss over the window (he plays in every option but
    his own drop), protected holds never."""
    out = []
    for b in back:
        cands = [p for p in roster if p not in ir or p == b]
        opts = []
        for d in cands:
            if d != b and (out_until.get(d, "") > start or drop_protection(ctx, d, start)):
                continue
            after = {p: e for p, e in roster.items() if p != d}
            opts.append({"back": _who(ctx, b, roster[b]), "drop": _who(ctx, d, roster[d]),
                         "loss": sim.total(roster) - sim.total(after)})
        out += sorted(opts, key=lambda o: o["loss"])[:limit]
    return out


def trade_fixes(ctx, rosters: dict[int, dict[int, set[str]]], names: dict[int, str],
                summaries: dict[int, dict], me: int, start: str,
                out_until: dict[int, str], limit: int = 10,
                per_side: int = 5, market=None) -> list[dict]:
    """1-for-1 trades with teams whose build mirrors yours. Only ones the
    other manager would take: his lineup gains (or it's a close call) and
    the market doesn't see him handing over the bigger name
    (teams.market_check)."""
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
        gets = ranked(theirs, members(mine["thin"] or
                      [g for g in GROUPS if g not in mine["crowded"]]), per_side)
        gives = ranked(my_roster, members(mine["crowded"] or
                       [g for g in GROUPS if g not in mine["thin"]]), per_side)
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
                    "fills": [LABEL[x] for x in mine["thin"] if theirs[t] & members([x])],
                    "frees": [LABEL[x] for x in mine["crowded"]
                              if my_roster[g] & members([x])],
                    "get_out_until": out_until.get(t),
                    **market_check(ctx, market, g, t)})
    # a deal they'd clearly lose isn't one they'll take: keep the mutual
    # ones and the close calls
    out = [t for t in out if (t["mutual"] or t["close"]) and t["realistic"]]
    out.sort(key=lambda t: (not t["mutual"],
                            -(min(t["my_gain"], t["their_gain"]) if t["mutual"]
                              else t["my_gain"])))
    return out[:limit]


def build_report(ctx, league: dict | None, team: int | None, start: str,
                 days: int, my_roster: dict[int, set[str]] | None = None,
                 fas: PlayerList | None = None, market=None,
                 ir: set[int] | None = None) -> dict:
    """The build check for ``team`` (None = yours). ``league``: the stored
    league_rosters.json (None if not pulled: no league baseline, no trades;
    ``my_roster`` is used instead)."""
    import datetime
    # once tonight's games are under way, the build is about the nights
    # still ahead
    if start == datetime.date.today().isoformat():
        start = lineup_day(int(ctx.icfg.get("tonight_cutoff_hour", 19)))
    # a short window is mostly your teams' schedule, not your roster
    days = max(days, int(ctx.icfg.get("build_min_days", 14)))
    dates = dates_from(start, days)
    slots = league_slots(ctx)
    rosters: dict[int, dict[int, set[str]]] = {}
    names: dict[int, str] = {}
    out_until: dict[int, str] = {}
    me = None
    ir_slot: set[int] = set(ir or ())     # players sitting in an IR / IR+ spot
    if league:
        from src.inseason.roster import parse_list
        from src.inseason.teams import _roster_text
        me = int(league["my_team_id"])
        for tid, t in league["teams"].items():
            rosters[int(tid)], ou = trade_roster(ctx, t["players"], start)
            if int(tid) == me:
                ir_slot |= set(parse_list(ctx, _roster_text(t["players"])).inactive)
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
    fixable = fa_nights(sim, fas)
    comps = {tid: composition(sim, r, out_until, fixable) for tid, r in rosters.items()}
    avg = None
    if len(comps) > 1:
        avg = {}
        for p in GROUPS:
            rows = [c["positions"][p] for c in comps.values() if p in c["positions"]]
            if rows:
                avg[p] = {"empty_rate": sum(r["empty_rate"] for r in rows) / len(rows),
                          "fixable_rate": sum(r["fixable_rate"] for r in rows) / len(rows),
                          "benched": sum(r["benched"] for r in rows) / len(rows),
                          "per_seat": sum(r["per_seat"] for r in rows) / len(rows)}
    summaries = {tid: judge(c, avg, ctx.icfg) for tid, c in comps.items()}
    s_me = summaries[team]
    s_me["stacked_pairs"] = {LABEL[g]: v for g, v in
                             same_nights(ctx, sim, rosters[team], s_me["stacked"]).items()}
    out = {"team": {"id": team, "name": names[team], "mine": team == me},
           "start": start, "min_days": int(ctx.icfg.get("build_min_days", 14)),
           "dates": dates, "slots": slots, **comps[team], "summary": summaries[team],
           "league": [{"id": tid, "name": names[tid], "mine": tid == me,
                       "thin": [LABEL[g] for g in s["thin"]],
                       "crowded": [LABEL[g] for g in s["crowded"]],
                       "stacked": [LABEL[g] for g in s["stacked"]]}
                      for tid, s in sorted(summaries.items(), key=lambda kv: names[kv[0]].lower())]
           if league else [],
           "free_agent_fixes": [], "trade_fixes": [], "back_on_ir": [], "activate": []}
    if team == me:
        if fas is not None:
            out["free_agent_fixes"] = free_agent_fixes(
                ctx, sim, rosters[me], fas, start, summaries[me], out_until, ir=ir_slot)
        # back from injury but still in an IR spot: Yahoo won't allow an add
        # until he's activated, and activating him takes an active spot
        back = [p for p in sorted(ir_slot) if p in rosters[me] and out_until.get(p, "") <= start]
        out["back_on_ir"] = [_who(ctx, p, rosters[me][p]) for p in back]
        if back and not out["free_agent_fixes"]:
            out["activate"] = activate(ctx, sim, rosters[me], back, out_until, start, ir_slot)
        if league:
            out["trade_fixes"] = trade_fixes(ctx, rosters, names, summaries, me,
                                             start, out_until, market=market)
    return out
