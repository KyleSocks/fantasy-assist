"""Roster-build diagnostic: replays build.py night by night and flags
anything that can't be right. Run inside the container:

  docker exec -w /app fantasy-assist python data/diag_build.py [START] [DAYS] [LEAGUE]

Read-only: writes nothing, prints JSON-ish text to stdout.
"""
import json
import sys
from collections import Counter

from src.api import inseason as ins
from src.inseason.build import POSITIONS, build_report, composition
from src.inseason.roster import dates_from
from src.inseason.teams import _Sim, league_slots, trade_roster

start = ins._day(sys.argv[1] if len(sys.argv) > 1 else None)
days = int(sys.argv[2]) if len(sys.argv) > 2 else 21
league = sys.argv[3] if len(sys.argv) > 3 else None

ctx = ins._ctx(league)
d = ins._dir(ctx)
lpath = d / ins.LEAGUE_FILE
data = json.loads(lpath.read_text(encoding="utf-8")) if lpath.exists() else None


def h(t):
    print(f"\n===== {t} =====")


h("CONTEXT")
print("league:", ctx.league.name, "| as_of:", ctx.as_of, "| start:", start, "| days:", days)
print("scoring:", "points" if ctx.scorer.points else "categories (z)")
print("roster_slots:", dict(ctx.league.roster_slots))
print("sim slots:", league_slots(ctx))
print("build cfg:", {k: v for k, v in ctx.icfg.items() if k.startswith("build_")})
print("data dir:", d, "| league file:", lpath.exists())
if not data:
    sys.exit("no league_rosters file -> no league baseline; press Refresh first")

dates = dates_from(start, days)
slots = league_slots(ctx)
me = int(data["my_team_id"])

h("SCHEDULE COVERAGE (NHL games per date in window)")
teams = sorted({ln.team for ln in ctx.lines.values() if ln.team})
per_date = Counter()
for t in teams:
    for dd, _ in ctx.team_games(t, dates[0], dates[-1]):
        per_date[dd] += 1
for dd in dates:
    print(dd, "teams playing:", per_date.get(dd, 0))

rosters, out_until, names, unparsed = {}, {}, {}, {}
for tid, t in data["teams"].items():
    r, ou = trade_roster(ctx, t["players"], start)
    rosters[int(tid)] = r
    out_until.update(ou)
    names[int(tid)] = t.get("name") or tid
    got = {ctx.lines[p].name for p in r if p in ctx.lines}
    unparsed[int(tid)] = [p["name"] for p in t["players"] if p["name"] not in got]

h("PARSE CHECK (Yahoo names that didn't match a player -> silently missing!)")
for tid, miss in unparsed.items():
    print(f"{names[tid]}: {len(data['teams'][str(tid)]['players'])} on Yahoo, "
          f"{len(rosters[tid])} parsed", "| MISSING:" if miss else "", miss or "")

sim = _Sim(ctx, dates, slots, out_until=out_until)
mine = rosters[me]

h(f"MY ROSTER ({names[me]})")
for p, e in sorted(mine.items(), key=lambda kv: -ctx.scorer.per_game.get(kv[0], 0)):
    ln = ctx.lines[p]
    g = sim.games(p)
    raw = [dd for dd, _ in ctx.team_games(ln.team, dates[0], dates[-1])]
    yahoo = next((x for x in data["teams"][str(me)]["players"] if x["name"] == ln.name), {})
    print(f"{ln.name:24} {ln.team:4} elig={sorted(e)} yahoo_pos={yahoo.get('positions')} "
          f"inactive={yahoo.get('inactive')} inj={yahoo.get('injury')} "
          f"per_game={ctx.scorer.per_game.get(p, 0):.3f} out_until={out_until.get(p)} "
          f"team_games={len(raw)} counted_games={len(g)} "
          f"nonpositive_games={sum(1 for v in g.values() if v <= 0)}")

h("MY NIGHTLY LINEUPS")
bad = 0
for dd in dates:
    total, assign = sim.night(mine, dd)
    playing = {p: v for p in mine if (v := sim.games(p).get(dd, 0.0)) > 0}
    used = Counter(assign.values())
    empty = {s: n - used.get(s, 0) for s, n in slots.items() if n - used.get(s, 0)}
    bench = [p for p in playing if p not in assign]
    print(f"{dd} total={total:.2f} playing={len(playing)} "
          f"empty={empty or '-'} "
          f"start={{{', '.join(f'{ctx.lines[p].name}:{s}' for p, s in assign.items())}}} "
          f"bench=[{', '.join(ctx.lines[p].name + str(sorted(mine[p])) for p in bench)}]")
    for p in bench:
        for s in empty:
            if s in mine[p] or (s == "Util" and mine[p] & {"C", "LW", "RW", "D"}):
                bad += 1
                print(f"   !! BUG: {ctx.lines[p].name} {sorted(mine[p])} benched while {s} seat empty")
print("impossible bench/empty nights:", bad)

h("BUILD REPORT (what the UI gets) -- mine + league avg")
rep = build_report(ctx, data, None, start, days)
print(json.dumps({k: rep[k] for k in ("positions", "summary", "util_empty", "nights")}, indent=1))
print("league:", json.dumps(rep["league"], indent=1))

h("EVERY TEAM'S COMPOSITION")
for tid, r in rosters.items():
    c = composition(sim, r, out_until)
    print(names[tid], {p: (x["rostered"], round(x["per_seat"], 2),
                           f"{x['empty_rate']:.0%}", x["benched"])
                       for p, x in c["positions"].items()})
