"""SQLite: состояние загрузок, сегментов, история и статистика провайдеров."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE jobs (
        id TEXT PRIMARY KEY,
        source_enc TEXT NOT NULL,          -- исходная ссылка, зашифрованная DPAPI
        source_masked TEXT NOT NULL,       -- для показа и журналов
        provider TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'file',
        save_dir TEXT NOT NULL,
        status TEXT NOT NULL,
        strategy TEXT NOT NULL DEFAULT '',
        total_size INTEGER,
        downloaded INTEGER NOT NULL DEFAULT 0,
        files_total INTEGER,
        files_done INTEGER NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT '',
        avg_speed REAL NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        finished_at REAL
    );
    CREATE TABLE files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        rel_path TEXT NOT NULL,
        name TEXT NOT NULL,
        size INTEGER,
        remote_id TEXT NOT NULL DEFAULT '',
        version TEXT NOT NULL DEFAULT '',
        etag TEXT NOT NULL DEFAULT '',
        last_modified TEXT NOT NULL DEFAULT '',
        checksums TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'pending',
        downloaded INTEGER NOT NULL DEFAULT 0,
        segments TEXT NOT NULL DEFAULT '[]',
        final_path TEXT NOT NULL DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT '',
        verified TEXT NOT NULL DEFAULT '',
        extra TEXT NOT NULL DEFAULT '{}',
        UNIQUE(job_id, rel_path)
    );
    CREATE INDEX files_job ON files(job_id);
    CREATE TABLE provider_stats (
        provider TEXT PRIMARY KEY,
        best_connections INTEGER NOT NULL,
        avg_speed REAL NOT NULL DEFAULT 0,
        samples INTEGER NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL
    );
    """,
]


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    def _migrate(self) -> None:
        with self._lock:
            ver = self.conn.execute("PRAGMA user_version").fetchone()[0]
            for i in range(ver, len(MIGRATIONS)):
                self.conn.executescript("BEGIN;" + MIGRATIONS[i] + f"; PRAGMA user_version={i + 1}; COMMIT;")

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self.conn.execute("BEGIN")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, params)

    def query(self, sql: str, params: Any = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def close(self) -> None:
        with self._lock:
            self.conn.close()


# ----------------------------------------------------------------------------- репозитории


class JobRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, job_id: str, source_enc: str, source_masked: str, save_dir: str) -> None:
        now = time.time()
        self.db.execute(
            "INSERT INTO jobs(id, source_enc, source_masked, save_dir, status, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (job_id, source_enc, source_masked, save_dir, "queued", now, now),
        )

    def update(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))  # noqa: S608

    def get(self, job_id: str) -> sqlite3.Row | None:
        rows = self.db.query("SELECT * FROM jobs WHERE id=?", (job_id,))
        return rows[0] if rows else None

    def unfinished(self) -> list[sqlite3.Row]:
        return self.db.query(
            "SELECT * FROM jobs WHERE status NOT IN ('done','cancelled','failed') ORDER BY created_at"
        )

    def history(self, limit: int = 200) -> list[sqlite3.Row]:
        return self.db.query("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))

    def delete(self, job_id: str) -> None:
        self.db.execute("DELETE FROM jobs WHERE id=?", (job_id,))


class FileRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    def upsert(self, job_id: str, rel_path: str, name: str, size: int | None, remote_id: str,
               version: str, checksums: dict, extra: dict) -> int:
        with self.db.tx() as c:
            row = c.execute("SELECT id FROM files WHERE job_id=? AND rel_path=?", (job_id, rel_path)).fetchone()
            if row:
                c.execute(
                    "UPDATE files SET size=COALESCE(?, size), remote_id=?, version=?, checksums=?, extra=?"
                    " WHERE id=?",
                    (size, remote_id, version, json.dumps(checksums), json.dumps(extra), row["id"]),
                )
                return int(row["id"])
            cur = c.execute(
                "INSERT INTO files(job_id, rel_path, name, size, remote_id, version, checksums, extra)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (job_id, rel_path, name, size, remote_id, version, json.dumps(checksums), json.dumps(extra)),
            )
            return int(cur.lastrowid or 0)

    def get(self, file_id: int) -> sqlite3.Row | None:
        rows = self.db.query("SELECT * FROM files WHERE id=?", (file_id,))
        return rows[0] if rows else None

    def by_job(self, job_id: str) -> list[sqlite3.Row]:
        return self.db.query("SELECT * FROM files WHERE job_id=? ORDER BY id", (job_id,))

    def update(self, file_id: int, **fields: Any) -> None:
        if not fields:
            return
        for k in ("segments", "checksums", "extra"):
            if k in fields and not isinstance(fields[k], str):
                fields[k] = json.dumps(fields[k])
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE files SET {cols} WHERE id=?", (*fields.values(), file_id))  # noqa: S608


class StatsRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, provider: str) -> tuple[int, float] | None:
        rows = self.db.query("SELECT best_connections, avg_speed FROM provider_stats WHERE provider=?", (provider,))
        return (int(rows[0][0]), float(rows[0][1])) if rows else None

    def record(self, provider: str, connections: int, speed: float) -> None:
        """Сглаженная память об эффективном числе соединений для провайдера."""
        old = self.get(provider)
        now = time.time()
        if old is None:
            self.db.execute(
                "INSERT INTO provider_stats(provider, best_connections, avg_speed, samples, updated_at)"
                " VALUES(?,?,?,?,?)",
                (provider, connections, speed, 1, now),
            )
            return
        best, avg = old
        if speed >= avg * 0.9:
            best = round(0.6 * connections + 0.4 * best)
        avg = 0.7 * avg + 0.3 * speed
        self.db.execute(
            "UPDATE provider_stats SET best_connections=?, avg_speed=?, samples=samples+1, updated_at=?"
            " WHERE provider=?",
            (max(1, best), avg, now, provider),
        )
