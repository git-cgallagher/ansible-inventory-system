"""Many writers at once, a killed server, the background worker: a real process, real sockets."""

from __future__ import annotations

import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from conftest import WEB, Api


def test_one_of_many_writers_wins_each_revision(server, editor):
    """Twelve clients read the same revision and write at once: one gets it, the rest are told."""
    node = editor.node_id(WEB)
    for round_ in range(4):
        base = editor.revision
        clients = [Api(server.url, editor.token) for _ in range(12)]
        with ThreadPoolExecutor(12) as pool:
            answers = list(pool.map(lambda ic: ic[1].send("PUT", f"/nodes/{node}/vars/race", {"value": [round_, ic[0]]}, if_match=base), enumerate(clients)))
        assert sorted(a.status_code for a in answers) == [200] + [409] * 11
        (winner,) = [i for i, a in enumerate(answers) if a.status_code == 200]
        assert editor.get(f"/nodes/{WEB}")["vars"]["race"] == [round_, winner]


def test_an_answered_write_is_saved(server, editor):
    """The moment a client has its answer, every other client sees the write. (The answer used
    to go out before the commit: the next write was refused as stale now and then.)"""
    node, other = editor.node_id(WEB), Api(server.url, editor.token)
    revision = editor.revision
    for i in range(150):
        revision = editor.send("PUT", f"/nodes/{node}/vars/saved", {"value": i}, if_match=revision).json()["revision"]
        assert other.revision == revision, i


def test_parallel_hosts_lose_no_update(controller, viewer):
    """A play whose hosts each write at once: throttled, all succeed; with forks a task may be
    refused as stale, but one that reports success is in the inventory."""
    paths = {h: d["path"] for h, d in viewer.get("/export")["hosts"].items()}

    def play(key, throttle, ok):
        run = controller.play("set_per_host", "--forks", "5", ok=ok, paths=paths, key=key, throttle=throttle)
        stored = {h: v[key] for h, v in controller.hostvars(controller.db).items() if key in v}
        return {t["host"]: t for t in run.tasks}, stored

    results, stored = play("serial_key", 1, True)
    assert len(results) == 5 and stored == {h: h for h in results}
    results, stored = play("forked_key", 0, None)
    assert stored and stored == {h: h for h, t in results.items() if t["status"] == "ok"}
    refusals = [t["result"]["msg"] for t in results.values() if t["status"] == "failed"]
    assert all("revision" in m for m in refusals), refusals


def test_kill_and_restart_lose_nothing_that_was_acknowledged(server, editor):
    """SIGKILL in the middle of a stream of writes. Every write the client saw succeed is there
    afterwards, each with one audit row, and the server takes the next one."""
    node, acknowledged = editor.node_id(WEB), []

    def write_until_dead():
        client = Api(server.url, editor.token)
        try:
            for i in range(10_000):
                body = client.write("PUT", f"/nodes/{node}/vars/counter", {"value": i})
                acknowledged.append((body["revision"], i))
        except (httpx.HTTPError, AssertionError):
            pass

    thread = threading.Thread(target=write_until_dead)
    thread.start()
    while len(acknowledged) < 15 and thread.is_alive():
        time.sleep(0.01)
    server.stop(signal.SIGKILL)
    thread.join(timeout=30)
    assert len(acknowledged) >= 15

    server.start()
    revision, value = acknowledged[-1]
    stored = editor.get(f"/nodes/{WEB}")["vars"]["counter"]
    assert stored in (value, value + 1)  # the write in flight may have made it
    rows = [r for r in editor.get("/audit", limit=1000) if r["revision"] and r["revision"] >= acknowledged[0][0]]
    assert {r for r, _i in acknowledged} <= {r["revision"] for r in rows}
    assert len({r["revision"] for r in rows}) == len(rows)
    editor.set_var(WEB, "counter", "after")
    assert editor.revision > revision


def test_the_background_worker_records_host_history(server, editor):
    first = editor.revision
    second = editor.set_var("all.commercial.prod.dc1.db", "worker_test", 1)["revision"]
    for _ in range(100):
        if editor.get("/snapshots/status")["passed"] == second:
            break
        time.sleep(0.2)
    else:
        raise AssertionError(editor.get("/snapshots/status"))
    diff = editor.get("/diff", host="db01", **{"from": first, "to": second})
    assert "worker_test" in str(diff) and "worker_test" not in str(editor.get("/diff", host="web01", **{"from": first, "to": second}))
