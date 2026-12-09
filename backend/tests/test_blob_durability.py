"""Synthetic directory durability and retry regressions for issue #19."""
import errno
import hashlib
import os
import stat

import pytest

from trapline_api.blob_store import BlobStore


def identity(info):
    return info.st_dev, info.st_ino


def test_put_syncs_file_and_directory_entries(tmp_path, monkeypatch):
    synced = []
    real_fsync = os.fsync

    def record(fd):
        info = os.fstat(fd)
        synced.append((identity(info), stat.S_ISDIR(info.st_mode)))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", record)
    store = BlobStore(tmp_path / "private")
    digest = store.put(b"synthetic durability")
    target = store._path(digest)
    for directory in (tmp_path, store.root, target.parent.parent, target.parent):
        assert (identity(directory.stat()), True) in synced
    file_sync = synced.index((identity(target.stat()), False))
    leaf_sync = synced.index((identity(target.parent.stat()), True))
    assert file_sync < leaf_sync


def test_failed_publication_sync_is_not_acknowledged_and_retry_syncs(tmp_path, monkeypatch):
    store = BlobStore(tmp_path / "private")
    content = b"synthetic retry"
    digest = hashlib.sha256(content).hexdigest()
    target = store._path(digest)
    real_fsync = os.fsync
    leaf_attempts = []

    def fail_once(fd):
        info = os.fstat(fd)
        if target.parent.exists() and identity(info) == identity(target.parent.stat()):
            leaf_attempts.append(True)
            if len(leaf_attempts) == 1:
                raise OSError(errno.EIO, "synthetic directory sync failure")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_once)
    with pytest.raises(OSError, match="synthetic directory sync failure"):
        store.put(content)
    assert target.read_bytes() == content
    assert list(target.parent.iterdir()) == [target]
    assert store.put(content) == digest
    assert len(leaf_attempts) == 2
    assert store.get(digest) == content
