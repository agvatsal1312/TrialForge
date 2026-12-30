"""TrialForge FastAPI application entrypoint."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import REPO_ROOT, get_config
from app.db.database import connect, init_db, recover_orphaned_jobs

logger = logging.getLogger(__name__)
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"


def _resolve_repo_path(raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else REPO_ROOT / path


def create_app() -> FastAPI:
    cfg = get_config()
    db_path = Path(cfg.paths.db_path)
    data_dir = _resolve_repo_path(cfg.paths.data_dir)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        init_db(db_path)
        recover_orphaned_jobs(db_path)
        yield

    app = FastAPI(title="TrialForge API", version="0.1.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors.allowed_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/v1/health")
    def health() -> JSONResponse:
        db_ok = False
        try:
            if db_path.is_file():
                conn = connect(db_path)
                try:
                    row = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_events'"
                    ).fetchone()
                    db_ok = row is not None
                finally:
                    conn.close()
        except (sqlite3.Error, OSError):
            logger.exception("Health check failed for database %s", db_path)
            db_ok = False

        manifest_path = data_dir / "manifest.json"
        dataset_present = False
        try:
            if manifest_path.is_file():
                with manifest_path.open("rb"):
                    dataset_present = True
        except OSError:
            dataset_present = False

        payload = {
            "status": "ok" if db_ok else "degraded",
            "db_ok": db_ok,
            "config_hash": cfg.config_hash(),
            "llm_mode": cfg.llm.mode,
            "dataset_present": dataset_present,
        }
        return JSONResponse(status_code=200 if db_ok else 503, content=payload)

    if FRONTEND_DIST.is_dir():
        dist_root = FRONTEND_DIST.resolve()
        assets_dir = dist_root / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def spa_fallback(full_path: str) -> FileResponse:
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not Found")
            if full_path.startswith("assets/"):
                raise HTTPException(status_code=404, detail="Not Found")
            if full_path:
                candidate = (dist_root / full_path).resolve()
                if not candidate.is_relative_to(dist_root):
                    raise HTTPException(status_code=404, detail="Not Found")
                if candidate.is_file():
                    return FileResponse(candidate)
                if candidate.suffix:
                    raise HTTPException(status_code=404, detail="Not Found")
            index_file = dist_root / "index.html"
            if not index_file.is_file():
                raise HTTPException(status_code=404, detail="Not Found")
            return FileResponse(index_file)

    return app


app = create_app()
