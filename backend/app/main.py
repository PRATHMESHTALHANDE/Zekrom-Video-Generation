"""FastAPI entrypoint for Zekrom Studio (127.0.0.1 only, static frontend/dist hosting)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings, settings as default_settings
from .gpu_guard import GpuGuard
from .manifest import ManifestStore
from .routers.assets import build_assets_router
from .routers.generate import build_generate_router
from .routers.projects import build_projects_router
from .routers.security import SESSION_COOKIE, allowed_origins_for_port
from .routers.system import build_system_router
from .services.comfy_client import ComfyClient
from .services.media_service import MediaService
from .services.ollama_service import OllamaService
from .services.pipeline_runner import JobHub, PipelineRunner

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)


def create_app(cfg: Settings | None = None) -> FastAPI:
    app_settings = cfg or default_settings

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app_settings.ensure_dirs()
        recovered = app.state.store.recover_stale_running_states()
        if recovered:
            logger.info("Recovered %d interrupted shot(s) from previous session.", recovered)
        yield
        app.state.gpu_guard.stop_comfy_process()

    app = FastAPI(title="Zekrom Studio", version="0.1.0", lifespan=lifespan)
    app.state.settings = app_settings
    app.state.store = ManifestStore(app_settings)
    app.state.gpu_guard = GpuGuard(app_settings)
    app.state.ollama = OllamaService(app_settings, app.state.gpu_guard)
    app.state.comfy = ComfyClient(app_settings)
    app.state.media = MediaService(app_settings)
    app.state.hub = JobHub()
    app.state.runner = PipelineRunner(
        app_settings,
        app.state.store,
        app.state.gpu_guard,
        app.state.ollama,
        app.state.comfy,
        app.state.media,
        app.state.hub,
    )

    # Localhost security middleware (blocks DNS rebinding & cross-origin browser abuse)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "testserver"],
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(allowed_origins_for_port(app_settings.port)),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-Zekrom-Token"],
    )

    gen_api, gen_ws = build_generate_router()
    app.include_router(gen_api)
    app.include_router(gen_ws)
    app.include_router(build_projects_router())
    app.include_router(build_assets_router())
    app.include_router(build_system_router())

    # Serve pre-built React UI directly from FastAPI (saves ~250-500 MB Node/Vite RAM!)
    dist_dir = app_settings.frontend_dist_dir
    if dist_dir.exists() and (dist_dir / "assets").exists():
        app.mount("/assets", StaticFiles(directory=str(dist_dir / "assets")), name="frontend-assets")

    @app.get("/")
    async def serve_index():
        index = dist_dir / "index.html"
        if index.exists():
            resp = FileResponse(index)
        else:
            resp = JSONResponse({"name": "Zekrom Studio API", "status": "ok", "ui": "Run pnpm --dir frontend build"})
        if app_settings.session_token:
            resp.set_cookie(
                key=SESSION_COOKIE,
                value=app_settings.session_token,
                httponly=True,
                samesite="strict",
                secure=False,
            )
        return resp

    return app


app = create_app()
