"""Filesystem stand-in for the lake S3 client.

LAKE_LOCAL_DIR replaces the bucket. Object keys are relative paths under that
directory, so partition layout matches the S3 writers. Conditional puts follow
the same If-Match and If-None-Match rules lake.py uses for upserts.
"""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from types import SimpleNamespace

from botocore.exceptions import ClientError

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(root: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(root)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[root] = lock
        return lock


class _NoSuchKey(Exception):
    """Missing local object. Matches the attribute lake.py reads off a client error."""

    def __init__(self, key: str):
        super().__init__(key)
        self.response = {"Error": {"Code": "NoSuchKey", "Message": key}}


def _precondition(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "PutObject")


class _Body:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self) -> bytes:
        return self._payload


class _Paginator:
    def __init__(self, store: LocalLake):
        self._store = store

    def paginate(self, **kwargs):
        token = None
        while True:
            page = self._store.list_objects_v2(ContinuationToken=token, **kwargs)
            yield page
            if not page.get("IsTruncated"):
                break
            token = page.get("NextContinuationToken")


class LocalLake:
    """Subset of the S3 client lake.py calls: get, put, list, paginator."""

    def __init__(self, root: str):
        self.root = Path(root).resolve()
        self.exceptions = SimpleNamespace(NoSuchKey=_NoSuchKey, ClientError=ClientError)

    def _path(self, key: str) -> Path:
        if not key or key.startswith(("/", "\\")) or "\\" in key:
            raise ValueError(f"invalid lake key: {key}")
        parts = Path(key).parts
        if not parts or any(part in {"", ".", ".."} for part in parts):
            raise ValueError(f"invalid lake key: {key}")
        path = self.root.joinpath(*parts)
        if not path.is_relative_to(self.root):
            raise ValueError(f"invalid lake key: {key}")
        return path

    def _etag(self, payload: bytes) -> str:
        return f'"{hashlib.md5(payload).hexdigest()}"'

    def _keys(self) -> list[str]:
        if not self.root.exists():
            return []
        found = []
        for path in self.root.rglob("*"):
            if path.is_file() and not path.name.endswith(".tmp"):
                found.append(path.relative_to(self.root).as_posix())
        found.sort()
        return found

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kwargs) -> dict[str, str]:
        del Bucket
        if not isinstance(Body, (bytes, bytearray)):
            raise TypeError("local lake put_object expects bytes")
        payload = bytes(Body)
        path = self._path(Key)
        with _lock_for(str(self.root)):
            current = path.read_bytes() if path.is_file() else None
            etag = self._etag(current) if current is not None else None
            if_match = kwargs.get("IfMatch")
            if_none = kwargs.get("IfNoneMatch")
            if if_match is not None and etag != if_match:
                raise _precondition("PreconditionFailed")
            if if_none == "*" and current is not None:
                raise _precondition("PreconditionFailed")
            previous = os.umask(0o077)
            try:
                _mkdir_private(path.parent)
                temporary = path.with_name(path.name + ".tmp")
                temporary.write_bytes(payload)
                temporary.replace(path)
                path.chmod(0o600)
            finally:
                os.umask(previous)
            return {"ETag": self._etag(payload)}

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        del Bucket
        path = self._path(Key)
        with _lock_for(str(self.root)):
            if not path.is_file():
                raise _NoSuchKey(Key)
            payload = path.read_bytes()
            return {"Body": _Body(payload), "ETag": self._etag(payload), "ContentLength": len(payload)}

    def list_objects_v2(self, *, Bucket: str, Prefix: str = "", MaxKeys: int = 1000, ContinuationToken=None, **kwargs):
        del Bucket, kwargs
        start = int(ContinuationToken or 0)
        with _lock_for(str(self.root)):
            matched = [key for key in self._keys() if key.startswith(Prefix)]
        page = matched[start : start + MaxKeys]
        truncated = start + MaxKeys < len(matched)
        listed = {
            "Contents": [{"Key": key, "Size": (self.root / key).stat().st_size} for key in page],
            "KeyCount": len(page),
            "IsTruncated": truncated,
        }
        if truncated:
            listed["NextContinuationToken"] = str(start + MaxKeys)
        return listed

    def get_paginator(self, name: str) -> _Paginator:
        if name != "list_objects_v2":
            raise ValueError(f"unsupported paginator: {name}")
        return _Paginator(self)


def _mkdir_private(path: Path) -> None:
    """Create missing parents at mode 0700. Leave directories that already exist alone."""
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    path.mkdir(parents=True, exist_ok=True)
    for directory in reversed(missing):
        if directory.is_dir():
            directory.chmod(0o700)


def read_bytes(root: str, key: str) -> bytes:
    """Read one local object back. Tests compare this with the S3 writer."""
    return LocalLake(root).get_object(Bucket="local", Key=key)["Body"].read()
