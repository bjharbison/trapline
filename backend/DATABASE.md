# V2 SQL persistence foundation (issue #18, first increment)

This PR introduces a **schema only**. It does not expose a database endpoint, save uploaded files, or enable autosave. Browser-only V1 and the existing FastAPI health API remain unchanged.

From `backend/`, with Python 3.12+ and `pip install -e '.[test]'`:

```bash
export TRAPLINE_DATA_DIR="$HOME/.local/share/trapline" # optional; default is this path
python -m alembic -c alembic.ini upgrade head
python -m pytest -q
```

`TRAPLINE_DATABASE_URL` can explicitly select a SQLite URL for tests and later deployments. Default is `~/.local/share/trapline/trapline.db`, outside the Git checkout. The SQLite database parent directory must be private (mode 0700), and existing database files must be regular files owned by the current user with no group/world permissions. Unsafe paths fail closed. An existing permissive data directory or database requires manual remediation; do not silently change ownership. The default SQLite URL is constructed structurally, preserving special characters in directory names. Do not put a database or real source documents in the public repository. Back up before upgrades and store backups separately. `downgrade` is destructive and is for disposable test databases only; never use it on user data.

Initial tables: `investigations`, `documents`, `entities`, `relationships`, `evidence`. Foreign keys are enabled for each SQLite connection and delete behavior is restrictive. Document records contain metadata and extracted text; original binary file storage is issue #19. Composite foreign keys now enforce same-investigation ownership across relationship endpoints, evidence, and source documents. Rich evidence fields, analyst edit history, blob integrity, end-to-end backup/restore, API authorization and CRUD endpoints remain future work. Do not expose state-changing routes before security issue #34 and Origin/CSRF review.

Validation: `tests/test_database.py` uses synthetic names, tests migration idempotency, persistence, cross-investigation rejection, strict local permissions, special-character directory names and injected migration rollback/retry. SQLite migrations use an explicit transaction so an interrupted initial migration does not leave partial tables. CI runs these through the existing backend pytest workflow. No live investigative material is used.

## SQLite filesystem trust boundary (issue #46)

File-backed SQLite currently requires local POSIX filesystem semantics. Every directory ancestor must be owned by root or the current user; writable group/world ancestors are rejected unless sticky and trusted-owned (e.g. `/tmp`). The database directory itself must be private and user-owned. Parent traversal and symlink directories are rejected. Existing database files and `-journal`, `-wal`, `-shm` sidecars must be private, single-link regular files owned by the current user. Unsafe files are rejected, not chmodded or deleted; legitimate private crash-recovery sidecars are preserved. Relative paths are pinned to absolute paths when the engine is constructed. Validation runs at engine construction and before opening each new physical connection, not on every SQL operation or pooled checkout. SQLite still opens files by pathname; the namespace must remain trusted while the engine is in use. This is not protection from root, same-UID processes, hostile mounts or ACLs that violate the assumed POSIX ownership policy. Do not move or replace a live storage directory. Shared-host/multiuser deployment and coordinated database/blob backup and recovery remain out of scope.
