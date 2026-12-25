"""Private local content-addressed blob storage; no network or database calls.

Directory-relative descriptors and O_NOFOLLOW prevent link-following between
checking a path and opening it. This implementation assumes POSIX local storage.
Metadata commit / orphan reconciliation is a separate V2.0 integration gate.
Trusted ancestors must be owned by root or the current user; shared writable
ancestors require the sticky bit. This is not isolation from root or same-UID
processes, and assumes local POSIX permission and sticky-bit semantics.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import secrets
import stat

MAX_BLOB_BYTES = 16 * 1024 * 1024

if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
    raise RuntimeError("secure blob storage currently requires POSIX O_NOFOLLOW/O_DIRECTORY")

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)


def _check_dir(fd: int, private: bool) -> None:
    mode = os.fstat(fd)
    if not stat.S_ISDIR(mode.st_mode):
        raise ValueError("blob storage component is not a directory")
    if private and (mode.st_uid != os.getuid() or mode.st_mode & 0o077):
        raise ValueError("blob directory must be private and owned by current user")
    # Sticky directories protect child names only when their owner is trusted.
    if mode.st_uid not in (0, os.getuid()):
        raise ValueError("untrusted blob ancestor owner")
    if mode.st_mode & 0o022 and not mode.st_mode & stat.S_ISVTX:
        raise ValueError("unsafe group/world-writable blob ancestor")


def _child_dir(parent: int, name: str, *, create: bool, private: bool) -> int:
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
    try:
        fd = os.open(name, DIR_FLAGS, dir_fd=parent)
    except OSError as exc:
        raise ValueError("invalid or symlink blob directory") from exc
    try:
        _check_dir(fd, private=private)
        if create:
            # Persist the child directory entry, including retries after a failed sync.
            os.fsync(parent)
    except BaseException:
        os.close(fd)
        raise
    return fd


class BlobStore:
    def __init__(self, root: Path, max_bytes: int = MAX_BLOB_BYTES):
        if not 0 < max_bytes <= MAX_BLOB_BYTES:
            raise ValueError("invalid blob limit")
        self.root = Path(root).expanduser().absolute()
        if ".." in self.root.parts:
            raise ValueError("parent traversal in blob storage root")
        self.max_bytes = max_bytes
        fd = self._root_fd(create=True)
        os.close(fd)

    def _root_fd(self, *, create: bool) -> int:
        components = self.root.parts
        fd = os.open("/", DIR_FLAGS)
        try:
            _check_dir(fd, private=False)
            for i, component in enumerate(components[1:]):
                next_fd = _child_dir(fd, component, create=create, private=i == len(components) - 2)
                os.close(fd)
                fd = next_fd
            _check_dir(fd, private=True)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _shard_fd(self, digest: str, *, create: bool) -> int:
        self._path(digest)  # strict input validation before touching disk
        fd = self._root_fd(create=False)
        try:
            for component in (digest[:2], digest[2:4]):
                next_fd = _child_dir(fd, component, create=create, private=True)
                os.close(fd)
                fd = next_fd
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _path(self, digest: str) -> Path:
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise ValueError("invalid SHA-256 digest")
        return self.root / digest[:2] / digest[2:4] / digest

    def _read_at(self, directory: int, digest: str) -> bytes:
        try:
            fd = os.open(digest, FILE_FLAGS, dir_fd=directory)
        except OSError as exc:
            if isinstance(exc, FileNotFoundError):
                raise
            raise ValueError("blob must be a non-symlink regular file") from exc
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > self.max_bytes):
                raise ValueError("unsafe blob file or size")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                content = stream.read(self.max_bytes + 1)
            if len(content) > self.max_bytes or hashlib.sha256(content).hexdigest() != digest:
                raise ValueError("blob integrity check failed")
            return content
        finally:
            os.close(fd)

    def put(self, content: bytes) -> str:
        if not isinstance(content, bytes):
            raise TypeError("content must be bytes")
        if len(content) > self.max_bytes:
            raise ValueError("blob exceeds size limit")
        digest = hashlib.sha256(content).hexdigest()
        directory = self._shard_fd(digest, create=True)
        try:
            try:
                if self._read_at(directory, digest) != content:
                    raise ValueError("existing blob checksum mismatch")
                # A prior publication may have failed its directory sync.
                os.fsync(directory)
                return digest
            except FileNotFoundError:
                pass
            temp_name = ".incoming-" + secrets.token_hex(16)
            fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
            try:
                try:
                    with os.fdopen(fd, "wb", closefd=False) as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(fd)
                finally:
                    os.close(fd)
                try:
                    os.link(temp_name, digest, src_dir_fd=directory, dst_dir_fd=directory,
                            follow_symlinks=False)
                except FileExistsError:
                    if self._read_at(directory, digest) != content:
                        raise ValueError("existing blob checksum mismatch")
            finally:
                os.unlink(temp_name, dir_fd=directory)
            # The inode was synced before linking; persist the final name before success.
            os.fsync(directory)
            return digest
        finally:
            os.close(directory)

    def get(self, digest: str) -> bytes:
        directory = self._shard_fd(digest, create=False)
        try:
            return self._read_at(directory, digest)
        finally:
            os.close(directory)
