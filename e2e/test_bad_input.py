"""Hand-written files and odd values: refused with a reason, never a 500 or a traceback, and
never stored as something else."""

from __future__ import annotations

import json

import pytest

from conftest import WEB

SLIPS = {
    "a list of hosts": ("all: {children: {x: {hosts: [a, b]}}}", "'hosts' must be a mapping"),
    "a list of children": ("all: {children: [a]}", "'children' must be a mapping"),
    "a list of vars": ("all: {vars: [a]}", "variables must be a mapping"),
    "text as host vars": ("all: {children: {x: {hosts: {h1: text}}}}", "must be a mapping"),
    "an unknown kind": ("all: {children: {x: {kind: region}}}", "unknown kind 'region'"),
    "a bare strategy": ("{all: {}, variables: {p: append}}", "variable 'p' must be a mapping"),
    "a numeric host name": ("all: {children: {x: {hosts: {10: {}}}}}", "quote a number"),
    "a dotted host name": ("all: {children: {x: {hosts: {web.example.com: {}}}}}", "invalid node name"),
    "a date": ("all: {vars: {day: 2026-01-01}}", "day at all: not a JSON value"),
    "not a number": ("all: {vars: {n: .nan}}", "n at all: not a JSON value"),
    "no root": ("web: {}", "top-level 'all' is required"),
}


@pytest.mark.parametrize("slip", SLIPS)
def test_import_refuses_with_a_reason(server, editor, tmp_path, slip):
    text, message = SLIPS[slip]
    revision = editor.revision
    path = tmp_path / "tree.yml"
    path.write_text(text)
    out = server.ais("import", str(path), ok=False)
    assert out.returncode == 1 and message in out.stderr and "Traceback" not in out.stderr, out.stderr
    if slip not in ("a date", "not a number", "a numeric host name"):  # not expressible in JSON
        import yaml

        r = editor.send("POST", "/import", {"tree": yaml.safe_load(text)})
        assert r.status_code == 422 and message in r.json()["detail"], r.text
    assert editor.revision == revision


@pytest.mark.parametrize("raw", ["NaN", "-Infinity", "1e999", '"\\ud800"', '"a\\u0000b"', '{"k": ["\\u0000"]}'])
def test_values_that_are_not_storable_json(editor, raw):
    revision, node = editor.revision, editor.node_id(WEB)
    headers = {"If-Match": f'"{revision}"', "Content-Type": "application/json"}
    r = editor.http.put(f"/nodes/{node}/vars/odd", content=f'{{"value": {raw}}}', headers=headers)
    assert r.status_code == 422, r.text
    assert editor.revision == revision and "odd" not in editor.get(f"/nodes/{WEB}")["vars"]


def test_a_backslash_u0000_in_text_is_fine(editor):
    value = "a \\u0000 b"  # six ordinary characters, not a NUL
    editor.set_var(WEB, "odd", value)
    assert editor.get(f"/nodes/{WEB}")["vars"]["odd"] == value


def test_equal_in_python_is_not_equal_in_json(server, editor, tmp_path):
    """``1 == True`` in Python: writing true over 1 was "nothing to change", by every route."""
    path = tmp_path / "tree.yml"
    for old, new in ((1, True), ({"a": [0]}, {"a": [False]})):
        editor.set_var("all", "flag", old)
        assert editor.set_var("all", "flag", new)["changed"] is True
        assert json.dumps(editor.get("/nodes/all")["vars"]["flag"]) == json.dumps(new)
        editor.set_var("all", "flag", old)
        path.write_text(json.dumps({"all": {"vars": {"flag": new}}}))
        assert "1 variables set" in server.ais("import", str(path)).stdout
        assert "nothing to change" in server.ais("import", str(path)).stdout
        assert json.dumps(editor.get("/nodes/all")["vars"]["flag"]) == json.dumps(new)


def test_importing_numeric_keys_twice_changes_nothing(server, tmp_path):
    path = tmp_path / "tree.yml"
    path.write_text("all: {vars: {ports: {80: http, 443: https}}}")
    server.ais("import", str(path))
    assert "nothing to change" in server.ais("import", str(path)).stdout


def test_inventory_revision_is_the_server_s(controller, editor):
    """A stored variable of that name cannot make the render differ from the play."""
    editor.set_var("all", "inventory_revision", 777)
    current = editor.revision
    out = editor.render(host="web01")
    assert out["resolved"]["inventory_revision"] == current == controller.hostvars(controller.db)["web01"]["inventory_revision"]
    assert [p["value"] for p in out["provenance"]["inventory_revision"]] == [current]
