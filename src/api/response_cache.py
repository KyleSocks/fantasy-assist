"""Ready-made answers for the in-season page.

Every GET under /api/inseason is a pure function of the data on disk (the
DB, config/, data/) plus today's date and whether tonight's games have
started -- none of them writes anything. So each answer is kept, keyed by
its URL and a stamp of all of that, and served straight from memory until
something changes. Fixes the 3-10 s per tab seen in the Dec 2 dump.

The warmer makes them ready before anyone asks: it remembers every URL the
page has requested (dates equal to "today" are stored as @today, so they
roll forward), and whenever the stamp changes -- a Refresh, a settings or
roster edit, midnight, puck drop -- it re-requests them in the background,
one at a time. The URL list survives restarts in data/warm_urls.json.
"""
from __future__ import annotations

import datetime
import json
import os
import threading
import time
from collections import OrderedDict
from urllib.parse import parse_qsl, urlencode

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

PREFIX = "/api/inseason/"
SKIP = {"/api/inseason/refresh", "/api/inseason/cache-stats"}
MAX_ENTRIES = 200
MAX_URLS = 120
TODAY = "@today"
CUTOFF_HOUR = 19                          # lineup_day's default puck drop

_lock = threading.Lock()
_store: OrderedDict[tuple, tuple[bytes, dict]] = OrderedDict()
_urls: OrderedDict[str, float] = OrderedDict()   # canonical url -> last used
_stats = {"hits": 0, "misses": 0, "warmed": 0, "warm_runs": 0, "last_warm_s": 0.0}
_wake = threading.Event()
_started = False


def poke() -> None:
    """Data just changed (a Refresh): warm now, not at the next poll."""
    _wake.set()


def _data_dir():
    from src.api import inseason as ins       # its paths (tests point them elsewhere)
    return ins.DATA_DIR


def enabled() -> bool:
    return os.environ.get("FA_RESPONSE_CACHE", "1") != "0"


def _urls_path():
    return _data_dir() / "warm_urls.json"


def stamp() -> tuple:
    """Everything an answer depends on. Data files are stamped by mtime and
    size; the DB through its own stamp (WAL included)."""
    from src.api import inseason as ins
    from src.cache import config_stamp, db_stamp
    files = []
    root = _data_dir()
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ("backups", "draft_live", "raw")]
        for n in names:
            if n.endswith((".db", ".db-wal", ".db-shm", ".tmp")) or n == "warm_urls.json":
                continue
            try:
                st = os.stat(os.path.join(dirpath, n))
            except FileNotFoundError:
                continue
            files.append((dirpath, n, st.st_mtime_ns, st.st_size))
    now = datetime.datetime.now()
    return (db_stamp(ins.DB_PATH), config_stamp(), hash(tuple(sorted(files))),
            now.date().isoformat(), now.hour >= CUTOFF_HOUR)


def canonical(path: str, query: str, today: str | None = None) -> str:
    """Sorted params, empty values dropped, today's date as @today."""
    today = today or datetime.date.today().isoformat()
    q = sorted((k, TODAY if v == today else v) for k, v in parse_qsl(query) if v != "")
    return path + ("?" + urlencode(q) if q else "")


def concrete(url: str) -> str:
    return url.replace(TODAY, datetime.date.today().isoformat())


class ResponseCache(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if (request.method != "GET" or not path.startswith(PREFIX) or path in SKIP
                or not enabled()):
            return await call_next(request)
        url = canonical(path, request.url.query)
        st = stamp()
        key = (url, st)
        with _lock:
            _urls[url] = time.time()
            _urls.move_to_end(url)
            while len(_urls) > MAX_URLS:
                _urls.popitem(last=False)
            hit = _store.get(key)
            if hit:
                _store.move_to_end(key)
                _stats["hits"] += 1
        if hit:
            body, headers = hit
            return Response(body, status_code=200, headers={**headers, "X-Cache": "hit"})
        resp = await call_next(request)
        if resp.status_code != 200 or "json" not in resp.headers.get("content-type", ""):
            return resp
        body = b"".join([chunk async for chunk in resp.body_iterator])
        headers = {k: v for k, v in resp.headers.items() if k.lower() != "content-length"}
        with _lock:
            _stats["misses"] += 1
            if stamp() == st:              # data didn't change mid-request
                _store[key] = (body, headers)
                while len(_store) > MAX_ENTRIES:
                    _store.popitem(last=False)
        return Response(body, status_code=200, headers={**headers, "X-Cache": "miss"})


# ── warmer ────────────────────────────────────────────────────────────────

def _load_urls() -> None:
    try:
        saved = json.loads(_urls_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    with _lock:
        for u, t in sorted(saved.items(), key=lambda kv: kv[1]):
            _urls.setdefault(u, t)


def _save_urls() -> None:
    with _lock:
        data = dict(_urls)
    try:
        tmp = _urls_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, _urls_path())
    except OSError:
        pass


def warm(app, max_age_days: float = 3.0) -> int:
    """Request every URL used in the last ``max_age_days``, newest first.
    Returns how many were fetched."""
    from starlette.testclient import TestClient
    cutoff = time.time() - max_age_days * 86400
    with _lock:
        urls = [u for u, t in reversed(_urls.items()) if t >= cutoff]
    n, t0 = 0, time.time()
    with TestClient(app, base_url="http://localhost") as c:
        for u in urls:
            try:
                if c.get(concrete(u), headers={"X-Warm": "1"}).status_code == 200:
                    n += 1
            except Exception:          # one bad URL mustn't stop the rest
                continue
    with _lock:
        _stats["warmed"] += n
        _stats["warm_runs"] += 1
        _stats["last_warm_s"] = round(time.time() - t0, 1)
    return n


def start_warmer(app, every_s: float = 30.0) -> threading.Thread | None:
    """Background loop: when the stamp changes, warm; save the URL list
    now and then. Once per process."""
    global _started
    if _started:
        return None
    _started = True
    _load_urls()

    def loop():
        last = None
        saved = 0.0
        while True:
            try:
                st = stamp()
                if st != last:
                    warm(app)
                    last = stamp()     # what we warmed against
                if time.time() - saved > 300:
                    _save_urls()
                    saved = time.time()
            except Exception:
                pass
            _wake.wait(every_s)
            _wake.clear()
    t = threading.Thread(target=loop, name="response-warmer", daemon=True)
    t.start()
    return t


def stats() -> dict:
    with _lock:
        return {**_stats, "entries": len(_store), "urls": len(_urls)}
