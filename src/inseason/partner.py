"""Trade with one team: every 1-for-1, 2-for-1, 1-for-2 and 2-for-2 package,
valued like teams.trade_options (your model vs the market's view, rest of
season through the fantasy playoffs) plus each lineup's fit over a window.

Your side is valued as your best nightly lineup (RosLineup): a player who'd
sit on your bench adds nothing, a below-replacement player never starts.
Simulating ~30k packages that way is too slow, so it's two stages:
  1. screen: each player's lineup value alone -- what he adds to your
     lineup (theirs) or what losing him costs (yours) -- summed per deal;
  2. the best ``screen`` deals by that estimate get the exact simulation,
     which catches the interactions (two D for one D slot, etc.).
"""
from __future__ import annotations

import itertools

from .evaluate import Context
from .roster import dates_from
from .teams import (
    Market,
    RosLineup,
    _Sim,
    close_call,
    league_slots,
    market_after,
    market_per_game,
    ros_after,
    team_tags,
    trade_roster,
)


def partner_trades(ctx: Context, league: dict, my_team_id: int, partner_id: int,
                   start: str, days: int = 21, market: Market | None = None,
                   max_size: int = 2, offer: tuple[list[int], list[int]] | None = None,
                   limit: int = 60,
                   require: tuple[list[int], list[int]] | None = None,
                   screen: int = 300,
                   free_agents: dict[int, set[str]] | None = None) -> dict:
    """Every package deal (up to ``max_size`` players a side) with one team.

    ``my_gain``: change in your rest-of-season lineup (RosLineup, through
    the fantasy playoffs, playoff nights weighted). Taking back more players
    than you send means cutting the ones who add least to your lineup.
    ``their_view``: what the other manager gains as the MARKET sees it --
    per-player value above replacement, floored at 0 (nobody counts dumping
    a bad player as a loss); they cut their lowest market values.
    ``tilt`` = their_view / market value of what they send; deals beyond
    -0.6 are dropped (they'd never accept). ``their_gain``: change in THEIR
    rest-of-season lineup, simulated like yours. ``sweet_spot``: you gain,
    it looks even or better to them by market value, and their lineup
    doesn't drop by more than ``trade_their_lineup_slack`` (default 0) --
    a deal that makes their team worse isn't one they'll take, however
    even the names look. ``my_fit`` / ``their_fit`` = change in
    each lineup over the next ``days``. ``offer``: one specific deal (your
    ids, their ids) scored the same way. ``require``: (your ids, their ids)
    every listed deal must include -- the other spots up to ``max_size`` a
    side are filled from both rosters; losing and lopsided deals are kept
    (you asked about these players); sweet spots first, then by your gain.
    ``free_agents`` (healthy ones, {id: Yahoo positions}): a deal that
    leaves you an open roster spot fills it with the best of them for your
    lineup (``my_adds``) -- a lower bound, since you'd really stream it.
    """
    rosters, out_until = {}, {}
    for t, v in league["teams"].items():
        rosters[int(t)], out = trade_roster(ctx, v["players"], start)
        out_until.update(out)
    names = {int(k): v["name"] for k, v in league["teams"].items()}
    if partner_id not in rosters or partner_id == my_team_id:
        raise ValueError(f"unknown trade partner {partner_id}")
    mine, theirs = rosters[my_team_id], rosters[partner_id]
    need_g, need_t = (set(require[0]), set(require[1])) if require else (set(), set())
    if not need_g <= set(mine) or not need_t <= set(theirs):
        raise ValueError("ticked players must be on the two rosters")
    if len(need_g) > max_size or len(need_t) > max_size:
        raise ValueError(f"tick at most {max_size} players a side")
    constrained = bool(need_g or need_t)
    mkt_pg = market.per_game if market else (lambda p: market_per_game(ctx, p))
    card = market.card if market else (lambda p: {"market_source": "season-to-date"})
    avg_ros = ctx.weighted_team_games(start, ctx.fantasy_end())

    def market_value(p: int) -> float:
        return market_after(ctx, p, mkt_pg(p), start, out_until)

    M = {p: market_value(p) for p in (*mine, *theirs)}

    ros = RosLineup(ctx, mine, start, out_until)
    # their lineup, the same way: a manager (above all a contender) asks
    # whether his own team gets better, not whether the names look even
    ros_t = RosLineup(ctx, theirs, start, out_until)
    their_slack = ctx.icfg.get("trade_their_lineup_slack", 0.0)
    keeps = {p: ros.loss_without(p) for p in mine}                # >= 0
    adds = {p: ros.gain_with(p, e) for p, e in theirs.items()}   # >= 0
    # free-agent shortlist for open spots: the best 2 at each position
    fa_pool = {p: e for p, e in (free_agents or {}).items()
               if p in ctx.lines and p not in mine and p not in theirs}
    short: dict[int, set[str]] = {}
    for pos in ("C", "LW", "RW", "D", "G"):
        elig = sorted((p for p, e in fa_pool.items() if pos in e),
                      key=lambda p: -ctx.scorer.per_game[p])[:2]
        short.update({p: fa_pool[p] for p in elig})
    fa_best = max((ros.gain_with(p, e) for p, e in short.items()), default=0.0)

    def cuts(keep: list[int], vals: dict[int, float], n: int) -> list[int]:
        return sorted(keep, key=lambda p: (vals[p], p))[:n] if n > 0 else []

    def active(ps) -> int:
        """Players who need an active roster spot (injured ones go to IR)."""
        return sum(1 for p in ps if p not in out_until)

    def deal(give: tuple[int, ...], get: tuple[int, ...]) -> dict:
        # roster spots: only healthy players count; cuts come from healthy
        # players too (an injured one sits in an IR slot)
        need = active(get) - active(give)
        m_cut = cuts([p for p in mine if p not in give and p not in out_until], keeps, need)
        t_cut = cuts([p for p in theirs if p not in get and p not in out_until], M, -need)
        view = (sum(M[p] for p in give) - sum(M[p] for p in get)
                - sum(M[p] for p in t_cut))
        scale = max(sum(M[p] for p in get), 0.25 * avg_ros, 1e-9)
        tilt = view / scale
        return {"give": list(give), "get": list(get), "my_cut": m_cut,
                "their_cut": t_cut, "their_view": view, "tilt": tilt,
                "lean": ("they win" if tilt > 0.15 else
                         "you win" if tilt < -0.15 else "even"),
                # stage-1 estimate; replaced by the exact simulation below
                "my_gain": (sum(adds[p] for p in get) - sum(keeps[p] for p in give)
                            - sum(keeps[p] for p in m_cut)
                            + fa_best * max(-need, 0))}

    def exact(d: dict) -> dict:
        out = {*d["give"], *d["my_cut"]}
        add = {p: theirs[p] for p in d["get"]}
        gain = ros.gain(out, add)
        d["my_adds"] = []
        d["my_adds_until"] = []
        # open roster spots: add the free agent who helps the lineup most.
        # A spot opened because an injured player you get sits on IR only
        # lasts until he's back -- then the stop-gap goes -- so that free
        # agent counts only until his return (earliest first).
        opened = max(active(d["give"]) - active(d["get"]), 0)
        inj_get = sorted(out_until[p] for p in d["get"] if p in out_until)
        inj_give = sum(1 for p in d["give"] if p in out_until)
        expiring = inj_get[inj_give:][:opened]
        for i in range(opened):
            end = expiring[i] if i < len(expiring) else None
            prev = {k: v for k, v in zip(d["my_adds"], d["my_adds_until"]) if v}
            ros.sim.until = {**prev, **({f: end for f in short if f not in add} if end else {})}
            best = max(((ros.gain(out, {**add, f: e}), f)
                        for f, e in short.items() if f not in add), default=None)
            if best is None or best[0] <= gain + 1e-9:
                ros.sim.until = {k: v for k, v in zip(d["my_adds"], d["my_adds_until"]) if v}
                break
            gain, f = best
            add[f] = short[f]
            d["my_adds"].append(f)
            d["my_adds_until"].append(end)
            ros.sim.until = {k: v for k, v in zip(d["my_adds"], d["my_adds_until"]) if v}
        ros.sim.until = {}
        d["my_gain"] = gain
        d["close"] = close_call(gain, sum(keeps[p] for p in d["give"])
                                + sum(adds[p] for p in d["get"]))
        d["their_gain"] = ros_t.gain({*d["get"], *d["their_cut"]},
                                     {p: mine[p] for p in d["give"]})
        # a sweet spot: you gain, it looks even or better to them by name
        # value, AND their own lineup through the playoffs doesn't get worse
        d["sweet_spot"] = (d["my_gain"] > 0 and d["tilt"] >= -0.15
                           and d["their_gain"] >= -their_slack)
        return d

    def combos(roster: dict, need: set[int], n: int):
        # the required players plus every way to fill the rest
        if len(need) > n:
            return
        free = [p for p in roster if p not in need]
        for extra in itertools.combinations(free, n - len(need)):
            yield (*sorted(need), *extra)

    cands = []
    sizes = range(1, max_size + 1)
    for ng in sizes:
        for nt in sizes:
            for give in combos(mine, need_g, ng):
                for get in combos(theirs, need_t, nt):
                    d = deal(give, get)
                    if constrained or d["tilt"] >= -0.6:
                        cands.append(d)
    n_considered = len(cands)
    cands.sort(key=lambda d: -d["my_gain"])
    rows = [exact(d) for d in cands[:screen]]
    if not constrained:
        rows = [d for d in rows if d["my_gain"] > 0]
    rows.sort(key=lambda d: (not d["sweet_spot"],
                             -(d["my_gain"] if d["sweet_spot"] or constrained
                               else d["tilt"])))
    n_found = len(rows)
    rows = rows[:limit]

    sim = _Sim(ctx, dates_from(start, days), league_slots(ctx), out_until=out_until)
    base_m, base_t = sim.total(mine), sim.total(theirs)

    def fit(d: dict) -> dict:
        m1 = {p: e for p, e in mine.items() if p not in d["give"] and p not in d["my_cut"]}
        m1.update({p: theirs[p] for p in d["get"]})
        m1.update({p: short[p] for p in d.get("my_adds", [])})
        t1 = {p: e for p, e in theirs.items() if p not in d["get"] and p not in d["their_cut"]}
        t1.update({p: mine[p] for p in d["give"]})
        d["my_fit"] = sim.total(m1) - base_m
        d["their_fit"] = sim.total(t1) - base_t
        return d

    for d in rows:
        fit(d)
    offer_row = None
    if offer and offer[0] and offer[1]:
        g = tuple(p for p in offer[0] if p in mine)
        t = tuple(p for p in offer[1] if p in theirs)
        if len(g) != len(offer[0]) or len(t) != len(offer[1]):
            raise ValueError("offer players must be on the two rosters")
        offer_row = fit(exact(deal(g, t)))

    tags = {**team_tags(ctx, league["teams"][str(my_team_id)]["players"]),
            **team_tags(ctx, league["teams"][str(partner_id)]["players"])}

    def player(p: int, elig: set[str], lineup: float) -> dict:
        ln = ctx.lines[p]
        return {"id": p, "name": ln.name, "team": ln.team, "elig": sorted(elig),
                "per_game": ctx.scorer.per_game[p], "market_pg": mkt_pg(p),
                "ros_value": ros_after(ctx, p, start, out_until),
                "out_until": out_until.get(p),
                "lineup_value": lineup, "market_value": market_value(p),
                "injury": tags.get(p), "playoff_games": ctx.playoff_games(ln.team),
                "luck": (ctx.luck.get(p) or {}).get("status"),
                "avail": ln.start_share if ln.is_goalie else ln.play_share, **card(p)}

    return {
        "partner": {"id": partner_id, "name": names[partner_id]},
        "dates": sim.dates, "ros_games": avg_ros, "ros_end": ctx.fantasy_end(),
        "playoff_game_weight": ctx.focus_weights()[1],
        "regular_game_weight": ctx.focus_weights()[0],
        "trade_focus": ctx.focus(),
        "considered": n_considered, "scored": min(screen, n_considered),
        "found": n_found,
        "mine": sorted((player(p, e, keeps[p]) for p, e in mine.items()),
                       key=lambda x: -x["lineup_value"]),
        "theirs": sorted((player(p, e, adds[p]) for p, e in theirs.items()),
                         key=lambda x: -x["lineup_value"]),
        "free_agents": [player(p, e, ros.gain_with(p, e)) for p, e in short.items()],
        "deals": rows, "offer": offer_row, "constrained": constrained,
    }
