"""Who may do what, for every route the server has."""

from __future__ import annotations

import httpx
import pytest

from conftest import Api

OPEN = {("post", "/api/v1/auth/login"), ("get", "/api/v1/auth/oidc/login"), ("get", "/api/v1/auth/oidc/callback"), ("get", "/healthz"), ("get", "/readyz")}
ANY_ROLE = {("post", "/api/v1/auth/logout"), ("put", "/api/v1/auth/me/look"), ("post", "/api/v1/tokens"), ("delete", "/api/v1/tokens/{token_id}"), ("post", "/api/v1/render")}


def _routes(server):
    paths = httpx.get(f"{server.url}/openapi.json").json()["paths"]
    return sorted((m, p) for p, methods in paths.items() for m in methods)


def _call(server, method, path, token):
    for name in ("node_id", "token_id", "user_id", "revision_id", "revision"):
        path = path.replace("{%s}" % name, "999999")
    path = path.replace("{ref}", "all.nowhere").replace("{change}", "NONE-1")
    path = path.replace("{name}", "nothing").replace("{key}", "nothing")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.request(method, server.url + path, headers=headers, json={} if method in ("post", "put", "patch") else None).status_code


def test_every_route_needs_a_token(server):
    """A route added later without a principal fails here."""
    routes = _routes(server)
    assert len(routes) > 45
    for method, path in routes:
        if (method, path) not in OPEN:
            assert _call(server, method, path, None) == 401, (method, path)
            assert _call(server, method, path, "ais_wrong-token") == 401, (method, path)


def test_roles_on_every_route(server, viewer, editor):
    for method, path in _routes(server):
        if (method, path) in OPEN | ANY_ROLE:
            continue
        admin_only = path.startswith(("/api/v1/users", "/api/v1/system"))
        editor_only = method != "get" or path == "/api/v1/audit"
        assert (_call(server, method, path, viewer.token) == 403) is (admin_only or editor_only), (method, path)
        assert (_call(server, method, path, editor.token) == 403) is admin_only, (method, path)


def test_a_capped_token_and_an_expired_one(server, viewer):
    capped = Api(server.url, server.token("editor", "--role", "viewer"))
    assert capped.send("PUT", "/tags/nope", {}).status_code == 403
    server.ais("token", "create", "--user", "viewer@example.com", "--expires-days", "1")
    expired = server.token("viewer", "--expires-days", "-1")
    assert httpx.get(f"{server.url}/api/v1/export", headers={"Authorization": f"Bearer {expired}"}).status_code == 401


@pytest.mark.parametrize("template", ["{{ lookup('pipe', 'id') }}", "{{ query('file', '/etc/passwd') }}", "{{ '/etc/passwd' is file }}", "{{ '$HOME' | expandvars }}"])
def test_a_viewer_cannot_make_the_server_run_things(viewer, template):
    out = viewer.render(path="all", overrides={"x": template})
    assert "x" not in out["rendered"] and "does not run in the server render" in out["errors"]["x"]["message"]
