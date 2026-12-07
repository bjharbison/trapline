"""Synthetic-only, offline blob storage tests."""
import hashlib
import pytest

from trapline_api.blob_store import BlobStore


def test_round_trip_dedup_and_private_permissions(tmp_path):
    store = BlobStore(tmp_path)
    digest = store.put(b"synthetic evidence only")
    assert digest == hashlib.sha256(b"synthetic evidence only").hexdigest()
    assert store.put(b"synthetic evidence only") == digest
    assert store.get(digest) == b"synthetic evidence only"
    assert store._path(digest).stat().st_mode & 0o777 == 0o600


def test_limit_and_invalid_digest(tmp_path):
    store = BlobStore(tmp_path, max_bytes=3)
    with pytest.raises(ValueError):
        store.put(b"1234")
    for digest in ("../x", "f" * 63, "G" * 64):
        with pytest.raises(ValueError):
            store.get(digest)


def test_tamper_and_symlink_rejected(tmp_path):
    store = BlobStore(tmp_path)
    digest = store.put(b"abc")
    store._path(digest).write_bytes(b"changed")
    with pytest.raises(ValueError):
        store.get(digest)
    store._path(digest).unlink()
    store._path(digest).symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError):
        store.put(b"abc")


def test_empty_blob(tmp_path):
    store = BlobStore(tmp_path)
    assert store.get(store.put(b"")) == b""


def test_private_directories_even_with_permissive_umask(tmp_path):
    import os
    original = os.umask(0)
    try:
        store = BlobStore(tmp_path / "private")
        digest = store.put(b"synthetic permissions")
    finally:
        os.umask(original)
    for directory in (store.root, store._path(digest).parent.parent, store._path(digest).parent):
        assert directory.stat().st_mode & 0o777 == 0o700
    assert store._path(digest).stat().st_mode & 0o777 == 0o600


def test_unsafe_existing_directory_rejected(tmp_path):
    path = tmp_path / "unsafe"
    path.mkdir()
    path.chmod(0o777)
    with pytest.raises(ValueError):
        BlobStore(path)


def test_shard_symlink_cannot_escape_storage_root(tmp_path):
    store = BlobStore(tmp_path / "private")
    outside = tmp_path / "outside"
    outside.mkdir()
    content = b"synthetic escape attempt"
    digest = hashlib.sha256(content).hexdigest()
    (store.root / digest[:2]).symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        store.put(content)
    assert list(outside.iterdir()) == []


def test_replaced_root_symlink_rejected_before_writing(tmp_path):
    store = BlobStore(tmp_path / "private")
    original = tmp_path / "renamed"
    store.root.rename(original)
    outside = tmp_path / "outside"
    outside.mkdir()
    store.root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        store.put(b"synthetic root replacement")
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="POSIX FIFO only")
def test_fifo_and_directory_blob_entries_fail_without_blocking(tmp_path):
    import os
    store = BlobStore(tmp_path / "private")
    content = b"synthetic FIFO"
    digest = store.put(content)
    target = store._path(digest)
    target.unlink()
    os.mkfifo(target)
    with pytest.raises(ValueError):
        store.get(digest)
    with pytest.raises(ValueError):
        store.put(content)
    target.unlink()
    target.mkdir()
    with pytest.raises(ValueError):
        store.get(digest)
