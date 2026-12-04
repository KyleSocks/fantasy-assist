"""Your roster and the free-agent pool: parsing, audit, and the roster-aware
streaming plan. Shared by the CLI (`plan`) and the GUI (/api/inseason/...).

List format (data/my_roster.txt, data/fa.txt): one player per line,
"Name | TEAM | C,LW" -- Yahoo eligibility; team and positions optional;
# comments.
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from .evaluate import Context, find_players, form, game_value, hold_check
from .trend import trend
from .lineup import best_lineup, can_fit, marginal_values
from .plan import nhl_eligibility, plan_slot, week_key

# EV TOI/GP drop (seconds) that flags a possible role change.
TOI_FLAG_SEC = 90
# Below this many games a skater's season-to-date line is a small sample:
# no "below projection" / "ice time down" flags (the blend already leans
# on the preseason projection). Skaters only miss games when hurt.
MIN_GP_FLAGS = 8
INACTIVE_MARKERS = {"IR", "IR+", "NA", "INJ", "OUT"}


@dataclass
class PlayerList:
    """A parsed roster / free-agent list file."""

    active: dict[int, set[str]] = field(default_factory=dict)
    inactive: dict[int, set[str]] = field(default_factory=dict)  # IR / OUT
    available_from: dict[int, str] = field(default_factory=dict)  # waivers
    tags: dict[int, str] = field(default_factory=dict)  # "# IR-LT", "# DTD"
    missing: list[str] = field(default_factory=list)

    def status(self, pid: int) -> str:
        """FA, W (waivers), OUT (injured free agent) or IR (your IR slot)."""
        if pid in self.inactive:
            return self.inactive_kind.get(pid, "OUT")
        return "W" if pid in self.available_from else "FA"

    inactive_kind: dict[int, str] = field(default_factory=dict)


def _family(position: str) -> str:
    return {"D": "D", "G": "G"}.get(position, "F")


def _loose_match(ctx: Context, name: str, team: str, fam: str | None) -> list:
    """Yahoo and the NHL disagree on first names: nicknames ("Will" /
    "William" Borgen, "Jake" / "Jacob" Middleton, "Freddy" / "Frederick"
    Gaudreau) and Yahoo's initials for long names ("M. Brandsegg-Nygård").
    Same team, same surname, same first initial (and position family) --
    and only if that leaves exactly one player."""
    from .evaluate import _fold
    first, _, last = _fold(name).replace(".", " ").strip().partition(" ")
    last = " ".join(last.split())
    if not first or not last:
        return []
    hits = []
    for ln in ctx.lines.values():
        if ln.team != team or (fam and _family(ln.position) != fam):
            continue
        f2, _, l2 = _fold(ln.name).partition(" ")
        if " ".join(l2.split()) == last and f2[:1] == first[:1]:
            hits.append(ln)
    return hits if len(hits) == 1 else []


def _match(ctx: Context, parts: list[str]):
    hits = find_players(ctx, parts[0])
    team = parts[1] if len(parts) > 1 and parts[1] else None
    want = ({x.strip() for x in parts[2].split(",") if x.strip()}
            if len(parts) > 2 and parts[2] else set())
    fam = ("D" if "D" in want else "G" if "G" in want else "F") if want else None
    if team and len(hits) > 1:
        hits = [h for h in hits if h.team == team] or hits
    if fam and len(hits) > 1:
        # same name, same team (two Elias Petterssons on VAN): match the
        # position family -- D vs G vs forward
        hits = [h for h in hits if _family(h.position) == fam] or hits
    if not hits and team:
        hits = _loose_match(ctx, parts[0], team, fam)
    if not hits:
        return None
    h = hits[0]
    # A different player who happens to share the name: wrong team AND wrong
    # position family (Yahoo's "Sebastian Aho | NYI | D" is not CAR's centre).
    # A team mismatch alone is accepted -- usually a trade one source hasn't
    # caught up with.
    if team and fam and h.team != team and _family(h.position) != fam:
        return None
    return h


def parse_list(ctx: Context, text: str) -> PlayerList:
    """Parse "Name | TEAM | C,LW [| IR | OUT | W 2026-11-02]  # tag" lines.

    IR / OUT / NA players go to ``inactive`` (kept with their positions, so
    they can be listed -- but they never enter lineups, plans or streams);
    "W <date>" records when a waiver player can be added; the "# ..."
    comment (Yahoo's injury tag) is kept in ``tags``. An OUT free agent
    with a return date you set (teams.injury_returns) is active from that
    date instead, via ``available_from``.
    """
    from .teams import injury_returns
    returns = injury_returns()
    pl = PlayerList()
    for raw in text.splitlines():
        body, _, comment = raw.partition("#")
        parts = [x.strip() for x in body.split("|")]
        if not parts[0]:
            continue
        # tolerate a hand-written "Name | TEAM | W 2026-11-02" (no positions)
        if (len(parts) == 3 and parts[2]
                and parts[2].split()[0].upper() in INACTIVE_MARKERS | {"W"}):
            parts = [parts[0], parts[1], "", parts[2]]
        ln = _match(ctx, parts)
        if ln is None:
            pl.missing.append(parts[0])
            continue
        pid = ln.player_id
        elig = ({x.strip() for x in parts[2].split(",") if x.strip()}
                if len(parts) > 2 and parts[2] else nhl_eligibility(ln.position))
        if comment.strip():
            pl.tags[pid] = comment.strip()
        status = parts[3].split() if len(parts) > 3 else []
        if status and status[0].upper() == "OUT" and pid in returns:
            # an injured / holdout free agent you've dated yourself (player
            # card): addable from that date, like a waiver claim
            pl.available_from[pid] = returns[pid]
            pl.active[pid] = elig
            continue
        if status and status[0].upper() in INACTIVE_MARKERS:
            pl.inactive[pid] = elig
            pl.inactive_kind[pid] = "IR" if status[0].upper().startswith("IR") else "OUT"
            continue
        if len(status) > 1 and status[0].upper() == "W":
            pl.available_from[pid] = status[1]
        pl.active[pid] = elig
    return pl


def parse_players(ctx: Context, text: str, inactive: set[int] | None = None,
                  available_from: dict[int, str] | None = None,
                  ) -> tuple[dict[int, set[str]], list[str]]:
    """{player_id: eligible positions} for the ACTIVE players in list text,
    plus unmatched names (see parse_list). IR / OUT players are left out and
    added to ``inactive``; waiver dates go to ``available_from``."""
    pl = parse_list(ctx, text)
    if inactive is not None:
        inactive.update(pl.inactive)
    if available_from is not None:
        available_from.update(pl.available_from)
    return pl.active, pl.missing


def skater_slots(ctx: Context) -> dict[str, int]:
    slots = {k: v for k, v in ctx.league.roster_slots.items()
             if k not in ("BENCH", "G", "IR", "IR+")}
    slots["Util"] = slots.pop("UTIL", 0)
    return slots


def active_slots(ctx: Context) -> dict[str, int]:
    """Every nightly starting slot, goalies included. Goalie game values are
    weighted by start share (expected_line), so G slots fill correctly."""
    slots = skater_slots(ctx)
    g = ctx.league.roster_slots.get("G", 0)
    if g:
        slots["G"] = g
    return slots


def drop_protection(ctx: Context, pid: int, start: str) -> str | None:
    """Why ``pid`` must not be dropped for streamers, or None if he can be.

    Drops are free (only adds count against the weekly limit), but a dropped
    player is gone for good, so a light week or two is never a reason to cut
    a good player. He's protected while his blended per-game value is a HOLD
    (above replacement by ``hold_margin``) -- unless he is severely
    underperforming: ``protect_min_gp`` games (starts for goalies) or more
    and producing below replacement so far this season. Schedule is
    deliberately ignored here.
    """
    ln = ctx.lines[pid]
    h = hold_check(ctx, pid, start, 1)
    if h["verdict"] != "HOLD":
        return None
    obs = form(ctx, ln)["observed"]
    repl = h["replacement_pg"]
    min_gp = ctx.icfg.get("protect_min_gp", 15)
    if ln.gp >= min_gp and obs is not None and obs < repl:
        return None
    return (f"{ln.name} is a hold ({h['form']['team_game']:.2f}/gm vs "
            f"{repl:.2f} replacement): not dropped for streamers")


def lineup_day(cutoff_hour: int = 19, now: datetime.datetime | None = None) -> str:
    """The first day whose lineups are still open: today until the first
    puck drop (``cutoff_hour``, local -- the container runs on
    America/New_York), tomorrow after it. The schedule has no start times,
    so this is a clock rule; weekend matinees start earlier."""
    now = now or datetime.datetime.now()
    day = now.date() if now.hour < cutoff_hour else now.date() + datetime.timedelta(days=1)
    return day.isoformat()


def dates_from(start: str, days: int) -> list[str]:
    s = datetime.date.fromisoformat(start)
    return [(s + datetime.timedelta(days=i)).isoformat() for i in range(days)]


def game_values(ctx: Context, pid: int, dates: list[str],
                locked: set[str] = frozenset()) -> dict[str, float]:
    """Expected value of each of ``pid``'s games in ``dates``. Games on the
    first date for teams in ``locked`` (already started) are dropped."""
    ln = ctx.lines[pid]
    out = {}
    for d, opp in ctx.team_games(ln.team, dates[0], dates[-1]):
        if d == dates[0] and ln.team in locked:
            continue
        out[d] = game_value(ctx, ln, opp, d)
    return out


def luck_json(ctx: Context, pid: int) -> dict | None:
    """Luck for the page: the numbers, a one-line text and (points leagues)
    roughly how many fantasy points it has been worth so far."""
    from .luck import describe
    lk = ctx.luck.get(pid)
    if not lk:
        return None
    ln = ctx.lines.get(pid)
    pts = None
    if ln is not None and ctx.scorer.points:
        v = lambda st: ctx.scorer.value_stats(pid, ln.position, st)  # noqa: E731
        base = v({})
        per = (v({"saves": 1.0}) - v({"goals_against": 1.0})) if ln.is_goalie \
            else v({"goals": 1.0}) - base
        pts = lk["luck"] * per
    return {**{k: lk[k] for k in ("luck", "z", "status", "usual_pct", "expected")},
            "pct": lk.get("sh_pct", lk.get("sv_pct")), "text": describe(lk),
            "points": pts}


def role_json(ctx: Context, pid: int) -> dict | None:
    """Deployment for the page (src/inseason/lines.py), linemates named."""
    from .lines import label
    r = ctx.roles.get(pid)
    if not r:
        return None
    name = lambda q: ctx.lines[q].name if q in ctx.lines else str(q)  # noqa: E731
    out = {k: r.get(k) for k in ("line", "pp", "usual_line", "usual_pp", "change",
                                 "date", "games", "recent_toi", "prior_toi",
                                 "recent_pp_toi", "prior_pp_toi", "es_share", "pp_share")}
    out.update(label=label(r), mates=[{"id": q, "name": name(q)} for q in r.get("mates") or []])
    return out


from .trend import windows_json  # noqa: E402


def _rostered(ctx: Context, pid: int) -> dict | None:
    """% of Yahoo leagues rostering him now, and the change over 3 and 7
    days (src/inseason/rostered.py); None before the first pull."""
    r = ctx.__dict__.get("_rostered") or {}
    now = (r.get(7) or {}).get(pid)
    if not now:
        return None
    return {"pct": now["pct"], "d7": now["delta"], "since7": now["since"],
            "d3": ((r.get(3) or {}).get(pid) or {}).get("delta")}


def _role_flag(role: dict | None) -> str | None:
    if not role or not role.get("change"):
        return None
    was = ", ".join(x for x in (role.get("usual_line"), role.get("usual_pp") or "no PP") if x)
    now = role.get("label") or "no PP"
    return f"{'promoted' if role['change'] == 'up' else 'demoted'}: {now} (was {was})"


def _player_row(ctx: Context, pid: int, elig: set[str], start: str,
                days: int) -> dict:
    ln = ctx.lines[pid]
    f = form(ctx, ln)
    h = hold_check(ctx, pid, start, days)
    t = trend(ctx, ln)
    toi_drop = (ln.toi_pg_prior - ln.toi_pg_obs
                if ln.toi_pg_prior and ln.toi_pg_obs else None)
    flags = []
    small = not ln.is_goalie and ln.gp < MIN_GP_FLAGS
    if small:
        flags.append(f"small sample ({ln.gp} GP)")
    if not small and toi_drop is not None and toi_drop >= TOI_FLAG_SEC:
        flags.append("ice time down")
    if (not small and f["vs_prior_pct"] is not None
            and f["vs_prior_pct"] <= -0.15):
        flags.append("producing below projection")
    if h["verdict"] != "HOLD":
        flags.append(h["verdict"].lower())
    lk, role = luck_json(ctx, pid), role_json(ctx, pid)
    if lk and lk["text"]:
        flags.append(lk["text"])
    if _role_flag(role):
        flags.append(_role_flag(role))
    return {
        "id": pid, "name": ln.name, "team": ln.team, "pos": ln.position,
        "elig": sorted(elig), "gp": ln.gp,
        "prior": f["prior"], "now": f["observed"], "blended": f["blended"],
        "avail": f["avail"], "team_game": f["team_game"],
        "vs_prior_pct": f["vs_prior_pct"],
        "trend": t["per_game"], "trend_pct": t["pct"], "trend_diff": t["diff"],
        "trend_games": t["games"],
        "toi_prior": ln.toi_pg_prior, "toi_now": ln.toi_pg_obs,
        "rank": h["group_rank"], "pool": h["pool_size"],
        "ros_vs_repl": h["ros_vs_replacement"],
        "window_games": len(h["window"]["games"]),
        "verdict": h["verdict"], "flags": flags,
        "luck": lk, "role": role, "rostered": _rostered(ctx, pid),
        "windows": windows_json(ctx, ctx.lines[pid]),
    }


def audit(ctx: Context, roster: dict[int, set[str]], start: str,
          days: int = 9, inactive: set[int] = frozenset()) -> dict:
    """Per-player audit plus how much each adds to your nightly lineup.
    ``inactive`` (IR) players are listed as protected holds and kept out of
    the lineup simulation."""
    dates = dates_from(start, days)
    slots = active_slots(ctx)
    gv = {p: game_values(ctx, p, dates) for p in roster}

    def per_night(r: dict[int, set[str]]):
        return [best_lineup([(p, r[p], gv[p].get(d, 0.0)) for p in r
                             if gv[p].get(d, 0.0) > 0], slots) for d in dates]

    nights = per_night(roster)
    full = sum(t for t, _ in nights)
    rows = []
    for p, elig in roster.items():
        without = per_night({q: e for q, e in roster.items() if q != p})
        row = _player_row(ctx, p, elig, start, days)
        row["lineup_adds"] = full - sum(t for t, _ in without)
        row["starts"] = sum(1 for _, a in nights if p in a)
        rows.append(row)
    rows.sort(key=lambda r: r["team_game"])
    for p in sorted(inactive, key=lambda q: -ctx.scorer.per_game.get(q, 0)):
        if p not in ctx.lines:
            continue
        row = _player_row(ctx, p, nhl_eligibility(ctx.lines[p].position),
                          start, days)
        row.update(verdict="IR", lineup_adds=0.0, starts=0, window_games=0,
                   flags=["injured reserve: hold"]
                   + [f for f in row["flags"] if f.startswith("small")])
        rows.append(row)
    night_rows = []
    for d, (total, assign) in zip(dates, nights):
        used: dict[str, int] = {}
        for s in assign.values():
            used[s] = used.get(s, 0) + 1
        playing = [p for p in roster if gv[p].get(d, 0.0) > 0]
        tonight = [(p, roster[p], gv[p].get(d, 0.0)) for p in playing]
        night_rows.append({
            "date": d, "playing": len(playing), "lineup": total,
            # one arrangement's empty seats ...
            "open": {s: n - used.get(s, 0) for s, n in slots.items()
                     if n - used.get(s, 0) > 0},
            # ... and what can actually be added after re-arranging
            # multi-position starters (counts overlap: see can_fit)
            "can_fit": {k: v for k, v in can_fit(tonight, slots).items() if v},
            "benched": [ctx.lines[p].name for p in playing if p not in assign]})
    return {"players": rows, "nights": night_rows,
            "replacement": ctx.scorer.replacement,
            # who sets the bar (free agents); absent group = formula value
            "replacement_from": ctx.__dict__.get("replacement_from", {})}


def free_agent_table(ctx: Context, fas: dict[int, set[str]] | PlayerList,
                     start: str, days: int = 9,
                     available_from: dict[int, str] | None = None) -> list[dict]:
    """Every available player, best blended value first. Pass a PlayerList
    to include injured (OUT) free agents -- listed with ``status`` "OUT" so
    you can stash one in an IR slot; they never start in plans or streams.
    Each row has ``status`` (FA / W / OUT), ``waiver_until`` and ``tag``."""
    if isinstance(fas, PlayerList):
        pl = fas
    else:
        pl = PlayerList(active=dict(fas), available_from=dict(available_from or {}))
    rows = []
    for p, e in [*pl.active.items(), *pl.inactive.items()]:
        if p not in ctx.lines:
            continue
        row = _player_row(ctx, p, e, start, days)
        row.update(status=pl.status(p), waiver_until=pl.available_from.get(p),
                   tag=pl.tags.get(p))
        if row["status"] == "OUT":
            # can't play now: no keep/drop verdict. Worth an IR slot if he's
            # better than replacement once healthy.
            grp_repl = ctx.scorer.replacement[
                "G" if ctx.lines[p].is_goalie else
                "D" if ctx.lines[p].position == "D" else "F"]
            row["verdict"] = "IR STASH" if row["blended"] > grp_repl else "OUT"
            row["flags"] = [f"injured ({row['tag'] or 'out'})"] + [
                f for f in row["flags"] if f.startswith("small")]
        rows.append(row)
    rows.sort(key=lambda r: -r["team_game"])
    return rows


def screen_candidates(cands: dict[int, set[str]], games: dict[int, dict[str, float]],
                      dates: list[str], hold: int, max_candidates: int = 60,
                      per_night: int = 6) -> dict[int, set[str]]:
    """Keep the candidates that can plausibly win a plan.

    A candidate's lineup value on a night is at most his game value that
    night, so the plan can only pick players who are strong over the window
    or strong on some night. Kept: the top ``max_candidates`` by total game
    value in the window, plus for every night the top ``per_night`` by that
    night's game value at EACH position (C, LW, RW, D, G) -- so an RW for an
    RW-only open night survives even when dozens of C/LW outscore him.
    ``hold`` is always kept. ``max_candidates`` <= 0 disables screening.
    """
    if max_candidates <= 0 or len(cands) <= max_candidates:
        return dict(cands)
    keep = {hold}
    total = {p: sum(games.get(p, {}).values()) for p in cands}
    keep.update(sorted(cands, key=lambda p: -total[p])[:max_candidates])
    for d in dates:
        for pos in ("C", "LW", "RW", "D", "G"):
            pool = [p for p in cands
                    if pos in cands[p] and games.get(p, {}).get(d, 0) > 0]
            keep.update(sorted(pool, key=lambda p: -games[p][d])[:per_night])
    return {p: e for p, e in cands.items() if p in keep}


def roster_plan(ctx: Context, roster: dict[int, set[str]],
                cands: dict[int, set[str]], hold: int, start: str, days: int,
                adds: list[int], locked: set[str] = frozenset(),
                available_from: dict[int, str] | None = None,
                max_candidates: int = 60, force: bool = False,
                injured_until: str | None = None) -> dict:
    """Roster-aware add/drop plan for ``hold``'s roster spot.

    Candidates are screened first (screen_candidates) so a full free-agent
    list (~450 players) doesn't mean ~450 lineup simulations per night.
    A protected hold (drop_protection) is never dropped unless ``force``;
    the result's ``protected`` says why. Goalies count: the lineup has its
    G slots.

    ``injured_until``: the hold is hurt and won't play before this date
    (past the horizon = all of it). His spot is streamed while he sits on
    IR: no protection, his first "drop" is a move to IR, and he can come
    back into the spot on a day he plays without using an add.
    """
    dates = dates_from(start, days)
    roster = dict(roster)
    hold_elig = (cands.get(hold) or roster.get(hold)
                 or nhl_eligibility(ctx.lines[hold].position))
    roster.pop(hold, None)
    cands = dict(cands)
    cands[hold] = hold_elig
    games = {p: game_values(ctx, p, dates) for p in roster}
    games.update({p: game_values(ctx, p, dates, locked) for p in cands})
    if injured_until:
        games[hold] = {d: v for d, v in games[hold].items() if d >= injured_until}
    cands = screen_candidates(cands, games, dates, hold, max_candidates)
    mv = marginal_values(roster, cands, games, dates, active_slots(ctx))
    weeks = sorted({week_key(d) for d in dates})
    budget = {w: (adds[i] if i < len(adds) else adds[-1])
              for i, w in enumerate(weeks)}
    protected = None if force or injured_until else drop_protection(ctx, hold, start)
    # waiver players can't be added before they clear; a protected hold
    # keeps his spot (zero adds available for it)
    pl = plan_slot(hold, mv, dates, {w: 0 for w in weeks} if protected else budget,
                   available_from=available_from,
                   returner=hold if injured_until else None)

    def who(p):
        ln = ctx.lines[p]
        return {"id": p, "name": ln.name, "team": ln.team,
                "elig": sorted(cands.get(p) or roster.get(p) or [])}

    return {
        "hold": who(hold), "dates": dates, "budget": budget,
        "protected": protected, "injured_until": injured_until,
        "keep_value": sum(mv[hold].values()), "plan_value": pl.total,
        # with an injured hold: his first step out is a move to IR, and a
        # step adding him back is his return (no add used)
        "steps": [{"date": s.date, "drop": who(s.drop), "add": who(s.add),
                   "kind": ("return" if injured_until and s.add == hold
                            else "ir" if injured_until and s.drop == hold
                            and s.date < injured_until else "add")}
                  for s in pl.steps],
        "nightly": [{"date": d, "holder": who(pl.holder_by_date[d]),
                     "value": mv[pl.holder_by_date[d]].get(d, 0.0)}
                    for d in dates],
        "singles": [dict(who(p), adds=sum(mv[p].values()), nights=list(mv[p]))
                    for p in sorted(mv, key=lambda p: -sum(mv[p].values()))
                    if p != hold][:12],
    }
