"""Tests for Neon PostgreSQL URL normalization, DB-only startup seeding (no auto-reseed), and persistence."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from backend.app.config import get_config, validate_production_config
from backend.app.db import Base, make_engine, make_session_factory, normalize_database_url
from backend.app.i18n import load_locale
from backend.app.main import ensure_demo_db_ready, run_additive_migrations
from backend.app.messaging import build_cover_whatsapp_link, build_portal_whatsapp_link
from backend.app.models import Absence, Machine, Worker


def test_normalize_database_url_for_neon_and_sqlite() -> None:
    assert normalize_database_url("sqlite:///./data/test.db") == "sqlite:///./data/test.db"
    neon = normalize_database_url("postgres://user:pass@ep-cool.neon.tech/neondb")
    assert neon.startswith("postgresql+psycopg://")
    assert "sslmode=require" in neon
    neon2 = normalize_database_url("postgresql://user:pass@ep-cool.neon.tech/neondb?sslmode=verify-full")
    assert "sslmode=verify-full" in neon2
    local_pg = normalize_database_url("postgresql://user:pass@localhost:5432/devdb")
    assert local_pg == "postgresql+psycopg://user:pass@localhost:5432/devdb"


def test_startup_seeds_only_when_empty_and_never_auto_reseeds(tmp_path: Path) -> None:
    db_file = tmp_path / "persist.db"
    url = f"sqlite:///{db_file.as_posix()}"
    day0 = date(2026, 12, 26)

    engine1 = make_engine(url)
    Base.metadata.create_all(engine1)
    run_additive_migrations(engine1)
    with make_session_factory(engine1)() as db:
        assert ensure_demo_db_ready(db, base_today=day0) == "seeded"
        db.commit()
        db.add(Worker(name="Persisted", phone="+91 90000 00099", language="ta", has_smartphone=True, active=True))
        ravi = db.scalar(select(Worker).where(Worker.name == "Ravi"))
        assert ravi is not None
        db.add(
            Absence(
                worker_id=ravi.id,
                date=day0 + timedelta(days=1),
                shift_id="morning",
                transcript="saved in db",
                audio_path="db",
                audio_bytes=b"RAW_AUDIO_BYTES",
                audio_mime="audio/webm",
                status="reported",
            )
        )
        db.commit()
    engine1.dispose()

    # Reopen engine 30 days later -> data & audio MUST survive restart, NO auto-reseed!
    engine2 = make_engine(url)
    run_additive_migrations(engine2)
    with make_session_factory(engine2)() as db:
        assert ensure_demo_db_ready(db, base_today=day0 + timedelta(days=30)) == "kept"
        assert db.scalar(select(Worker).where(Worker.name == "Persisted")) is not None
        ab = db.scalar(select(Absence))
        assert ab is not None and ab.audio_bytes == b"RAW_AUDIO_BYTES" and ab.audio_mime == "audio/webm"
        assert len(db.scalars(select(Machine)).all()) == 4
    engine2.dispose()


def test_production_config_fails_on_missing_or_default_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SUPERVISOR_PIN", "1234")
    monkeypatch.setenv("SESSION_SECRET", "change-me-to-a-long-random-string")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:8000")
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.setenv("SARVAM_API_KEY", "")

    with pytest.raises(RuntimeError) as exc:
        validate_production_config(get_config())
    msg = str(exc.value)
    assert "SUPERVISOR_PIN" in msg
    assert "SESSION_SECRET" in msg
    assert "PUBLIC_BASE_URL" in msg

    monkeypatch.setenv("SUPERVISOR_PIN", "839201")
    monkeypatch.setenv("SESSION_SECRET", "a-very-long-random-production-secret-key")
    monkeypatch.setenv("PUBLIC_BASE_URL", "")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://shift-fixer.onrender.com")
    cfg = get_config()
    validate_production_config(cfg)
    assert cfg.public_base_url == "https://shift-fixer.onrender.com"

    portal = build_portal_whatsapp_link("+91 90000 00001", "Ravi", "ta", "tok123")
    cover = build_cover_whatsapp_link("+91 90000 00006", "Manoj", "hi", "2026-12-27", "morning", "winding_1", None, "cov456")
    assert portal["link"] == "https://shift-fixer.onrender.com/w/shift/tok123"
    assert cover["link"] == "https://shift-fixer.onrender.com/w/cover/cov456"
    assert "localhost" not in portal["url"]
    assert "localhost" not in cover["url"]


def test_login_demo_reset_note_present_in_all_languages() -> None:
    for code in ("en", "ta", "hi"):
        bundle = load_locale(code)
        note = bundle["auth"]["demo_reset_note"]
        assert isinstance(note, str) and len(note.strip()) > 10


def test_spa_index_sets_no_cache_header() -> None:
    from fastapi.testclient import TestClient

    from backend.app.main import FRONTEND_DIST, app

    if not (FRONTEND_DIST / "index.html").is_file():
        pytest.skip("frontend/dist/index.html not built")
    client = TestClient(app)
    res = client.get("/login")
    assert res.status_code == 200
    assert "no-store" in res.headers.get("cache-control", "")
    assert "no-cache" in res.headers.get("cache-control", "")
