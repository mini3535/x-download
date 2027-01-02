"""Durable, owner-scoped JSON documents for the live workspace."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


_COLLECTIONS = frozenset({"rooms", "replays", "pushes", "obs", "settings"})
_METADATA = frozenset({"id", "owner", "created_at", "updated_at"})


def _collection(value: str) -> str:
    if not isinstance(value, str) or value not in _COLLECTIONS:
        raise ValueError("Unknown live workspace collection")
    return value


def _owner(value: int) -> str:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError("Owner must be a nonnegative integer")
    # Decimal text avoids imposing SQLite's signed 64-bit limit on owner IDs.
    return str(int(value))


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Document id must be a nonempty string")
    return value


def _private_file(path: Path, *, create: bool = False) -> None:
    if path.is_symlink():
        raise ValueError("Live database files must not be symbolic links")
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    if create:
        flags |= os.O_CREAT
    try:
        fd = os.open(path, flags, 0o600)
    except FileNotFoundError:
        if create:
            raise
        return
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Live database must be a regular file")
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        else:
            path.chmod(0o600)
    finally:
        os.close(fd)


def _payload(row: sqlite3.Row) -> dict:
    try:
        value = json.loads(row["document"])
    except (TypeError, ValueError, RecursionError):
        value = {}
    # Identity never comes from the JSON blob, including damaged/legacy blobs.
    if not isinstance(value, dict):
        return {}
    return {key: item for key, item in value.items() if key not in _METADATA}


def _document(row: sqlite3.Row) -> dict:
    return {
        **_payload(row),
        "id": row["id"],
        "owner": int(row["owner"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class LiveStore:
    """Shallow-merge documents; collection/id pairs have immutable ownership.

    An omitted read/delete owner is for internal maintenance only. Every save
    requires an explicit owner; an existing id cannot be claimed by another
    account. SQLite transactions serialize merges across processes, while the
    lock also makes a single instance safe to share between worker threads.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        if self.root.is_symlink():
            raise ValueError("Live storage directory must not be a symbolic link")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.chmod(0o700)
        self.path = self.root / "live.sqlite3"
        _private_file(self.path, create=True)
        for suffix in ("-journal", "-wal", "-shm"):
            _private_file(self.path.with_name(self.path.name + suffix))
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = sqlite3.connect(
            self.path, timeout=30, isolation_level=None, check_same_thread=False,
        )
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=FULL")
            with self._transaction(write=True) as db:
                db.execute("""CREATE TABLE IF NOT EXISTS documents (
                    collection TEXT NOT NULL CHECK (collection IN
                        ('rooms', 'replays', 'pushes', 'obs', 'settings')),
                    id TEXT NOT NULL, owner TEXT NOT NULL,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    document TEXT NOT NULL, PRIMARY KEY (collection, id)
                )""")
                db.execute("""CREATE INDEX IF NOT EXISTS documents_owner_time
                    ON documents (collection, owner, created_at, id)""")
        except BaseException:
            self.close()
            raise

    @contextmanager
    def _transaction(self, *, write: bool = False):
        with self._lock:
            db = self._db
            if db is None:
                raise RuntimeError("LiveStore is closed")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def list(self, collection: str, owner: int | None = None) -> list[dict]:
        collection = _collection(collection)
        owner_key = _owner(owner) if owner is not None else None
        with self._transaction() as db:
            if owner_key is None:
                rows = db.execute(
                    "SELECT * FROM documents WHERE collection=? ORDER BY created_at, id",
                    (collection,),
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT * FROM documents WHERE collection=? AND owner=?
                       ORDER BY created_at, id""", (collection, owner_key),
                ).fetchall()
            return [_document(row) for row in rows]

    def get(self, collection: str, id: str, owner: int | None = None) -> dict | None:
        collection, id = _collection(collection), _identifier(id)
        owner_key = _owner(owner) if owner is not None else None
        with self._transaction() as db:
            row = db.execute(
                "SELECT * FROM documents WHERE collection=? AND id=? AND (? IS NULL OR owner=?)",
                (collection, id, owner_key, owner_key),
            ).fetchone()
            return _document(row) if row is not None else None

    def save(self, collection: str, document: dict, owner: int) -> dict:
        collection, owner_key = _collection(collection), _owner(owner)
        if not isinstance(document, dict):
            raise ValueError("Document must be a JSON object")
        supplied_id = document.get("id")
        id = uuid.uuid4().hex if supplied_id is None or supplied_id == "" else _identifier(supplied_id)
        patch = {key: value for key, value in document.items() if key not in _METADATA}
        with self._transaction(write=True) as db:
            row = db.execute(
                "SELECT * FROM documents WHERE collection=? AND id=?", (collection, id),
            ).fetchone()
            if row is not None and row["owner"] != owner_key:
                raise PermissionError("Document belongs to another owner")
            merged = _payload(row) if row is not None else {}
            merged.update(patch)
            try:
                encoded = json.dumps(merged, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                result = json.loads(encoded)
            except (TypeError, ValueError, OverflowError, RecursionError):
                raise ValueError("Document must contain valid JSON data") from None
            now = time.time()
            created_at = row["created_at"] if row is not None else now
            db.execute(
                """INSERT INTO documents (collection, id, owner, created_at, updated_at, document)
                   VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (collection, id) DO UPDATE SET
                   updated_at=excluded.updated_at, document=excluded.document""",
                (collection, id, owner_key, created_at, now, encoded),
            )
            result.update(id=id, owner=int(owner_key), created_at=created_at, updated_at=now)
            return result

    def delete(self, collection: str, id: str, owner: int | None = None) -> dict | None:
        collection, id = _collection(collection), _identifier(id)
        owner_key = _owner(owner) if owner is not None else None
        with self._transaction(write=True) as db:
            row = db.execute(
                "SELECT * FROM documents WHERE collection=? AND id=? AND (? IS NULL OR owner=?)",
                (collection, id, owner_key, owner_key),
            ).fetchone()
            if row is None:
                return None
            result = _document(row)
            db.execute("DELETE FROM documents WHERE collection=? AND id=?", (collection, id))
            return result

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None
