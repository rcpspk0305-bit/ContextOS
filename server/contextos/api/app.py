from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from contextos.a2a.router import router as a2a_router
from contextos.api.routes import router as api_router
from contextos.api.websocket import router as ws_router


def _resolve_web_dist(web_dist_dir: Path | None = None) -> Path | None:
    if web_dist_dir is not None:
        return web_dist_dir if web_dist_dir.is_dir() else None
    repo_dist = Path(__file__).resolve().parents[3] / "web" / "dist"
    return repo_dist if repo_dist.is_dir() else None


def create_app(serve_web: bool = False, web_dist_dir: Path | None = None) -> FastAPI:
    app = FastAPI(
        title="ContextOS AI Operating Layer",
        description="Local-first AI supervisor, context broker, and Model Context Protocol daemon.",
        version="0.1.0",
    )

    # Enable local CORS for frontend control center
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(api_router)
    app.include_router(ws_router)
    app.include_router(a2a_router)

    if serve_web:
        dist_dir = _resolve_web_dist(web_dist_dir)
        if dist_dir is not None:
            app.mount(
                "/", StaticFiles(directory=str(dist_dir), html=True), name="web-ui"
            )

    return app


app = create_app()
