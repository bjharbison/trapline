"""Local-first SQLAlchemy engine factory. No database is opened at import time.

Reject unsafe existing SQLite files and directories before any connection. This
protects a single-user local workspace; it is not multi-user authentication.
"""
from contextlib import contextmanager
from pathlib import Path
import os
import stat

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.orm import Session, sessionmaker


def _absolute_path(path: Path) -> Path:
    absolute = path.expanduser().absolute()
    if ".." in absolute.parts:
        raise ValueError("parent traversal in database path")
    return absolute


def _check_directory(fd: int, *, private: bool) -> None:
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("database path component is not a directory")
    if info.st_uid not in (0, os.getuid()):
        raise ValueError("untrusted database ancestor owner")
    if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
        raise ValueError("unsafe group/world-writable database ancestor")
    if private and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("database directory must be owned by user and mode 0700")


@contextmanager
def _directory_fd(path: Path, *, create: bool):
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise RuntimeError("private SQLite storage requires POSIX directory descriptors")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parts = _absolute_path(path).parts
    fd = os.open(parts[0], flags)
    try:
        _check_directory(fd, private=len(parts) == 1)
        for index, part in enumerate(parts[1:], 1):
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, flags, dir_fd=fd)
            except OSError as exc:
                raise ValueError("invalid or symlink database directory") from exc
            os.close(fd)
            fd = child
            _check_directory(fd, private=index == len(parts) - 1)
        yield fd
    finally:
        os.close(fd)


def _private_directory(path: Path) -> Path:
    absolute = _absolute_path(path)
    with _directory_fd(absolute, create=True):
        return absolute


def _check_file(directory: int, name: str, *, optional: bool = False) -> None:
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        if optional:
            return
        raise ValueError("database file disappeared") from None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        raise ValueError("database and sidecars must be a private regular file, owned by user, without hardlinks")


def _private_sqlite_file(path: Path, *, create: bool = True) -> None:
    with _directory_fd(path.parent, create=create) as directory:
        for suffix in ("-journal", "-wal", "-shm"):
            _check_file(directory, path.name + suffix, optional=True)
        if create:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            try:
                fd = os.open(path.name, flags, 0o600, dir_fd=directory)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        _check_file(directory, path.name)


def default_database_url() -> URL:
    """Construct a structured URL; '?' in a filesystem path must not become SQL parameters."""
    base = _private_directory(Path(os.environ.get("TRAPLINE_DATA_DIR", Path.home() / ".local" / "share" / "trapline")))
    return URL.create("sqlite", database=str(base / "trapline.db"))


def make_engine(url: str | URL | None = None) -> Engine:
    target = url if url is not None else os.environ.get("TRAPLINE_DATABASE_URL") or default_database_url()
    parsed = make_url(target)
    sqlite_path = None
    if parsed.get_backend_name() == "sqlite" and parsed.database and parsed.database != ":memory:":
        if parsed.query:
            raise ValueError("SQLite URI query parameters are unsupported for local private storage")
        sqlite_path = _absolute_path(Path(parsed.database))
        _private_sqlite_file(sqlite_path)
        parsed = parsed.set(database=str(sqlite_path))
    engine = create_engine(parsed, pool_pre_ping=True)
    if sqlite_path is not None:
        @event.listens_for(engine, "do_connect")
        def revalidate_storage(_dialect, _record, _args, _params):
            # SQLite opens by pathname. The validated POSIX namespace must
            # remain trusted; this is not a defense against root or same UID.
            _private_sqlite_file(sqlite_path, create=False)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def enable_foreign_keys(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    return engine


def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)
