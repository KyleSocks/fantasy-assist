"""ASGI entry point: uv run uvicorn src.api.main:app

routes.py defines the draft-board app; the in-season router and page are
mounted here so routes.py stays under the 500-line limit.
"""
import os
from contextlib import asynccontextmanager

from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse

from src.api.draft_live import router as draft_live_router
from src.api.inseason import router as inseason_router
from src.api.response_cache import ResponseCache
from src.api.routes import STATIC_DIR, app  # noqa: F401
from src.api.security import SecurityMiddleware

app.include_router(inseason_router)
app.include_router(draft_live_router)
# innermost: keeps finished /api/inseason answers (uncompressed) and serves
# them until the data changes; a background warmer pre-builds them
app.add_middleware(ResponseCache)
app.add_middleware(SecurityMiddleware)
# The board payload is every ranked player (hundreds of KB of JSON); gzip
# cuts it ~5-8x, which is what matters on a phone over Tailscale.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)


@app.get("/inseason")
def inseason_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "inseason.html",
                        headers={"Cache-Control": "no-store"})


@asynccontextmanager
async def _lifespan(_app):
    """Pre-build the in-season answers in the background (FA_WARM=0 turns
    it off)."""
    from src.api import response_cache
    if os.environ.get("FA_WARM", "1") != "0":
        response_cache.start_warmer(app)
    yield


app.router.lifespan_context = _lifespan


@app.get("/api/inseason/cache-stats")
def cache_stats() -> dict:
    from src.api import response_cache
    return response_cache.stats()
