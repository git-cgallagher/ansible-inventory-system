"""``/readyz`` and ``GET /api/v1/system/health``. That each answer has the documented fields is
checked by ``conftest.AuthClient``."""

from __future__ import annotations

import datetime as dt
import pathlib
import time

import pytest
from sqlalchemy import text

from ais import db as aisdb
from ais import health, snapshots
from ais.models import Revision, SnapshotPass

URL = "/api/v1/system/health"
MB = 2**20


def _named(out):
    return {c["name"]: c["status"] for c in out["checks"]}


def test_ready_needs_the_database(anon, engine, tmp_path):
    assert anon.get("/readyz").json() == {"status": "ok"}
    # Nothing listens on port 1. The answer must not say where the database is.
    aisdb.configure(aisdb.make_engine("postgresql+psycopg://someone:hidden@127.0.0.1:1/ais"))
    down = anon.get("/readyz")
    assert (down.status_code, down.json()) == (503, {"detail": "the database does not answer"})
    assert anon.get("/healthz").status_code == 200  # the process itself is fine
    # SQLite creates a missing file on connect: an empty database is not ready either.
    aisdb.configure(aisdb.make_engine(f"sqlite:///{tmp_path}/gone.db"))
    assert anon.get("/readyz").status_code == 503
    aisdb.configure(engine)
    assert anon.get("/readyz").status_code == 200


def test_a_restarted_database_costs_no_request(admin, engine):
    """The server closes every pooled connection, as a restart does; the next request must work."""
    if engine.dialect.name != "postgresql":
        pytest.skip("SQLite has no server to restart")
    assert admin.get("/api/v1/revisions").status_code == 200
    killer = aisdb.make_engine(engine.url.render_as_string(hide_password=False))
    with killer.connect() as conn:
        killed = conn.execute(text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()")).all()
    killer.dispose()
    assert killed
    assert admin.get("/api/v1/revisions").status_code == 200


def test_report(admin, engine, seeded):
    out = admin.get(URL).json()
    assert out["status"] == "ok"
    proc, db = out["process"], out["database"]
    assert 0 <= proc["uptime_seconds"] < 24 * 3600 and proc["cpu_seconds"] > 0
    assert 10 * MB < proc["memory_bytes"] < 10_000 * MB
    assert db["kind"] == engine.dialect.name and db["size_bytes"] > 50_000
    if db["kind"] == "sqlite":
        assert db["size_bytes"] == pathlib.Path(engine.url.database).stat().st_size
        assert 0 < db["disk_free_bytes"] < db["disk_total_bytes"]
        assert db["tables"] == [] and db["started_at"] is None
    else:
        sizes = {t["name"]: t["size_bytes"] for t in db["tables"]}
        assert sizes["node"] > 0 and sum(sizes.values()) < db["size_bytes"]
        assert list(sizes.values()) == sorted(sizes.values(), reverse=True)
        assert db["uptime_seconds"] >= 0
        assert db["disk_free_bytes"] is None and _named(out)["disk"] == "unknown"


def test_only_admins(anon, viewer, editor):
    assert [c.get(URL).status_code for c in (anon, viewer, editor)] == [401, 403, 403]


def test_cpu_is_measured_between_readings():
    meter = health.CpuMeter()
    meter.min_window = 0.2
    meter.read()
    end = time.process_time() + 0.3
    while time.process_time() < end:
        pass
    busy, window = meter.read()
    assert busy > 30 and window >= 0.2
    assert meter.read() == (busy, window)  # too soon for a new one
    time.sleep(0.4)
    assert meter.read()[0] < busy


@pytest.mark.parametrize(("content", "limit"), [("max\n", None), ("104857600\n", 100 * MB), ("9223372036854771712\n", None), (None, None)])
def test_memory_limit(monkeypatch, tmp_path, content, limit):
    path = tmp_path / "memory.max"
    if content is not None:
        path.write_text(content)
    monkeypatch.setattr(health, "_CGROUP_LIMITS", (str(path),))
    assert health.memory_limit() == limit


def _checks(proc=None, db=None, hist=None):
    proc = {"memory_percent": None} | (proc or {})
    db = {"disk_free_bytes": None, "disk_total_bytes": None} | (db or {})
    hist = {"enabled": True, "running": True, "behind_seconds": 0} | (hist or {})
    return {c["name"]: c["status"] for c in health.checks(proc, db, hist)}


def test_verdicts():
    assert _checks() == {"database": "ok", "memory": "unknown", "disk": "unknown", "history": "ok"}
    assert [_checks(proc={"memory_percent": p})["memory"] for p in (89.9, 90)] == ["ok", "warning"]
    assert [_checks(db={"disk_free_bytes": f, "disk_total_bytes": 100})["disk"] for f in (10, 9)] == ["ok", "warning"]
    assert [_checks(hist={"behind_seconds": s})["history"] for s in (600, 601)] == ["ok", "warning"]
    assert _checks(hist={"running": False})["history"] == "failed"
    assert _checks(hist={"enabled": False, "running": False})["history"] == "ok"


def test_history_lag_and_the_overall_status(admin, session, seeded, monkeypatch):
    snapshots.run_pass(session)
    session.commit()
    monkeypatch.setenv("AIS_SNAPSHOTS", "on")
    monkeypatch.setattr(type(snapshots.worker), "running", property(lambda self: True))
    out = admin.get(URL).json()
    assert (out["status"], out["history"]["behind_seconds"], out["history"]["passed"]) == ("ok", 0, seeded.id)

    now = dt.datetime.now(dt.timezone.utc)
    session.add_all([Revision(ts=now - dt.timedelta(minutes=20)), Revision(ts=now)])
    session.commit()
    out = admin.get(URL).json()
    assert out["status"] == _named(out)["history"] == "warning"
    assert 1200 <= out["history"]["behind_seconds"] < 1300  # the oldest one waiting, not the newest

    session.add(SnapshotPass(revision=out["history"]["revision"], hosts_checked=0, rows_written=0, seconds=0.0))
    session.commit()
    assert admin.get(URL).json()["status"] == "ok"

    monkeypatch.setattr(type(snapshots.worker), "running", property(lambda self: False))
    assert admin.get(URL).json()["status"] == "failed"
