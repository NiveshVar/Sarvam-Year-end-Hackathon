"""Tests for Render deployment config, startup reseeding, secret guards, and HTTPS links."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from backend.app.config import get_config, validate_production_config
from backend.app.db import Base, make_engine, make_session_factory
from backend.app.i18n import load_locale
from backend.app.main import ensure_demo_db_ready
from backend.app.messaging import build_cover_whatsapp_link, build_portal_whatsapp_link
from backend.app.models import Machine, Worker


def test_startup_seed_only_if_empty_and_reseed_if_stale() -> None:
    engine = make_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    day0 = date(2026, 12, 26)

    with factory() as db:
        assert ensure_demo_db_ready(db, base_today=day0) == "seeded"
        db.commit()
        assert len(db.scalars(select(Machine)).all()) == 4
        # Add a custom worker to verify non-stale restart preserves data
        db.add(Worker(name="Custom", phone="+91 90000 00099", language="ta", has_smartphone=True, active=True))
        db.commit()

    # Same day (day0): keeps existing DB
    with factory() as db:
        assert ensure_demo_db_ready(db, base_today=day0) == "kept"
        assert db.scalar(select(Worker).where(Worker.name == "Custom")) is not None

    # Tomorrow (day0 + 1 == demo_date): still keeps existing DB
    with factory() as db:
        assert ensure_demo_db_ready(db, base_today=day0 + timedelta(days=1)) == "kept"
        assert db.scalar(select(Worker).where(Worker.name == "Custom")) is not None

    # Day after tomorrow (day0 + 2 > demo_date): automatically reseeds!
    with factory() as db:
        assert ensure_demo_db_ready(db, base_today=day0 + timedelta(days=2)) == "reseeded_stale"
        db.commit()
        assert db.scalar(select(Worker).where(Worker.name == "Custom")) is None
        assert len(db.scalars(select(Worker)).all()) == 10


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

    # Valid production config (using RENDER_EXTERNAL_URL, SARVAM_API_KEY still optional)
    monkeypatch.setenv("SUPERVISOR_PIN", "839201")
    monkeypatch.setenv("SESSION_SECRET", "a-very-long-random-production-secret-key")
    monkeypatch.setenv("PUBLIC_BASE_URL", "")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://shift-fixer.onrender.com")
    cfg = get_config()
    validate_production_config(cfg)
    assert cfg.public_base_url == "https://shift-fixer.onrender.com"

    # WhatsApp and portal links use public HTTPS URL, never localhost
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
