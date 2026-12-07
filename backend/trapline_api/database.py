"""Local-first SQLAlchemy engine factory. No database is opened at import time.

Reject unsafe existing SQLite files and directories before any connection. This
protects a single-user local workspace; it is not multi-user authentication.
"""
from pathlib import Path
import os
import stat

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.orm import Session, sessionmaker


def _private_directory(path: Path) -> Path:
    # Resolve before creating: reject symlinks on existing path components.
    absolute = path.expanduser().absolute()
    for component in (absolute, *absolute.parents):
        if component.is_symlink():
            raise ValueError("symlink in database directory path")
    absolute.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = absolute.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("database directory must be owned by user and mode 0700")
    return absolute


def _private_sqlite_file(path: Path) -> None:
    directory = _private_directory(path.parent)
    target = directory / path.name
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(target, flags, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    info = target.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("database must be a private regular file, owned by user")


def default_database_url() -> URL:
    """Construct a structured URL; '?' in a filesystem path must not become SQL parameters."""
    base = _private_directory(Path(os.environ.get("TRAPLINE_DATA_DIR", Path.home() / ".local" / "share" / "trapline")))
    return URL.create("sqlite", database=str(base / "trapline.db"))


def make_engine(url: str | URL | None = None) -> Engine:
    target = url if url is not None else os.environ.get("TRAPLINE_DATABASE_URL") or default_database_url()
    parsed = make_url(target)
    if parsed.get_backend_name() == "sqlite" and parsed.database and parsed.database != ":memory:":
        if parsed.query:
            raise ValueError("SQLite URI query parameters are unsupported for local private storage")
        _private_sqlite_file(Path(parsed.database))
    engine = create_engine(parsed, pool_pre_ping=True)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def enable_foreign_keys(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    return engine


def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)
