from __future__ import annotations

import asyncio
import os
import sys
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from fastapi.responses import JSONResponse
from backend import __version__
from backend.paths import BUNDLED, ROOT, WEB

from backend.media_api import router as media_router
from backend.live_api import router as live_router
from backend import live_workspace

app = FastAPI(
    title="x-download",
    description="本地视频解析、媒体下载、直播预览和录制。",
    version=__version__,
    docs_url=None if BUNDLED else "/docs",
    redoc_url=None if BUNDLED else "/redoc",
    openapi_url=None if BUNDLED else "/openapi.json",
)

if not BUNDLED:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.include_router(media_router)
app.include_router(live_router)
app.include_router(live_workspace.router)


@app.on_event('startup')
async def start_live_workspace():
    app.state.live_workspace = live_workspace.LiveWorkspace(live_workspace.state_root())
    await asyncio.to_thread(app.state.live_workspace.start)


@app.on_event('shutdown')
async def stop_live_workspace():
    manager = getattr(app.state, 'live_workspace', None)
    if manager is not None:
        await asyncio.to_thread(manager.stop)


@app.middleware("http")
async def disable_index_cache(request: Request, call_next):
    if BUNDLED:
        host = f"127.0.0.1:{request.scope['server'][1]}"
        if (request.headers.get("host") != host or
                request.headers.get("origin", "http://" + host) != "http://" + host or
                request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}):
            return JSONResponse({"error": "请在 x-download 应用内操作。"}, status_code=403)
    response = await call_next(request)
    if BUNDLED:
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path in {"/", "/index.html"}:
        response.headers["Cache-Control"] = "no-store"
    return response


@app.on_event("startup")
async def suppress_windows_browser_disconnects() -> None:
    if sys.platform != "win32":
        return
    loop = asyncio.get_running_loop()
    default_handler = loop.get_exception_handler()

    def handle_loop_exception(current_loop, context) -> None:
        error = context.get("exception")
        if isinstance(error, ConnectionResetError) and getattr(error, "winerror", None) == 10054:
            return
        if default_handler:
            default_handler(current_loop, context)
        else:
            current_loop.default_exception_handler(context)

    loop.set_exception_handler(handle_loop_exception)

if WEB.exists():
    app.mount("/", StaticFiles(directory=str(WEB), html=True), name="web")


def run() -> None:
    import uvicorn

    host = os.environ.get("XDOWNLOAD_HOST", "127.0.0.1")
    port = int(os.environ.get("XDOWNLOAD_PORT", "18111"))
    os.chdir(str(ROOT))
    uvicorn.run("backend.server:app", host=host, port=port, reload=False, log_level="info", access_log=False)


if __name__ == "__main__":
    run()
