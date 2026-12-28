"""The API document, Swagger, and node references by path. That answers match the document is
checked everywhere: ``conftest.AuthClient`` does it for every request of every test."""

from __future__ import annotations

import pytest

from ais.api import app
from ais.apimodels import MAX_ID
from ais.openapi import TAGS

PROD = "all.commercial.prod"


@pytest.fixture()
def rev(editor, seeded):
    return lambda: editor.get("/api/v1/revisions", params={"limit": 1}).json()[0]["id"]


def _operations():
    return [(m, p, o) for p, methods in app.openapi()["paths"].items() for m, o in methods.items()]


def test_every_operation_describes_itself():
    """A route added without ``openapi.op`` fails here."""
    sections = {name for name, _ in TAGS}
    ids = [o["operationId"] for _, _, o in _operations()]
    assert len(ids) == len(set(ids))
    for method, path, o in _operations():
        assert len(o["tags"]) == 1 and o["tags"][0] in sections, (method, path)
        assert "_api_v1_" not in o["operationId"], (method, path)
        ok = {s: r for s, r in o["responses"].items() if s in ("200", "201")}
        for r in ok.values():
            assert r["content"]["application/json"]["schema"] or path == "/api/v1/auth/oidc/login", (method, path)
        if method != "get" and any(p["name"] == "If-Match" for p in o.get("parameters", [])):
            assert {"401", "403", "409", "428"} <= o["responses"].keys(), (method, path)
            assert any(p["name"] == "X-AIS-Change" for p in o["parameters"]), (method, path)


def test_nodes_are_named_by_path_or_id(editor, rev):
    node = editor.get(f"/api/v1/nodes/{PROD}").json()
    for ref in (PROD, node["id"]):
        base = f"/api/v1/nodes/{ref}"
        assert [c["name"] for c in editor.get(f"{base}/children").json()] == ["dc1"]
        assert editor.put(f"{base}/vars/by_ref", json={"value": ref}, if_match=rev()).json()["node_id"] == node["id"]
        assert editor.get(f"{base}/vars/by_ref").json()["value"] == ref
        assert editor.delete(f"{base}/vars/by_ref", if_match=rev()).status_code == 200
        assert editor.patch(base, json={"meta": {"ref": ref}}, if_match=rev()).json()["node"]["meta"] == {"ref": ref}
        assert editor.put(f"{base}/profiles/web-baseline", json={}, if_match=rev()).json()["profiles"] == ["web-baseline"]
        assert editor.delete(f"{base}/profiles/web-baseline", if_match=rev()).json()["profiles"] == []
        assert editor.put(f"{base}/profiles", json={"profiles": []}, if_match=rev()).json()["changed"] is False
    moved = editor.post(f"/api/v1/nodes/{PROD}/move", json={"name": "live"}, if_match=rev()).json()
    assert moved["node"]["path"] == "all.commercial.live"
    assert editor.get(f"/api/v1/nodes/{PROD}/children").status_code == 404
    assert editor.delete("/api/v1/nodes/all.commercial.live", params={"recursive": True}, if_match=rev()).json()["deleted"][0] == "all.commercial.live"


@pytest.mark.parametrize("ref", [MAX_ID, MAX_ID + 1, 2**63 - 1, 10**30, "0", "²", "all.nowhere"])
def test_a_node_that_cannot_exist_is_a_404(editor, rev, ref):
    assert editor.get(f"/api/v1/nodes/{ref}").status_code == 404
    assert editor.get(f"/api/v1/nodes/{ref}/map").status_code == 404
    assert editor.get("/api/v1/audit", params={"node": ref}).status_code == 404
    assert editor.delete(f"/api/v1/nodes/{ref}", if_match=rev()).status_code == 404


@pytest.mark.parametrize("big", [MAX_ID + 1, -(10**30)])
def test_a_revision_beyond_the_database_is_refused(admin, seeded, big):
    for path in ("export", "tree", "nodes", "vars?key=x", "profiles/web-baseline", "audit"):
        assert admin.get(f"/api/v1/{path}", params={"revision": big} if "?" not in path else None).status_code in (200, 422), path
        assert admin.get(f"/api/v1/{path}{'&' if '?' in path else '?'}revision={big}").status_code == 422, path
    assert admin.get(f"/api/v1/hosts/web01/snapshots/{big}").status_code == 422
    assert admin.get(f"/api/v1/diff?host=web01&from=1&to={big}").status_code == 422
    assert admin.post("/api/v1/render", json={"host": "web01", "revision": big}).status_code == 422
    assert admin.post(f"/api/v1/revisions/{big}/revert", json={}, if_match=1).status_code == 422
    assert admin.delete(f"/api/v1/tokens/{big}").status_code == 422
    assert admin.patch(f"/api/v1/users/{big}", json={}).status_code == 422
    assert admin.get(f"/api/v1/revisions?before={big}").status_code == 422
    assert admin.put(f"/api/v1/nodes/{PROD}/vars/x", json={"value": 1}, if_match=MAX_ID + 1).status_code == 409


def test_a_patch_that_changes_nothing_makes_no_revision(editor, rev):
    url = f"/api/v1/nodes/{PROD}"
    assert editor.patch(url, json={"meta": {"rack": 7}, "inventory_name": "production"}, if_match=rev()).json()["changed"] is True
    before = rev()
    rows = len(editor.get("/api/v1/audit").json())
    for body in ({"meta": {"rack": 7}}, {"inventory_name": "production"}, {}):
        answer = editor.patch(url, json=body).json()
        assert (answer["changed"], answer["revision"]) == (False, before)
        assert answer["node"]["inventory_name"] == "production"
    assert editor.patch(url, params={"dry_run": True}, json={}).json()["impact"]["total"] == 0
    assert (rev(), len(editor.get("/api/v1/audit").json())) == (before, rows)
    assert editor.patch(url, json={"meta": {"rack": True}}, if_match=before).json()["changed"] is True
    assert editor.patch(url, json={"clear_inventory_name": True}).status_code == 428
    assert editor.patch(url, json={"clear_inventory_name": True}, if_match=rev()).json()["node"]["inventory_name"] is None


def test_swagger_uses_the_built_files_and_falls_back(anon, tmp_path, monkeypatch):
    (tmp_path / "assets").mkdir()
    monkeypatch.setenv("AIS_WEB_DIR", str(tmp_path))
    assert 'src="https://cdn.jsdelivr.net/' in anon.get("/docs").text
    for name in ("swagger-ui-bundle-9.9.9.js", "swagger-ui-9.9.9.css", "swagger-ui-LICENSE.txt"):
        (tmp_path / "assets" / name).write_text("x")
    page = anon.get("/docs").text
    assert 'src="/assets/swagger-ui-bundle-9.9.9.js"' in page and 'href="/assets/swagger-ui-9.9.9.css"' in page
    assert "https://" not in page
    assert anon.get("/openapi.json").status_code == 200
