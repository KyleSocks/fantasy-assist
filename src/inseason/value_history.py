"""A snapshot of every player's value after each Refresh, so "why did his
value move?" has an answer (GET /api/inseason/value-diff).

data/<league>/value_history/YYYY-MM-DD.json, one per day (the day's last
Refresh wins), kept ``KEEP_DAYS``. Per player: per game, the blend's parts
(prior / observed / blended), games played, the deployment factors, his
line and PP unit, shooting luck; per group: the replacement level and the
free agent who sets it.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

KEEP_DAYS = 30


def _r(x, n=3):
    return round(x, n) if isinstance(x, float) else x


def snapshot(ctx) -> dict:
    from .evaluate import form
    players = {}
    for p, ln in ctx.lines.items():
        pg = ctx.scorer.per_game.get(p)
        if pg is None:
            continue
        f = form(ctx, ln)
        dep = (getattr(ln, "extra", None) or {}).get("deploy") or {}
        role = ctx.roles.get(p) or {}
        lk = ctx.luck.get(p) or {}
        players[str(p)] = {
            "name": ln.name, "team": ln.team, "pos": ln.position, "gp": ln.gp,
            "per_game": _r(pg), "prior": _r(f.get("prior")), "observed": _r(f.get("observed")),
            "blended": _r(f.get("blended")), "avail": _r(f.get("avail")),
            "deploy": {k: _r(dep[k]) for k in ("pp", "ev", "toi", "exp_pp", "exp_ev") if k in dep},
            "line": role.get("line"), "pp_unit": role.get("pp"),
            "luck": lk.get("status"), "sh_pct": _r(lk.get("sh_pct")),
        }
    return {"as_of": ctx.as_of, "saved": datetime.datetime.now().isoformat(timespec="seconds"),
            "replacement": {g: _r(v) for g, v in ctx.scorer.replacement.items()},
            "replacement_from": ctx.__dict__.get("replacement_from"),
            "players": players}


def save(ctx, folder: Path, today: str | None = None) -> Path:
    d = folder / "value_history"
    d.mkdir(parents=True, exist_ok=True)
    today = today or datetime.date.today().isoformat()
    path = d / f"{today}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(snapshot(ctx), separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)
    cutoff = (datetime.date.fromisoformat(today) - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    for old in d.glob("*.json"):
        if old.stem < cutoff:
            old.unlink(missing_ok=True)
    return path


def days(folder: Path) -> list[str]:
    d = folder / "value_history"
    return sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []


def load(folder: Path, day: str) -> dict | None:
    try:
        return json.loads((folder / "value_history" / f"{day}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def diff(a: dict, b: dict, pid: str) -> dict:
    """What moved for one player between two snapshots: his own numbers,
    and his group's replacement level."""
    pa, pb = a["players"].get(pid) or {}, b["players"].get(pid) or {}
    changed = {k: [pa.get(k), pb.get(k)] for k in sorted(pa.keys() | pb.keys())
               if pa.get(k) != pb.get(k)}
    return {"from": a["as_of"], "to": b["as_of"], "changed": changed,
            "replacement": [a["replacement"], b["replacement"]],
            "replacement_from": [a.get("replacement_from"), b.get("replacement_from")]}
