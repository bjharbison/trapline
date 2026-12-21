"""Synthetic POSIX namespace trust regressions; no external access."""
import os
from types import SimpleNamespace

import pytest

from trapline_api.blob_store import BlobStore, _check_dir


@pytest.mark.parametrize("mode", [0o770, 0o777])
def test_writable_nonsticky_ancestor_rejected_before_creation(tmp_path, mode):
    ancestor = tmp_path / "shared"
    ancestor.mkdir()
    ancestor.chmod(mode)
    root = ancestor / "private"
    with pytest.raises(ValueError, match="ancestor"):
        BlobStore(root)
    assert not root.exists()


def test_trusted_sticky_ancestor_allows_private_storage(tmp_path):
    ancestor = tmp_path / "sticky"
    ancestor.mkdir()
    ancestor.chmod(0o1777)
    store = BlobStore(ancestor / "private")
    assert store.get(store.put(b"synthetic sticky control")) == b"synthetic sticky control"


def test_ancestor_permissions_rechecked_on_read_and_write(tmp_path):
    ancestor = tmp_path / "parent"
    ancestor.mkdir(mode=0o700)
    store = BlobStore(ancestor / "private")
    digest = store.put(b"synthetic original")
    ancestor.chmod(0o770)
    with pytest.raises(ValueError, match="ancestor"):
        store.get(digest)
    with pytest.raises(ValueError, match="ancestor"):
        store.put(b"synthetic new")
    ancestor.chmod(0o700)
    assert store.get(digest) == b"synthetic original"


@pytest.mark.parametrize("mode", [0o40755, 0o41777])
def test_untrusted_owner_rejected_even_if_sticky(monkeypatch, mode):
    # Model metadata for a directory owned by a different, non-root UID.
    other_uid = 12345 if os.getuid() != 12345 else 12346
    monkeypatch.setattr(os, "fstat", lambda fd: SimpleNamespace(st_uid=other_uid, st_mode=mode))
    with pytest.raises(ValueError, match="owner"):
        _check_dir(-1, private=False)


def test_parent_traversal_rejected(tmp_path):
    child = tmp_path / "child"
    child.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="parent traversal"):
        BlobStore(child / ".." / "private")
    assert not (tmp_path / "private").exists()
