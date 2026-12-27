"""Random inventories against two independent oracles, for hundreds of hosts at a time.

- Ansible itself: a tree without merge strategies, written out as an ordinary YAML inventory,
  must give every host the same variables and groups as the same tree served by AIS.
- A fold written here from the documented rules (docs/getting-started.md, merge strategies),
  sharing no code with the server.
"""

from __future__ import annotations

import json
import os
import random

import pytest
import yaml

SEEDS = [int(s) for s in os.environ.get("AIS_E2E_SEEDS", "1 2 3").split()]
STRATEGIES = {"r1": "replace", "r2": "replace", "m1": "merge", "a1": "append", "u1": "unique_append"}


def _scalar(rng: random.Random):
    return rng.choice([0, 1, True, False, None, 1.5, "", "1", "text", "ünï", "a\nb", -7])


def _value(rng: random.Random, strategy: str, depth: int = 0):
    if strategy == "merge":
        return {
            k: _value(rng, "merge", depth + 1) if depth < 2 and rng.random() < 0.4 else _scalar(rng) for k in rng.sample("abcd", rng.randint(0, 3))
        }
    if strategy in ("append", "unique_append"):
        # strings: whether 1 and true are "the same item" is not what this tests
        return [rng.choice("pqrstuv") for _ in range(rng.randint(0, 3))]
    return rng.choice([_scalar(rng), [_scalar(rng), {"k": _scalar(rng)}], {"k": [_scalar(rng)]}])


def random_tree(seed: int, folds: bool) -> dict:
    rng = random.Random(seed)
    counter = iter(range(10_000))

    def variables():
        keys = [k for k in STRATEGIES if rng.random() < 0.35]
        return {k: _value(rng, STRATEGIES[k] if folds else "replace") for k in keys}

    def node(depth: int) -> dict:
        spec: dict = {"vars": variables()}
        if depth < 7 and (depth < 4 or rng.random() < 0.55):
            names = rng.sample(["ops", "web", "db", "x-1", "Y2", "edge"], rng.randint(1, 2 if depth else 3))
            spec["children"] = {n: node(depth + 1) for n in names}
        if depth >= 3:
            spec["hosts"] = {f"h{next(counter)}": variables() for _ in range(rng.randint(1, 4))}
        return spec

    tree: dict = {"all": node(0)}
    tree["all"]["hosts"] = {f"h{next(counter)}": variables() for _ in range(rng.randint(1, 2))}
    if folds:
        tree["variables"] = {k: {"merge_strategy": s} for k, s in STRATEGIES.items()}
    return tree


def walk(tree: dict):
    """(path names below ``all``, node, chain of variable dicts) for every node."""
    stack = [((), tree["all"], [tree["all"].get("vars") or {}])]
    while stack:
        names, spec, chain = stack.pop()
        yield names, spec, chain
        for name, child in (spec.get("children") or {}).items():
            stack.append(((*names, name), child, [*chain, child.get("vars") or {}]))


def group(names: tuple[str, ...]) -> str:
    return "_".join(names).replace("-", "_") or "all"


def plain_inventory(tree: dict) -> dict:
    """The same tree as a stock Ansible YAML inventory: unique group names, nested children."""

    def convert(names, spec):
        out = {"vars": spec.get("vars") or {}, "hosts": spec.get("hosts") or {}}
        out["children"] = {group((*names, n)): convert((*names, n), c) for n, c in (spec.get("children") or {}).items()}
        return out

    return {"all": convert((), tree["all"])}


def documented_fold(strategy: str, acc, value):
    if strategy == "merge" and isinstance(acc, dict) and isinstance(value, dict):
        return {**acc, **{k: documented_fold("merge", acc[k], v) if k in acc and isinstance(v, dict) else v for k, v in value.items()}}
    if strategy == "append" and isinstance(acc, list):
        return acc + value
    if strategy == "unique_append" and isinstance(acc, list):
        for item in value:
            acc = acc if item in acc else [*acc, item]
        return acc
    return value


def load(editor, tree: dict) -> None:
    """Replace whatever the last test left with ``tree``."""
    for child in editor.get("/nodes/all/map", limit=200)["children"]:
        editor.write("DELETE", f"/nodes/{editor.node_id(child['path'])}?recursive=true")
    for d in editor.get("/variables"):
        editor.write("DELETE", f"/variables/{d['name']}")
    root = editor.get("/nodes/all")
    for key in root["vars"]:
        editor.write("DELETE", f"/nodes/{root['id']}/vars/{key}")
    editor.write("POST", "/import", {"tree": tree})


def exact(value) -> str:
    return json.dumps(value, sort_keys=True)


@pytest.mark.parametrize("seed", SEEDS)
def test_same_as_a_plain_yaml_inventory(controller, editor, tmp_path, seed):
    tree = random_tree(seed, folds=False)
    load(editor, tree)
    plain = tmp_path / "plain.yml"
    plain.write_text(yaml.safe_dump(plain_inventory(tree), allow_unicode=True))
    expected = controller.inventory("-i", plain, "--list")
    for source in (controller.db, controller.script):
        got = controller.inventory("-i", source, "--list")
        theirs, ours = expected["_meta"]["hostvars"], got["_meta"]["hostvars"]
        assert set(ours) == {h for _n, spec, _c in walk(tree) for h in spec.get("hosts") or {}}
        for host, seen in ours.items():
            seen.pop("inventory_revision")
            assert exact(seen) == exact(theirs.get(host, {})), (source.name, host)
        for name, data in expected.items():
            if name not in ("_meta", "all"):
                assert sorted(got[name].get("hosts", [])) == sorted(data.get("hosts", [])), (source.name, name)


@pytest.mark.parametrize("seed", SEEDS)
def test_folds_follow_the_documented_rules(controller, editor, seed):
    tree = random_tree(seed + 1000, folds=True)
    load(editor, tree)
    ours = controller.hostvars(controller.db)
    checked = 0
    for _names, spec, chain in walk(tree):
        for host, own in (spec.get("hosts") or {}).items():
            want: dict = {}
            for layer in [*chain, own or {}]:
                for key, value in layer.items():
                    want[key] = documented_fold(STRATEGIES[key], want[key], value) if key in want else value
            seen = ours[host]
            seen.pop("inventory_revision")
            assert exact(seen) == exact(want), host
            checked += 1
    assert checked > 10


@pytest.mark.parametrize("seed", SEEDS[:1])
def test_export_and_reimport_into_an_empty_server(controller, editor, server, collections, tmp_path, seed):
    """Backup and restore through the CLI: a second server fed the first one's export is the same
    inventory to Ansible."""
    if os.environ.get("AIS_E2E_DATABASE_URL"):
        pytest.skip("needs a second database; the SQLite run covers it")
    from conftest import Api, Controller, Server

    load(editor, random_tree(seed + 2000, folds=True))
    backup = tmp_path / "backup.yml"
    backup.write_text(server.ais("export-tree").stdout)
    (tmp_path / "second").mkdir()
    second = Server(tmp_path / "second")
    second.ais("import", str(backup))
    assert "nothing to change" in second.ais("import", str(backup)).stdout
    second.start()
    try:
        (tmp_path / "controller").mkdir()
        other = Controller(tmp_path / "controller", collections, second.url, second.token("viewer"))
        a, b = controller.inventory("-i", controller.db, "--list"), other.inventory("-i", other.db, "--list")
        for hostvars in (a["_meta"]["hostvars"], b["_meta"]["hostvars"]):
            for h in hostvars.values():
                h.pop("inventory_revision")
        for data in (a, b):  # the order of groups follows their creation
            for name, d in data.items():
                if name != "_meta":
                    d.update({k: sorted(v) for k, v in d.items()})
        assert a == b
        assert Api(second.url, other.token).revision == 1
    finally:
        second.stop()
