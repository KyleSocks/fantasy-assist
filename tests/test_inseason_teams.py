"""League analysis on the hand-computed world from tests/test_inseason.py
(points league, one team's worth of slots: C1 D1 G1, no LW/RW/Util)."""
import pytest

from src.inseason.evaluate import build_context
from src.inseason.teams import analyze
from src.inseason.yahoo_public import parse_roster, parse_team_links
from tests.test_inseason import ICFG, POINTS, PRIORS, db  # noqa: F401
from tests.test_yahoo_public import TEAM_PAGE

LEAGUE = {"teams": {
    "1": {"name": "Mine", "players": [
        {"name": "Alex Ovechkin", "team": "AAA", "positions": ["C"]},
        {"name": "Depth Wing", "team": "CCC", "positions": ["C"]},
        {"name": "Dee Man", "team": "BBB", "positions": ["D"]},
        {"name": "Dee Two", "team": "CCC", "positions": ["D"]}]},
    "2": {"name": "Theirs", "players": [
        {"name": "Strong Center", "team": "BBB", "positions": ["C"]},
        {"name": "Goalie B", "team": "BBB", "positions": ["G"]}]}}}


def test_team_totals_and_trades(db):  # noqa: F811
    ctx = build_context(db, POINTS, priors=PRIORS, icfg=ICFG)
    r = analyze(ctx, LEAGUE, 1, "2026-11-01", 4)
    mine = next(t for t in r["teams"] if t["mine"])
    assert mine["name"] == "Mine" and not r["unmatched"]
    # lineup total == what the starters scored, split by slot
    assert mine["total"] == pytest.approx(sum(mine["by_slot"].values()))
    # league average per slot is the mean of the two teams
    for s in ("C", "D", "G"):
        assert r["league_avg"][s] == pytest.approx(
            sum(t["by_slot"][s] for t in r["teams"]) / 2)
    # Both of my D play CCC/BBB on 11-02 and 11-04 with one D slot: one sits.
    assert mine["bench"] > 0
    for x in r["trades"]:
        assert x["my_gain"] > 0.05
        assert x["pg_delta"] == pytest.approx(x["get"]["per_game"] - x["give"]["per_game"])
        assert x["mutual"] == (x["their_gain"] > 0.05)
    # I have no goalie (empty G slot) and a D who sits; they have no D
    # (empty D slot). Dee Man for Goalie B fills both holes -> mutual.
    t = next(x for x in r["trades"]
             if x["give"]["name"] == "Dee Man" and x["get"]["name"] == "Goalie B")
    assert t["mutual"] and t["my_gain"] > 1 and t["their_gain"] > 1
    # Strong Center's games are vs CCC (stingy, GA factor 0.5): no gain for
    # Depth Wing, whose games are vs BBB -- schedule/opponent aware.
    assert not any(x["get"]["name"] == "Strong Center" for x in r["trades"])


def test_team_links_and_goalies():
    home = ('<a href="https://hockey.fantasysports.yahoo.com/hockey/19725/5">Robertson&#8217;s '
            'Rules of Hockey</a><a href="/hockey/19725/12">Staalin&#39; for Aho</a>'
            '<a href="/hockey/19725/5">Robertson’s Rules of Hockey</a><a href="/hockey/999/3">X</a>')
    assert parse_team_links(home, 19725) == {5: "Robertson’s Rules of Hockey",
                                             12: "Staalin' for Aho"}
    with_g = parse_roster(TEAM_PAGE, include_goalies=True)
    assert with_g[-1].name == "Jake Oettinger" and with_g[-1].positions == ("G",)
    assert "Jake Oettinger" not in [p.name for p in parse_roster(TEAM_PAGE)]


# ── trade explorer ─────────────────────────────────────────────────────

def _trade_ctx(db):  # noqa: F811
    return build_context(db, POINTS, priors=PRIORS, icfg=dict(ICFG))


def test_market_per_game_leans_on_this_season(db):  # noqa: F811
    from src.inseason.teams import market_per_game
    ctx = _trade_ctx(db)
    # Ovi: prior 3.75/gm, 1.9/gm over 10 GP, market k = 5 (default)
    assert market_per_game(ctx, 1) == pytest.approx((1.9 * 10 + 3.75 * 5) / 15, abs=1e-6)
    # the market reacts to a cold start much more than the model does
    assert market_per_game(ctx, 1) < ctx.scorer.per_game[1]
    ctx.icfg["market_k_games"] = 1e9            # all prior
    assert market_per_game(ctx, 1) == pytest.approx(3.75, abs=1e-6)


def test_trade_options_range_and_labels(db):  # noqa: F811
    """Ordered from 'looks like you win' to 'looks like they win', with
    your model's gain, labels and the sweet-spot flag consistent."""
    from src.inseason.teams import trade_options
    ctx = _trade_ctx(db)
    r = trade_options(ctx, LEAGUE, 1, 1, "2026-11-01", 4, max_tilt=99)
    opts = r["options"]
    assert {o["get"]["name"] for o in opts} == {"Strong Center", "Goalie B"}
    assert [o["market_edge"] for o in opts] == sorted(
        (o["market_edge"] for o in opts), reverse=True)
    from src.inseason.teams import RosLineup, team_players
    mine = team_players(ctx, LEAGUE["teams"]["1"]["players"])[0]
    lineup = RosLineup(ctx, mine, "2026-11-01")
    for o in opts:
        pid = o["get"]["id"]
        # my gain = the swap's change in my rest-of-season lineup
        assert o["my_gain"] == pytest.approx(lineup.gain({1}, {pid: set(o["get"]["elig"])}))
        assert o["lean"] == ("favors you" if o["tilt"] > .15 else
                             "favors them" if o["tilt"] < -.15 else "even")
        assert o["sweet_spot"] == (o["my_gain"] > 0 and o["tilt"] <= .15)
    # Ovi is cold (market below model), Strong Center hot (market above
    # model): the market thinks I'm winning that swap
    sc = next(o for o in opts if o["get"]["name"] == "Strong Center")
    assert sc["market_edge"] > 0
    # a tight tilt cap drops lopsided deals
    tight = trade_options(ctx, LEAGUE, 1, 1, "2026-11-01", 4, max_tilt=1e-6)
    assert all(abs(o["tilt"]) <= 1e-6 for o in tight["options"])


def test_trade_options_requires_my_player(db):  # noqa: F811
    from src.inseason.teams import trade_options
    with pytest.raises(ValueError):
        trade_options(_trade_ctx(db), LEAGUE, 1, 2, "2026-11-01", 4)   # theirs


def test_market_ranks_by_yahoo_signals_and_maps_to_model_values(db):  # noqa: F811
    """The crowd loves Strong Center (100% rostered, hot Fan Pts) and has
    soured on Ovi (20%): Strong Center gets the best forward model value,
    Ovi the next -- the market's rank, priced in model points."""
    from src.inseason.teams import Market
    ctx = _trade_ctx(db)
    rows = [
        {"name": "Strong Center", "team": "BBB", "positions": ["C"], "gp": 10,
         "fpts": 40.0, "pre_rank": 150, "pct_ros": 100.0},
        {"name": "Alex Ovechkin", "team": "AAA", "positions": ["LW"], "gp": 10,
         "fpts": 19.0, "pre_rank": 20, "pct_ros": 20.0},
        {"name": "Depth Wing", "team": "CCC", "positions": ["RW"], "gp": 10,
         "fpts": 8.0, "pre_rank": 400, "pct_ros": 5.0},
    ]
    m = Market(ctx, rows)
    model_f = sorted((ctx.scorer.per_game[p] for p in (1, 2, 3)), reverse=True)
    assert m.per_game(2) == pytest.approx(model_f[0])     # Strong Center
    assert m.per_game(1) == pytest.approx(model_f[1])     # Ovi
    assert m.per_game(3) == pytest.approx(model_f[2])
    assert m.card(2)["pct_ros"] == 100.0 and m.card(2)["market_source"] == "yahoo"
    # name recognition only: Ovi's pre-season rank wins
    m2 = Market(ctx, rows, {"rostered": 0, "points": 0, "name": 1})
    assert m2.per_game(1) == pytest.approx(model_f[0])
    # no Yahoo row -> season-to-date fallback
    from src.inseason.teams import market_per_game
    assert m.per_game(4) == pytest.approx(market_per_game(ctx, 4))
    assert m.card(4)["market_source"] == "season-to-date"
    # in trade_options: Ovi for the crowd's favourite looks like I'm winning
    r = trade_options_with(ctx, m)
    sc = next(o for o in r["options"] if o["get"]["name"] == "Strong Center")
    assert sc["market_edge"] > 0 and sc["get"]["pct_ros"] == 100.0


def trade_options_with(ctx, market):
    from src.inseason.teams import trade_options
    return trade_options(ctx, LEAGUE, 1, 1, "2026-11-01", 4, max_tilt=99, market=market)


# ── package deals with one team ────────────────────────────────────────

def test_partner_trades_packages_cuts_and_offer(db):  # noqa: F811
    from src.inseason.partner import partner_trades
    ctx = _trade_ctx(db)
    r = partner_trades(ctx, LEAGUE, 1, 2, "2026-11-01", 4, offer=([3, 4], [7]))
    assert r["partner"]["name"] == "Theirs"
    from src.inseason.teams import RosLineup, team_players
    mine = team_players(ctx, LEAGUE["teams"]["1"]["players"])[0]
    theirs = team_players(ctx, LEAGUE["teams"]["2"]["players"])[0]
    lineup = RosLineup(ctx, mine, "2026-11-01")
    their_lineup = RosLineup(ctx, theirs, "2026-11-01")
    M = {p["id"]: p["market_value"] for p in r["mine"] + r["theirs"]}
    keeps = {p["id"]: p["lineup_value"] for p in r["mine"]}
    assert all(v >= 0 for v in M.values())       # market floors at 0
    assert r["deals"] and r["found"] >= len(r["deals"])
    for d in r["deals"]:
        assert 1 <= len(d["give"]) <= 2 and 1 <= len(d["get"]) <= 2
        assert d["my_gain"] > 0 and d["tilt"] >= -0.6
        # taking back more players than you send cuts the ones who add
        # least to your lineup
        assert len(d["my_cut"]) == max(len(d["get"]) - len(d["give"]), 0)
        assert len(d["their_cut"]) == max(len(d["give"]) - len(d["get"]), 0)
        rest = [p for p in mine if p not in d["give"] and p not in d["my_cut"]]
        assert all(keeps[c] <= keeps[p] for c in d["my_cut"] for p in rest)
        # my gain: exact rest-of-season lineup simulation
        assert d["my_gain"] == pytest.approx(lineup.gain(
            {*d["give"], *d["my_cut"]}, {p: theirs[p] for p in d["get"]}))
        assert d["their_view"] == pytest.approx(
            sum(M[p] for p in d["give"]) - sum(M[p] for p in d["get"])
            - sum(M[p] for p in d["their_cut"]))
        # their gain: the same simulation on their roster
        assert d["their_gain"] == pytest.approx(their_lineup.gain(
            {*d["get"], *d["their_cut"]}, {p: mine[p] for p in d["give"]}))
        # a sweet spot also needs their own lineup not to get worse
        assert d["sweet_spot"] == (d["tilt"] >= -0.15 and d["their_gain"] >= 0)
        assert "my_fit" in d and "their_fit" in d
    # sweet spots first
    flags = [d["sweet_spot"] for d in r["deals"]]
    assert flags == sorted(flags, reverse=True)
    # 2-for-1 offer: they must cut one of their own, I lose nothing extra
    o = r["offer"]
    assert o["give"] == [3, 4] and o["get"] == [7]
    assert len(o["their_cut"]) == 1 and o["my_cut"] == []
    # a deal that looks even by name value but makes their team worse
    # isn't a sweet spot
    assert any(not d["sweet_spot"] and d["tilt"] >= -0.15 and d["their_gain"] < 0
               for d in r["deals"]) or all(d["their_gain"] >= 0 for d in r["deals"])
    # 1-for-1 only
    one = partner_trades(ctx, LEAGUE, 1, 2, "2026-11-01", 4, max_size=1)
    assert all(len(d["give"]) == len(d["get"]) == 1 for d in one["deals"])


def test_partner_trades_rejects_bad_input(db):  # noqa: F811
    from src.inseason.partner import partner_trades
    ctx = _trade_ctx(db)
    with pytest.raises(ValueError):
        partner_trades(ctx, LEAGUE, 1, 1, "2026-11-01", 4)      # myself
    with pytest.raises(ValueError):
        partner_trades(ctx, LEAGUE, 1, 2, "2026-11-01", 4, offer=([7], [3]))  # swapped


def test_partner_trades_ticked_players_filter_deals(db):  # noqa: F811
    """Ticking 2 of mine + 1 of theirs lists only deals with all three --
    2-for-1 and 2-for-2 with one more of theirs -- losses included."""
    from src.inseason.partner import partner_trades
    ctx = _trade_ctx(db)
    r = partner_trades(ctx, LEAGUE, 1, 2, "2026-11-01", 4, require=([3, 4], [7]))
    assert r["constrained"]
    combos = {(tuple(sorted(d["give"])), tuple(sorted(d["get"]))) for d in r["deals"]}
    # their roster is Strong Center (2) + Goalie B (7): exactly two packages
    assert combos == {((3, 4), (7,)), ((3, 4), (2, 7))}
    keys = [(not d["sweet_spot"], -d["my_gain"]) for d in r["deals"]]
    assert keys == sorted(keys)        # likely-accept first, then my gain
    # one side ticked: every deal has him, sizes 1-2 on both sides
    one = partner_trades(ctx, LEAGUE, 1, 2, "2026-11-01", 4, require=([1], []))
    assert one["deals"] and all(1 in d["give"] for d in one["deals"])
    assert {len(d["give"]) for d in one["deals"]} == {1, 2}
    with pytest.raises(ValueError):    # 3 ticks on one side
        partner_trades(ctx, LEAGUE, 1, 2, "2026-11-01", 4, require=([1, 3, 4], []))
    with pytest.raises(ValueError):    # 2 ticks in 1-for-1 mode
        partner_trades(ctx, LEAGUE, 1, 2, "2026-11-01", 4, max_size=1, require=([1, 3], []))


# ── rest of season = lineup value through the fantasy playoffs ────────

def test_ros_lineup_bench_player_is_worth_only_his_open_nights(db):  # noqa: F811
    """One D slot. Dee Two (CCC) plays 11-01 vs AAA, 11-02 and 11-04 vs BBB;
    Dee Man (BBB) plays 11-02 and 11-04 vs CCC, 11-03 vs AAA. Losing Dee
    Two costs his 11-01 game (no other D plays) plus, on the two shared
    nights, only what he beats Dee Man by."""
    from src.inseason.evaluate import game_value
    from src.inseason.teams import RosLineup, team_players
    ctx = _trade_ctx(db)
    mine = team_players(ctx, LEAGUE["teams"]["1"]["players"])[0]
    r = RosLineup(ctx, mine, "2026-11-01")
    dt, dm = ctx.lines[5], ctx.lines[4]
    shared = 2 * max(game_value(ctx, dt, "BBB") - game_value(ctx, dm, "CCC"), 0)
    assert r.loss_without(5) == pytest.approx(game_value(ctx, dt, "AAA") + shared)
    # Goalie B fills my empty G slot: every game of his counts
    gb = ctx.lines[7]
    assert r.gain_with(7, {"G"}) == pytest.approx(
        2 * game_value(ctx, gb, "CCC") + game_value(ctx, gb, "AAA"))


def test_fantasy_end_and_playoff_weight(db):  # noqa: F811
    """Fantasy playoffs = 11-03 only, weight 2: 11-04 doesn't count, 11-03
    counts double. Ovi (AAA) plays 11-01 vs CCC and 11-03 vs BBB."""
    from src.inseason.evaluate import game_value, hold_check, ros_value
    ctx = _trade_ctx(db)
    ctx.league = POINTS.model_copy(update={
        "regular_window": ("2026-10-01", "2026-11-02"),
        "playoff_window": ("2026-11-03", "2026-11-03")})
    ctx.icfg["playoff_game_weight"] = 2.0
    assert ctx.season_end() == "2026-11-04" and ctx.fantasy_end() == "2026-11-03"
    assert [ctx.game_weight(d) for d in ("2026-11-02", "2026-11-03", "2026-11-04")] == [1, 2, 0]
    # games 11-01, 11-02 (weight 1) + 11-03 (weight 2) = 4, x2 teams / 3 teams
    assert ctx.weighted_team_games("2026-11-01", "2026-11-04") == pytest.approx(8 / 3)
    ovi = ctx.lines[1]
    expect = game_value(ctx, ovi, "CCC") + 2 * game_value(ctx, ovi, "BBB")
    assert ros_value(ctx, 1, "2026-11-01") == pytest.approx(expect)
    h = hold_check(ctx, 1, "2026-11-01", 4)
    assert h["ros_end"] == "2026-11-03" and h["ros_games"] == 2
    assert h["ros_vs_replacement"] == pytest.approx(
        expect - ctx.scorer.replacement["F"] * 8 / 3)


def test_waiver_replacement_is_best_free_agent(db):  # noqa: F811
    """Formula replacement: F 2.445 (Strong Center), D 1.495 (Dee Two). With
    Depth Wing + Dee Two the only free agents, F replacement drops to Depth
    Wing's value, D stays Dee Two's, G (no free agent) keeps the formula."""
    from src.inseason.evaluate import apply_waiver_replacement
    ctx = _trade_ctx(db)
    formula = dict(ctx.scorer.replacement)
    by = apply_waiver_replacement(ctx, {3, 5})
    assert by == {"F": "Depth Wing", "D": "Dee Two"}
    assert ctx.scorer.replacement["F"] == pytest.approx(ctx.scorer.per_game[3])
    assert ctx.scorer.replacement["D"] == pytest.approx(1.495)
    assert ctx.scorer.replacement["G"] == pytest.approx(formula["G"])
    # re-applying starts from the formula, not the last result
    apply_waiver_replacement(ctx, set())
    assert ctx.scorer.replacement == pytest.approx(formula)


def test_open_roster_spot_gets_best_free_agent(db):  # noqa: F811
    """Give Depth Wing + Dee Man for Strong Center: one spot opens. Goalie A
    (a free agent) fills my empty G slot, so the deal is worth the lineup
    with Strong Center AND Goalie A."""
    from src.inseason.partner import partner_trades
    from src.inseason.teams import RosLineup, team_players
    ctx = _trade_ctx(db)
    mine = team_players(ctx, LEAGUE["teams"]["1"]["players"])[0]
    lineup = RosLineup(ctx, mine, "2026-11-01")
    r = partner_trades(ctx, LEAGUE, 1, 2, "2026-11-01", 4, require=([3, 4], [2]),
                       free_agents={6: {"G"}})
    d = next(x for x in r["deals"] if x["give"] == [3, 4] and x["get"] == [2])
    assert d["my_adds"] == [6]
    with_fa = lineup.gain({3, 4}, {2: {"C"}, 6: {"G"}})
    assert d["my_gain"] == pytest.approx(with_fa)
    assert with_fa > lineup.gain({3, 4}, {2: {"C"}})
    assert [p["name"] for p in r["free_agents"]] == ["Goalie A"]
    # without free agents the spot is worth 0
    r0 = partner_trades(ctx, LEAGUE, 1, 2, "2026-11-01", 4, require=([3, 4], [2]))
    d0 = next(x for x in r0["deals"] if x["give"] == [3, 4] and x["get"] == [2])
    assert d0["my_adds"] == [] and d0["my_gain"] < d["my_gain"]


def test_market_points_signal_is_season_total_by_default(db):  # noqa: F811
    """Strong Center: 40 Fan Pts in 10 GP (4.0/gm). Ovi: 30 in 5 GP (6.0/gm,
    missed games). Points only: the trade screen's total ranks Strong Center
    first; per game ranks Ovi first."""
    from src.inseason.teams import Market
    ctx = _trade_ctx(db)
    rows = [{"name": "Strong Center", "team": "BBB", "positions": ["C"], "gp": 10, "fpts": 40.0},
            {"name": "Alex Ovechkin", "team": "AAA", "positions": ["LW"], "gp": 5, "fpts": 30.0}]
    w = {"rostered": 0, "points": 1, "name": 0}
    top = max(ctx.scorer.per_game[1], ctx.scorer.per_game[2])
    assert Market(ctx, rows, w).per_game(2) == pytest.approx(top)
    ctx.icfg["market_points"] = "per_game"
    assert Market(ctx, rows, w).per_game(1) == pytest.approx(top)


def test_waiver_replacement_nth_best_free_agent(db):  # noqa: F811
    """Forwards by per-game value: Ovechkin 2.825, Strong Center 2.445,
    Depth Wing. With all three free agents and replacement_fa_rank F: 2 the
    bar is the 2nd best (Strong Center), so the best free agent reads above
    replacement. D has two free agents and rank 5 -> the last one (Dee Two,
    1.495). An int applies to every group."""
    from src.inseason.evaluate import apply_waiver_replacement, hold_check
    ctx = _trade_ctx(db)
    ctx.icfg["replacement_fa_rank"] = {"F": 2, "D": 5}
    by = apply_waiver_replacement(ctx, {1, 2, 3, 4, 5})
    assert by == {"F": "Strong Center", "D": "Dee Two"}
    assert ctx.scorer.replacement["F"] == pytest.approx(2.445)
    assert ctx.scorer.replacement["D"] == pytest.approx(1.495)
    assert hold_check(ctx, 1, "2026-11-01", 4)["verdict"] == "HOLD"
    ctx.icfg["replacement_fa_rank"] = 1
    assert apply_waiver_replacement(ctx, {1, 2, 3})["F"] == "Alex Ovechkin"
    assert ctx.scorer.replacement["F"] == pytest.approx(2.825)


# Strong Center on their IR, Dee Two on mine. IR = 2 days here (0.3 weeks
# rounds to 2), so from 2026-11-01 both are back 2026-11-03: Strong
# Center's 11-02 game doesn't count, his later ones do.
IR_LEAGUE = {"teams": {
    "1": {"name": "Mine", "players": [
        *LEAGUE["teams"]["1"]["players"][:3],
        {"name": "Dee Two", "team": "CCC", "positions": ["D"], "inactive": True,
         "injury": "IR"}]},
    "2": {"name": "Theirs", "players": [
        {"name": "Strong Center", "team": "BBB", "positions": ["C"], "inactive": True,
         "injury": "IR"},
        {"name": "Goalie B", "team": "BBB", "positions": ["G"]}]}}}


def _ir_ctx(db):  # noqa: F811
    return build_context(db, POINTS, priors=PRIORS,
                         icfg=dict(ICFG, trade_injury_weeks={"IR": 0.3}))


def test_trade_roster_keeps_injured_players_with_a_return_date(db):  # noqa: F811
    from src.inseason.teams import injury_weeks, trade_roster
    ctx = _ir_ctx(db)
    roster, out = trade_roster(ctx, IR_LEAGUE["teams"]["2"]["players"], "2026-11-01")
    assert set(roster) == {2, 7} and out == {2: "2026-11-03"}
    # defaults by Yahoo tag, then the IR/OUT marker
    plain = _trade_ctx(db)
    assert injury_weeks(plain, "IR-LT", "IR") == 10 and injury_weeks(plain, None, "IR") == 3
    assert injury_weeks(plain, "O", "OUT") == 1 and injury_weeks(plain, "weird", None) == 3


def test_injured_players_are_tradeable(db):  # noqa: F811
    from src.inseason.evaluate import ros_over_replacement
    from src.inseason.partner import partner_trades
    from src.inseason.teams import RosLineup, analyze, trade_options, trade_roster
    ctx = _ir_ctx(db)
    mine, out = trade_roster(ctx, IR_LEAGUE["teams"]["1"]["players"], "2026-11-01")
    out_until = {**out, 2: "2026-11-03"}
    lineup = RosLineup(ctx, mine, "2026-11-01", out_until)
    r = partner_trades(ctx, IR_LEAGUE, 1, 2, "2026-11-01", 4, offer=([3], [2]))
    sc = next(p for p in r["theirs"] if p["id"] == 2)
    assert sc["out_until"] == "2026-11-03"
    # worth only the games after he's back, and nothing over replacement
    # while he's out
    assert sc["lineup_value"] == pytest.approx(lineup.gain_with(2, {"C"}))
    assert lineup.sim.games(2) and min(lineup.sim.games(2)) >= "2026-11-03"
    assert sc["ros_value"] == pytest.approx(ros_over_replacement(ctx, 2, "2026-11-03"))
    assert any(p["id"] == 5 and p["out_until"] for p in r["mine"])       # my IR guy too
    # Depth Wing (healthy) for Strong Center (IR): he goes to my IR slot, so
    # I cut no one and have an open active spot; they take a healthy player
    # for an IR one, so they must cut one of theirs.
    o = r["offer"]
    assert o["my_cut"] == [] and o["their_cut"] == [7]
    # Shop my IR player; the league tab lists both injured players
    s = trade_options(ctx, IR_LEAGUE, 1, 5, "2026-11-01", 4, max_tilt=99)
    assert s["give"]["out_until"] == "2026-11-03"
    a = analyze(ctx, IR_LEAGUE, 1, "2026-11-01", 4)
    listed = {p["id"]: p["out_until"] for t in a["teams"] for p in t["players"]}
    assert listed[2] == listed[5] == "2026-11-03" and listed[1] is None


def test_trade_focus_weights(db):  # noqa: F811
    """Playoffs 2026-11-04 to 2026-11-05 here. balanced: playoff games x
    playoff_game_weight; make_playoffs: all 1; playoffs (spot safe):
    regular x contender_regular_weight, playoffs x contender_playoff_weight."""
    import copy
    ctx = build_context(db, POINTS, priors=PRIORS, icfg=dict(ICFG, playoff_game_weight=2.0))
    ctx.league = copy.copy(ctx.league)
    ctx.league.playoff_window = ["2026-11-04", "2026-11-05"]
    assert (ctx.game_weight("2026-11-02"), ctx.game_weight("2026-11-04")) == (1.0, 2.0)
    ctx.icfg["trade_focus"] = "make_playoffs"
    assert (ctx.game_weight("2026-11-02"), ctx.game_weight("2026-11-04")) == (1.0, 1.0)
    ctx.icfg.update(trade_focus="playoffs", contender_regular_weight=0.25, contender_playoff_weight=3.0)
    assert (ctx.game_weight("2026-11-02"), ctx.game_weight("2026-11-04")) == (0.25, 3.0)
    assert ctx.game_weight("2026-11-06") == 0.0              # after the fantasy season


def test_your_return_date_beats_the_tag(db):  # noqa: F811
    """Set Strong Center back 2026-11-05: trade tools use it while he's
    listed injured; clearing it goes back to the tag estimate (11-03)."""
    from src.inseason.teams import injury_returns, set_injury_return, trade_roster
    ctx = _ir_ctx(db)
    set_injury_return(2, "2026-11-05")
    assert injury_returns() == {2: "2026-11-05"}
    assert trade_roster(ctx, IR_LEAGUE["teams"]["2"]["players"], "2026-11-01")[1] == {2: "2026-11-05"}
    # a date already past counts from the start
    set_injury_return(2, "2026-10-01")
    assert trade_roster(ctx, IR_LEAGUE["teams"]["2"]["players"], "2026-11-01")[1] == {2: "2026-11-01"}
    set_injury_return(2, None)
    assert trade_roster(ctx, IR_LEAGUE["teams"]["2"]["players"], "2026-11-01")[1] == {2: "2026-11-03"}
    with pytest.raises(ValueError):
        set_injury_return(2, "next week")


def test_stop_gap_for_an_injured_pickup_ends_when_he_returns(db):  # noqa: F811
    """Depth Wing (healthy) for Strong Center (IR, back 11-03): an active
    spot opens and Goalie A fills it, but only until Strong Center is back
    -- then the stop-gap goes. So the deal is worth Strong Center from 11-03
    plus Goalie A before 11-03."""
    from src.inseason.partner import partner_trades
    from src.inseason.teams import RosLineup, trade_roster
    ctx = _ir_ctx(db)
    mine, out = trade_roster(ctx, IR_LEAGUE["teams"]["1"]["players"], "2026-11-01")
    r = partner_trades(ctx, IR_LEAGUE, 1, 2, "2026-11-01", 4, offer=([3], [2]),
                       free_agents={6: {"G"}})
    o = r["offer"]
    assert o["my_adds"] == [6] and o["my_adds_until"] == ["2026-11-03"]
    lineup = RosLineup(ctx, mine, "2026-11-01", {**out, 2: "2026-11-03"})
    lineup.sim.until = {6: "2026-11-03"}
    capped = lineup.gain({3}, {2: {"C"}, 6: {"G"}})
    lineup.sim.until = {}
    assert o["my_gain"] == pytest.approx(capped)
    assert capped < lineup.gain({3}, {2: {"C"}, 6: {"G"}})     # a permanent add would be worth more



def test_your_return_date_counts_for_an_active_listed_player(db):  # noqa: F811
    """Goalie B isn't on IR at Yahoo, but you know he's out until 11-04:
    trades count him from then. A date already past changes nothing."""
    from src.inseason.teams import set_injury_return, trade_roster
    ctx = _ir_ctx(db)
    set_injury_return(7, "2026-11-04")
    assert trade_roster(ctx, IR_LEAGUE["teams"]["2"]["players"], "2026-11-01")[1] == {
        2: "2026-11-03", 7: "2026-11-04"}
    set_injury_return(7, "2026-10-01")
    assert 7 not in trade_roster(ctx, IR_LEAGUE["teams"]["2"]["players"], "2026-11-01")[1]


def test_ir_spot_without_an_injury_tag_is_back(db):  # noqa: F811
    """Yahoo drops the tag when a player is healthy but still sitting in an
    IR spot (Carlsson, Dec 4). The old reading -- "IR" marker -> 3 weeks
    from today, recomputed every day -- kept him out forever."""
    from src.inseason.teams import trade_roster
    ctx = _ir_ctx(db)
    players = [{"name": "Dee Two", "team": "CCC", "positions": ["D"], "inactive": True}]
    assert trade_roster(ctx, players, "2026-11-01")[1] == {5: "2026-11-01"}
