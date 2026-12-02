"""Goalie wins (src/inseason/wins.py), worked by hand."""
from __future__ import annotations

import pytest

from src.inseason import wins
from src.inseason.evaluate import expected_line
from src.inseason.model import Line

CFG = {"goalie_k_starts": {"wins": 20}, "goalie_wins": {"pyth_exp": 2.0}}


def g(pid=6, team="AAA", prior_w=0.5):
    return Line(pid, "G", "G", team, 10, {"wins": prior_w}, {}, {"wins": 0.6, "saves": 25.0,
                "goals_against": 2.5, "shutouts": 0.1, "save_pct": 0.909}, start_share=0.7)


def test_pyth():
    # 1.2^2 / (1.2^2 + .8^2) = 1.44 / 2.08
    assert wins.pyth(1.2, 0.8, 2) == pytest.approx(0.692308, abs=1e-6)
    assert wins.pyth(0, 0, 2) == 0.5


def test_deserved_wins_replace_actual():
    """League GA a start = 50 / 20 = 2.5. Goalie 6: 20 GA in 10 starts ->
    .8 of league; his team scores 1.2x -> p = .692308, deserved 6.923 wins
    (he has 7). Blend with .5 prior, k 20: (10 + 6.92308) / 30 = .564103."""
    goalies = {6: {"games_started": 10, "wins": 7, "goals_against": 20},
               7: {"games_started": 10, "wins": 3, "goals_against": 30}}
    factors = {"AAA": {"gf": 1.2, "ga": 0.9, "sf": 1, "sa": 1}}
    lines = {6: g()}
    wins.apply(lines, goalies, factors, CFG)
    w = lines[6].extra["wins"]
    assert w["ga_rel"] == pytest.approx(0.8) and w["p"] == pytest.approx(0.692308, abs=1e-6)
    assert w["deserved"] == pytest.approx(6.92308, abs=1e-5) and w["actual"] == 7
    assert w["before"] == 0.6
    assert lines[6].blended["wins"] == pytest.approx(0.564103, abs=1e-6)
    # off: plain blend kept
    lines = {6: g()}
    wins.apply(lines, goalies, factors, dict(CFG, goalie_wins={"pyth": False}))
    assert lines[6].blended["wins"] == 0.6 and "wins" not in lines[6].extra


def test_opponent_factor_and_expected_line():
    """His team: gf 1.2, ga .9 (p vs average = 1.44/2.25 = .64). Opponent:
    gf .8, ga 1.1 -> his team's goals 1.32, against .72: p = 1.7424 /
    2.2608 = .770701; factor .770701/.64 = 1.204220. Wins in the game:
    .7 starts x .6 x 1.20422 = .505772."""
    lines = {6: g()}
    wins.apply(lines, {}, {"AAA": {"gf": 1.2, "ga": 0.9, "sf": 1, "sa": 1}}, CFG)
    opp = {"gf": 0.8, "ga": 1.1, "sf": 1.0, "sa": 1.0}
    assert wins.opponent_factor(lines[6].extra["wins_opp"], opp) == pytest.approx(1.204220, abs=1e-6)
    e = expected_line(lines[6], opp)
    assert e["wins"] == pytest.approx(0.7 * 0.6 * 1.204220, abs=1e-6)
    # league-average opponent (None): unchanged
    assert expected_line(lines[6], None)["wins"] == pytest.approx(0.42)
    # clamped: a mismatch can't move it past max_factor
    w = dict(lines[6].extra["wins_opp"], hi=1.1)
    assert wins.opponent_factor(w, opp) == 1.1
    # opponent step off: no wins_opp attached
    lines = {6: g()}
    wins.apply(lines, {}, {"AAA": {"gf": 1.2, "ga": 0.9}}, dict(CFG, goalie_wins={"opponent": False}))
    assert "wins_opp" not in lines[6].extra
