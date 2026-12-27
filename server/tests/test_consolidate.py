"""Consolidation (``ais.consolidate``): suggestions, the plan, and the write.

The oracle is ``test_impact``'s: the export and ``resolve`` of every host before and after."""

from __future__ import annotations

import json
import random

import pytest
from sqlalchemy import select

from ais import consolidate
from ais.importer import import_tree_report
from ais.models import AuditLog, NodeKind
from ais.resolver import load_snapshot
from ais.varsearch import canonical, parse_value
from tests.conftest import current_rev
from tests.test_impact import _check, _world

URL = "/api/v1/consolidations"
PROD = "all.commercial.prod"

# Under prod: dc1 and dc2 repeat tz (dc2 on its two hosts), dc3 has another one, dc4 none.
TREE = {
    "variables": {"packages": {"merge_strategy": "unique_append"}, "motd": {"json_schema": {"type": "string"}}},
    "profiles": {"base": {"vars": {"tz": "CET"}}},
    "all": {
        "vars": {"packages": ["vim"], "log_level": "warn"},
        "children": {
            "commercial": {
                "children": {
                    "prod": {
                        "children": {
                            "dc1": {
                                "vars": {"tz": "UTC", "log_level": "info", "packages": ["nginx"], "motd": "hi"},
                                "children": {"web": {"vars": {"tz": "UTC"}, "hosts": {"a1": {}, "a2": {"tz": "EST"}}}},
                            },
                            "dc2": {
                                "vars": {"log_level": "info", "packages": ["nginx"], "motd": "hi"},
                                "children": {"web": {"hosts": {"b1": {"tz": "UTC"}, "b2": {"tz": "UTC"}}}},
                            },
                            "dc3": {"vars": {"tz": "EST", "packages": ["nginx", "jq"]}, "children": {"web": {"hosts": {"c1": {"tz": "UTC"}}}}},
                            "dc4": {"children": {"web": {"hosts": {"d1": {}, "d2": {}}}, "db": {"hosts": {"d3": {}}}}},
                        }
                    }
                }
            }
        },
    },
}


@pytest.fixture()
def tree(session):
    import_tree_report(session, TREE)
    session.commit()


def _values(engine, key: str) -> dict[str, object]:
    return {h: v.get(key) for h, (_path, v, _groups) in _world(engine).items()}


def _plan(client, key: str, target: str = PROD, **kw):
    return client.get(f"{URL}/plan", params={"key": key, "target": target, **kw})


def test_plan_sorts_every_branch(viewer, tree):
    p = _plan(viewer, "tz").json()
    assert (p["value"], p["target_value"], p["writes_target"], p["current"]) == ("UTC", "UTC", True, None)
    assert p["values"] == [{"value": "UTC", "nodes": 3}, {"value": "EST", "nodes": 1}]
    # web repeats its parent's value, so both go; c1 stays: without it, it would get dc3's EST
    assert [s["path"] for s in p["sources"]] == [f"{PROD}.dc1", f"{PROD}.dc1.web", f"{PROD}.dc2.web.b1", f"{PROD}.dc2.web.b2"]
    assert [(k["path"], k["value"]) for k in p["keeps"]] == [(f"{PROD}.dc1.web.a2", "EST"), (f"{PROD}.dc3", "EST"), (f"{PROD}.dc3.web.c1", "UTC")]
    assert p["gaps"] == [{"path": f"{PROD}.dc4", "kind": "datacenter", "hosts": 3}] and p["gap_hosts"] == 3
    assert p["can_override"] and p["suggest"] == "inherit"  # they have no value to lose


def test_move_up_only_changes_the_gaps(editor, engine, tree):
    before = _values(engine, "tz")
    found = _check(editor, engine, "POST", URL, {"key": "tz", "target": PROD}, in_body=True)
    assert [h["host"] for h in found["hosts"]] == ["d3", "d1", "d2"]
    assert _values(engine, "tz") == {**before, "d1": "UTC", "d2": "UTC", "d3": "UTC"}
    p = _plan(editor, "tz", value="UTC")
    assert p.status_code == 422 and "nothing directly movable" in p.json()["detail"]


def test_an_override_keeps_a_branch_out(editor, engine, tree):
    # log_level is "warn" from all today: the plan says dc3 and dc4 would change
    p = _plan(editor, "log_level").json()
    assert p["current"] == {"value": "warn", "from": "all"} and p["suggest"] == "override"
    assert [g["path"] for g in p["gaps"]] == [f"{PROD}.dc3", f"{PROD}.dc4"]
    before = _values(engine, "log_level")
    keep = [{"path": g["path"], "value": "warn"} for g in p["gaps"]]
    found = _check(editor, engine, "POST", URL, {"key": "log_level", "target": PROD, "overrides": keep}, in_body=True)
    assert found["total"] == 0 and _values(engine, "log_level") == before


def test_an_override_can_be_deeper_than_the_gap(editor, engine, tree):
    body = {"key": "tz", "target": PROD, "overrides": [{"path": f"{PROD}.dc4.web", "value": "PST"}]}
    r = editor.post(URL, json=body, if_match=current_rev(editor))
    assert r.status_code == 200, r.text
    assert r.json()["inherits"] == [f"{PROD}.dc4"]
    got = _values(engine, "tz")
    assert (got["d1"], got["d3"]) == ("PST", "UTC")


@pytest.mark.parametrize(
    "change, status, text",
    [
        ({"target": "all.nope"}, 404, "all.nope"),
        ({"target": f"{PROD}.dc1.web.a1"}, 422, "is a host"),
        ({"key": "nope"}, 422, "nothing below"),
        ({"value": "CET"}, 422, "nothing directly movable"),
        ({"overrides": [{"path": f"{PROD}.nope", "value": 1}]}, 404, "nope"),
        ({"overrides": [{"path": f"{PROD}.dc3", "value": 1}]}, 422, "takes no override"),
        ({"overrides": [{"path": f"{PROD}.dc4", "value": "UTC"}]}, 422, "leave it out"),
        ({"overrides": [{"path": f"{PROD}.dc4", "value": 1}] * 2}, 422, "two overrides"),
        ({"key": "motd", "overrides": [{"path": f"{PROD}.dc4", "value": 1}]}, 422, "motd"),
        ({"key": "packages", "overrides": [{"path": f"{PROD}.dc4", "value": []}]}, 422, "cannot opt out"),
    ],
)
def test_refusals_write_nothing(editor, engine, tree, change, status, text):
    rev, world = current_rev(editor), _world(engine)
    for dry in (True, False):
        r = editor.post(URL, json={"key": "tz", "target": PROD, "dry_run": dry, **change}, if_match=rev)
        assert r.status_code == status and text in r.text, r.text
    assert current_rev(editor) == rev and _world(engine) == world


def test_locked_like_every_write(editor, viewer, tree):
    body = {"key": "tz", "target": PROD}
    assert viewer.post(URL, json=body, if_match=1).status_code == 403
    assert editor.post(URL, json=body).status_code == 428
    assert editor.post(URL, json=body, if_match=999).status_code == 409


def test_one_revision_with_an_ordinary_row_per_node(editor, session, tree):
    body = {"key": "tz", "target": PROD, "overrides": [{"path": f"{PROD}.dc4", "value": "PST"}]}
    rev = editor.post(URL, json=body, if_match=current_rev(editor)).json()["revision"]
    rows = session.scalars(select(AuditLog).where(AuditLog.revision == rev).order_by(AuditLog.id)).all()
    assert [r.action for r in rows] == ["variable.unset"] * 4 + ["variable.set"] * 2 and {r.key for r in rows} == {"tz"}
    assert editor.get("/api/v1/audit", params={"node": f"{PROD}.dc1", "key": "tz"}).json()[0]["action"] == "variable.unset"


def test_a_value_that_applies_already_is_not_written_again(editor, engine, tree):
    top = editor.get("/api/v1/nodes/all").json()["id"]
    editor.put(f"/api/v1/nodes/{top}/vars/tz", json={"value": "UTC"}, if_match=current_rev(editor))
    p = _plan(editor, "tz").json()
    assert p["writes_target"] is False and p["suggest"] == "inherit"
    found = _check(editor, engine, "POST", URL, {"key": "tz", "target": PROD}, in_body=True)
    assert found["total"] == 0


def test_a_profile_below_the_own_value_keeps_the_node(editor, engine, tree):
    dc1 = editor.get(f"/api/v1/nodes/{PROD}.dc1").json()["id"]
    editor.put(f"/api/v1/nodes/{dc1}/profiles/base", json={}, if_match=current_rev(editor))
    p = _plan(editor, "tz").json()
    kept = {k["path"]: k["profile"] for k in p["keeps"]}
    assert kept[f"{PROD}.dc1"] == "base"  # without its own UTC it would get the profile's CET
    before = _values(engine, "tz")
    _check(editor, engine, "POST", URL, {"key": "tz", "target": PROD}, in_body=True)
    assert {h: v for h, v in _values(engine, "tz").items() if h[0] != "d"} == {h: v for h, v in before.items() if h[0] != "d"}


def test_the_type_of_a_value_matters(editor, engine, session, tree):
    import_tree_report(session, {"all": {"vars": {"flag": 1}, "children": {"x": {"vars": {"flag": True}, "children": {}}, "y": {"vars": {"flag": True}, "children": {}}}}})
    session.commit()
    r = editor.post(URL, json={"key": "flag", "target": "all"}, if_match=current_rev(editor)).json()
    assert r["writes_target"] is True and editor.get("/api/v1/nodes/all").json()["vars"]["flag"] is True


# --------------------------------------------------------------- fold keys


def test_a_fold_key_adds_to_the_target_and_to_everything_below(editor, engine, tree):
    p = _plan(editor, "packages", target="all").json()
    assert p["target_value"] == ["vim", "nginx"] and p["can_override"] is False and p["suggest"] == "inherit"
    assert [k["path"] for k in p["keeps"]] == [f"{PROD}.dc3"]
    _check(editor, engine, "POST", URL, {"key": "packages", "target": "all"}, in_body=True)
    got = _values(engine, "packages")
    assert got["a1"] == got["d1"] == ["vim", "nginx"] and got["c1"] == ["vim", "nginx", "jq"]


def _fold_tree(session, strategy: str, above, d1: dict, d2: dict, **more):
    dc = lambda host, d: {"kind": "group", "children": {}, "hosts": {host: {}}, **d}  # noqa: E731
    import_tree_report(session, {"variables": {"o": {"merge_strategy": strategy}}, **more, "all": {**above, "children": {"c": {"children": {"d1": dc("h1", d1), "d2": dc("h2", d2)}}}}})
    session.commit()


@pytest.mark.parametrize("strategy, x, y", [("merge", {"a": 2}, {"a": 1}), ("append", ["x"], ["y"])])
def test_a_fold_source_never_lies_below_another_setter(editor, engine, session, strategy, x, y):
    # h3 gets y then x; taking g's x would put it in front of d2's y
    g = {"g": {"kind": "group", "vars": {"o": x}, "hosts": {"h3": {}}}}
    _fold_tree(session, strategy, {}, {"vars": {"o": x}}, {"vars": {"o": y}, "children": g})
    p = _plan(editor, "o", target="all.c", value=json.dumps(x)).json()
    assert [s["path"] for s in p["sources"]] == ["all.c.d1"] and [k["path"] for k in p["keeps"]] == ["all.c.d2", "all.c.d2.g"]
    before = _values(engine, "o")
    _check(editor, engine, "POST", URL, {"key": "o", "target": "all.c", "value": x}, in_body=True)
    assert _values(engine, "o")["h1"] == before["h1"]


def test_a_fold_source_has_no_profile_that_sets_the_key(editor, session):
    _fold_tree(session, "merge", {}, {"vars": {"o": {"a": 2}}, "profiles": ["p"]}, {"vars": {"o": {"a": 2}}}, profiles={"p": {"vars": {"o": {"a": 1}}}})
    p = _plan(editor, "o", target="all.c").json()
    assert [s["path"] for s in p["sources"]] == ["all.c.d2"]
    assert [(k["path"], k["profile"]) for k in p["keeps"]] == [("all.c.d1", "p")]


def test_types_that_do_not_fold_alike_are_refused(editor, session):
    # h1 gets {"k": {"y": 1}}: c's 5 replaces all's mapping. c = fold(5, {"y": 1}) would bring x back
    same = {"vars": {"o": {"k": {"y": 1}}}}
    _fold_tree(session, "merge", {"vars": {"o": {"k": {"x": 1}}}}, same, same)
    c = editor.get("/api/v1/nodes/all.c").json()["id"]
    editor.put(f"/api/v1/nodes/{c}/vars/o", json={"value": {"k": 5}}, if_match=current_rev(editor))
    r = _plan(editor, "o", target="all.c")
    assert r.status_code == 422 and "another type" in r.json()["detail"]
    assert editor.get(URL).json()["total"] == 0


# ------------------------------------------------------------- suggestions


def test_suggestions(viewer, tree):
    r = viewer.get(URL, params={"min_share": 0}).json()
    found = {(s["key"], s["target"], s["value"] if isinstance(s["value"], str) else json.dumps(s["value"])): s for s in r["suggestions"]}
    tz = found["tz", PROD, "UTC"]
    assert (tz["nodes"], tz["saves"], tz["hosts"], tz["hosts_with_value"], tz["gaps"]) == (4, 3, 8, 4, 1)
    assert found["tz", f"{PROD}.dc2.web", "UTC"]["hosts_with_value"] == 2
    assert not any(k == "log_level" for k, _t, _v in found)  # two places now, three with the overrides
    assert not any(k == "packages" for k, _t, _v in found)  # dc3 and dc4 would gain nginx
    # the default asks for half of the hosts; the best comes first
    r = viewer.get(URL, params={"key": "tz"}).json()
    assert [s["target"] for s in r["suggestions"]] == [f"{PROD}.dc2.web", PROD]
    assert viewer.get(URL, params={"subtree": f"{PROD}.dc2"}).json()["total"] == 1
    assert viewer.get(URL, params={"subtree": "all.nope"}).status_code == 404


def test_a_fold_key_is_suggested_when_every_branch_repeats_it(editor, engine, session):
    dc = {"kind": "datacenter", "vars": {"packages": ["nginx"]}}
    tree = {
        "variables": {"packages": {"merge_strategy": "append"}},
        "all": {"vars": {"packages": ["vim"]}, "children": {"c": {"children": {"p": {"children": {"d1": {**dc, "children": {"g": {"hosts": {"h1": {"packages": ["jq"]}}}}}, "d2": {**dc, "children": {"g": {"hosts": {"h2": {}}}}}}}}}}},
    }
    import_tree_report(session, tree)
    session.commit()
    (s,) = editor.get(URL).json()["suggestions"]
    assert (s["target"], s["value"], s["saves"]) == ("all.c.p", ["nginx"], 1)
    found = _check(editor, engine, "POST", URL, {"key": "packages", "target": "all.c.p"}, in_body=True)
    assert found["total"] == 0


def _random_tree(rng: random.Random) -> dict:
    count = iter(range(10_000))
    values = ["a", "b", 1, True, ["x"], {"k": 1}]

    def some_vars() -> dict:
        out = {k: rng.choice(values[:3]) for k in ("r1", "r2") if rng.random() < 0.45}
        if rng.random() < 0.4:
            out["f1"] = rng.choice([["x"], ["y"]])
        if rng.random() < 0.4:
            out["f2"] = rng.choice([{"a": 1}, {"a": 2}, {"a": {"b": 1}}])
        return out

    def node(depth: int) -> dict:
        out: dict = {"vars": some_vars()}
        if rng.random() < 0.25:
            out["profiles"] = [rng.choice(["p1", "p2"])]
        if depth < 4:
            out["children"] = {f"n{next(count)}": node(depth + 1) for _ in range(rng.randint(1, 3))}
        else:
            out["hosts"] = {f"h{next(count)}": some_vars() for _ in range(rng.randint(0, 3))}
        return out

    return {
        "variables": {"f1": {"merge_strategy": rng.choice(["append", "unique_append"])}, "f2": {"merge_strategy": "merge"}},
        "profiles": {"p1": {"vars": {"r1": "a"}}, "p2": {"vars": {"r2": "b", "f1": ["x"], "f2": {"a": 1}}}},
        "all": node(0),
    }


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4, 6])  # 5 has nothing to suggest
def test_random_trees_hold_the_promise(editor, engine, session, seed):
    """Every suggestion's numbers equal the plan's and the resolver's; moving it up changes
    exactly the hosts in gaps (none for a fold key), and none at all with the overrides."""
    import_tree_report(session, _random_tree(random.Random(seed)))
    session.commit()
    items = editor.get(URL, params={"min_share": 0, "limit": 200}).json()["suggestions"]
    assert items
    start = current_rev(editor)
    world = _world(engine)
    for s in items:
        key, target = s["key"], s["target"]
        plan = consolidate.plan(session, key, target, parse_value(json.dumps(s["value"])))
        below = {h: v for h, (path, v, _g) in world.items() if path.startswith(target + ".")}
        assert s["nodes"] == len(plan.sources) and s["gaps"] == len(plan.gaps) and s["hosts"] == len(below)
        if not plan.folds:
            assert s["hosts_with_value"] == sum(key in v and canonical(v[key]) == canonical(s["value"]) for v in below.values())
        gaps = {n.path for n in plan.gaps}
        body = {"key": key, "target": target, "value": s["value"]}

        def run(**extra):
            r = editor.post(URL, json={**body, **extra}, if_match=current_rev(editor))
            assert r.status_code == 200, r.text
            after = _world(engine)
            undo = editor.post(f"/api/v1/revisions/{r.json()['revision']}/revert", json={}, if_match=r.json()["revision"])
            assert undo.status_code == 201, undo.text
            assert _world(engine) == world
            return {h for h in world if canonical(world[h][1]) != canonical(after[h][1])}, after

        changed, after = run()
        in_gaps = {h for h, (path, _v, _g) in world.items() if any(path == g or path.startswith(g + ".") for g in gaps)}
        assert changed <= in_gaps
        assert all(canonical(after[h][1][key]) == canonical(s["value"]) for h in in_gaps)
        if plan.suggest == "override":
            assert run(overrides=[{"path": g, "value": plan.current["value"]} for g in gaps])[0] == set()
    assert current_rev(editor) > start


@pytest.mark.parametrize("seed", range(6))
def test_random_hand_picked_moves_change_no_host_below_a_source(editor, engine, session, seed):
    """Any level and any value, suggested or not: a node that loses its copy keeps its result."""
    rng = random.Random(seed)
    import_tree_report(session, _random_tree(rng))
    session.commit()
    world = _world(engine)
    snap = load_snapshot(session)
    picks = []
    for key in ("f1", "f2", "r1"):
        moves = []
        for node in snap.nodes.values():
            if node.kind is NodeKind.host:
                continue
            try:
                values = consolidate.plan(session, key, node.path).values
            except consolidate.ConsolidateError:
                continue
            moves += [(key, node.path, v["value"]) for v in values]
        picks += rng.sample(moves, min(6, len(moves)))
    assert {k for k, _t, _v in picks} == {"f1", "f2", "r1"}
    moved = 0
    for key, target, value in picks:
        try:
            sources = [n.path for n in consolidate.plan(session, key, target, parse_value(json.dumps(value))).sources]
        except consolidate.ConsolidateError as exc:
            assert "another type" in str(exc)
            continue
        assert sources
        r = editor.post(URL, json={"key": key, "target": target, "value": value}, if_match=current_rev(editor))
        assert r.status_code == 200, r.text
        after = _world(engine)
        for h, (path, resolved, _g) in world.items():
            if any(path == s or path.startswith(s + ".") for s in sources):
                assert canonical(after[h][1]) == canonical(resolved), (key, target, value, h)
        rev = r.json()["revision"]
        assert editor.post(f"/api/v1/revisions/{rev}/revert", json={}, if_match=rev).status_code == 201
        moved += 1
    assert moved
