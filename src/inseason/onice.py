"""On-ice 5-on-5 results: shots, goals and expected goals for and against
while a skater is on the ice, and the same for every pair of teammates.

Inputs per game: the shift chart (who is on the ice each second, from
lines.on_ice) and the play-by-play shots stored by xg.py. A shot at game
second t is credited to the players on for the second just before it
(shift start < t <= shift end), the usual convention: a skater whose shift
ends on the goal whistle was on for the goal, one who jumps on after it
wasn't. 5-on-5 = five skaters a side (goalies excluded) at that second and
no empty net. Overtime is left out (3-on-3).

Stored per game in ``game_onice``, one row per (player, mate) with mate =
player for his own totals:

  sec                      5v5 seconds together
  sf, ff, gf, xgf          shots on goal, unblocked attempts, goals and xG
                           by his team with both on
  sa, fa, ga, xga          the same against

xG per shot uses the xg_model coefficients at the time the game is
tallied (blocked attempts carry no xG and aren't counted). Pair rows give
with/without splits: "p without q" = p's own row minus the (p, q) row.

Uses:
  advanced.onice_assists   his real on-ice shots for (rate x his 5v5
                           minutes) in place of a league-typical rate
  extra["onice_xg"]        xGF/60, xGA/60, xGF% and GF/GA for the player page
  extra["stars"]           a D's key forwards and the with/without split;
                           extra["star_cut"] while any of them is out
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict

from . import xg as xg_mod
from .lines import PERIOD_SEC, SHIFT_URL, on_ice

BACKFILL = 120             # older games' shift charts refetched per refresh
COLS = ("sec", "sf", "ff", "gf", "xgf", "sa", "fa", "ga", "xga")

SCHEMA = """
CREATE TABLE IF NOT EXISTS game_onice (
    game_id INTEGER NOT NULL, player_id INTEGER NOT NULL, mate_id INTEGER NOT NULL,
    sec INTEGER NOT NULL,
    sf INTEGER, ff INTEGER, gf INTEGER, xgf REAL,
    sa INTEGER, fa INTEGER, ga INTEGER, xga REAL,
    PRIMARY KEY (game_id, player_id, mate_id));
CREATE TABLE IF NOT EXISTS game_onice_done (game_id INTEGER PRIMARY KEY);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def tally(shifts: list[dict], positions: dict[int, str], shots: list[tuple],
          coefs: dict) -> dict[tuple[int, int], list[float]]:
    """{(player, mate): [sec, sf, ff, gf, xgf, sa, fa, ga, xga]} for one game.

    ``shots``: (period, game second, shooter, kind, is_goal, dist, angle,
    rebound, rush, strength, shot_type, empty_net) as stored by xg.py; the
    shooting team is the shooter's team in the shift chart."""
    on, team_of, periods, goalies, teams = on_ice(shifts, positions)
    out: dict[tuple[int, int], list[float]] = defaultdict(lambda: [0.0] * len(COLS))
    if len(teams) != 2:
        return {}
    empty = [set() for _ in range(PERIOD_SEC)]

    def skaters(per, team, t):
        return [p for p in on.get((per, team), empty)[t] if p not in goalies]

    # 5v5 seconds per pair
    for per in periods:
        for t in range(PERIOD_SEC):
            sk = {tm: skaters(per, tm, t) for tm in teams}
            if any(len(v) != 5 for v in sk.values()):
                continue
            for players in sk.values():
                for p in players:
                    for q in players:
                        out[(p, q)][0] += 1

    for (per, t_abs, shooter, kind, goal, dist, ang, reb, rush, strength, stype,
         empty_net) in shots:
        if per not in periods or kind == "blocked-shot" or empty_net:
            continue
        team = team_of.get(shooter)
        if team is None:
            continue
        idx = max(int(t_abs) - (per - 1) * PERIOD_SEC - 1, 0)
        if idx >= PERIOD_SEC:
            continue
        other = teams[1] if team == teams[0] else teams[0]
        us, them = skaters(per, team, idx), skaters(per, other, idx)
        if len(us) != 5 or len(them) != 5:
            continue
        on_goal = kind in ("shot-on-goal", "goal")
        x = xg_mod.prob(coefs, dist, ang, reb, rush, strength, stype) if dist is not None else 0.0
        for side, base in ((us, 1), (them, 5)):
            for p in side:
                for q in side:
                    r = out[(p, q)]
                    r[base] += on_goal
                    r[base + 1] += 1
                    r[base + 2] += goal
                    r[base + 3] += x
    return {k: v for k, v in out.items() if v[0] or any(v[1:])}


def _shots(conn: sqlite3.Connection, gid: int) -> list[tuple]:
    return list(conn.execute(
        "SELECT period, sec, shooter, kind, is_goal, dist, angle, rebound, rush, strength,"
        " shot_type, empty_net FROM shots WHERE game_id=?", (gid,)))


def store_game(conn: sqlite3.Connection, gid: int, shifts: list[dict],
               positions: dict[int, str]) -> int:
    """Tally and store one game if its play-by-play is in; 1 if stored."""
    ensure_schema(conn)
    try:
        if not conn.execute("SELECT 1 FROM shots_done WHERE game_id=?", (gid,)).fetchone():
            return 0
    except sqlite3.OperationalError:          # xg.py hasn't run yet
        return 0
    rows = tally(shifts, positions, _shots(conn, gid), xg_mod.coefs(conn))
    if not rows:
        return 0
    conn.execute("DELETE FROM game_onice WHERE game_id=?", (gid,))
    conn.executemany(f"INSERT INTO game_onice VALUES ({','.join('?' * 12)})",
                     [(gid, p, q, *v) for (p, q), v in rows.items()])
    conn.execute("INSERT OR REPLACE INTO game_onice_done VALUES (?)", (gid,))
    return 1


def ingest_onice(conn: sqlite3.Connection, fetcher, season: int, as_of: str) -> dict:
    """Games with play-by-play stored but no on-ice tally yet (mostly the
    season before this existed), newest first, ``BACKFILL`` per refresh."""
    ensure_schema(conn)
    try:
        todo = [g for (g,) in conn.execute(
            "SELECT s.game_id FROM schedule s JOIN shots_done d ON d.game_id = s.game_id"
            " WHERE s.season_id=? AND s.game_type=2 AND s.game_date < ?"
            " AND s.game_id NOT IN (SELECT game_id FROM game_onice_done)"
            " ORDER BY s.game_date DESC, s.game_id DESC LIMIT ?", (season, as_of, BACKFILL))]
    except sqlite3.OperationalError:
        return {"onice_games": 0}
    positions = dict(conn.execute("SELECT player_id, position FROM players"))
    n = 0
    for gid in todo:
        data = fetcher.get_json(SHIFT_URL.format(gid=gid))
        shifts = data.get("data", []) if isinstance(data, dict) else []
        n += store_game(conn, gid, shifts, positions)
    return {"onice_games": n}


def load_onice(conn: sqlite3.Connection, season: int) -> dict[int, dict]:
    """{pid: {sec, sf, ff, gf, xgf, sa, fa, ga, xga}}: his own 5v5 on-ice
    totals over this season's tallied games."""
    try:
        rows = conn.execute(
            f"SELECT o.player_id, {', '.join('SUM(o.' + c + ')' for c in COLS)}"
            " FROM game_onice o JOIN schedule s ON s.game_id = o.game_id"
            " WHERE s.season_id=? AND o.player_id = o.mate_id GROUP BY o.player_id", (season,))
        return {r[0]: dict(zip(COLS, r[1:])) for r in rows}
    except sqlite3.OperationalError:
        return {}


def summary(o: dict) -> dict:
    """Per-60 rates and shares for the player page."""
    hrs = o["sec"] / 3600 if o["sec"] else 0
    xt = (o["xgf"] or 0) + (o["xga"] or 0)
    gt = (o["gf"] or 0) + (o["ga"] or 0)
    return {"minutes": o["sec"] / 60,
            "sf60": o["sf"] / hrs if hrs else None,
            "xgf60": o["xgf"] / hrs if hrs else None,
            "xga60": o["xga"] / hrs if hrs else None,
            "xgf_pct": o["xgf"] / xt if xt else None,
            "gf": o["gf"], "ga": o["ga"],
            "gf_pct": o["gf"] / gt if gt else None}


# ── a skater without his key forwards ──────────────────────────────────
#
# Built for defencemen; forwards get the same (a winger whose centre is
# out), with his forward linemates as the key forwards, unless
# ``star_forwards`` is false.
#
# Most of a D's 5v5 assists come from the forwards he's out with, and a
# lot of D play most of their minutes with one or two stars (Makar with
# MacKinnon, Bouchard with McDavid and Draisaitl). When one is out -- his
# team has played since his last game, or he's been traded -- the D's
# chances don't stay where they were with him:
#
#   key forwards   every forward with at least ``star_min_share`` of his
#                  5v5 seconds this season, best first (blended goals +
#                  assists a game), so the star leads, not whichever of his
#                  wingers logged a few more shifts with the D
#   f              his team's xGF/60 with him on WITHOUT that forward, over
#                  his overall on-ice xGF/60
#   regressed      1 + (f - 1) x T / (T + ``star_k_sec``), T = with x apart
#                  / (with + apart) seconds: both sides of the split need
#                  real time, so a big gap over a few shifts together (or
#                  apart) counts for little
#   no boosts      capped at ``star_max_factor`` (1.0): a linemate out can
#                  cut his projection but not raise it (a "better without
#                  him" split is mostly who else he played with)
#   which ones     only his top ``star_cut_top`` key forwards (by points)
#                  move his projection; a depth winger out doesn't
#   several out    forwards who play together (each with >= half of the
#                  other's time) count once, at the bigger drop; separate
#                  lines multiply. Floor 0.5
#   change         blended assists x his 5v5 share of assists x (F - 1)
#
# It applies only while they're out, so it lifts itself when they're back.

def load_pairs(conn: sqlite3.Connection, season: int) -> dict[int, dict[int, dict]]:
    """{pid: {mate: {sec, sf, ...}}} over this season's tallied games
    (mate = pid is his own total)."""
    out: dict[int, dict[int, dict]] = {}
    try:
        rows = conn.execute(
            f"SELECT o.player_id, o.mate_id, {', '.join('SUM(o.' + c + ')' for c in COLS)}"
            " FROM game_onice o JOIN schedule s ON s.game_id = o.game_id"
            " WHERE s.season_id=? GROUP BY o.player_id, o.mate_id", (season,))
        for r in rows:
            out.setdefault(r[0], {})[r[1]] = dict(zip(COLS, r[2:]))
    except sqlite3.OperationalError:
        return {}
    return out


def with_without(own: dict, pair: dict) -> dict:
    """xGF/60 with him on overall, with the mate and without him."""
    def per60(x, sec):
        return x / sec * 3600 if sec > 0 else None
    sec_wo = own["sec"] - pair["sec"]
    return {"sec_with": pair["sec"], "sec_without": sec_wo,
            "xgf60_all": per60(own["xgf"], own["sec"]),
            "xgf60_with": per60(pair["xgf"], pair["sec"]),
            "xgf60_without": per60(own["xgf"] - pair["xgf"], sec_wo),
            "xga60_with": per60(pair["xga"], pair["sec"]),
            "xga60_without": per60(own["xga"] - pair["xga"], sec_wo)}


def key_forwards(pid: int, mates: dict[int, dict], positions: dict[int, str],
                 min_share: float, quality: dict[int, float]) -> list[tuple[int, float]]:
    """[(forward, share of his 5v5 time)] at ``min_share`` or more, best
    forward first (``quality``: points a game), then by time together."""
    own = mates.get(pid)
    if not own or not own["sec"]:
        return []
    fwd = [(q, m["sec"] / own["sec"]) for q, m in mates.items()
           if q != pid and positions.get(q) not in (None, "D", "G")]
    fwd = [t for t in fwd if t[1] >= min_share]
    return sorted(fwd, key=lambda t: (-quality.get(t[0], 0.0), -t[1], t[0]))


def is_out(q: int, team: str | None, roles: dict[int, dict], latest: dict[str, str],
           q_team: str | None = None) -> bool:
    """He's missed his team's latest game, or no longer plays for it. With
    no stored game at all (out longer than the stored games reach), he's
    out if his team has stored games, or if he's moved teams."""
    if not team:
        return False
    r = roles.get(q)
    if not r or not r.get("date"):     # ice-time windows only: no stored game
        if q_team and q_team != team:
            return True
        return bool(latest.get(team))
    if r.get("team") and r["team"] != team:
        return True
    return bool(r.get("date")) and r["date"] < latest.get(team, "")


def regressed_factor(ww: dict, k_sec: float, hi: float = 1.5) -> tuple[float, float] | None:
    """(raw, regressed) xGF/60 without / overall; None without data."""
    if not ww["xgf60_all"] or ww["xgf60_without"] is None:
        return None
    f = ww["xgf60_without"] / ww["xgf60_all"]
    tw, ta = ww["sec_with"], ww["sec_without"]
    t = tw * ta / (tw + ta) if tw + ta > 0 else 0.0
    return f, min(hi, max(0.5, 1 + (f - 1) * t / (t + k_sec)))


def combine(out: list[dict], pairs: dict[int, dict[int, dict]]) -> float:
    """One factor for several key forwards out: linemates (each with half
    or more of the other's time) count once at the bigger drop; separate
    lines multiply; floor 0.5."""
    groups: list[list[dict]] = []
    for s in out:
        for g in groups:
            if any(_together(s["id"], t["id"], pairs) for t in g):
                g.append(s)
                break
        else:
            groups.append([s])
    f = 1.0
    for g in groups:
        f *= min(t["factor"] for t in g)
    return max(0.5, f)


def _together(a: int, b: int, pairs: dict[int, dict[int, dict]]) -> bool:
    pa, pb = pairs.get(a, {}), pairs.get(b, {})
    ab = (pa.get(b) or {}).get("sec", 0)
    sa, sb = (pa.get(a) or {}).get("sec", 0), (pb.get(b) or {}).get("sec", 0)
    return bool(sa and sb) and ab >= 0.5 * min(sa, sb)


def apply_star_out(lines: dict, pairs: dict[int, dict[int, dict]], roles: dict[int, dict],
                   adv: dict[int, dict], cfg: dict) -> None:
    """Attach ``extra["stars"]`` (his key forwards with the with/without
    split, best first) to skaters, and while any are out move blended
    assists (``extra["star_cut"]``)."""
    min_share = cfg.get("star_min_share", 0.3)
    k_sec = cfg.get("star_k_sec", 1800)
    top = cfg.get("star_cut_top", 2)
    positions = {p: ln.position for p, ln in lines.items()}
    quality = {p: (ln.blended.get("goals") or 0) + (ln.blended.get("assists") or 0)
               for p, ln in lines.items()}
    latest: dict[str, str] = {}
    for r in roles.values():
        if r.get("team") and r.get("date"):
            latest[r["team"]] = max(latest.get(r["team"], ""), r["date"])
    for pid, ln in lines.items():
        if ln.is_goalie or pid not in pairs:
            continue
        if ln.position != "D" and not cfg.get("star_forwards", True):
            continue
        stars = []
        for q, share in key_forwards(pid, pairs[pid], positions, min_share, quality):
            ww = with_without(pairs[pid][pid], pairs[pid][q])
            rf = regressed_factor(ww, k_sec, cfg.get("star_max_factor", 1.0))
            stars.append({"id": q, "name": lines[q].name if q in lines else str(q),
                          "share": share, **ww,
                          "out": is_out(q, ln.team, roles, latest,
                                        lines[q].team if q in lines else None),
                          "raw_factor": rf[0] if rf else None,
                          "factor": rf[1] if rf else None})
        if not stars:
            continue
        ln.extra["stars"] = stars
        for j, s in enumerate(stars):
            s["counts"] = j < top
        out = [s for s in stars if s["out"] and s["counts"] and s["factor"] is not None]
        if not out:
            continue
        fr = combine(out, pairs)
        a = adv.get(pid) or {}
        tot = (ln.observed.get("assists") or 0) * ln.gp
        share5 = min(1.0, a["assists_5v5"] / tot) if a.get("assists_5v5") and tot else 0.6
        delta = (ln.blended.get("assists") or 0) * share5 * (fr - 1)
        ln.extra["star_cut"] = {"factor": fr, "share_5v5": share5, "delta_pg": delta,
                                "out": [s["name"] for s in out]}
        ln.blended["assists"] = max(0.0, ln.blended["assists"] + delta)
