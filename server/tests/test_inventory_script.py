"""``inventory/plugin.py`` (``ansible -i plugin.py``) gives Ansible what the db plugin gives it."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

from ais.importer import import_tree
from ais.resolver import build_export, load_snapshot, resolve
from tests.conftest import ROOT, _ansible_inventory_bin, ansible_inventory, current_rev

SCRIPT = ROOT / "inventory" / "plugin.py"


@pytest.fixture()
def script(server, tmp_path, monkeypatch):
    """An executable copy, so a checkout that lost the mode bit still tests the code."""
    copy = tmp_path / "plugin.py"
    shutil.copyfile(SCRIPT, copy)
    copy.chmod(0o755)
    monkeypatch.setenv("AIS_URL", server)
    # run it with this interpreter, whatever python3 is on PATH
    monkeypatch.setenv("PATH", f"{pathlib.Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    return copy


def _run(script, *args, **env):
    return subprocess.run([str(script), *args], capture_output=True, text=True, env=dict(os.environ, **env))


def _bin(name: str) -> str:
    return str(pathlib.Path(_ansible_inventory_bin()).with_name(name))


def test_every_host_matches_the_render(session, script):
    snap = load_snapshot(session)
    for host in build_export(snap)["hosts"]:
        assert ansible_inventory(script, "--host", host) == resolve(snap, host=host)["resolved"], host


@pytest.mark.parametrize(
    "option, variable, value",
    [
        (None, None, None),
        ("subtree", "AIS_SUBTREE", "all.commercial.prod"),
        ("revision", "AIS_REVISION", "1"),
        ("group_separator", "AIS_GROUP_SEPARATOR", "__"),
        ("emit_tags", "AIS_EMIT_TAGS", "false"),
    ],
)
def test_same_inventory_as_the_db_plugin(session, script, inventory_file, monkeypatch, option, variable, value):
    # an empty group (no hosts, vars or children) must stay a group, not become a host;
    # revision 1 predates it
    import_tree(session, {"all": {"children": {"commercial": {"children": {"empty": {}}}}}})
    session.commit()
    if option:
        inventory_file.write_text(inventory_file.read_text() + f"{option}: '{value}'\n")
        monkeypatch.setenv(variable, value)
    for args in (("--list",), ("--list", "--export")):  # --export keeps the vars on their groups
        theirs = ansible_inventory(inventory_file, *args)
        assert ansible_inventory(script, *args) == theirs
    if option is None:
        assert "commercial_empty" in json.loads(_run(script, "--list").stdout)
        assert "commercial_empty" not in theirs["_meta"]["hostvars"]


def test_playbooks_evaluate_stored_templates(editor, script):
    web = editor.get("/api/v1/nodes/all.commercial.prod.dc1.web").json()["id"]
    editor.put(f"/api/v1/nodes/{web}/vars/listen", json={"value": "{{ ansible_host }}:{{ http_port | int + 1 }}"}, if_match=current_rev(editor))
    out = subprocess.run(
        [_bin("ansible"), "web01", "-i", str(script), "-c", "local", "-m", "ansible.builtin.debug", "-a", '{"msg": "{{ listen }}"}'],
        capture_output=True, text=True,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert json.loads(out.stdout.split("=>", 1)[1])["msg"] == "10.1.1.11:8081"


def test_host_prints_own_vars_and_refuses_unknown(script):
    out = _run(script, "--host", "web01")
    assert out.returncode == 0 and json.loads(out.stdout) == {"ansible_host": "10.1.1.11"}
    out = _run(script, "--host", "nope")
    assert out.returncode == 1 and out.stdout == "" and "no host named 'nope'" in out.stderr


def test_store_is_shared_with_the_db_plugin_and_only_revalidates(script, inventory_file, tmp_path):
    ansible_inventory(inventory_file, "--list")
    (stored,) = (tmp_path / "etag").glob("export-*.json")
    # a marker in the stored copy shows that the 304 path answered from it
    doc = json.loads(stored.read_text())
    doc["data"]["hosts"]["web01"]["vars"]["marker"] = "from-store"
    stored.write_text(json.dumps(doc))
    assert json.loads(_run(script, "--host", "web01").stdout)["marker"] == "from-store"
    assert list((tmp_path / "etag").iterdir()) == [stored]
    # a damaged store is ignored
    stored.write_text("[]")
    assert json.loads(_run(script, "--host", "web01").stdout) == {"ansible_host": "10.1.1.11"}
    # a warm store never stands in for a refusing server
    out = _run(script, "--list", AIS_TOKEN="ais_wrong")
    assert out.returncode == 1 and out.stdout == "" and "rejected the token (401)" in out.stderr


@pytest.mark.parametrize(
    "env, message",
    [
        ({"AIS_URL": ""}, "set AIS_URL"),
        ({"AIS_URL": "file:///etc"}, "must start with http"),
        ({"AIS_TOKEN": ""}, "set AIS_TOKEN"),
        ({"AIS_URL": "http://127.0.0.1:1"}, "failed to fetch"),
        ({"AIS_REVISION": "999"}, "answered 404: "),
        ({"AIS_REVISION": "latest"}, "AIS_REVISION must be a whole number"),
        ({"AIS_SUBTREE": "all.nope"}, "answered 404: subtree 'all.nope' does not exist"),
        ({"AIS_EMIT_TAGS": "maybe"}, "AIS_EMIT_TAGS must be true or false"),
    ],
)
def test_failures_exit_1_with_a_reason(script, env, message):
    out = _run(script, "--list", **env)
    assert out.returncode == 1 and out.stdout == ""
    assert message in out.stderr and "Traceback" not in out.stderr


def test_dead_server_fails_the_ansible_run(script, tmp_path):
    env = dict(os.environ, AIS_URL="http://127.0.0.1:1", ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED="1")
    out = subprocess.run([_bin("ansible"), "-i", str(script), "all", "--list-hosts"], capture_output=True, text=True, env=env)
    assert out.returncode != 0
    assert "failed to fetch http://127.0.0.1:1/" in " ".join(out.stderr.split())
