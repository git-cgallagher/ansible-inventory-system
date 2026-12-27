"""The collection as built and installed: complete, documented, and free of local test files."""

from __future__ import annotations

import json

import yaml

from conftest import COLLECTION, SERVER_BIN, Controller


def test_installed_collection_is_complete_and_documented(collections, tmp_path):
    installed = collections / "ansible_collections" / "git_cgallagher" / "inventory"
    modules = sorted(p.stem for p in (COLLECTION / "plugins" / "modules").glob("*.py"))
    assert sorted(p.stem for p in (installed / "plugins" / "modules").glob("*.py")) == modules
    # module_defaults for the group reach every module only if every module is in it
    group = yaml.safe_load((installed / "meta" / "runtime.yml").read_text())["action_groups"]["inventory"]
    assert sorted(group) == modules
    # built from a developer's checkout, it must not carry the token file or test output
    assert not list(installed.rglob("integration_config.yml")) and not (installed / "tests" / "output").exists()

    ctl = Controller(tmp_path, collections, "http://127.0.0.1:1", "ais_none")
    docs = json.loads(ctl.run("ansible-doc", "--json", *(f"git_cgallagher.inventory.{m}" for m in modules)).stdout)
    for name in modules:
        doc = docs[f"git_cgallagher.inventory.{name}"]
        assert doc["doc"]["short_description"] and doc["examples"] and doc["return"], name
    assert json.loads(ctl.run("ansible-doc", "-t", "inventory", "--json", "git_cgallagher.inventory.db").stdout)
    assert (SERVER_BIN / "ais").exists()
