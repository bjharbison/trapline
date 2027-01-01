"""Synthetic local filesystem regressions for issue #46."""
import os
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import URL, text

from trapline_api.database import make_engine


def url(path: Path) -> URL:
    return URL.create("sqlite", database=str(path))


@pytest.mark.parametrize("mode", [0o770, 0o777])
def test_unsafe_ancestor_rejected_before_creation(tmp_path, mode):
    parent = tmp_path / "shared"
    parent.mkdir()
    parent.chmod(mode)
    with pytest.raises(ValueError, match="ancestor"):
        make_engine(url(parent / "private" / "case.db"))
    assert not (parent / "private").exists()


def test_trusted_sticky_ancestor(tmp_path):
    parent = tmp_path / "sticky"
    parent.mkdir()
    parent.chmod(0o1777)
    engine = make_engine(url(parent / "private" / "case.db"))
    with engine.begin() as conn:
        conn.execute(text("create table synthetic (id integer)"))
    engine.dispose()


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
@pytest.mark.parametrize("kind", ["permissive", "symlink", "directory", "hardlink"])
def test_unsafe_sidecar_rejected(tmp_path, suffix, kind):
    db = tmp_path / "case.db"
    sidecar = Path(str(db) + suffix)
    target = tmp_path / "untouched"
    target.write_bytes(b"synthetic")
    target.chmod(0o600)
    if kind == "permissive":
        sidecar.touch(mode=0o600)
        sidecar.chmod(0o666)
    elif kind == "symlink":
        sidecar.symlink_to(target)
    elif kind == "directory":
        sidecar.mkdir(mode=0o700)
    else:
        os.link(target, sidecar)
    with pytest.raises(ValueError, match="private regular file"):
        make_engine(url(db))
    assert not db.exists()
    assert target.read_bytes() == b"synthetic"


def test_revalidate_before_first_connection(tmp_path):
    db = tmp_path / "case.db"
    engine = make_engine(url(db))
    sidecar = Path(str(db) + "-wal")
    sidecar.touch()
    sidecar.chmod(0o666)
    try:
        with pytest.raises(ValueError, match="private regular file"):
            with engine.connect():
                pytest.fail("opened unsafe database")
    finally:
        engine.dispose()


def test_parent_traversal_rejected(tmp_path):
    (tmp_path / "sub").mkdir(mode=0o700)
    with pytest.raises(ValueError, match="traversal"):
        make_engine(url(tmp_path / "sub" / ".." / "case.db"))


def test_relative_database_path_pinned(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    engine = make_engine(url(Path("case.db")))
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    monkeypatch.chdir(other)
    with engine.begin() as conn:
        conn.execute(text("create table synthetic (id integer)"))
    engine.dispose()
    assert not (other / "case.db").exists()


@pytest.mark.parametrize("journal", ["DELETE", "WAL"])
def test_crash_recovery_with_private_sidecars(tmp_path, journal):
    db = tmp_path / "case.db"
    engine = make_engine(url(db))
    with engine.begin() as conn:
        conn.execute(text("create table synthetic (id integer)"))
        conn.execute(text("insert into synthetic values (1)"))
    engine.dispose()
    # Abruptly terminate a synthetic writer without cleanup. In WAL mode the
    # committed row must survive; in rollback mode the uncommitted row must not.
    script = """
import os, sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute('PRAGMA journal_mode=' + sys.argv[2])
conn.execute('insert into synthetic values (2)')
if sys.argv[2] == 'WAL':
    conn.commit()
os._exit(0)
"""
    subprocess.run([sys.executable, "-c", script, str(db), journal], check=True)
    suffix = "-wal" if journal == "WAL" else "-journal"
    assert Path(str(db) + suffix).is_file()
    assert Path(str(db) + suffix).stat().st_mode & 0o077 == 0
    engine = make_engine(url(db))
    with engine.connect() as conn:
        rows = conn.execute(text("select id from synthetic order by id")).scalars().all()
    engine.dispose()
    assert rows == ([1, 2] if journal == "WAL" else [1])
