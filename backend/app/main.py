"""FastAPI application entrypoint. Serves API and compiled frontend bundle."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from backend.app.config import REPO_ROOT, load_languages_config
from backend.app.db import Base, get_engine, make_session_factory
from backend.app.i18n import load_locale
from backend.app.models import Machine
from backend.app.routers import supervisor, worker
from backend.app.seed import seed_demo_data

FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    engine = get_engine()
    Base.metadata.create_all(engine)
    session_factory = make_session_factory(engine)
    with session_factory() as db:
        has_machines = db.scalar(select(Machine).limit(1)) is not None
        if not has_machines:
            seed_demo_data(db)
            db.commit()
    yield


app = FastAPI(title="Shift Fixer", version="0.3.0", lifespan=lifespan)
app.include_router(supervisor.router)
app.include_router(worker.router)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/locales")
def get_locales() -> dict:
    registry = load_languages_config()
    bundles = {entry["code"]: load_locale(entry["code"]) for entry in registry["languages"]}
    return {"registry": registry, "bundles": bundles}


if (FRONTEND_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")


@app.get("/{full_path:path}")
def serve_spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail={"code": "not_found"})
    if FRONTEND_DIST.is_dir():
        candidate = (FRONTEND_DIST / full_path).resolve()
        if str(candidate).startswith(str(FRONTEND_DIST.resolve())) and candidate.is_file():
            return FileResponse(candidate)
        index = FRONTEND_DIST / "index.html"
        if index.is_file():
            return FileResponse(index)
    raise HTTPException(status_code=404, detail={"code": "frontend_not_built"})
