"""
NEXA Industrial Job Store, Sliding-Window IP Rate Limiter & Disk TTL Cleaner
============================================================================
- Persistent SQLite (WAL mode) job state store so jobs survive server restarts
  and multi-worker Gunicorn setups (optional Redis mirror when REDIS_URL is set).
- Thread-safe per-IP sliding-window rate limiter for /api/start & heavy APIs.
- Automatic 30-day TTL cleanup for old jobs/ directories to prevent disk exhaustion.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, Optional, Tuple


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "nexa_jobs.db"


class SlidingWindowRateLimiter:
    """Thread-safe per-IP sliding-window rate limiter."""

    def __init__(self, max_requests: int = 12, window_seconds: int = 3600):
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(1, int(window_seconds))
        self._lock = threading.Lock()
        self._hits: Dict[str, Deque[float]] = {}

    def check_and_record(self, key: str) -> Tuple[bool, int, int]:
        """Returns (allowed, remaining, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            dq = self._hits.setdefault(key, deque())
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - dq[0])))
                return False, 0, retry_after
            dq.append(now)
            return True, self.max_requests - len(dq), 0

    def reset(self, key: Optional[str] = None) -> None:
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)


class PersistentJobStore:
    """SQLite WAL-mode persistent job state store with optional Redis mirror."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or DEFAULT_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._redis = None
        redis_url = os.environ.get("REDIS_URL", "").strip()
        if redis_url:
            try:
                import redis  # type: ignore
                self._redis = redis.from_url(redis_url, decode_responses=True, socket_timeout=1.5)
                self._redis.ping()
            except Exception:
                self._redis = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS nexa_jobs (
                    job_id TEXT PRIMARY KEY,
                    job_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    target_url TEXT DEFAULT '',
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def upsert(self, job_id: str, job_type: str, status: str, payload: Dict[str, Any], target_url: str = "") -> None:
        now = time.time()
        raw = json.dumps(payload, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO nexa_jobs (job_id, job_type, status, target_url, payload_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status=excluded.status,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (job_id, job_type, status, target_url, raw, now, now),
            )
            conn.commit()
        if self._redis is not None:
            try:
                self._redis.setex(f"nexa:job:{job_id}", 86400 * 7, raw)
            except Exception:
                pass

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        if self._redis is not None:
            try:
                cached = self._redis.get(f"nexa:job:{job_id}")
                if cached:
                    return json.loads(cached)
            except Exception:
                pass
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM nexa_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                return None
            return json.loads(row[0])

    def stats(self) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM nexa_jobs").fetchone()[0]
            active = conn.execute("SELECT COUNT(*) FROM nexa_jobs WHERE status IN ('queued','running')").fetchone()[0]
        return {
            "backend": "redis+sqlite_wal" if self._redis is not None else "sqlite_wal",
            "persisted_jobs": int(total),
            "persisted_active": int(active),
        }


def cleanup_old_job_dirs(jobs_dir: Path, max_age_days: int = 30) -> int:
    """Delete timestamped job directories older than max_age_days (preserves vaka_* folders)."""
    if not jobs_dir.exists():
        return 0
    cutoff = time.time() - max(1, max_age_days) * 86400
    removed = 0
    for child in jobs_dir.iterdir():
        if not child.is_dir() or child.name.startswith("vaka_"):
            continue
        try:
            if child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        except Exception:
            pass
    return removed
