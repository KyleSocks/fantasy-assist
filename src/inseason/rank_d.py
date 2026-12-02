"""Top defencemen (or, with --pos F, forwards) by projected fantasy value
per game, in a league's scoring, with the numbers behind them.

    python -m src.inseason.rank_d [--league kyle_12_points] [--top 25] [--pos D|F|G] [--stars [--all]]

Columns: value a game in your scoring; 5v5 xGF% and xGF/xGA per 60 with
him on (tracked shifts, onice.py); the on-ice shooting adjustment to his
assists a game (with his own past on-ice SH% in the target); his line / PP
unit; and, when his key forwards are out, the cut to his assists a game.
"""
from __future__ import annotations

import argparse
import sqlite3

from src.inseason.evaluate import build_context
from src.inseason.lines import label, load_roles
from src.paths import DB_PATH, DEFAULT_LEAGUE_PATH, LEAGUE_DIR
from src.league_files import league_path
from src.valuation.league import load_league


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--league", default=DEFAULT_LEAGUE_PATH.stem)
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--pos", default="D", choices=["D", "F", "G"])
    ap.add_argument("--stars", action="store_true",
                    help="list each D's key forwards and the with/without split instead")
    ap.add_argument("--all", action="store_true",
                    help="with --stars, include pairs with under 30 minutes apart")
    a = ap.parse_args(argv)
    ctx = build_context(str(DB_PATH), load_league(str(league_path(a.league, LEAGUE_DIR))))
    if a.stars:
        return stars(ctx, a.top, a.all, a.pos)
    roles = load_roles(sqlite3.connect(DB_PATH))
    teams = {r["team"] for r in roles.values() if r.get("team")}
    role = lambda ln: (label(roles.get(ln.player_id)) or ""  # noqa: E731
                       if (roles.get(ln.player_id) or {}).get("date")
                       else "out (no recent games)" if ln.team in teams else "")
    if a.pos == "F":
        return forwards(ctx, role, a.top)
    if a.pos == "G":
        return goalies(ctx, a.top)
    want = (lambda p: p == "D") if a.pos == "D" else (lambda p: p not in ("D", "G"))
    lines = [ln for ln in ctx.lines.values() if not ln.is_goalie and want(ln.position)]
    lines.sort(key=lambda ln: -ctx.scorer.per_game.get(ln.player_id, 0.0))
    pct = lambda x: "  -  " if x is None else f"{x * 100:4.1f}%"   # noqa: E731
    num = lambda x: "  - " if x is None else f"{x:4.2f}"            # noqa: E731
    print(f"{'#':>3}  {'player':<24}{'team':<5}{'val/g':>6}  {'xGF%':>6} {'xGF60':>5} {'xGA60':>5}"
          f"  {'A adj':>6}  {'mins':>5}  role")
    for i, ln in enumerate(lines[:a.top], 1):
        x = ln.extra.get("onice_xg") or {}
        o = ln.extra.get("onice") or {}
        adj = f"{o['delta_pg']:+.3f}" if o else "   -  "
        cut = ln.extra.get("star_cut")
        note = (f"  no {', '.join(n.split()[-1] for n in cut['out'])} ({cut['delta_pg']:+.3f})"
                if cut else "")
        print(f"{i:>3}  {ln.name[:23]:<24}{(ln.team or "-"):<5}{ctx.scorer.per_game.get(ln.player_id, 0):6.2f}"
              f"  {pct(x.get('xgf_pct')):>6} {num(x.get('xgf60')):>5} {num(x.get('xga60')):>5}"
              f"  {adj:>6}  {x.get('minutes', 0):5.0f}  {role(ln)}{note}")
    return 0


def forwards(ctx, role, top: int) -> int:
    """Top forwards by value a game, with the shooting behind the goals:
    goals a game so far and projected from here; his shooting % so far and
    the shooting % his shot quality is worth (xG per shot on goal, xg.py);
    his finishing factor from past seasons (goals vs xG, history.py);
    first / second assists and the second-assist adjustment (assists.py);
    individual xG a game; shots a game projected; the on-ice assist
    adjustment; his team's 5v5 xG share with him on; line / PP unit."""
    fw = [ln for ln in ctx.lines.values() if ln.position not in ("D", "G")]
    fw.sort(key=lambda ln: -ctx.scorer.per_game.get(ln.player_id, 0.0))
    pct = lambda x: "  -  " if x is None else f"{x * 100:4.1f}%"   # noqa: E731
    print(f"{'#':>3}  {'player':<24}{'team':<5}{'val/g':>6}  {'G/g':>4} {'proj':>4}"
          f"  {'SH%':>5} {'xSH%':>5} {'fin':>4}  {'ixG/g':>5} {'S/g':>4}  {'A adj':>6} {'A1':>3} {'A2':>3}"
          f" {'A2adj':>6}  {'xGF%':>5}  {'trend':<5}  role")
    for i, ln in enumerate(fw[:top], 1):
        x = ln.extra.get("xg") or {}
        gp = ln.gp or 0
        g_now = ln.observed.get("goals")
        sh = (x["goals"] / x["sog"]) if x.get("sog") else None
        xsh = x.get("quality") if x.get("quality") is not None else (
            x["ixg"] / x["sog"] if x.get("sog") else None)
        ixg = x["ixg"] / gp if x.get("ixg") is not None and gp else None
        o = ln.extra.get("onice") or {}
        adj = f"{o['delta_pg']:+.3f}" if o else "   -  "
        oxg = (ln.extra.get("onice_xg") or {}).get("xgf_pct")
        fn = x.get("finishing")
        fin = f"{fn['factor']:.2f}" if fn else "  - "
        a2 = ln.extra.get("a2") or {}
        a2adj = f"{a2['delta_pg']:+.3f}" if a2 else "   -  "
        st = (ln.extra.get("trend") or {}).get("state")
        trend = {"declining": "down", "rising": "up"}.get(st, "")
        f2 = lambda v: "  - " if v is None else f"{v:4.2f}"            # noqa: E731
        print(f"{i:>3}  {ln.name[:23]:<24}{(ln.team or '-'):<5}"
              f"{ctx.scorer.per_game.get(ln.player_id, 0):6.2f}"
              f"  {f2(g_now)} {f2(ln.blended.get('goals'))}"
              f"  {pct(sh):>5} {pct(xsh):>5} {fin:>4}  {f2(ixg):>5} {f2(ln.blended.get('shots')):>4}"
              f"  {adj:>6} {a2.get('a1', 0):3d} {a2.get('a2', 0):3d} {a2adj:>6}"
              f"  {pct(oxg):>5}  {trend:<5}  {role(ln)}")
    return 0


def goalies(ctx, top: int) -> int:
    """Goalies by value a game: start share, this season's save % against
    the save % his shots were worth (xSV%), goals saved above expected, his
    team's expected save % from here, his skill from here (GSAx per shot),
    and the projected save % from the split vs the plain blend (gsax.py);
    wins so far, the wins his team's goals and his GA deserve, and wins a
    start from here vs the plain blend (wins.py); his starts in his team's
    last games and the start share before they were mixed in (starts.py)."""
    gs = [ln for ln in ctx.lines.values() if ln.is_goalie and ln.start_share > 0]
    gs.sort(key=lambda ln: -ctx.scorer.per_game.get(ln.player_id, 0.0))
    p3 = lambda x: "  -  " if x is None else f"{x:.3f}"            # noqa: E731
    print(f"{'#':>3}  {'goalie':<24}{'team':<5}{'val/g':>6}  {'start':>5}  {'SOG':>4}"
          f"  {'SV%':>5} {'xSV%':>5} {'GSAx':>5}  {'teamX':>5} {'skill':>6}  {'proj':>5} {'blend':>5}"
          f"  {'W':>3} {'dsrv':>4}  {'W/GS':>4} {'was':>4}  {'last':>5} {'was':>4}  {'pastGSAx':>8}")
    for i, ln in enumerate(gs[:top], 1):
        x = ln.extra.get("gsax") or {}
        wn = ln.extra.get("wins") or {}
        sr = ln.extra.get("starts_recent")
        last = f"{sr['starts']}/{sr['games']}" if sr else "-"
        h = x.get("hist")
        phist = f"{h['xga'] - h['ga']:+.1f}/{h['sog']}" if h else "-"
        sk = f"{x['skill'] * 100:+.2f}" if x else "   -  "
        gsx = f"{x['gsax']:+5.1f}" if x else "  -  "
        print(f"{i:>3}  {ln.name[:23]:<24}{(ln.team or '-'):<5}"
              f"{ctx.scorer.per_game.get(ln.player_id, 0):6.2f}  {ln.start_share * 100:4.0f}%"
              f"  {x.get('sog', 0):4d}  {p3(x.get('sv'))} {p3(x.get('xsv'))} {gsx}"
              f"  {p3(x.get('team_xsv'))} {sk:>6}  {p3(ln.blended.get('save_pct'))}"
              f" {p3(x.get('blend_save_pct'))}"
              f"  {wn.get('actual', 0):3d} {wn.get('deserved', 0):4.1f}"
              f"  {ln.blended.get('wins', 0):.2f} {wn.get('before') or 0:.2f}"
              f"  {last:>5} {sr['before'] * 100 if sr else ln.start_share * 100:3.0f}%"
              f"  {phist:>8}")
    return 0


def stars(ctx, top: int, show_all: bool = False, pos: str = "D") -> int:
    """Every D with key forwards (onice.apply_star_out), D ranked by value a
    game, his forwards best first: share of the D's 5v5 time, his team's
    xGF/60 overall / with / without that forward, minutes apart, and
    whether the forward is out now. Pairs under ``MIN_APART`` minutes apart
    are left out unless ``show_all`` (too few to read anything into)."""
    is_pos = (lambda p: p == "D") if pos == "D" else (lambda p: p not in ("D", "G"))  # noqa: E731
    rows = [ln for ln in ctx.lines.values() if is_pos(ln.position) and ln.extra.get("stars")]
    rows.sort(key=lambda ln: -ctx.scorer.per_game.get(ln.player_id, 0.0))
    num = lambda x: "  - " if x is None else f"{x:4.2f}"            # noqa: E731
    print(f"{'#':>3}  {'defenceman' if pos == 'D' else 'forward':<22}{'team':<5}{'key forward':<22}{'share':>6}"
          f"  {'xGF60':>5} {'with':>5} {'w/o':>5}  {'apart':>5}  now")
    shown = hidden = 0
    for ln in rows:
        fw = [s for s in ln.extra["stars"] if show_all or s["sec_without"] >= MIN_APART * 60]
        hidden += len(ln.extra["stars"]) - len(fw)
        if not fw:
            continue
        shown += 1
        if shown > top:
            break
        cut = ln.extra.get("star_cut")
        for j, s in enumerate(fw):
            now = ("OUT" if s.get("counts", True) else "out, not counted") if s.get("out") else ""
            if j == 0 and cut:
                now += f"  cut {cut['delta_pg']:+.3f} A/g"
            head = (f"{shown:>3}  {ln.name[:21]:<22}{(ln.team or '-'):<5}" if j == 0
                    else " " * 32)
            print(f"{head}{s['name'][:21]:<22}{s['share'] * 100:5.0f}%"
                  f"  {num(s['xgf60_all']) if j == 0 else '':>5} {num(s['xgf60_with']):>5}"
                  f" {num(s['xgf60_without']):>5}  {s['sec_without'] / 60:5.0f}  {now}".rstrip())
    n_d = sum(1 for ln in ctx.lines.values() if is_pos(ln.position) and ln.gp)
    print(f"\n{len(rows)} of {n_d} {'D' if pos == 'D' else 'forwards'} have a key forward"
          " (>= star_min_share of his 5v5 time)")
    if hidden:
        print(f"{hidden} pairs under {MIN_APART} minutes apart not shown (--all to show)")
    return 0


MIN_APART = 30


if __name__ == "__main__":
    raise SystemExit(main())
