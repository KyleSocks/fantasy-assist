"""Daily value snapshots and /value-diff."""
import json

from src.inseason import value_history as vh
from tests.test_inseason import ctx, db  # noqa: F401  (pytest fixtures)
from tests.test_inseason_gui_api import _client


def test_snapshot_save_diff_and_prune(ctx, tmp_path):  # noqa: F811
    old = vh.save(ctx, tmp_path, today="2026-10-01")       # 30+ days back
    vh.save(ctx, tmp_path, today="2026-11-01")
    ctx.scorer.per_game[1] += 0.5                          # Ovechkin moves
    ctx.scorer.replacement["F"] += 0.1
    vh.save(ctx, tmp_path, today="2026-11-03")
    assert not old.exists() and vh.days(tmp_path) == ["2026-11-01", "2026-11-03"]
    a, b = vh.load(tmp_path, "2026-11-01"), vh.load(tmp_path, "2026-11-03")
    d = vh.diff(a, b, "1")
    assert list(d["changed"]) == ["per_game"]
    lo, hi = d["changed"]["per_game"]
    assert round(hi - lo, 3) == 0.5
    assert round(d["replacement"][1]["F"] - d["replacement"][0]["F"], 3) == 0.1


def test_value_diff_endpoint(db, tmp_path, monkeypatch):  # noqa: F811
    from src.api import inseason as ins
    c = _client(db, tmp_path, monkeypatch)
    assert c.get("/api/inseason/value-diff?league=t&name=Ovechkin").status_code == 400
    x = ins._ctx("t")
    vh.save(x, ins._dir(x), today="2026-11-01")
    x.scorer.per_game[1] += 1.0
    vh.save(x, ins._dir(x), today="2026-11-02")
    r = c.get("/api/inseason/value-diff?league=t&name=ovech").json()
    p = r["players"][0]
    assert p["name"] == "Alex Ovechkin" and "per_game" in p["changed"]
    assert c.get("/api/inseason/value-diff?league=t&name=nobody").status_code == 404
