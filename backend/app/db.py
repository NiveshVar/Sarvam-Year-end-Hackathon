"""SQLAlchemy database engine and session management (PostgreSQL/Neon + SQLite fallback)."""

from __future__ import annotations

from pathlib import Path
from typing import Generator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from backend.app.config import get_config


class Base(DeclarativeBase):
    pass


def normalize_database_url(raw_url: str) -> str:
    """Normalize Postgres/Neon URLs to use psycopg v3 with SSL, leaving SQLite untouched."""
    url = raw_url.strip()
    if url.startswith("sqlite"):
        return url

    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]

    # Require SSL for non-local PostgreSQL connections (e.g., Neon) if not already specified
    if url.startswith("postgresql+psycopg://"):
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        is_local = host in {"localhost", "127.0.0.1", "::1"}
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        if not is_local and "sslmode" not in query:
            query["sslmode"] = "require"
            url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    return url


def make_engine(database_url: str | None = None) -> Engine:
    url = normalize_database_url(database_url or get_config().database_url)
    connect_args: dict[str, object] = {}
    kwargs: dict[str, object] = {"future": True}

    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        if url.startswith("sqlite:///") and ":memory:" not in url:
            db_path = Path(url.removeprefix("sqlite:///"))
            db_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        kwargs["pool_pre_ping"] = True
        kwargs["pool_recycle"] = 300

    engine = create_engine(url, connect_args=connect_args, **kwargs)

    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False, class_=Session)


_default_engine: Engine | None = None
_default_session_factory: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _default_engine, _default_session_factory
    if _default_engine is None:
        _default_engine = make_engine()
        _default_session_factory = make_session_factory(_default_engine)
    return _default_engine


def get_db() -> Generator[Session, None, None]:
    global _default_session_factory
    if _default_session_factory is None:
        get_engine()
    assert _default_session_factory is not None
    db = _default_session_factory()
    try:
        yield db
    finally:
        db.close()
