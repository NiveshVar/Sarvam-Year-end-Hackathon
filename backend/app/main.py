"""FastAPI application entrypoint. Serves API and compiled frontend bundle."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from backend.app.config import REPO_ROOT, load_languages_config, today_ist, validate_production_config
from backend.app.db import Base, get_engine, make_session_factory
from backend.app.i18n import load_locale
from backend.app.models import Machine
from backend.app.routers import live_calls, supervisor, voice, voice_agent, worker
from backend.app.seed import seed_demo_data
from backend.app.voice_agent import install_secret_log_filter

FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"


def run_additive_migrations(engine) -> None:
    """DB-agnostic additive column checks using SQLAlchemy inspect (PostgreSQL & SQLite)."""
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    is_pg = engine.dialect.name == "postgresql"
    blob_type = "BYTEA" if is_pg else "BLOB"
    bool_false = "FALSE" if is_pg else "0"
    json_type = "JSON"
    dt_type = "TIMESTAMP" if is_pg else "DATETIME"

    additions: dict[str, list[tuple[str, str]]] = {
        "workers": [
            ("pin_hash", "VARCHAR(255)"),
            ("ready_for_calls", f"BOOLEAN NOT NULL DEFAULT {bool_false}"),
        ],
        "pin_attempts": [
            ("scope", "VARCHAR(32) NOT NULL DEFAULT 'supervisor'"),
            ("identifier", "VARCHAR(128) NOT NULL DEFAULT 'supervisor'"),
        ],
        "absences": [
            ("transcript_translations", json_type),
            ("audio_bytes", blob_type),
            ("audio_mime", "VARCHAR(64)"),
        ],
        "cover_requests": [
            ("confirmed_via_call", f"BOOLEAN NOT NULL DEFAULT {bool_false}"),
            ("confirmed_via_voice_screen", f"BOOLEAN NOT NULL DEFAULT {bool_false}"),
            ("plan_approved_at", dt_type),
            ("reply_transcript", "TEXT"),
            ("reply_audio_bytes", blob_type),
            ("reply_audio_mime", "VARCHAR(64)"),
        ],
    }

    with engine.begin() as conn:
        for table_name, cols_to_add in additions.items():
            if table_name not in tables:
                continue
            existing = {c["name"] for c in insp.get_columns(table_name)}
            for col_name, col_sql in cols_to_add:
                if col_name not in existing:
                    conn.exec_driver_sql(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_sql}")


def ensure_demo_db_ready(db: Session, base_today: date | None = None) -> str:
    """Seed ONLY when the database is empty. Never auto-reseed or delete existing data."""
    has_machines = db.scalar(select(Machine).limit(1)) is not None
    if not has_machines:
        seed_demo_data(db, base_today=base_today or today_ist(), actor="system:startup")
        return "seeded"
    return "kept"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    install_secret_log_filter()
    validate_production_config()
    engine = get_engine()
    Base.metadata.create_all(engine)
    run_additive_migrations(engine)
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
app.include_router(live_calls.router)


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
            return FileResponse(
                index,
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
            )
    raise HTTPException(status_code=404, detail={"code": "frontend_not_built"})
