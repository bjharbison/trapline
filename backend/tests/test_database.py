"""Synthetic SQLite migration and integrity tests; no user data or network."""

import os
import shutil
import stat
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from trapline_api.database import default_database_url, make_engine, session_factory
from trapline_api.models import Document, Entity, Evidence, Investigation, Relationship

BACKEND = Path(__file__).resolve().parents[1]


def migrate(db: Path, revision: str = "head") -> None:
    env = {**os.environ, "TRAPLINE_DATABASE_URL": f"sqlite:///{db}"}
    subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", revision], cwd=BACKEND, env=env, check=True, capture_output=True, text=True)


def test_migration_persists_across_restart_and_is_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "case.db"
    migrate(db)
    migrate(db)
    engine = make_engine(f"sqlite:///{db}")
    assert {"investigations", "documents", "entities", "relationships", "evidence", "alembic_version"} <= set(inspect(engine).get_table_names())
    with session_factory(engine)() as session:
        case = Investigation(title="Synthetic test case")
        session.add(case)
        session.commit()
        case_id = case.id
    engine.dispose()
    reopened = make_engine(f"sqlite:///{db}")
    with session_factory(reopened)() as session:
        assert session.get(Investigation, case_id).title == "Synthetic test case"
    reopened.dispose()


def test_foreign_keys_enforced(tmp_path: Path) -> None:
    db = tmp_path / "case.db"
    migrate(db)
    engine = make_engine(f"sqlite:///{db}")
    with session_factory(engine)() as session:
        session.add(Document(investigation_id="missing", filename="fiction.txt", sha256="0" * 64, content_type="text/plain", byte_size=2))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
    engine.dispose()


def test_relationship_and_evidence_survive_reopen(tmp_path: Path) -> None:
    db = tmp_path / "case.db"
    migrate(db)
    engine = make_engine(f"sqlite:///{db}")
    with session_factory(engine)() as session:
        inv = Investigation(title="Fictional investigation")
        session.add(inv)
        session.flush()
        doc = Document(investigation_id=inv.id, filename="fiction.txt", sha256="a" * 64, content_type="text/plain", byte_size=25, extracted_text="A met B in a fictional town")
        a = Entity(investigation_id=inv.id, name="A", entity_type="PERSON")
        b = Entity(investigation_id=inv.id, name="B", entity_type="PERSON")
        session.add_all([doc, a, b])
        session.flush()
        rel = Relationship(investigation_id=inv.id, source_entity_id=a.id, target_entity_id=b.id, label="met")
        session.add(rel)
        session.flush()
        evidence = Evidence(investigation_id=inv.id, relationship_id=rel.id, document_id=doc.id, quote="A met B", start_offset=0, end_offset=7)
        session.add(evidence)
        session.commit()
        evidence_id = evidence.id
    engine.dispose()
    engine = make_engine(f"sqlite:///{db}")
    with session_factory(engine)() as session:
        assert session.get(Evidence, evidence_id).quote == "A met B"
    engine.dispose()


def test_relationship_and_evidence_cannot_cross_investigations(tmp_path: Path) -> None:
    db = tmp_path / "isolated.db"
    migrate(db)
    engine = make_engine(f"sqlite:///{db}")
    with session_factory(engine)() as session:
        first = Investigation(title="A")
        second = Investigation(title="B")
        session.add_all([first, second])
        session.flush()
        a = Entity(investigation_id=first.id, name="A", entity_type="PERSON")
        b = Entity(investigation_id=second.id, name="B", entity_type="PERSON")
        a_doc = Document(investigation_id=first.id, filename="a.txt", sha256="a"*64, content_type="text/plain", byte_size=1)
        b_doc = Document(investigation_id=second.id, filename="b.txt", sha256="b"*64, content_type="text/plain", byte_size=1)
        session.add_all([a, b, a_doc, b_doc])
        session.commit()
        first_id, second_id, a_id, b_id = first.id, second.id, a.id, b.id
        a_doc_id, b_doc_id = a_doc.id, b_doc.id

        session.add(Relationship(investigation_id=first_id, source_entity_id=a_id, target_entity_id=b_id, label="invalid"))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
        valid = Relationship(investigation_id=first_id, source_entity_id=a_id, target_entity_id=a_id, label="synthetic")
        session.add(valid)
        session.commit()

        session.add(Evidence(investigation_id=first_id, relationship_id=valid.id, document_id=b_doc_id, quote="bad cross-case"))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
        session.add(Evidence(investigation_id=first_id, relationship_id=valid.id, document_id=a_doc_id, quote="same-case"))
        session.commit()
    engine.dispose()


def test_default_path_with_question_mark_stays_in_private_directory(tmp_path: Path, monkeypatch) -> None:
    data = tmp_path / "private?case"
    monkeypatch.setenv("TRAPLINE_DATA_DIR", str(data))
    monkeypatch.delenv("TRAPLINE_DATABASE_URL", raising=False)
    engine = make_engine()
    with engine.connect() as connection:
        connection.execute(text("select 1"))
    engine.dispose()
    assert (data / "trapline.db").is_file()
    assert not (tmp_path / "private").exists()
    assert (data.stat().st_mode & 0o077) == 0
    assert ((data / "trapline.db").stat().st_mode & 0o077) == 0


def test_reject_permissive_or_symlink_database_paths(tmp_path: Path) -> None:
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir(mode=0o700)
    unsafe.chmod(0o777)
    with pytest.raises(ValueError, match="unsafe group/world-writable database ancestor"):
        make_engine(f"sqlite:///{unsafe / 'case.db'}")
    assert not (unsafe / "case.db").exists()
    unsafe.chmod(0o700)
    db = unsafe / "case.db"
    db.write_bytes(b"")
    db.chmod(0o644)
    with pytest.raises(ValueError, match="private regular file"):
        make_engine(f"sqlite:///{db}")
    db.unlink()
    db.symlink_to(tmp_path / "out.db")
    with pytest.raises(ValueError, match="private regular file"):
        make_engine(f"sqlite:///{db}")


def test_interrupted_migration_rollback_and_retry(tmp_path: Path) -> None:
    # Copy only synthetic migration scripts to inject failure after the first
    # table is created. No production database or existing user data is touched.
    work = tmp_path / "scripts"
    shutil.copytree(BACKEND / "migrations", work / "migrations")
    ini = work / "alembic.ini"
    ini.write_text("[alembic]\nscript_location = %(here)s/migrations\nsqlalchemy.url = sqlite://\n")
    version = work / "migrations" / "versions" / "0001_initial_schema.py"
    baseline = version.read_text()
    marker = '    op.create_table("documents",'
    version.write_text(baseline.replace(marker, '    raise RuntimeError("synthetic injected failure")\n' + marker, 1))
    db = tmp_path / "recover.db"
    env = {**os.environ, "TRAPLINE_DATABASE_URL": f"sqlite:///{db}"}
    failed = subprocess.run([sys.executable, "-m", "alembic", "-c", str(ini), "upgrade", "head"],
                            cwd=BACKEND, env=env, capture_output=True, text=True)
    assert failed.returncode != 0 and "synthetic injected failure" in failed.stderr, failed.stderr
    engine = make_engine(f"sqlite:///{db}")
    assert "investigations" not in inspect(engine).get_table_names()
    engine.dispose()
    version.write_text(baseline)
    retried = subprocess.run([sys.executable, "-m", "alembic", "-c", str(ini), "upgrade", "head"],
                             cwd=BACKEND, env=env, capture_output=True, text=True)
    assert retried.returncode == 0, retried.stderr
    engine = make_engine(f"sqlite:///{db}")
    assert "evidence" in inspect(engine).get_table_names()
    engine.dispose()
