"""Roster build check (src/inseason/build.py) -- hand-worked."""
import json

import pytest

from src.inseason.build import composition, judge
from src.inseason.lineup import best_lineup
from tests.test_inseason import db  # noqa: F401  (pytest fixture)
from tests.test_inseason_gui_api import _client

D1, D2 = "2026-11-02", "2026-11-03"


class FakeSim:
    """Just what composition() reads: dates, slots, games(), night()."""
    def __init__(self, games, slots):
        self.dates, self.slots, self.gv = [D1, D2], slots, games

    def games(self, p):
        return self.gv.get(p, {})

    def night(self, roster, d):
        return best_lineup([(p, e, self.gv[p][d]) for p, e in roster.items()
                            if self.gv.get(p, {}).get(d, 0) > 0], self.slots)


def test_composition_counts():
    """One C seat, one D seat. Two C (1 plays both nights at 2, 2 only D1 at
    1), one D (3, only D2). D1: 1 starts at C, 2 sits, D seat empty.
    D2: 1 at C, 3 at D."""
    sim = FakeSim({1: {D1: 2.0, D2: 2.0}, 2: {D1: 1.0}, 3: {D2: 1.0}}, {"C": 1, "D": 1})
    c = composition(sim, {1: {"C"}, 2: {"C"}, 3: {"D"}})
    C, D = c["positions"]["C"], c["positions"]["D"]
    assert (C["empty"], C["benched"], C["bench_value"], C["rostered"], C["per_seat"]) == (0, 1, 1.0, 2, 2.0)
    assert (D["empty"], D["empty_rate"], D["benched"], D["playing_per_night"]) == (1, 0.5, 0, 0.5)
    assert C["playing_per_night"] == 1.5
    # a C/RW counts half at each; out for the whole window = hurt, not rostered
    c = composition(sim, {1: {"C", "RW"}, 2: {"C"}, 3: {"D"}}, {3: "2026-12-01"})
    assert c["positions"]["C"]["per_seat"] == 1.5
    assert (c["positions"]["D"]["rostered"], c["positions"]["D"]["injured"]) == (0, 1)


def _pos(seats, empty, benched, per_seat, nights=10):
    return {"seats": seats, "empty": empty, "empty_rate": empty / (seats * nights),
            "benched": benched, "per_seat": per_seat}


def test_judge_thin_crowded_malformed():
    """10 nights. C: 2.5 players a seat vs 1.4 league (+1.1 >= 0.5): crowded.
    D: half its seats empty vs 35% league (+15 pts >= 10): thin. G: 9 benched
    games vs 3 league (>= 3 + 0.25*10): crowded. LW: just inside both."""
    comp = {"nights": 10, "positions": {
        "C": _pos(2, 0, 0, 2.5), "D": _pos(4, 20, 0, 0.75), "G": _pos(2, 0, 9, 1.5),
        "LW": _pos(2, 8, 5, 1.8)}}
    avg = {"C": {"empty_rate": 0.3, "benched": 0.5, "per_seat": 1.4},
           "D": {"empty_rate": 0.35, "benched": 0.5, "per_seat": 1.1},
           "G": {"empty_rate": 0.1, "benched": 3.0, "per_seat": 1.5},
           "LW": {"empty_rate": 0.31, "benched": 2.6, "per_seat": 1.31}}
    s = judge(comp, avg, {})
    assert s["thin"] == ["D"] and s["crowded"] == ["C", "G"] and s["malformed"]
    assert "Move a C for a D" in s["text"]
    assert comp["positions"]["LW"]["verdict"] == "ok"
    assert comp["positions"]["D"]["league_empty_rate"] == 0.35
    # balanced: nothing flagged
    s = judge({"nights": 10, "positions": {"C": _pos(2, 6, 1, 1.4)}},
              {"C": {"empty_rate": 0.3, "benched": 0.5, "per_seat": 1.4}}, {})
    assert not s["thin"] and not s["crowded"] and s["text"].startswith("Balanced")


def test_build_endpoint(db, tmp_path, monkeypatch):  # noqa: F811
    """Mine has no goalie, so both G seats sit empty every night: thin at G,
    and the best fix adds the free-agent goalie (into an open spot: four
    players on an 18-man roster). Dee Man is a protected hold
    and is never the drop. Each fix's gain matches re-running the lineups."""
    from src.api import inseason as api
    from src.inseason.roster import dates_from
    from src.inseason.teams import _Sim, league_slots, trade_roster
    from tests.test_inseason_teams import LEAGUE

    c = _client(db, tmp_path, monkeypatch)
    (tmp_path / "league_rosters.json").write_text(json.dumps(dict(LEAGUE, my_team_id=1)))
    (tmp_path / "fa.txt").write_text("Goalie A | AAA | G\n")
    r = c.get("/api/inseason/build?league=t&start=2026-11-01&days=4").json()
    assert r["team"]["mine"] and r["positions"]["G"]["empty_rate"] == 1.0
    assert "G" in r["summary"]["thin"]
    assert {t["name"] for t in r["league"]} == {"Mine", "Theirs"}
    fixes = r["free_agent_fixes"]
    assert fixes and fixes[0]["add"]["name"] == "Goalie A" and fixes[0]["fills"] == ["G"]
    assert all(f["drop"] is None or f["drop"]["name"] != "Dee Man" for f in fixes)
    ctx = api._ctx("t")
    roster, out = trade_roster(ctx, LEAGUE["teams"]["1"]["players"], "2026-11-01")
    sim = _Sim(ctx, r["dates"], league_slots(ctx), out_until=out)
    for f in fixes:
        after = {p: e for p, e in roster.items() if not f["drop"] or p != f["drop"]["id"]}
        after[f["add"]["id"]] = set(f["add"]["elig"])
        assert f["gain"] == pytest.approx(sim.total(after) - sim.total(roster))
    for t in r["trade_fixes"]:
        assert t["my_gain"] > 0.05 and (t["mutual"] or t["close"])
    # another team: its diagnosis, no fixes
    o = c.get("/api/inseason/build?league=t&start=2026-11-01&days=4&team=2").json()
    assert not o["team"]["mine"] and o["free_agent_fixes"] == [] and o["trade_fixes"] == []
    assert c.get("/api/inseason/build?league=t&team=9").status_code == 404


def test_wings_pooled_and_bench_counted_once():
    """Two LW/RW wingers, one LW + one RW seat, plus a C/LW who only plays
    D1 when both wingers do. The optimiser's LW-first fill used to leave RW
    'empty' and LW full; pooled, the wing seats are judged together. The
    C/LW's benched game counts once: half at C, half at the wings."""
    sim = FakeSim({1: {D1: 3.0}, 2: {D1: 2.0, D2: 2.0}, 3: {D1: 1.0}},
                  {"LW": 1, "RW": 1, "C": 0})
    c = composition(sim, {1: {"LW", "RW"}, 2: {"LW", "RW"}, 3: {"C", "LW"}})
    assert "LW" not in c["positions"] and "RW" not in c["positions"]
    W = c["positions"]["W"]
    assert (W["label"], W["seats"], W["empty"], W["empty_rate"]) == ("LW/RW", 2, 1, 0.25)
    assert W["benched"] == 0.5 and c["positions"]["C"]["benched"] == 0.5
    assert W["bench_value"] == 0.5


def test_empty_seat_only_counts_when_a_free_agent_could_fill_it():
    """One D seat; my D plays D1 only. D2's empty seat counts only if a free
    agent D plays D2 -- otherwise it's the schedule, not the roster."""
    sim = FakeSim({1: {D1: 1.0}}, {"D": 1})
    none = composition(sim, {1: {"D"}}, fixable={"D": set()})["positions"]["D"]
    some = composition(sim, {1: {"D"}}, fixable={"D": {D2}})["positions"]["D"]
    assert (none["empty"], none["empty_fixable"], none["fixable_rate"]) == (1, 0, 0.0)
    assert (some["empty_fixable"], some["fixable_rate"]) == (1, 1.0)


def test_lineup_day():
    import datetime

    from src.inseason.roster import lineup_day
    at = lambda h: datetime.datetime(2026, 12, 2, h, 30)  # noqa: E731
    assert lineup_day(19, at(18)) == "2026-12-02"
    assert lineup_day(19, at(22)) == "2026-12-03"


def test_build_window_skips_tonight_and_has_a_floor(db, tmp_path, monkeypatch):  # noqa: F811
    import datetime

    from src.inseason import build
    from tests.test_inseason_teams import LEAGUE
    tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
    monkeypatch.setattr(build, "lineup_day", lambda cutoff=19: tomorrow)  # after puck drop
    c = _client(db, tmp_path, monkeypatch)
    (tmp_path / "league_rosters.json").write_text(json.dumps(dict(LEAGUE, my_team_id=1)))
    today = datetime.date.today()
    r = c.get(f"/api/inseason/build?league=t&start={today}&days=5").json()
    assert r["dates"][0] == (today + datetime.timedelta(days=1)).isoformat()
    assert len(r["dates"]) == 14
