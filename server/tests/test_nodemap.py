"""``GET /api/v1/nodes/{ref}/map``: one node and a page of its children with counts."""

from __future__ import annotations

from tests.conftest import current_rev


def _map(client, ref, **params):
    r = client.get(f"/api/v1/nodes/{ref}/map", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_counts_match_the_whole_node_list(viewer, seeded):
    rows = viewer.get("/api/v1/nodes").json()
    for n in rows:
        body = _map(viewer, n["path"])
        assert body["node"]["id"] == n["id"]
        for shown in [body["node"], *body["children"]]:
            below = [m for m in rows if m["path"].startswith(shown["path"] + ".")]
            hosts = sum(m["kind"] == "host" for m in below)
            own = viewer.get(f"/api/v1/nodes/{shown['id']}").json()
            assert shown["counts"] == {
                "children": sum(m["parent_id"] == shown["id"] for m in rows),
                "groups": len(below) - hosts,
                "hosts": hosts,
                "vars": len(own["vars"]),
                "profiles": len(own["profiles"]),
            }, shown["path"]


def test_groups_come_first_and_pages_cover_every_child_once(viewer, seeded):
    ref = "all.federal.prod.dc2.web"  # a group and a host as direct children
    body = _map(viewer, ref)
    assert [c["name"] for c in body["children"]] == ["edge", "fed-web01"]
    assert body["revision"] == current_rev(viewer)
    first, second = _map(viewer, ref, limit=1), _map(viewer, ref, limit=1, offset=1)
    assert [c["name"] for c in first["children"] + second["children"]] == ["edge", "fed-web01"]
    # counts are of the whole node, not of the page
    assert first["node"]["counts"] == second["node"]["counts"] == body["node"]["counts"]
    assert _map(viewer, ref, offset=2)["children"] == []


def test_deleted_nodes_and_values_do_not_count(viewer, editor, seeded):
    before = _map(viewer, "all")["node"]["counts"]
    prod = viewer.get("/api/v1/nodes/all.commercial.prod").json()
    assert editor.delete(f"/api/v1/nodes/{prod['id']}/vars/log_level", if_match=current_rev(viewer)).status_code == 200
    commercial = {c["name"]: c for c in _map(viewer, "all.commercial")["children"]}
    assert commercial["prod"]["counts"]["vars"] == len(prod["vars"]) - 1
    r = editor.delete(f"/api/v1/nodes/{prod['id']}", params={"recursive": True}, if_match=current_rev(viewer))
    assert r.status_code == 200, r.text
    after = _map(viewer, "all")["node"]["counts"]
    assert after["hosts"] == before["hosts"] - r.json()["hosts"]
    assert after["hosts"] + after["groups"] == before["hosts"] + before["groups"] - r.json()["nodes"]
    assert viewer.get(f"/api/v1/nodes/{prod['id']}/map").status_code == 404
    assert viewer.get("/api/v1/nodes/all.commercial.prod/map").status_code == 404


def test_limit_is_bounded_and_a_token_is_needed(anon, viewer, seeded):
    assert viewer.get("/api/v1/nodes/all/map", params={"limit": 201}).status_code == 422
    assert viewer.get("/api/v1/nodes/all/map", params={"limit": 0}).status_code == 422
    assert anon.get("/api/v1/nodes/all/map").status_code == 401
