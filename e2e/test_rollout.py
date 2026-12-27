"""Playbooks that change the inventory and act on the result: the collection's modules, the
plugin and the server working together."""

from __future__ import annotations

import json

import pytest

from conftest import WEB, Server, Api, SEED, Controller

CACHE = "all.commercial.prod.dc1.cache"


@pytest.fixture()
def fresh(tmp_path, tmp_path_factory, collections):
    """A server of its own: these tests compare whole inventories before and after."""
    srv = Server(tmp_path_factory.mktemp("server"))
    srv.ais("import", str(SEED))
    srv.start()
    editor = Api(srv.url, srv.token("editor"))
    yield editor, Controller(tmp_path, collections, srv.url, editor.token), srv
    srv.stop()
    assert "Traceback" not in srv.log, srv.log


def _state(ctl) -> dict:
    data = ctl.inventory("-i", ctl.db, "--list")
    for h in data["_meta"]["hostvars"].values():
        h.pop("inventory_revision")
    return data


@pytest.mark.parametrize("source", ["db", "script"])
def test_provision_configure_and_repeat(fresh, tmp_path, source):
    editor, ctl, _srv = fresh
    first = ctl.play("rollout", source=source, out=str(tmp_path), change="CHG-1", fail=False)
    # hosts the run itself created were configured, with values folded from the profile, the
    # group and two levels above
    assert (tmp_path / "cache01.conf").read_text() == "6379,6380 1gb True warning"
    assert (tmp_path / "cache02.conf").exists() and first.changed == 8
    assert {r["change"] for r in editor.get("/revisions", limit=7)} == {"CHG-1"}
    assert editor.get("/audit", change="CHG-1", limit=50)
    # again: nothing changes, neither a task nor the revision
    revision = editor.revision
    assert ctl.play("rollout", source=source, out=str(tmp_path), change="CHG-1", fail=False).changed == 0
    assert editor.revision == revision


def test_every_failed_run_is_rolled_back_even_under_one_change_id(fresh, tmp_path):
    """The rescue block undoes the change. Run twice under one ticket, as one does after a fix:
    the second rollback must undo the second run (it used to answer "already reverted", report
    success and leave the change in place)."""
    editor, ctl, _srv = fresh
    before = _state(ctl)
    for attempt in (1, 2):
        run = ctl.play("rollout", out=str(tmp_path), change="CHG-2", fail=True)
        undo = run.result("Undo the change", "cache01")
        assert undo["changed"] and len(undo["reverted"]) == 7, attempt
        assert _state(ctl) == before, attempt
    # nothing is left to undo: idempotent, and it says by which revisions
    again = ctl.module("revert", revert_change="CHG-2")
    assert again["changed"] is False and len(again["reverted_by"]) == 2
    # a revert can be reverted, group and hosts together, and that one too
    redo = ctl.module("revert", revision=again["reverted_by"][-1])
    assert {"cache01", "cache02"} <= set(_state(ctl)["commercial_prod_dc1_cache"]["hosts"])
    ctl.module("revert", revision=redo["revision"])
    assert _state(ctl) == before


CHANGES = {
    "variable": ("variable", {"path": "all.commercial.prod", "key": "log_level", "value": "error"}),
    "true over 1": ("variable", {"path": WEB, "key": "one", "value": True}),
    "fold": ("node", {"path": "all.commercial", "vars": {"packages": ["jq"], "sysctl": {"vm.swappiness": 5}}}),
    "strategy": ("variable_definition", {"name": "packages", "merge_strategy": "replace"}),
    "host": ("host", {"name": "web03", "parent_path": WEB, "ansible_host": "10.1.1.13"}),
    "move": ("node_move", {"path": WEB, "new_path": "all.commercial.lab.dc1.web2"}),
    "tag": ("tag", {"name": "canary", "paths": ["all.federal"]}),
    "profile": ("profile", {"name": "web-baseline", "vars": {"nginx_worker_processes": 8}}),
    "detach": ("profile", {"name": "web-baseline", "detach": [WEB]}),
    "delete": ("node", {"path": "all.federal", "state": "absent", "recursive": True}),
    "import": ("import", {"tree": {"all": {"vars": {"ntp_server": "t2.example.com"}, "children": {"commercial": {"children": {"qa": {}}}}}}}),
}


def test_check_mode_predicts_what_ansible_then_sees(fresh):
    """For each module: ``--check`` writes nothing and names exactly the hosts whose variables or
    groups differ between ansible-inventory before and after; the task then changes, once; the
    ``revert`` module takes it back exactly."""
    editor, ctl, _srv = fresh
    editor.set_var(WEB, "one", 1)

    def per_host() -> dict[str, str]:
        data = _state(ctl)
        groups: dict[str, list[str]] = {h: [] for h in data["_meta"]["hostvars"]}
        parents = {c: g for g, d in data.items() if g != "_meta" for c in d.get("children", []) if g != "all"}
        for g, d in data.items():
            for h in d.get("hosts", []) if g != "_meta" else []:
                name: str | None = g
                while name:
                    groups[h].append(name)
                    name = parents.get(name)
        return {h: json.dumps([v, sorted(groups[h])], sort_keys=True) for h, v in data["_meta"]["hostvars"].items()}

    before = per_host()
    for name, (module, args) in CHANGES.items():
        revision = editor.revision
        check = ctl.module(module, "--check", **args)
        assert check["changed"] and editor.revision == revision, name
        predicted = {h["host"] for h in check["impact"]["hosts"]}

        change = f"case-{name.replace(' ', '-')}"  # a task can take several revisions
        assert ctl.module(module, change=change, **args)["changed"], name
        after = per_host()
        assert predicted == {h for h in before.keys() | after.keys() if before.get(h) != after.get(h)}, name
        if module != "node_move":
            assert ctl.module(module, **args)["changed"] is False, name
        assert ctl.module("revert", revert_change=change)["changed"], name
        assert per_host() == before, name


def test_read_modules_agree_with_the_inventory(fresh):
    _editor, ctl, _srv = fresh
    hostvars = ctl.hostvars(ctl.db)
    where = ctl.module("variable_info", key="packages", hosts=True)
    assert {h["host"]: h["value"] for h in where["hosts"]} == {h: v["packages"] for h, v in hostvars.items()}
    assert ctl.module("render_info", host="web02")["resolved"] == hostvars["web02"]
    assert ctl.module("node_info", path=WEB)["node"]["path"] == WEB


def test_refusals_fail_the_task_and_change_nothing(fresh):
    editor, ctl, srv = fresh
    editor.write("PUT", "/variables/http_port", {"json_schema": {"type": "integer"}})
    revision, before = editor.revision, _state(ctl)
    refused = {
        "does not match its json_schema": ("variable", {"path": WEB, "key": "http_port", "value": "eighty"}),
        "recursive": ("node", {"path": "all.federal", "state": "absent"}),
        "does not exist": ("host", {"name": "x1", "parent_path": "all.nowhere"}),
        "the inventory moved": ("variable", {"path": WEB, "key": "http_port", "value": 81, "expect_revision": 1}),
        "invalid node name": ("host", {"name": "web+01", "parent_path": WEB}),
    }
    for message, (module, args) in refused.items():
        for flags in ([], ["--check"]):
            out = ctl.module(module, *flags, ok=False, **args)
            assert message in out["msg"], (message, out["msg"])
    ctl.token = srv.token("viewer")
    assert "editor" in ctl.module("variable", ok=False, path=WEB, key="a", value=1)["msg"]
    assert editor.revision == revision and _state(ctl) == before
