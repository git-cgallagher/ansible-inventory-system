"""How the server itself is doing: the API process, its database and the background history
(``GET /api/v1/system/health``), and whether the database answers at all (``GET /readyz``).

Nothing here looks at the hosts in the inventory. Every number is read when asked for and none is
stored, so graphs and alerts belong to a monitoring system. What the process cannot see is null,
never a guess: with PostgreSQL that is the free space on the database's volume, which is another
machine or container. Its own disk would be the wrong one.
"""

from __future__ import annotations

import datetime as dt
import os
import pathlib
import shutil
import threading
import time
from typing import Any

import psutil
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ais import snapshots
from ais.auth import _aware
from ais.models import Revision
from ais.resolver import current_revision

MEMORY_WARN_PERCENT = 90  # of the container's limit
DISK_WARN_PERCENT = 10  # free, SQLite only
HISTORY_LATE = dt.timedelta(minutes=10)  # a pass takes about 20 s at 100k hosts

_CGROUP_LIMITS = ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes")


def ready(engine: Engine) -> None:
    """Raises when the database does not answer or holds no schema. Reads a table because
    SQLite creates a missing file on connect, and ``SELECT 1`` would then succeed."""
    with engine.connect() as conn:
        conn.execute(text("SELECT version_num FROM alembic_version")).one()


# --------------------------------------------------------------------- process


class CpuMeter:
    """CPU use between two readings, in percent of one core. Readings closer together than
    ``min_window`` get the previous answer: several people may be asking, and a window of a few
    milliseconds says nothing. The first one covers the time since the server started."""

    min_window = 1.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._at, self._used = time.monotonic(), time.process_time()
        self._last: tuple[float, float] | None = None

    def read(self) -> tuple[float, float]:
        """``(percent, seconds the percentage covers)``"""
        with self._lock:
            now, used = time.monotonic(), time.process_time()
            window = now - self._at
            if self._last is None or window >= self.min_window:
                self._last = (round(100 * (used - self._used) / max(window, 1e-6), 1), round(window, 1))
                self._at, self._used = now, used
            return self._last


cpu = CpuMeter()


def memory_limit() -> int | None:
    """The container's memory limit; None outside a container or without a limit."""
    for name in _CGROUP_LIMITS:
        try:
            limit = int(pathlib.Path(name).read_text())
        except (OSError, ValueError):  # not there, or "max"
            continue
        if limit < psutil.virtual_memory().total:  # cgroup v1 writes "no limit" as a huge number
            return limit
    return None


def process() -> dict[str, Any]:
    me = psutil.Process()
    started = dt.datetime.fromtimestamp(me.create_time(), dt.timezone.utc)
    rss, limit = me.memory_info().rss, memory_limit()
    percent, window = cpu.read()
    return {
        "started_at": started,
        "uptime_seconds": _since(started),
        "cpu_percent": percent,
        "cpu_window_seconds": window,
        "cpu_seconds": round(time.process_time(), 1),
        "cpu_count": os.cpu_count(),
        "memory_bytes": rss,
        "memory_limit_bytes": limit,
        "memory_percent": None if limit is None else round(100 * rss / limit, 1),
    }


def _since(then: dt.datetime) -> int:
    return max(0, int((dt.datetime.now(dt.timezone.utc) - then).total_seconds()))


# -------------------------------------------------------------------- database


def database(session: Session) -> dict[str, Any]:
    if session.get_bind().dialect.name == "postgresql":
        return _postgresql(session)
    return _sqlite(session)


def _postgresql(session: Session) -> dict[str, Any]:
    row = session.execute(text("SELECT current_setting('server_version'), pg_postmaster_start_time(), pg_database_size(current_database())")).one()
    # Each table with its indexes and TOAST.
    tables = session.execute(
        text(
            "SELECT c.relname, pg_total_relation_size(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE c.relkind = 'r' AND n.nspname = current_schema() ORDER BY 2 DESC, 1"
        )
    ).all()
    return {
        "kind": "postgresql",
        "version": row[0],
        "started_at": row[1],
        "uptime_seconds": _since(row[1]),
        "size_bytes": row[2],
        "tables": [{"name": name, "size_bytes": size} for name, size in tables],
        "disk_total_bytes": None,
        "disk_free_bytes": None,
    }


def _sqlite(session: Session) -> dict[str, Any]:
    # The file SQLite has open, not the one the URL names relative to some directory.
    name = next((row[2] for row in session.execute(text("PRAGMA database_list")) if row[1] == "main"), "")
    size, disk = 0, None
    if name:
        size = pathlib.Path(name).stat().st_size
        wal = pathlib.Path(name + "-wal")  # only if someone switched the file to WAL mode
        size += wal.stat().st_size if wal.exists() else 0
        disk = shutil.disk_usage(pathlib.Path(name).parent)
    return {
        "kind": "sqlite",
        "version": session.scalar(text("SELECT sqlite_version()")),
        "started_at": None,
        "uptime_seconds": None,
        "size_bytes": size,
        "tables": [],
        "disk_total_bytes": disk and disk.total,
        "disk_free_bytes": disk and disk.free,
    }


# --------------------------------------------------------------------- history


def history(session: Session) -> dict[str, Any]:
    """Where the background pass stands. ``snapshots.status`` counts every stored row, which
    grows without end; this must stay cheap enough to poll."""
    latest, passed = current_revision(session), snapshots.last_passed(session)
    waiting = None
    if latest > passed:
        waiting = _aware(session.scalar(select(func.min(Revision.ts)).where(Revision.id > passed)))
    return {
        "enabled": snapshots.enabled(),
        "running": snapshots.worker.running,
        "revision": latest,
        "passed": passed,
        "behind_seconds": 0 if waiting is None else _since(waiting),
    }


# --------------------------------------------------------------------- verdict


def _check(name: str, status: str, message: str) -> dict[str, str]:
    return {"name": name, "status": status, "message": message}


def checks(proc: dict[str, Any], db: dict[str, Any], hist: dict[str, Any]) -> list[dict[str, str]]:
    out = [_check("database", "ok", "The database answers")]

    if proc["memory_percent"] is None:
        out.append(_check("memory", "unknown", "No memory limit is set, so there is nothing to compare with"))
    else:
        high = proc["memory_percent"] >= MEMORY_WARN_PERCENT
        out.append(_check("memory", "warning" if high else "ok", f"{proc['memory_percent']}% of the container's memory limit is in use"))

    if db["disk_free_bytes"] is None:
        out.append(_check("disk", "unknown", "The API cannot see the database's disk; watch it where the database runs"))
    else:
        free = round(100 * db["disk_free_bytes"] / db["disk_total_bytes"], 1)
        out.append(_check("disk", "warning" if free < DISK_WARN_PERCENT else "ok", f"{free}% of the database's disk is free"))

    if not hist["enabled"]:
        out.append(_check("history", "ok", "Background history is turned off (AIS_SNAPSHOTS)"))
    elif not hist["running"]:
        out.append(_check("history", "failed", "The background history task is not running; restart the server"))
    elif hist["behind_seconds"] > HISTORY_LATE.total_seconds():
        out.append(_check("history", "warning", f"Host history is {hist['behind_seconds'] // 60} minutes behind; the server log says why"))
    else:
        out.append(_check("history", "ok", "Host history is up to date or catching up"))
    return out


def report(session: Session) -> dict[str, Any]:
    proc, db, hist = process(), database(session), history(session)
    found = checks(proc, db, hist)
    # "unknown" is not a problem: it stands for what this process can never see.
    status = next((s for s in ("failed", "warning") if any(c["status"] == s for c in found)), "ok")
    return {"status": status, "checks": found, "process": proc, "database": db, "history": hist}
