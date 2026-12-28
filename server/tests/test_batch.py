"""``POST /batch``. The random test holds the promises a batch makes by being ordinary rows
under one revision: its preview is exact, one revert restores the state, and reverting that
revert brings the batch back."""

from __future__ import annotations

import random

import pytest

from tests.conftest import current_rev
from tests.test_impact import _check
from tests.test_revert import _revert, _rows, _state, built  # noqa: F401
from tests.test_revert import EAST, POD, WEST

URL = "/api/v1/batch"
PROD = "all.commercial.prod"
WEB = f"{PROD}.dc1.web"


def _post(client, *operations, rev=None, **body):
    return client.post(URL, json={"operations": list(operations), **body}, if_match=current_rev(client) if rev is None else rev)


def _set(path, key, value):
    return {"op": "set_variable", "path": path, "key": key, "value": value}


def test_every_operation_in_one_revision(editor, engine, session, seeded):
    editor.put("/api/v1/tags/canary", json={"description": "first", "members": [f"{WEB}.web01"]}, if_match=current_rev(editor))
    ops = [
        {"op": "create_node", "path": f"{PROD}.dc9", "vars": {"site": "nine"}},
        {"op": "create_node", "path": f"{PROD}.dc9.web", "kind": "group"},
        {"op": "create_node", "path": f"{PROD}.dc9.web.web91", "kind": "host", "meta": {"asset": "A-1"}, "vars": {"ansible_host": "192.0.2.91"}},
        {"op": "update_node", "path": WEB, "meta": {"owner": "web team"}, "inventory_name": "frontends"},
        {"op": "delete_node", "path": f"{WEB}.web02"},
        _set(PROD, "log_level", "error"),
        {"op": "unset_variable", "path": f"{PROD}.dc9", "key": "site"},
        {"op": "tag_nodes", "tag": "canary", "paths": [f"{PROD}.dc9"]},
        {"op": "untag_nodes", "tag": "canary", "paths": [f"{WEB}.web01"]},
        {"op": "tag_nodes", "tag": "fresh", "paths": [WEB]},
    ]
    revisions = len(editor.get("/api/v1/revisions").json())
    dry = editor.post(URL, json={"operations": ops, "dry_run": True}).json()
    assert dry["results"][0] == {"op": "create_node", "path": f"{PROD}.dc9", "changed": True, "id": None}
    found = _check(editor, engine, "POST", URL, {"operations": ops}, in_body=True)
    assert found["added"] == found["removed"] == 1
    new = current_rev(editor)
    assert len(editor.get("/api/v1/revisions").json()) == revisions + 1
    assert [a for a, _ in _rows(session, new)] == [
        "node.create", "node.create", "node.create", "node.update", "node.delete", "variable.set", "variable.unset", "tag.set", "tag.set", "tag.set",
    ]  # fmt: skip
    assert editor.get("/api/v1/tags/canary").json() == {"name": "canary", "description": "first", "members": [f"{PROD}.dc9"]}
    assert editor.get(f"/api/v1/nodes/{PROD}.dc9.web.web91").json()["meta"] == {"asset": "A-1"}


def test_all_or_nothing_and_the_answer_names_the_operation(editor, session, seeded):
    before, rev = _state(session), current_rev(editor)
    good = _set(PROD, "a", 1)
    cases = [
        (404, _set("all.nowhere", "a", 1)),
        (404, {"op": "unset_variable", "path": PROD, "key": "nope"}),
        (404, {"op": "delete_node", "path": f"{PROD}.nope"}),
        (404, {"op": "create_node", "path": f"{PROD}.nope.deeper"}),
        (404, {"op": "tag_nodes", "tag": "t", "paths": ["all.nowhere"]}),
        (404, {"op": "untag_nodes", "tag": "nope", "paths": [PROD]}),
        (409, {"op": "create_node", "path": WEB, "kind": "group"}),
        (409, {"op": "delete_node", "path": WEB}),
        (409, {"op": "delete_node", "path": WEB, "recursive": True, "expect_count": 99}),
        (422, {"op": "delete_node", "path": "all", "recursive": True}),
        (422, {"op": "create_node", "path": "elsewhere"}),
        (422, {"op": "create_node", "path": f"{PROD}.bad name"}),
        (422, {"op": "update_node", "path": f"{WEB}.web01", "inventory_name": "x"}),
        (422, {"op": "tag_nodes", "tag": "all", "paths": [PROD]}),
    ]
    for status, bad in cases:
        r = _post(editor, good, bad, good)
        assert r.status_code == status, (bad, r.text)
        detail = r.json()["detail"]
        assert detail["operation"] == 1 and detail["message"].startswith(f"operations[1] ({bad['op']}): "), detail
        assert editor.post(URL, json={"operations": [good, bad], "dry_run": True}).status_code == status
    assert _post(editor, good, {"op": "delete_node", "path": WEB}).json()["detail"]["hosts"] == 2  # the refusal's own fields stay
    created = {"op": "create_node", "path": f"{WEB}.web08", "kind": "host"}
    r = _post(editor, created, {"op": "delete_node", "path": WEB, "recursive": True})
    assert r.status_code == 422 and "this batch created" in r.json()["detail"]["message"]
    # the other way round there would be two web01 for a moment, which a revert could not undo
    r = _post(editor, {"op": "create_node", "path": f"{PROD}.dc1.db.web01", "kind": "host"}, {"op": "delete_node", "path": f"{WEB}.web01"})
    assert r.status_code == 409 and r.json()["detail"]["operation"] == 0
    # what only the whole tree can show is checked once, at the end
    r = _post(editor, good, {"op": "update_node", "path": PROD, "inventory_name": "commercial"})
    assert r.status_code == 409 and "collision" in r.json()["detail"]
    assert _state(session) == before and current_rev(editor) == rev


def test_requests_that_are_not_a_batch(editor, viewer, seeded):
    ok = _set(PROD, "a", 1)
    for body in ({}, {"operations": []}, {"operations": [{"op": "nope"}]}, {"operations": [{**ok, "typo": 1}]}, {"operations": [ok] * 1001}, {"operations": [ok], "typo": 1}):
        assert editor.post(URL, json=body, if_match=1).status_code == 422, str(body)[:80]
    assert editor.post(URL, json={"operations": [ok]}).status_code == 428
    assert editor.post(URL, json={"operations": [ok]}, if_match=999).status_code == 409
    assert viewer.post(URL, json={"operations": [ok], "dry_run": True}).status_code == 403


def test_a_host_can_change_place_and_a_node_can_be_replaced(editor, session, seeded):
    before = _state(session)
    r = _post(
        editor,
        {"op": "delete_node", "path": f"{WEB}.web01"},
        {"op": "create_node", "path": f"{PROD}.dc1.db.web01", "kind": "host"},
        {"op": "delete_node", "path": f"{WEB}.web02"},
        {"op": "create_node", "path": f"{WEB}.web02", "kind": "host", "vars": {"fresh": True}},
        _set(f"{WEB}.web02", "fresh", False),
    )
    assert r.status_code == 200, r.text
    assert editor.get(f"/api/v1/nodes/{WEB}.web02").json()["vars"] == {"fresh": False}
    done = r.json()["revision"]
    assert _revert(editor, done, done).status_code == 201
    assert _state(session) == before


def test_a_batch_that_changes_nothing(editor, session, seeded):
    ops = [_set(PROD, "a", 1), {"op": "tag_nodes", "tag": "t", "paths": [PROD]}, {"op": "update_node", "path": PROD, "meta": {"x": 1}}]
    first = _post(editor, *ops)
    assert first.json()["operations_changed"] == 3
    rev = current_rev(editor)
    for body in ({}, {"dry_run": True}):
        again = _post(editor, *ops, **body)
        assert again.json()["changed"] is False and again.json()["revision"] == rev and again.headers["ETag"] == f'"{rev}"'
        assert [r["changed"] for r in again.json()["results"]] == [False] * 3
    assert current_rev(editor) == rev
    mixed = _post(editor, *ops, _set(PROD, "a", True)).json()  # true is not 1
    assert [r["changed"] for r in mixed["results"]] == [False, False, False, True]


def test_undeclared_keys_are_reviewed_once_for_all(editor, seeded, monkeypatch):
    r = _post(editor, _set(PROD, "dns_server", ["192.0.2.1"]), _set(WEB, "dns_server", ["192.0.2.2"])).json()
    assert r["warnings_total"] == 2 and {w["did_you_mean"] for w in r["warnings"]} == {"dns_servers"}
    monkeypatch.setenv("AIS_STRICT_KEYS", "true")
    assert _post(editor, _set(PROD, "brand_new_key", 1)).status_code == 422


KEYS = ["packages", "ntp_server", "http_port", "sysctl", "fresh_a", "fresh_b"]


def _value(rng, key):
    if key == "packages":
        return rng.sample(["vim", "curl", "git", "jq"], 2)
    if key == "sysctl":
        return {rng.choice("ab"): rng.randrange(3)}
    return rng.choice([1, True, "x", None, rng.randrange(1000)])


def _random_op(rng, client, new):
    nodes = client.get("/api/v1/nodes").json()
    pick = rng.choice(nodes)
    groups = [n for n in nodes if n["kind"] == "group"]
    kind = rng.choice(["set_variable"] * 3 + ["unset_variable", "create_node", "create_node", "update_node", "delete_node", "tag_nodes", "untag_nodes"])
    if kind == "set_variable":
        key = rng.choice(KEYS)
        return _set(pick["path"], key, _value(rng, key))
    if kind == "unset_variable":
        return {"op": kind, "path": pick["path"], "key": rng.choice(KEYS)}
    if kind == "create_node":
        new[0] += 1
        gone = [n["name"] for n in new[2] if n["kind"] == "host"]
        parent = rng.choice(groups)["path"] if not new[1] or rng.random() < 0.5 else rng.choice(new[1])
        host = rng.random() < 0.5
        path = f"{parent}.{rng.choice(gone) if host and gone else f'n{new[0]}'}"  # a deleted host's name, in a new place
        if not host:
            new[1].append(path)
        return {"op": kind, "path": path, "kind": "host" if host else "group", "vars": {"http_port": rng.randrange(9)}, "meta": {"n": new[0]}, "profiles": [] if host else rng.choice([[], ["web-role"]])}
    if kind == "update_node":
        return {"op": kind, "path": pick["path"], "meta": {"m": rng.randrange(5)}}
    if kind == "delete_node":
        node = rng.choice([n for n in nodes if n["depth"] > 2])
        new[2].append(node)
        return {"op": kind, "path": node["path"], "recursive": True}
    return {"op": kind, "tag": rng.choice(["canary", "patch_wave_1", "new_tag"]), "paths": [pick["path"]]}


@pytest.mark.parametrize("seed", range(16))
def test_random_batches_preview_exactly_and_revert(seed, editor, engine, session, built):  # noqa: F811
    rng = random.Random(seed)
    ops: list[dict] = []
    new: list = [0, [], []]  # a counter, the groups created, the nodes deleted
    for _ in range(40):  # keep the operations that work after the ones before them
        candidate = _random_op(rng, editor, new)
        if editor.post(URL, json={"operations": [*ops, candidate], "dry_run": True}).status_code == 200:
            ops.append(candidate)
        elif candidate["op"] == "create_node" and candidate["path"] in new[1]:
            new[1].remove(candidate["path"])
    assert len(ops) > 8
    before = _state(session)
    _check(editor, engine, "POST", URL, {"operations": ops}, in_body=True)
    after = _state(session)
    done = current_rev(editor)
    r = _revert(editor, done, done)
    assert r.status_code == 201, r.text
    assert _state(session) == before
    r = _revert(editor, r.json()["revision"], r.json()["revision"])
    assert r.status_code == 201, r.text
    assert _state(session) == after
