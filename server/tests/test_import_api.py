"""POST /import: additive, idempotent (a no-op leaves no revision), dry run."""

from __future__ import annotations

from sqlalchemy import func, select

from ais.models import AuditLog
from tests.conftest import current_rev

TREE = {
    "variables": {"queue_size": {"merge_strategy": "replace", "description": "q"}},
    "all": {"children": {"commercial": {"children": {"prod": {"children": {"dc1": {"children": {"mq": {"vars": {"queue_size": 10}, "hosts": {"mq01": {"ansible_host": "10.1.9.1"}}}}}}}}}}},
}


def _audits(session):
    return session.scalar(select(func.count()).select_from(AuditLog))


def test_dry_run_then_real_then_noop(editor, viewer, session, seeded):
    rev = current_rev(editor)
    dry = editor.post("/api/v1/import", json={"tree": TREE, "dry_run": True})  # no If-Match needed
    assert dry.status_code == 200
    body = dry.json()
    found = body.pop("impact")
    assert body == {"revision": rev, "changed": True, "dry_run": True, "nodes_created": 2, "variables_set": 2, "definitions": ["queue_size"], "tags": [], "profiles": [], "attachments": 0, "warnings": [], "warnings_total": 0}
    assert (found["total"], found["added"], found["hosts"][0]["host"], found["hosts"][0]["status"]) == (1, 1, "mq01", "added")
    assert current_rev(editor) == rev and viewer.get("/api/v1/nodes/all.commercial.prod.dc1.mq").status_code == 404
    real = editor.post("/api/v1/import", json={"tree": TREE}, if_match=rev)
    new = real.json()["revision"]
    assert real.status_code == 201 and new == rev + 1  # the dry run took no sequence value, on PostgreSQL either and real.json() == {**body, "revision": new, "dry_run": False}
    before = _audits(session)
    again = editor.post("/api/v1/import", json={"tree": TREE}, if_match=new)
    assert again.status_code == 200
    assert again.json() == {"revision": new, "changed": False, "dry_run": False, "nodes_created": 0, "variables_set": 0, "definitions": [], "tags": [], "profiles": [], "attachments": 0, "warnings": [], "warnings_total": 0}
    assert current_rev(editor) == new and _audits(session) == before
    assert editor.post("/api/v1/import", json={"tree": TREE, "dry_run": True}).json()["changed"] is False


def test_import_refusals(editor, seeded):
    rev = current_rev(editor)
    assert editor.post("/api/v1/import", json={"tree": {"nope": {}}}, if_match=rev).status_code == 422
    bad_kind = {"all": {"children": {"commercial": {"kind": "tier"}}}}  # exists as business
    assert editor.post("/api/v1/import", json={"tree": bad_kind}, if_match=rev).status_code == 422
    bad_strategy = {"variables": {"x": {"merge_strategy": "zip"}}, "all": {}}
    assert editor.post("/api/v1/import", json={"tree": bad_strategy}, if_match=rev).status_code == 422
    assert current_rev(editor) == rev


def test_reimport_rejects_a_different_root_kind(editor, viewer, session, seeded):
    rev = current_rev(editor)
    audits = _audits(session)
    root = viewer.get("/api/v1/nodes/all").json()
    tree = {"all": {"kind": "group", "meta": {"asset_id": "0007"}}}

    for dry_run in (True, False):
        refused = editor.post("/api/v1/import", json={"tree": tree, "dry_run": dry_run}, if_match=rev)
        assert refused.status_code == 422
        assert "root" in refused.json()["detail"]
        assert current_rev(editor) == rev and _audits(session) == audits
        assert viewer.get("/api/v1/nodes/all").json()["meta"] == root["meta"]


def test_reimport_names_and_metadata_are_previewed_and_revertible(editor, viewer, seeded):
    def put(fields, rev, *, dry=False):
        tree = {"all": {"children": {"example-tools": {"kind": "group", **fields}}}}
        return editor.post("/api/v1/import", json={"tree": tree, "dry_run": dry}, if_match=rev)

    def exported():
        return viewer.get("/api/v1/tree").json()["all"]["children"]["example-tools"]

    original = {"inventory_name": "sample_before", "meta": {"asset_id": "0007"}, "hosts": {"example-01": {}}}
    result = put(original, current_rev(editor))
    assert result.status_code == 201
    rev = result.json()["revision"]
    before = exported()
    edited = {"inventory_name": "sample_after", "meta": {"asset_id": "0012"}}

    preview = put(edited, rev, dry=True)
    assert preview.status_code == 200
    assert preview.json()["changed"] and preview.json()["nodes_updated"] == ["all.example-tools"]
    assert preview.json()["impact"]["hosts"][0]["host"] == "example-01"
    assert exported() == before
    actual = put(edited, rev)
    assert actual.status_code == 201
    rev = actual.json()["revision"]
    assert exported() == {**before, **edited}
    assert put(edited, rev).json()["changed"] is False

    refused = put({"kind": "business", **original}, rev)
    assert refused.status_code == 422 and "not business" in refused.json()["detail"]
    assert exported() == {**before, **edited}

    revert = editor.post(f"/api/v1/revisions/{rev}/revert", json={}, if_match=rev)
    assert revert.status_code == 201
    assert exported() == before


def test_reimport_omits_fields_or_explicitly_clears_them(editor, viewer, seeded):
    def upload(fields):
        tree = {"all": {"children": {"example-tools": {"kind": "group", **fields}}}}
        return editor.post("/api/v1/import", json={"tree": tree}, if_match=current_rev(editor))

    assert upload({"inventory_name": "sample_name", "meta": {"asset_id": "007"}}).status_code == 201
    assert upload({}).json()["changed"] is False
    assert upload({"inventory_name": None, "meta": {}}).status_code == 201
    assert viewer.get("/api/v1/tree").json()["all"]["children"]["example-tools"] == {"kind": "group"}


def test_reimport_preserves_json_metadata_types(editor, viewer, seeded):
    def upload(meta):
        tree = {"all": {"children": {"example-tools": {"kind": "group", "meta": meta}}}}
        return editor.post("/api/v1/import", json={"tree": tree}, if_match=current_rev(editor))

    assert upload({"checked": 0}).status_code == 201
    changed = upload({"checked": False})
    assert changed.status_code == 201
    assert viewer.get("/api/v1/tree").json()["all"]["children"]["example-tools"]["meta"]["checked"] is False
    rev = changed.json()["revision"]
    assert editor.post(f"/api/v1/revisions/{rev}/revert", json={}, if_match=rev).status_code == 201
    assert type(viewer.get("/api/v1/tree").json()["all"]["children"]["example-tools"]["meta"]["checked"]) is int
