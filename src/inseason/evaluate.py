"""Answers for the mid-season assistant: single-game streams, hold/drop
checks over a schedule window, and the team schedule grid."""
from __future__ import annotations

import datetime
import sqlite3
import unicodedata
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

from src.cache import project_all_cached
from src.valuation.league import LeagueConfig
from src.valuation.valuation import value_group

from .model import (
    Line,
    build_lines,
    load_current,
    load_inseason_config,
    load_recent,
    opponent_factors,
    priors_from_projections,
    season_and_as_of,
    team_games_played,
)
from .scoring import GameScorer


@dataclass
class Context:
    league: LeagueConfig
    icfg: dict
    season: int
    as_of: str
    lines: dict[int, Line]
    factors: dict[str, dict[str, float]]
    scorer: GameScorer
    games: list[tuple[str, str, str]]   # (date, home, away), regular season
    # shooting / save luck per player (src/inseason/luck.py)
    luck: dict[int, dict] = field(default_factory=dict)
    # deployment: line, PP unit and TOI windows (src/inseason/lines.py)
    roles: dict[int, dict] = field(default_factory=dict)

    def _index(self) -> "_ScheduleIndex":
        """Per-date counts and per-team game lists, built once per
        ``games`` list (rebuilt if ``games`` is reassigned). Every lookup
        below used to scan the whole season's schedule."""
        idx = self.__dict__.get("_sched_idx")
        if idx is None or idx.games is not self.games:
            idx = _ScheduleIndex(self.games)
            self.__dict__["_sched_idx"] = idx
        return idx

    def team_games(self, team: str | None, start: str, end: str,
                   ) -> list[tuple[str, str]]:
        """(date, opponent) for ``team`` with start <= date <= end."""
        if not team:
            return []
        idx = self._index()
        dates, opps = idx.by_team.get(team, ((), ()))
        lo, hi = bisect_left(dates, start), bisect_right(dates, end)
        return list(zip(dates[lo:hi], opps[lo:hi]))

    def games_on(self, date: str) -> int:
        return self._index().per_date.get(date, 0)

    def avg_team_games(self, start: str, end: str) -> float:
        idx = self._index()
        n = bisect_right(idx.dates, end) - bisect_left(idx.dates, start)
        return 2 * n / len(idx.by_team) if idx.by_team else 0.0

    def schedule_warning(self) -> str | None:
        """Non-None when some date has more games than 32 teams can play
        (a mis-dated schedule ingest)."""
        per: dict[str, int] = {}
        for d, _, _ in self.games:
            per[d] = per.get(d, 0) + 1
        bad = sorted(d for d, n in per.items() if n > 16)
        if not bad:
            return None
        return (f"schedule looks wrong: {per[bad[0]]} games on {bad[0]}"
                f" ({len(bad)} date(s) over 16). Press Refresh data / re-run"
                " uv run python -m src.inseason.ingest")

    def season_end(self) -> str:
        """Last NHL regular-season date."""
        dates = self._index().dates
        return dates[-1] if dates else self.as_of

    # ── the fantasy season: what "rest of season" means ──────────────────
    # Rest-of-season values run to the end of the league's fantasy playoffs
    # (league yaml playoff_window), not the NHL's last day, and a playoff
    # game counts ``playoff_game_weight`` times (inseason.yaml): those weeks
    # decide the title. Without a playoff_window: NHL season end, weight 1.

    def fantasy_end(self) -> str:
        end = self.season_end()
        po = self.league.playoff_window
        return min(end, po[1]) if po else end

    # ``trade_focus`` (settings gear / trade tools) says what you're playing
    # for, and so how much a regular-season game counts against a playoff one:
    #   make_playoffs  every game the same (you need the regular season)
    #   balanced       playoff games x playoff_game_weight (default)
    #   playoffs       your spot is safe: regular season x
    #                  contender_regular_weight, playoffs x
    #                  contender_playoff_weight -- an injured star back in
    #                  time for the playoffs is worth the weeks without him
    def focus(self) -> str:
        """trade_focus, with "auto" resolved from your playoff odds
        (standings.py; set on the context from standings.json)."""
        f = self.icfg.get("trade_focus", "balanced")
        if f == "auto":
            return self.__dict__.get("_auto_focus") or "balanced"
        return f

    def focus_weights(self) -> tuple[float, float]:
        f = self.focus()
        if f == "make_playoffs":
            return 1.0, 1.0
        if f == "playoffs":
            return (float(self.icfg.get("contender_regular_weight", 0.25)),
                    float(self.icfg.get("contender_playoff_weight", 3.0)))
        return 1.0, float(self.icfg.get("playoff_game_weight", 1.0))

    def game_weight(self, date: str) -> float:
        if date > self.fantasy_end():
            return 0.0
        regular, playoff = self.focus_weights()
        po = self.league.playoff_window
        if po and po[0] <= date <= po[1]:
            return playoff
        return regular

    def playoff_games(self, team: str | None) -> int | None:
        """Games ``team`` plays in the fantasy playoffs (None: no window)."""
        po = self.league.playoff_window
        return len(self.team_games(team, po[0], po[1])) if po else None

    def weighted_team_games(self, start: str, end: str) -> float:
        """avg_team_games with each game weighted by game_weight."""
        idx = self._index()
        if not idx.by_team:
            return 0.0
        lo, hi = bisect_left(idx.dates, start), bisect_right(idx.dates, end)
        return 2 * sum(self.game_weight(d) for d in idx.dates[lo:hi]) / len(idx.by_team)


class _ScheduleIndex:
    """Sorted views of a regular-season schedule for O(log n) lookups."""

    def __init__(self, games: list[tuple[str, str, str]]):
        self.games = games
        self.dates = sorted(d for d, _, _ in games)       # one per game
        self.per_date: dict[str, int] = {}
        per_team: dict[str, list[tuple[str, str]]] = {}
        for d, h, a in games:
            self.per_date[d] = self.per_date.get(d, 0) + 1
            per_team.setdefault(h, []).append((d, a))
            per_team.setdefault(a, []).append((d, h))
        # stable sort keeps same-day games in schedule (game_id) order
        self.by_team = {t: (tuple(d for d, _ in g), tuple(o for _, o in g))
                        for t, g in ((t, sorted(g, key=lambda x: x[0]))
                                     for t, g in per_team.items())}


def build_context(db_path: str, league: LeagueConfig,
                  priors: dict[int, dict] | None = None,
                  icfg: dict | None = None) -> Context:
    icfg = icfg or load_inseason_config()
    conn = sqlite3.connect(db_path)
    try:
        season, as_of = season_and_as_of(conn)
        if priors is None:
            # include_inactive: free agents off NHL rosters (call-ups,
            # waiver players) get their own projection as the prior; the
            # league-average fallback made one of them "the best free
            # agent" and set replacement level far too high.
            priors = priors_from_projections(
                project_all_cached(season, db_path, include_inactive=True))
        lines = build_lines(conn, season, priors, icfg)
        for pid, rec in load_recent(conn).items():
            if pid in lines:
                lines[pid].extra["recent"] = rec
        from .advanced import apply as apply_advanced, load_advanced, load_inputs
        # advanced stats; on-ice shooting luck (vs his linemates' career
        # shooting) comes out of assists
        adv = load_advanced(conn, season)
        acfg = icfg.get("advanced") or {}
        from .onice import load_onice
        from .advanced import load_hist
        apply_advanced(lines, adv, acfg, icfg.get("skater_k_games") or {},
                       load_inputs(conn, season, adv, acfg), load_onice(conn, season),
                       load_hist(conn, season), season)
        # season-by-season points trend: declining veterans, rising kids (decline.py)
        from .decline import apply as apply_trend, load as load_trend
        apply_trend(lines, *load_trend(conn, season), season, as_of, icfg)
        # second assists regressed toward what his first assists bring (assists.py)
        from .assists import apply as apply_a2, load as load_a2
        apply_a2(lines, load_a2(conn, season), icfg,
                 (icfg.get("skater_k_games") or {}).get("assists", 30))
        # expected goals: shot quality into the shooting % the projection
        # starts from (xg.py)
        from .xg import apply as apply_xg, player_xg
        # past seasons' play-by-play: finishing talent, goalie GSAx history
        from .history import finishing, load as load_history
        hist_shooters, hist_goalies = load_history(conn, season, acfg.get("history_weights"))
        apply_xg(lines, player_xg(conn, season), acfg, icfg.get("skater_sh_pct_k_shots"),
                 finishing(hist_shooters, acfg.get("finishing_k_xg", 40)))
        # goalie start share leans on who started his team's last games (starts.py)
        from .starts import apply as apply_starts, load_starters
        apply_starts(lines, load_starters(conn, season), icfg)
        # goalies: save % = the shots his team allows + his own skill (gsax.py)
        from .gsax import apply as apply_gsax, load as load_gsax
        apply_gsax(lines, *load_gsax(conn, season), icfg, hist_goalies)
        from .windows import load_windows
        for pid, w in load_windows(conn).items():
            if pid in lines:
                lines[pid].extra["windows"] = w
        skaters, goalies = load_current(conn, season)
        factors = opponent_factors(skaters, goalies, team_games_played(skaters),
                                   icfg["opponent_k_games"])
        # goalie wins from his team's goals and his GA, not results; and
        # per game against the opponent (wins.py)
        from .wins import apply as apply_wins
        apply_wins(lines, goalies, factors, icfg)
        from .deploy import apply as apply_deployment
        from .lines import load_roles
        from .luck import load_luck
        luck = load_luck(conn, season)
        roles = load_roles(conn, as_of)
        # ice time from here on (line / PP changes) scales the blended rates
        apply_deployment(lines, roles, skaters, icfg.get("deployment") or {})
        # a D whose key forwards are out loses some 5v5 assists (onice.py)
        from .onice import apply_star_out, load_pairs
        apply_star_out(lines, load_pairs(conn, season), roles, adv, acfg)
        games = [tuple(r) for r in conn.execute(
            "SELECT game_date, home_abbrev, away_abbrev FROM schedule"
            " WHERE season_id=? AND game_type=2 ORDER BY game_date, game_id",
            (season,))]
    finally:
        conn.close()
    scorer = GameScorer(league, {pid: (ln.position, expected_line(ln, None))
                                 for pid, ln in lines.items()})
    return Context(league, icfg, season, as_of, lines, factors, scorer, games,
                   luck, roles)


def expected_line(line: Line, opp: dict[str, float] | None,
                  assume_start: bool = False) -> dict[str, float]:
    """Expected stats for one TEAM game, weighted by the share of games he
    starts (goalies) or plays (skaters); ``assume_start``: he's confirmed in
    tonight's lineup (single-game streams), share 1.

    ``opp`` is the opponent's factor dict (None = league-average opponent).
    Skaters: goals/assists/PPP scale with opponent goals-against, shots with
    shots-against. Goalies: GA scales with opponent goals-for, saves with
    opponent shots-for; wins by his team vs this opponent (wins.py);
    shutouts and SV% are not opponent-adjusted.
    """
    f = opp or {"ga": 1.0, "sa": 1.0, "gf": 1.0, "sf": 1.0}
    b = line.blended
    if line.is_goalie:
        # assume_start: value of a game he starts (single-game streams --
        # you'd only stream a confirmed starter); otherwise weight by the
        # share of team games he starts.
        s = 1.0 if assume_start else line.start_share
        from .wins import opponent_factor
        w = min(1.0, b["wins"] * opponent_factor(line.extra.get("wins_opp"), opp))
        return {"wins": s * w, "saves": s * b["saves"] * f["sf"],
                "goals_against": s * b["goals_against"] * f["gf"],
                "shutouts": s * b["shutouts"], "games_started": s,
                "save_pct": b["save_pct"]}
    s = 1.0 if assume_start else line.play_share
    return {"goals": s * b["goals"] * f["ga"], "assists": s * b["assists"] * f["ga"],
            "pp_points": s * b["pp_points"] * f["ga"], "shots": s * b["shots"] * f["sa"],
            "hits": s * b["hits"], "blocks": s * b["blocks"],
            "sh_points": s * b.get("sh_points", 0.0)}


def _value(ctx: Context, line: Line, stats: dict[str, float]) -> float:
    return ctx.scorer.value_stats(line.player_id, line.position, stats)


def form(ctx: Context, line: Line) -> dict[str, float | None]:
    """Per-game value: preseason prior vs season-to-date vs blended.

    Goalies: per TEAM game (each weighted by its start share). Skaters: per
    game PLAYED, so an injured-but-productive player isn't shown as
    underperforming; ``avail`` (share of team games he plays) is separate,
    and ``team_game`` = blended x avail is what every decision uses."""
    if line.is_goalie:
        def g(rates, share):
            return dict({k: share * v for k, v in rates.items()
                         if k != "save_pct"},
                        games_started=share, save_pct=rates["save_pct"])
        prior = _value(ctx, line, g(line.prior, line.start_share_prior))
        obs = (_value(ctx, line, g(line.observed, line.start_share_obs))
               if line.gp else None)
    else:
        prior = _value(ctx, line, line.prior)
        obs = _value(ctx, line, line.observed) if line.gp else None
    team_game = ctx.scorer.per_game[line.player_id]
    blended = (team_game if line.is_goalie
               else _value(ctx, line, expected_line(line, None, assume_start=True)))
    diff = (obs - prior) if obs is not None else None
    # A % change is only meaningful against a positive, natural-zero value
    # (fantasy points). Category z-values can sit near 0, so report the
    # difference instead.
    pct = (diff / prior if diff is not None and ctx.scorer.points and prior > 0
           else None)
    return {"prior": prior, "observed": obs, "blended": blended,
            "vs_prior_pct": pct, "vs_prior_diff": diff,
            "avail": line.start_share if line.is_goalie else line.play_share,
            "team_game": team_game}


def game_value(ctx: Context, line: Line, opp: str | None,
               date: str | None = None) -> float:
    """Value of one team game for ``line`` against ``opp``, memoised per
    context: it depends only on the player and the opponent, and windows
    re-ask it for every game of every candidate. ``date``: goalies' start
    chance that night (back-to-backs, goalie_share)."""
    memo = ctx.__dict__.setdefault("_game_value", {})
    key = (line.player_id, opp)
    v = memo.get(key)
    if v is None:
        v = memo[key] = _value(ctx, line,
                               expected_line(line, ctx.factors.get(opp)))
    if date and line.is_goalie and line.start_share > 0:
        v *= goalie_share(ctx, line, date) / line.start_share
    return v


def _prev_day(d: str) -> str:
    import datetime as _dt
    return (_dt.date.fromisoformat(d) - _dt.timedelta(days=1)).isoformat()


def goalie_share(ctx: Context, line: Line, date: str) -> float:
    """Chance ``line`` starts his team's game on ``date``. Normally his
    start share; on the second night of a back-to-back the team's usual
    starter (biggest share) starts goalie_b2b_starter_factor as often and
    his partners split the difference by their shares. Over a season this
    moves a few starts from the starter to the backup, as teams do."""
    f = ctx.icfg.get("goalie_b2b_starter_factor")
    if not f or not line.team or not ctx.team_games(line.team, _prev_day(date), _prev_day(date)):
        return line.start_share
    pool = ctx.__dict__.setdefault("_goalie_pool", {})
    if line.team not in pool:
        pool[line.team] = sorted(
            ((ln.start_share, pid) for pid, ln in ctx.lines.items()
             if ln.is_goalie and ln.team == line.team and ln.start_share > 0),
            reverse=True)
    gs = pool[line.team]
    if not gs:
        return line.start_share
    top_share, top = gs[0]
    if line.player_id == top:
        return top_share * f
    others = sum(sh for sh, _ in gs[1:])
    freed = top_share * (1 - f)
    return line.start_share + (freed * line.start_share / others if others else 0.0)


def player_window(ctx: Context, pid: int, start: str, end: str) -> dict:
    line = ctx.lines[pid]
    off = ctx.icfg["off_night_max_games"]
    games = []
    for d, opp in ctx.team_games(line.team, start, end):
        v = game_value(ctx, line, opp, d)
        games.append({"date": d, "opp": opp, "value": v,
                      "off_night": ctx.games_on(d) <= off})
    return {"games": games, "value": sum(g["value"] for g in games),
            "off_nights": sum(g["off_night"] for g in games)}


def _fa_rank(ctx: Context, group: str) -> int:
    r = ctx.icfg.get("replacement_fa_rank", 1)
    return max(1, int(r.get(group, 1) if isinstance(r, dict) else r))


def apply_waiver_replacement(ctx: Context, available) -> dict[str, str]:
    """Replacement level = a healthy player you could actually pick up in
    YOUR league, per group (F / D / G), instead of the formula's
    (pool size + 1)th player: the Nth best free agent, N =
    ``replacement_fa_rank`` (the last one if the group has fewer).

    N = 1 (the single best free agent) sets the bar with the hottest start
    on the wire -- the max of a few hundred noisy values -- and by
    definition no free agent can then beat it. ``available``: player ids of
    the healthy free agents / waiver players (data/fa.txt's active list). A
    group with none keeps the formula value. Re-applying starts from the
    formula values. Returns {group: name of the player who sets it}."""
    sc = ctx.scorer
    base = ctx.__dict__.setdefault("_formula_replacement", dict(sc.replacement))
    groups: dict[str, list[int]] = {}
    for p in available:
        ln = ctx.lines.get(p)
        if ln is None or not ln.team:
            continue
        groups.setdefault(value_group(ln.position), []).append(p)
    setter: dict[str, int] = {}
    for g, ps in groups.items():
        ps.sort(key=lambda p: (-sc.per_game[p], p))
        setter[g] = ps[min(_fa_rank(ctx, g), len(ps)) - 1]
    sc.replacement = {g: (sc.per_game[setter[g]] if g in setter else v)
                      for g, v in base.items()}
    ctx.__dict__["replacement_from"] = {g: ctx.lines[p].name
                                        for g, p in setter.items()}
    return ctx.__dict__["replacement_from"]


def ros_value(ctx: Context, pid: int, start: str) -> float:
    """Weighted value of every game from ``start`` to the fantasy end."""
    line = ctx.lines[pid]
    return sum(game_value(ctx, line, opp, d) * ctx.game_weight(d)
               for d, opp in ctx.team_games(line.team, start, ctx.fantasy_end()))


def ros_over_replacement(ctx: Context, pid: int, start: str) -> float:
    """ros_value minus a replacement player's on a league-average schedule
    (same weights)."""
    repl = ctx.scorer.replacement[value_group(ctx.lines[pid].position)]
    return (ros_value(ctx, pid, start)
            - repl * ctx.weighted_team_games(start, ctx.fantasy_end()))


def _end(start: str, days: int) -> str:
    return (datetime.date.fromisoformat(start)
            + datetime.timedelta(days=days - 1)).isoformat()


def streams(ctx: Context, date: str, top: int = 25, group: str | None = None,
            likely_available: bool = True,
            taken: set[int] | None = None,
            unavailable: set[int] = frozenset()) -> list[dict]:
    """Best single-game plays on ``date`` (opponent-adjusted).

    ``group``: "F", "D", "G", or "S" (all skaters). Goalies are valued as
    if they start (assume_start) but only listed when their blended start
    share is at least ``stream_goalie_min_start_share``.
    ``taken``: player ids rostered in your league -- excluded when given.
    Otherwise ``likely_available`` keeps only players ranked outside the
    league's rosterable pool by blended per-game value, an approximation of
    the waiver wire.
    """
    sc = ctx.scorer
    min_share = ctx.icfg.get("stream_goalie_min_start_share", 0.0)
    out = []
    for pid, line in ctx.lines.items():
        grp = value_group(line.position)
        if group == "S":
            if grp == "G":
                continue
        elif group and grp != group:
            continue
        if line.is_goalie and line.start_share < min_share:
            continue
        if pid in unavailable:      # on waivers that day, or injured (OUT)
            continue
        if taken is not None:
            if pid in taken:
                continue
        elif likely_available and sc.group_rank[pid] <= sc.pool_sizes[grp]:
            continue
        g = ctx.team_games(line.team, date, date)
        if not g:
            continue
        opp = g[0][1]
        out.append({
            "player_id": pid, "name": line.name, "pos": line.position,
            "team": line.team, "opp": opp, "gp": line.gp,
            "value": _value(ctx, line, expected_line(
                line, ctx.factors.get(opp), assume_start=True)),
            # per game he plays / starts, comparable with tonight's value
            "per_game": (goalie_per_start(ctx)[pid] if line.is_goalie
                         else form(ctx, line)["blended"]),
            "group_rank": sc.group_rank[pid],
            "pool_size": sc.pool_sizes[grp],
            "replacement": (goalie_start_replacement(ctx) if line.is_goalie
                            else sc.replacement[grp]),
            "start_share": line.start_share if line.is_goalie else None,
            **{k: v for k, v in form(ctx, line).items()
               if k in ("vs_prior_pct", "vs_prior_diff")}})
    out.sort(key=lambda r: (-r["value"], r["player_id"]))
    return out[:top]


def goalie_per_start(ctx: Context) -> dict[int, float]:
    """Opponent-neutral value of a game each goalie STARTS (cached)."""
    cache = getattr(ctx, "_g_per_start", None)
    if cache is None:
        cache = {pid: _value(ctx, ln, expected_line(ln, None, assume_start=True))
                 for pid, ln in ctx.lines.items() if ln.is_goalie}
        ctx._g_per_start = cache
    return cache


def goalie_start_replacement(ctx: Context) -> float:
    """Per-start value of the first goalie outside the rosterable pool."""
    sc = ctx.scorer
    n = sc.pool_sizes["G"]
    ranked = sorted((p for p, ln in ctx.lines.items() if ln.is_goalie),
                    key=lambda p: sc.group_rank[p])
    return goalie_per_start(ctx)[ranked[n]] if n < len(ranked) else 0.0


def hold_check(ctx: Context, pid: int, start: str, days: int) -> dict:
    """Short-window and rest-of-season value vs a replacement-level player
    on a league-average schedule, plus a verdict."""
    line = ctx.lines[pid]
    grp = value_group(line.position)
    sc = ctx.scorer
    repl = sc.replacement[grp]
    end = _end(start, days)
    win = player_window(ctx, pid, start, end)
    ros = player_window(ctx, pid, start, ctx.fantasy_end())
    avg_win = ctx.avg_team_games(start, end)
    avg_ros = ctx.avg_team_games(start, ctx.fantasy_end())
    vpg = sc.per_game[pid]
    margin = ctx.icfg["hold_margin"]
    # rest of season over replacement, with his real schedule and playoff
    # weighting, as a share of a replacement player's season from here
    ros_vr = ros_over_replacement(ctx, pid, start)
    ros_scale = abs(repl) * ctx.weighted_team_games(start, ctx.fantasy_end())
    ros_share = ros_vr / ros_scale if ros_scale > 0 else 0.0
    # lenient: a HOLD when either his per-game value or his whole rest of
    # season clears the bar (a riser whose blend still leans on a low
    # projection holds) ...
    if vpg > 0 and (vpg >= repl + margin * abs(repl) or ros_share >= margin):
        verdict = "HOLD"
    elif vpg < repl - ctx.icfg.get("drop_margin", 0.0) * abs(repl):
        verdict = "DROP CANDIDATE"
    else:
        verdict = "BORDERLINE"
    # ... but not when the rest of his season is clearly worth less than a
    # free agent's (by more than the margin: one fewer playoff game, Chabot's
    # 9 vs the league's 9.9, is noise, not a slip) -- as long as
    # enough season is left that one light week can't decide it
    if verdict == "HOLD" and ros_share < -margin and ctx.avg_team_games(
            start, ctx.fantasy_end()) >= ctx.icfg.get("ros_min_games", 20):
        verdict = "BORDERLINE"
    # cold shooting / saving: his numbers should come back, so not a drop
    lk = ctx.luck.get(pid)
    if verdict == "DROP CANDIDATE" and lk and lk.get("status") == "cold":
        verdict = "BORDERLINE"
    return {
        "player_id": pid, "name": line.name, "pos": line.position,
        "team": line.team, "gp": line.gp, "line": line,
        "form": form(ctx, line), "replacement_pg": repl,
        "group_rank": sc.group_rank[pid], "pool_size": sc.pool_sizes[grp],
        "start": start, "end": end, "window": win, "avg_window_games": avg_win,
        "window_vs_replacement": win["value"] - repl * avg_win,
        "ros_games": len(ros["games"]), "avg_ros_games": avg_ros,
        # weighted (playoff games count extra), to the fantasy end
        "ros_vs_replacement": ros_vr, "ros_share": ros_share,
        # what ros_vs_replacement actually counts: games x game_weight
        "ros_weighted_games": sum(ctx.game_weight(g["date"]) for g in ros["games"]),
        "avg_ros_weighted_games": ctx.weighted_team_games(start, ctx.fantasy_end()),
        "ros_playoff_games": ctx.playoff_games(line.team),
        "focus": ctx.focus(), "focus_weights": ctx.focus_weights(),
        "ros_end": ctx.fantasy_end(),
        "luck": lk, "verdict": verdict}


def schedule_grid(ctx: Context, start: str, days: int) -> list[dict]:
    end = _end(start, days)
    off = ctx.icfg["off_night_max_games"]
    teams = sorted({t for _, h, a in ctx.games for t in (h, a)})
    rows = []
    for t in teams:
        g = ctx.team_games(t, start, end)
        rows.append({
            "team": t, "games": len(g),
            "off_nights": sum(1 for d, _ in g if ctx.games_on(d) <= off),
            "opponents": [o for _, o in g],
            "opp_ga_factor": (sum(ctx.factors.get(o, {}).get("ga", 1.0)
                                  for _, o in g) / len(g)) if g else None})
    rows.sort(key=lambda r: (-r["games"], -r["off_nights"], r["team"]))
    return rows


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s or "")
                   if not unicodedata.combining(c)).lower()


def load_taken(ctx: Context, path: str) -> tuple[set[int], list[str]]:
    """Player ids from a text file of names (one per line, # comments).

    Returns (ids, names that matched no player).
    """
    ids: set[int] = set()
    missing: list[str] = []
    with open(path, encoding="utf-8") as f:
        for raw in f:
            name = raw.split("#", 1)[0].strip()
            if not name:
                continue
            hits = find_players(ctx, name)
            if hits:
                ids.add(hits[0].player_id)
            else:
                missing.append(name)
    return ids, missing


def _name_index(ctx: Context) -> dict[str, list[Line]]:
    idx = getattr(ctx, "_names", None)
    if idx is None:
        idx = {}
        for ln in ctx.lines.values():
            idx.setdefault(_fold(ln.name), []).append(ln)
        ctx._names = idx
    return idx


def find_players(ctx: Context, query: str) -> list[Line]:
    """Accent/case-insensitive match on full name: exact (indexed) first,
    then substring."""
    q = _fold(query.strip())
    exact = _name_index(ctx).get(q)
    if exact:
        return list(exact)
    return sorted((ln for ln in ctx.lines.values() if q in _fold(ln.name)),
                  key=lambda ln: -ctx.scorer.per_game[ln.player_id])
