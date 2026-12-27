"""TrialForge FastAPI application entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config import get_config
from app.db.database import connect, init_db, recover_orphaned_jobs

FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"


def create_app() -> FastAPI:
    cfg = get_config()
    db_path = Path(cfg.paths.db_path)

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
    def health() -> dict[str, object]:
        db_ok = False
        try:
            conn = connect(db_path)
            try:
                db_ok = conn.execute("SELECT 1").fetchone()[0] == 1
            finally:
                conn.close()
        except Exception:
            db_ok = False
        return {
            "status": "ok" if db_ok else "degraded",
            "db_ok": db_ok,
            "config_hash": cfg.config_hash(),
            "llm_mode": cfg.llm.mode,
            "dataset_present": Path(cfg.paths.data_dir).is_dir(),
        }

    if FRONTEND_DIST.is_dir():
        app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="static")

    return app


app = create_app()
