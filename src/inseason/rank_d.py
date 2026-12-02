"""Top defencemen by projected fantasy value per game, in a league's
scoring, with the on-ice 5v5 numbers behind them.

    python -m src.inseason.rank_d [--league kyle_12_points] [--top 25] [--pos D|F] [--stars]

Columns: value a game in your scoring; 5v5 xGF% and xGF/xGA per 60 with
him on (tracked shifts, onice.py); the on-ice shooting adjustment to his
assists a game (with his own past on-ice SH% in the target); his line / PP
unit; and, when his main forward is out, the cut to his assists a game.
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
    ap.add_argument("--pos", default="D", choices=["D", "F"])
    ap.add_argument("--stars", action="store_true",
                    help="list each D's main forward and the with/without split instead")
    a = ap.parse_args(argv)
    ctx = build_context(str(DB_PATH), load_league(str(league_path(a.league, LEAGUE_DIR))))
    if a.stars:
        return stars(ctx, a.top)
    roles = load_roles(sqlite3.connect(DB_PATH))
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
        st = ln.extra.get("star") or {}
        note = (f"  no {st['name'].split()[-1]} ({st['delta_pg']:+.3f})"
                if st.get("out") and st.get("factor") is not None else "")
        print(f"{i:>3}  {ln.name[:23]:<24}{(ln.team or "-"):<5}{ctx.scorer.per_game.get(ln.player_id, 0):6.2f}"
              f"  {pct(x.get('xgf_pct')):>6} {num(x.get('xgf60')):>5} {num(x.get('xga60')):>5}"
              f"  {adj:>6}  {x.get('minutes', 0):5.0f}  {label(roles.get(ln.player_id)) or ''}{note}")
    return 0


def stars(ctx, top: int) -> int:
    """Every D with a main forward (onice.apply_star_out), the D ranked by
    value a game: who, share of the D's 5v5 time, his team's xGF/60 with
    and without that forward, and whether the forward is out right now."""
    rows = [ln for ln in ctx.lines.values()
            if ln.position == "D" and ln.extra.get("star")]
    rows.sort(key=lambda ln: -ctx.scorer.per_game.get(ln.player_id, 0.0))
    num = lambda x: "  - " if x is None else f"{x:4.2f}"            # noqa: E731
    print(f"{'#':>3}  {'defenceman':<22}{'team':<5}{'main forward':<22}{'share':>6}"
          f"  {'xGF60':>5} {'with':>5} {'w/o':>5}  {'apart':>5}  now")
    for i, ln in enumerate(rows[:top], 1):
        s = ln.extra["star"]
        now = (f"OUT {s['delta_pg']:+.3f} A/g" if s.get("out") and s.get("factor") is not None
               else "OUT" if s.get("out") else "")
        print(f"{i:>3}  {ln.name[:21]:<22}{(ln.team or '-'):<5}{s['name'][:21]:<22}"
              f"{s['share'] * 100:5.0f}%  {num(s['xgf60_all']):>5} {num(s['xgf60_with']):>5}"
              f" {num(s['xgf60_without']):>5}  {s['sec_without'] / 60:5.0f}  {now}")
    n_d = sum(1 for ln in ctx.lines.values() if ln.position == "D" and ln.gp)
    print(f"\n{len(rows)} of {n_d} D have a main forward (>= star_min_share of his 5v5 time)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
