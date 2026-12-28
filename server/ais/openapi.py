"""The OpenAPI document (``/openapi.json``) and the Swagger page (``/docs``).

A route describes itself with ``op``: an operation id, a one-line summary, its section and the
model of its answer (``ais.apimodels``). What every route of a kind has in common is added here
from the document itself, so a new route cannot forget it: the errors it can answer, the change
id header of writes, and the ``ETag`` a write returns.

Swagger's script and style sheet come with the built web UI (``web/vite.config.ts`` copies them
into the assets), so the page works without internet access. Only a server without a UI build
falls back to FastAPI's CDN. ``/docs`` is open like the UI's own files: it holds no data, and
every request it sends needs a token.
"""

from __future__ import annotations

import json
import pathlib
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from pydantic.json_schema import models_json_schema

from ais import audit
from ais.apimodels import Error

TAGS = [
    ("Sign in", "Log in, see who you are, and manage API tokens and users."),
    ("Nodes", "The tree: groups and hosts. A `ref` is a node's path (`all.commercial.prod`) or its id."),
    ("Variables", "Values set on a node, and definitions that say how a variable merges and what it may hold."),
    ("Search", "Where a variable is set, and which hosts end up with which value."),
    ("Profiles", "Named bundles of variables, attached to groups."),
    ("Tags", "Named sets of groups and hosts, to target in a play. They carry no variables."),
    ("Render and export", "What Ansible sees: one host, or the whole inventory."),
    ("Bulk changes", "Many changes in one revision, tree import, and moving repeated values up the tree."),
    ("History", "Revisions, the audit log, host snapshots and undo."),
    ("System", "Whether the server and its database are well. Not about the hosts in the inventory."),
]

DESCRIPTION = """
The database behind your Ansible inventory. The web UI, the Ansible collection and `plugin.py` use this same API.

**Sign in.** Every call needs `Authorization: Bearer <token>`. Opened from the web UI, this page uses your
session. Otherwise press **Authorize** and paste a token: from the UI's Tokens page, `ais token create`, or
`POST /api/v1/auth/login`. Viewers read, editors write, admins manage users.

**Writing.** Send the revision your change is based on as `If-Match`, for example `"12"`. Read it from
`GET /api/v1/revisions?limit=1`; every write answers the next one. If someone wrote in between you get 409 and
nothing changes: read again and retry.

**Preview.** Every inventory write takes `dry_run`: it runs all checks, answers `impact` (what would change on
which hosts) and writes nothing. **Execute on this page is real**, so try `dry_run` first.

**Many changes.** `POST /api/v1/batch` applies up to 1,000 at once, all or nothing, as one revision.

**Undo.** Each write is one revision that can be reverted. Send `X-AIS-Change: SRE-1234` on several writes to
revert them together.
"""


def op(operation_id: str, summary: str, tag: str, model: Any = None, *, ok: tuple[int, ...] = (200,), errors: tuple[int, ...] = ()) -> dict[str, Any]:
    """Arguments for a route decorator. ``model`` describes the answer for every status in
    ``ok``; it is documentation only and does not filter or validate what the route returns.
    ``errors``: statuses only this route has (the common ones are added by ``build``)."""
    responses: dict[int | str, Any] = {}
    if model is not None:
        words = {200: "OK", 201: "Created"}
        responses.update({status: {"model": model, "description": words[status]} for status in ok})
    responses.update({status: {"model": Error, "description": _ERRORS[str(status)]} for status in errors})
    return {"operation_id": operation_id, "summary": summary, "tags": [tag], "responses": responses}


_ERRORS = {
    "400": "`If-Match` or `X-AIS-Change` is malformed",
    "401": "No token, or an invalid, expired or revoked one",
    "403": "The token's role is too low",
    "404": "Something the request names does not exist",
    "409": "Refused because of what is there: the revision is stale, a name is taken, or the write needs a confirmation",
    "422": "The request is invalid, or a value breaks a rule such as its definition's schema",
    "428": "`If-Match` is missing",
    "429": "Too many failed logins; `Retry-After` says when to try again",
    "501": "Single sign-on is not configured",
    "503": "The database does not answer",
}

_CHANGE = {
    "name": "X-AIS-Change",
    "in": "header",
    "required": False,
    "schema": {"type": "string", "pattern": audit.CHANGE_RE.pattern, "maxLength": 64, "title": "X-AIS-Change"},
    "description": f"Change id, such as SRE-1234, to find or revert this write with others: {audit.CHANGE_RULE}",
}


def _only_refs(schema: Any) -> Any:
    """A route's ``dict`` annotation and its documented model are merged into one schema; where a
    ``$ref`` is, it says everything."""
    if isinstance(schema, list):
        return [_only_refs(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    if "$ref" in schema:
        return {"$ref": schema["$ref"]}
    out = {k: _only_refs(v) for k, v in schema.items()}
    if "items" in out:
        out.pop("additionalProperties", None)
    return out


def _errors_of(operation: dict[str, Any]) -> list[str]:
    params = operation.get("parameters", [])
    named = {p["name"] for p in params}
    codes = ["400"]  # a malformed X-AIS-Change is refused on any route
    if operation.get("security"):
        codes += ["401", "403"]
    if "requestBody" in operation or named & {"revision", "subtree", "node", "host", "target"} or any(p["in"] == "path" for p in params):
        codes.append("404")
    if "If-Match" in named:
        codes += ["409", "428"]
    if params or "requestBody" in operation:
        codes.append("422")
    return codes


def build(app: FastAPI) -> dict[str, Any]:
    doc = get_openapi(
        title=app.title,
        version=app.version,
        description=DESCRIPTION.strip(),
        routes=app.routes,
        tags=[{"name": name, "description": text} for name, text in TAGS],
    )
    _, extra = models_json_schema([(Error, "serialization")], ref_template="#/components/schemas/{model}")
    schemas = doc["components"]["schemas"]
    for unused in ("HTTPValidationError", "ValidationError"):  # FastAPI's 422; ours is Error
        schemas.pop(unused, None)
    schemas.update(extra["$defs"])
    doc["components"]["securitySchemes"]["HTTPBearer"]["description"] = "A token (`ais_…`) from the Tokens page, `ais token create` or the login call"

    for path in ("/api/v1/export", "/api/v1/tree"):
        operation = doc["paths"][path]["get"]
        operation["parameters"].append({"name": "If-None-Match", "in": "header", "required": False, "schema": {"type": "string"}, "description": "The `ETag` of an earlier answer: 304 without a body when nothing changed"})
        operation["responses"]["200"]["headers"] = {"ETag": {"description": "For `If-None-Match`", "schema": {"type": "string"}}}
        operation["responses"]["304"] = {"description": "Unchanged since the `If-None-Match` answer"}
    doc["paths"]["/api/v1/tree"]["get"]["responses"]["200"]["content"]["application/yaml"] = {"schema": {"type": "string"}}

    for methods in doc["paths"].values():
        for operation in methods.values():
            responses = operation["responses"]
            responses.pop("422", None)
            writes = any(p["name"] == "If-Match" for p in operation.get("parameters", []))
            for status, response in responses.items():
                for content in response.get("content", {}).values():
                    if "schema" in content:
                        content["schema"] = _only_refs(content["schema"])
                if writes and status in ("200", "201"):
                    response["headers"] = {"ETag": {"description": "The revision now, quoted: the next `If-Match`", "schema": {"type": "string"}}}
            for code in _errors_of(operation):
                responses.setdefault(code, {"description": _ERRORS[code], "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}})
            operation["responses"] = dict(sorted(responses.items()))
            if writes:
                operation["parameters"].append(_CHANGE)
    return doc


def install(app: FastAPI) -> None:
    def cached() -> dict[str, Any]:
        if not app.openapi_schema:
            app.openapi_schema = build(app)
        return app.openapi_schema

    app.openapi = cached  # type: ignore[method-assign]


# -------------------------------------------------------------------- swagger

_CDN = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/"


def _asset(assets: dict[str, pathlib.Path], prefix: str, suffix: str, fallback: str) -> str:
    name = next((n for n in sorted(assets) if n.startswith(prefix) and n.endswith(suffix)), None)
    return f"/assets/{name}" if name else _CDN + fallback


def swagger_page(title: str, assets: dict[str, pathlib.Path]) -> str:
    """Swagger UI. In a tab where the web UI is signed in it takes over that session; it never
    stores a token itself."""
    js = _asset(assets, "swagger-ui-bundle-", ".js", "swagger-ui-bundle.js")
    css = _asset(assets, "swagger-ui-", ".css", "swagger-ui.css")
    config = {"url": "/openapi.json", "dom_id": "#swagger-ui", "deepLinking": True, "docExpansion": "none", "filter": True, "displayOperationId": False, "defaultModelsExpandDepth": -1}
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<title>{title} API</title>
<link rel="stylesheet" href="{css}">
<style>.back {{ font: 14px sans-serif; padding: 8px 20px; }}</style>
</head>
<body>
<nav class="back"><a href="/">Back to the inventory</a></nav>
<div id="swagger-ui"></div>
<script src="{js}"></script>
<script>
const ui = SwaggerUIBundle({{
  ...{json.dumps(config)},
  presets: [SwaggerUIBundle.presets.apis],
  onComplete: () => {{
    let session = null;
    try {{ session = JSON.parse(sessionStorage.getItem("ais.session")); }} catch {{ /* not signed in here */ }}
    if (session && session.token) ui.preauthorizeApiKey("HTTPBearer", session.token);
  }},
}});
</script>
</body>
</html>
"""
