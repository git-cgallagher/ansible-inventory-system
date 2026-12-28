"""Snapshot history: stored only on change, by a background pass, never on export or
render; lookups exact for every revision (stored, passed, or computed on demand)."""

from __future__ import annotations

import random
import time

import pytest
from sqlalchemy import func, select

from ais import snapshots
from ais.models import HostSnapshot, SnapshotPass
from ais.resolver import load_snapshot, resolve, resolved_vars
from tests.conftest import current_rev

HOSTS = ["db01", "fed-edge01", "fed-web01", "lab-web01", "web01", "web02"]


def _rows(session) -> list[tuple[str, int]]:
    session.expire_all()
    return sorted((r.host_name, r.revision) for r in session.scalars(select(HostSnapshot)))


def _pass(session):
    result = snapshots.run_pass(session)
    session.commit()
    return result


def _web(client) -> int:
    return client.get("/api/v1/nodes/all.commercial.prod.dc1.web").json()["id"]


def test_resolved_vars_equals_resolve(session, seeded):
    snap = load_snapshot(session)
    for name in HOSTS:
        assert resolved_vars(snap, snap.host(name)) == resolve(snap, host=name)["resolved"]


def test_export_and_render_store_nothing(viewer, session, seeded):
    viewer.get("/api/v1/export")
    viewer.post("/api/v1/render", json={"host": "web01"})
    assert _rows(session) == []


def test_pass_stores_every_host_once_then_only_changes(editor, viewer, session, seeded):
    first = _pass(session)
    assert (first.revision, first.hosts_checked, first.rows_written) == (seeded.id, 6, 6)
    assert _pass(session) is None  # nothing new to pass

    rev0 = current_rev(editor)
    rev1 = editor.put(f"/api/v1/nodes/{_web(editor)}/vars/http_port", json={"value": 9090}, if_match=rev0).json()["revision"]
    second = _pass(session)
    assert (second.revision, second.rows_written) == (rev1, 2)  # web01 + web02 only
    assert _rows(session) == sorted([(h, seeded.id) for h in HOSTS] + [("web01", rev1), ("web02", rev1)])
    assert [s["revision"] for s in viewer.get("/api/v1/hosts/web01/snapshots").json()] == [seeded.id, rev1]
    assert [s["revision"] for s in viewer.get("/api/v1/hosts/db01/snapshots").json()] == [seeded.id]

    # db01 did not change at rev1: its state there is the row stored at seeded.id
    view = viewer.get(f"/api/v1/hosts/db01/snapshots/{rev1}").json()
    assert view["revision"] == rev1 and view["stored_revision"] == seeded.id
    assert view["resolved"]["inventory_revision"] == rev1  # reported at the asked revision


def test_burst_coalesces_and_skipped_revisions_compute_on_demand(editor, viewer, session, seeded):
    _pass(session)
    rev = current_rev(editor)
    web = _web(editor)
    ports = {}
    for port in (9001, 9002, 9003):  # three writes, one pass
        rev = editor.put(f"/api/v1/nodes/{web}/vars/http_port", json={"value": port}, if_match=rev).json()["revision"]
        ports[rev] = port
    result = _pass(session)
    assert result.revision == max(ports) and result.rows_written == 2
    assert session.scalar(select(func.count()).select_from(SnapshotPass)) == 2
    for r, port in ports.items():  # every revision answers exactly, passed or not
        view = viewer.get(f"/api/v1/hosts/web01/snapshots/{r}").json()
        assert view["resolved"]["http_port"] == port
        assert (view["stored_revision"] is None) == (r != max(ports))
    assert _rows(session).count(("web01", min(ports))) == 0  # on-demand results are never stored


def test_diff_between_revisions(editor, viewer, session, seeded):
    rev0 = current_rev(editor)
    _pass(session)
    web = _web(editor)
    rev1 = editor.put(f"/api/v1/nodes/{web}/vars/http_port", json={"value": 9090}, if_match=rev0).json()["revision"]
    rev2 = editor.put(f"/api/v1/nodes/{web}/vars/tls", json={"value": True}, if_match=rev1).json()["revision"]
    _pass(session)
    rev3 = editor.delete(f"/api/v1/nodes/{web}/vars/http_port", if_match=rev2).json()["revision"]
    d = viewer.get("/api/v1/diff", params={"host": "web01", "from": rev0, "to": rev2}).json()
    assert d["changed"] == {"http_port": {"from": 8080, "to": 9090}} and d["added"] == {"tls": True} and d["removed"] == {}
    assert d["identical"] is False and d["from_hash"] != d["to_hash"]
    d = viewer.get("/api/v1/diff", params={"host": "web01", "from": rev1, "to": rev3}).json()  # neither passed
    assert d["removed"] == {"http_port": 9090} and d["added"] == {"tls": True}
    same = viewer.get("/api/v1/diff", params={"host": "db01", "from": rev0, "to": rev3}).json()
    assert same["identical"] is True and same["from_hash"] == same["to_hash"]
    assert viewer.get("/api/v1/diff", params={"host": "web01", "from": rev0, "to": 9999}).status_code == 404
    assert viewer.get("/api/v1/diff", params={"host": "ghost", "from": rev0, "to": rev1}).status_code == 404


def test_deleted_host_has_no_snapshot_after_deletion(editor, viewer, session, seeded):
    rev0 = current_rev(editor)
    _pass(session)
    web01 = editor.get("/api/v1/nodes/all.commercial.prod.dc1.web.web01").json()["id"]
    rev1 = editor.delete(f"/api/v1/nodes/{web01}", if_match=rev0).json()["revision"]
    _pass(session)  # rev1 passed; web01's latest row is still the one at rev0
    assert viewer.get(f"/api/v1/hosts/web01/snapshots/{rev0}").status_code == 200
    assert viewer.get(f"/api/v1/hosts/web01/snapshots/{rev1}").status_code == 404
    assert viewer.get("/api/v1/diff", params={"host": "web01", "from": rev0, "to": rev1}).status_code == 404
    assert viewer.get("/api/v1/hosts/nope/snapshots").status_code == 404


def test_move_keeps_history_by_name(editor, viewer, session, seeded):
    rev0 = current_rev(editor)
    _pass(session)
    web = _web(editor)
    rev1 = editor.post(f"/api/v1/nodes/{web}/move", json={"parent_path": "all.federal.prod.dc2", "name": "www"}, if_match=rev0).json()["revision"]
    result = _pass(session)
    assert result.revision == rev1
    hist = [s["revision"] for s in viewer.get("/api/v1/hosts/web01/snapshots").json()]
    assert hist == [rev0, rev1]  # moved under federal: compliance_profile and more changed
    d = viewer.get("/api/v1/diff", params={"host": "web01", "from": rev0, "to": rev1}).json()
    assert d["changed"]["compliance_profile"] == {"from": "cis-level1", "to": "fedramp-moderate"}


def test_status_endpoint(viewer, session, seeded):
    before = viewer.get("/api/v1/snapshots/status").json()
    assert before["behind"] is True and before["passed"] == 0 and before["worker"] is False
    _pass(session)
    after = viewer.get("/api/v1/snapshots/status").json()
    assert after["behind"] is False and after["passed"] == seeded.id and after["rows"] == 6
    assert after["last_pass"]["hosts_checked"] == 6


def test_worker_passes_after_a_write(editor, session, seeded, monkeypatch):
    monkeypatch.setenv("AIS_SNAPSHOT_POLL_SECONDS", "30")  # prove the wake-up, not the poll
    worker = snapshots.SnapshotWorker()
    worker.debounce = 0.05
    monkeypatch.setattr(snapshots, "worker", worker)
    worker.start()
    try:
        deadline = time.time() + 10
        while time.time() < deadline and _status(session)["passed"] != seeded.id:
            time.sleep(0.05)
        assert _status(session)["passed"] == seeded.id  # caught up at start
        rev = editor.put(f"/api/v1/nodes/{_web(editor)}/vars/http_port", json={"value": 7070}, if_match=current_rev(editor)).json()["revision"]
        deadline = time.time() + 10
        while time.time() < deadline and _status(session)["passed"] != rev:
            time.sleep(0.05)
        assert _status(session)["passed"] == rev
        assert ("web01", rev) in _rows(session)
    finally:
        worker.stop()


def _status(session):
    session.expire_all()
    session.commit()
    return snapshots.status(session)


def _dedup_sql() -> str:
    import importlib.util
    import pathlib

    path = pathlib.Path(snapshots.__file__).parent / "migrations" / "versions" / "0005_snapshot_on_change.py"
    spec = importlib.util.spec_from_file_location("ais_migration_0005", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.DEDUP_SQL


def test_dedup_keeps_lookups_exact(engine, session, seeded):
    """Rows written the old way (one per host per exported revision) that repeat the host's
    previous row are dropped by 0005's statement; lookups stay exact."""
    from sqlalchemy import text

    from ais.importer import import_tree
    from ais.models import Revision

    snap = load_snapshot(session)
    rev2 = import_tree(session, {"all": {"vars": {"ntp_server": "ntp2.example.com"}}})  # changes every host
    session.commit()
    rev3 = Revision(actor="test", message="no-op")
    session.add(rev3)
    session.commit()
    for rev in (seeded.id, rev2.id, rev3.id):  # the old behaviour: a full row set per export
        s = load_snapshot(session, rev)
        for name in HOSTS:
            node = s.host(name)
            res = resolve(s, host=name)["resolved"]
            session.add(HostSnapshot(host_node_id=node.id, host_name=name, revision=rev, resolved=res, resolved_hash=snapshots.resolved_hash(res)))
    session.commit()
    assert len(_rows(session)) == 18
    session.execute(text(_dedup_sql()))
    session.commit()
    assert {r for _, r in _rows(session)} == {seeded.id, rev2.id}  # the rev3 copies are gone
    view = snapshots.get_snapshot(session, "web01", rev3.id)
    assert view.stored_revision is None and view.resolved["ntp_server"] == "ntp2.example.com"


def _history(client, host: str) -> list[dict]:
    return client.get(f"/api/v1/hosts/{host}/snapshots").json()


def test_history_names_the_write_not_the_pass(editor, viewer, session, seeded):
    """Issue #48: a change in a burst is stored at the burst's end but dated at its own revision."""
    _pass(session)
    rev1 = editor.put(f"/api/v1/nodes/{_web(editor)}/vars/http_port", json={"value": 9090}, if_match=current_rev(editor)).json()["revision"]
    rev2 = editor.put("/api/v1/nodes/all.commercial.prod.dc1.db/vars/x", json={"value": 1}, if_match=rev1).json()["revision"]
    _pass(session)
    first, second = _history(viewer, "web01")
    assert (first["revision"], first["changed_revision"], first["changed_after"]) == (seeded.id, seeded.id, None)
    assert (second["revision"], second["changed_revision"], second["changed_after"]) == (rev2, rev1, seeded.id)
    assert _history(viewer, "db01")[-1]["changed_revision"] == rev2


def test_history_shows_when_a_host_did_not_exist(editor, viewer, session, seeded):
    _pass(session)
    web01 = "all.commercial.prod.dc1.web.web01"
    gone = editor.delete(f"/api/v1/nodes/{web01}", if_match=current_rev(editor)).json()["revision"]
    _pass(session)
    assert _history(viewer, "web01")[-1]["absent"] == [{"from": gone, "to": None}]
    back = editor.post("/api/v1/nodes/restore", json={"path": web01}, if_match=gone).json()["revision"]
    _pass(session)
    (row,) = _history(viewer, "web01")  # the same state: still one row, now with the gap
    assert row["absent"] == [{"from": gone, "to": back}]
    # a move is no absence
    editor.post(f"/api/v1/nodes/{web01}/move", json={"parent_path": "all.commercial.prod.dc1.db"}, if_match=back)
    _pass(session)
    assert [r["absent"] for r in _history(viewer, "web01")] == [[{"from": gone, "to": back}], []]


def test_history_does_not_guess_across_a_changed_declaration(editor, viewer, session, seeded):
    _pass(session)
    rev = editor.put(f"/api/v1/nodes/{_web(editor)}/vars/http_port", json={"value": 9090}, if_match=current_rev(editor)).json()["revision"]
    last = editor.put("/api/v1/variables/zz", json={"merge_strategy": "merge"}, if_match=rev).json()["revision"]
    _pass(session)
    row = _history(viewer, "web01")[-1]
    assert (row["revision"], row["changed_revision"], row["changed_after"]) == (last, None, seeded.id)


def test_history_gives_up_instead_of_resolving_without_end(editor, viewer, session, seeded, monkeypatch):
    _pass(session)
    rev = current_rev(editor)
    for port in (1, 2, 3):
        rev = editor.put(f"/api/v1/nodes/{_web(editor)}/vars/http_port", json={"value": port}, if_match=rev).json()["revision"]
    _pass(session)
    assert _history(viewer, "web01")[-1]["changed_revision"] == rev
    monkeypatch.setattr(snapshots, "MAX_RESOLVED", 0)
    assert _history(viewer, "web01")[-1]["changed_revision"] is None


@pytest.mark.parametrize("seed", range(6))
def test_random_histories_date_every_change(editor, viewer, session, seeded, seed):
    """Against the oracle: resolve the host at every revision and see where it last changed."""
    rng = random.Random(seed)
    base, web, prod = "all.commercial.prod.dc1", "web", "all.commercial.prod"
    _pass(session)
    rev = current_rev(editor)
    rev = editor.put("/api/v1/profiles/tuned", json={"vars": {"http_port": 1}}, if_match=rev).json()["revision"]
    revisions = [seeded.id, rev]
    for _ in range(40):
        group = f"{base}.{web}"
        step = rng.randrange(7)
        value = {"value": rng.randrange(3)}
        if step == 0:
            r = editor.put(f"/api/v1/nodes/{group}/vars/http_port", json=value, if_match=rev)
        elif step == 1:
            r = editor.put(f"/api/v1/nodes/{prod}/vars/http_port", json=value, if_match=rev)  # often hidden by the group's
        elif step == 2:
            r = editor.delete(f"/api/v1/nodes/{group}/vars/http_port", if_match=rev)
        elif step == 3:
            r = editor.put("/api/v1/profiles/tuned", json={"vars": {"http_port": rng.randrange(3)}}, if_match=rev)
        elif step == 4:
            url = f"/api/v1/nodes/{group}/profiles/tuned"
            r = editor.put(url, json={}, if_match=rev) if rng.random() < 0.5 else editor.delete(url, if_match=rev)
        elif step == 5:
            web = "www" if web == "web" else "web"
            r = editor.post(f"/api/v1/nodes/{group}/move", json={"name": web}, if_match=rev)
        else:
            r = editor.delete(f"/api/v1/nodes/{group}.web01", if_match=rev)
            if r.status_code == 404:  # gone since an earlier step: back again (from under the group's name then)
                r = editor.post("/api/v1/nodes", json={"parent_path": group, "name": "web01", "kind": "host"}, if_match=rev)
        if r.status_code in (200, 201) and r.json()["changed"]:
            rev = r.json()["revision"]
            revisions.append(rev)
        if rng.random() < 0.3:
            _pass(session)
    _pass(session)
    states = {r: snapshots._digest_at(session, "web01", r) for r in revisions}
    rows = _history(viewer, "web01")
    assert len(rows) > 1
    for row in rows:
        at = revisions.index(row["revision"])
        while at > 0 and states[revisions[at - 1]] == row["resolved_hash"]:
            at -= 1
        assert row["changed_revision"] == revisions[at], (row, states)
