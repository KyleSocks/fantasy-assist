"""src/api/response_cache.py: answers kept until the data changes, and a
warmer that rebuilds the ones the page uses."""
import datetime
import os

import pytest

from src.api import response_cache as rc
from tests.test_inseason import db  # noqa: F401  (pytest fixture)
from tests.test_inseason_gui_api import _client


@pytest.fixture
def cache_on(monkeypatch):
    monkeypatch.setenv("FA_RESPONSE_CACHE", "1")
    rc._store.clear()
    rc._urls.clear()
    yield
    rc._store.clear()
    rc._urls.clear()


def test_canonical_rolls_today_and_sorts():
    today = datetime.date.today().isoformat()
    assert rc.canonical("/api/inseason/x", f"start={today}&league=t&days=9&team=") \
        == "/api/inseason/x?days=9&league=t&start=%40today"
    assert rc.concrete("/api/inseason/x?start=@today") == f"/api/inseason/x?start={today}"


def test_second_request_is_served_from_memory_until_data_changes(db, tmp_path, monkeypatch, cache_on):  # noqa: F811
    c = _client(db, tmp_path, monkeypatch)
    c.put("/api/inseason/lists?league=t", json={
        "roster": "Alex Ovechkin | AAA | LW\n", "free_agents": "Strong Center | BBB | C\n"})
    url = "/api/inseason/audit?league=t&start=2026-11-01&days=4"
    a = c.get(url)
    assert a.headers["x-cache"] == "miss"
    b = c.get(url)
    assert b.headers["x-cache"] == "hit" and b.json() == a.json()
    # a roster edit changes data/ -> recomputed, with the new roster
    c.put("/api/inseason/lists?league=t", json={
        "roster": "Alex Ovechkin | AAA | LW\nDee Man | BBB | D\n", "free_agents": ""})
    d = c.get(url)
    assert d.headers["x-cache"] == "miss" and {p["name"] for p in d.json()["players"]} == {
        "Alex Ovechkin", "Dee Man"}
    # errors aren't kept
    assert c.get("/api/inseason/audit?league=nope").status_code == 404
    assert c.get("/api/inseason/audit?league=nope").headers.get("x-cache") is None


def test_warm_rebuilds_the_urls_the_page_used(db, tmp_path, monkeypatch, cache_on):  # noqa: F811
    from src.api.main import app
    c = _client(db, tmp_path, monkeypatch)
    c.put("/api/inseason/lists?league=t", json={"roster": "Alex Ovechkin | AAA | LW\n", "free_agents": ""})
    url = "/api/inseason/schedule?league=t&start=2026-11-01&days=4"
    c.get(url)
    rc._store.clear()                                      # e.g. after a Refresh
    assert rc.warm(app) >= 1
    assert c.get(url).headers["x-cache"] == "hit"
    # the URL list survives a restart
    rc._save_urls()
    rc._urls.clear()
    rc._load_urls()
    assert any("schedule" in u for u in rc._urls)
    assert os.path.exists(tmp_path / "warm_urls.json")
