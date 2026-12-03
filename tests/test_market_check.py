"""teams.market_check: would the other manager take a 1-for-1?"""
from types import SimpleNamespace as NS

from src.inseason.teams import market_check


def test_bigger_name_for_smaller_is_not_realistic():
    """You give Cuylle (market 4.0 a game), get Connor (6.0): he gives 50%
    more by the crowd's view -- even if his lineup gains, he says no.
    Within 10% (4.0 for 4.3) is fair; getting the bigger name is fine."""
    ctx = NS(icfg={})
    mkt = {1: 4.0, 2: 6.0, 3: 4.3, 4: 3.0}
    market = NS(per_game=lambda p: mkt[p])
    bad = market_check(ctx, market, give=1, get=2)
    assert not bad["realistic"] and abs(bad["market_tilt"] - 0.5) < 1e-9
    assert market_check(ctx, market, give=1, get=3)["realistic"]
    assert market_check(ctx, market, give=1, get=4)["realistic"]
    assert not market_check(NS(icfg={"trade_realistic_tilt": 0.05}), market, 1, 3)["realistic"]
