"""The collection as built and installed: complete, documented, and free of local test files."""

from __future__ import annotations

import json

import yaml

from conftest import COLLECTION, OLD_NAME, SERVER_BIN, Controller


def test_installed_collection_is_complete_and_documented(collections, tmp_path):
    installed = collections / "ansible_collections" / "appalachiancloud" / "ais"
    modules = sorted(p.stem for p in (COLLECTION / "plugins" / "modules").glob("*.py"))
    assert sorted(p.stem for p in (installed / "plugins" / "modules").glob("*.py")) == modules
    # module_defaults for the group reach every module only if every module is in it
    group = yaml.safe_load((installed / "meta" / "runtime.yml").read_text())["action_groups"]["inventory"]
    assert sorted(group) == modules
    # built from a developer's checkout, it must not carry the token file or test output
    assert not list(installed.rglob("integration_config.yml")) and not (installed / "tests" / "output").exists()

    ctl = Controller(tmp_path, collections, "http://127.0.0.1:1", "ais_none")
    docs = json.loads(ctl.run("ansible-doc", "--json", *(f"appalachiancloud.ais.{m}" for m in modules)).stdout)
    for name in modules:
        doc = docs[f"appalachiancloud.ais.{name}"]
        assert doc["doc"]["short_description"] and doc["examples"] and doc["return"], name
    assert json.loads(ctl.run("ansible-doc", "-t", "inventory", "--json", "appalachiancloud.ais.db").stdout)
    assert (SERVER_BIN / "ais").exists()


def test_the_old_collection_name_still_works(collections_with_old_name, server, tmp_path):
    """An inventory file and a playbook written for ``git_cgallagher.inventory``, unchanged."""
    ctl = Controller(tmp_path, collections_with_old_name, server.url, server.token("viewer"))
    new = ctl.hostvars(ctl.db)
    old_file = tmp_path / "old" / "ais.yml"
    old_file.parent.mkdir()
    old_file.write_text(f"plugin: git_cgallagher.inventory.db\nurl: {server.url}\n")
    assert new and ctl.hostvars(old_file) == new
    assert ctl.hostvars(old_file, ANSIBLE_INVENTORY_ENABLED="git_cgallagher.inventory.db") == new

    # the URL reaches the module only through the old module_defaults group
    playbook = tmp_path / "old.yml"
    playbook.write_text(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        f"  module_defaults:\n    group/git_cgallagher.inventory.inventory: {{url: '{server.url}'}}\n"
        "  tasks:\n    - git_cgallagher.inventory.node_info: {path: all}\n      register: out\n"
        "    - ansible.builtin.assert: {that: out.node.path == 'all'}\n"
    )
    ctl.run("ansible-playbook", "-i", "localhost,", playbook, AIS_URL="")


def test_the_old_collection_name_redirects_to_what_exists():
    routing = yaml.safe_load((OLD_NAME / "meta" / "runtime.yml").read_text())["plugin_routing"]
    for kind, names in routing.items():
        for name, entry in names.items():
            assert entry == {"redirect": f"appalachiancloud.ais.{name}"}
            assert (COLLECTION / "plugins" / kind / f"{name}.py").exists()
    versions = {yaml.safe_load((c / "galaxy.yml").read_text())["version"] for c in (COLLECTION, OLD_NAME)}
    assert len(versions) == 1
