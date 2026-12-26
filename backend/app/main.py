"""FastAPI application entrypoint. Serves API and compiled frontend bundle."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.config import REPO_ROOT, load_languages_config, today_ist, validate_production_config
from backend.app.db import Base, get_engine, make_session_factory
from backend.app.i18n import load_locale
from backend.app.models import Assignment, AuditLog, Machine
from backend.app.routers import supervisor, voice, voice_agent, worker
from backend.app.seed import reset_demo, seed_demo_data
from backend.app.voice_agent import install_secret_log_filter

FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"


def ensure_demo_db_ready(db: Session, base_today: date | None = None) -> str:
    """Seed if DB is empty; reseed automatically if seeded demo dates are in the past.

    Returns one of: 'seeded', 'reseeded_stale', 'kept'.
    """
    ref_today = base_today or today_ist()
    has_machines = db.scalar(select(Machine).limit(1)) is not None
    if not has_machines:
        seed_demo_data(db, base_today=ref_today, actor="system:startup")
        return "seeded"

    last_seed_log = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "demo_seeded")
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    seeded_demo_date: date | None = None
    if last_seed_log and isinstance(last_seed_log.after_json, dict):
        raw = last_seed_log.after_json.get("demo_date")
        if isinstance(raw, str):
            try:
                seeded_demo_date = date.fromisoformat(raw)
            except ValueError:
                seeded_demo_date = None

    if seeded_demo_date is None:
        max_assign_date = db.scalar(select(func.max(Assignment.date)))
        seeded_demo_date = max_assign_date

    if seeded_demo_date is not None and seeded_demo_date < ref_today:
        reset_demo(db, base_today=ref_today, actor="system:auto_reseed")
        return "reseeded_stale"

    return "kept"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    install_secret_log_filter()
    validate_production_config()
    engine = get_engine()
    Base.metadata.create_all(engine)
    # Safe additive column check for existing SQLite files
    if str(engine.url).startswith("sqlite"):
        with engine.begin() as conn:
            cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(absences)").fetchall()}
            if "transcript_translations" not in cols:
                conn.exec_driver_sql("ALTER TABLE absences ADD COLUMN transcript_translations JSON")
            cr_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(cover_requests)").fetchall()}
            if "confirmed_via_call" not in cr_cols:
                conn.exec_driver_sql(
                    "ALTER TABLE cover_requests ADD COLUMN confirmed_via_call BOOLEAN NOT NULL DEFAULT 0"
                )
            if "confirmed_via_voice_screen" not in cr_cols:
                conn.exec_driver_sql(
                    "ALTER TABLE cover_requests ADD COLUMN confirmed_via_voice_screen BOOLEAN NOT NULL DEFAULT 0"
                )
            if "plan_approved_at" not in cr_cols:
                conn.exec_driver_sql("ALTER TABLE cover_requests ADD COLUMN plan_approved_at DATETIME")
    session_factory = make_session_factory(engine)
    with session_factory() as db:
        ensure_demo_db_ready(db)
        db.commit()
    yield


app = FastAPI(title="Shift Fixer", version="0.4.0", lifespan=lifespan)
app.include_router(supervisor.router)
app.include_router(worker.router)
app.include_router(voice.router)
app.include_router(voice_agent.router)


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
