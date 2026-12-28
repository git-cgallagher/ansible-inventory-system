"""FastAPI application.

Every ``/api/v1`` route needs a bearer token (``ais.auth``); reads need ``viewer``,
writes ``editor`` (``ais.api_write``), user management ``admin`` (``ais.api_auth``).
``/healthz`` and ``/readyz`` are open. The web UI (``web/``, built into ``ais/static``) is served at ``/``
and ``/assets/…``: static files only, no data, so they need no token; every call the UI
makes goes to ``/api/v1`` with the bearer like any other client.
"""

from __future__ import annotations

import datetime as dt
import enum
import hashlib
import json
import logging
import os
import pathlib
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ais import __version__
from ais import apimodels as m
from ais import api_auth, api_batch, api_consolidate, api_profiles, api_revert, api_tags, api_write, audit, health, impact, keycheck, nodemap, nodesearch, oidc, openapi, profiles, varsearch
from ais.apimodels import MAX_ID, RowId
from ais.auth import Principal, require
from ais.db import DbSession, get_engine, init_db
from ais.importer import ImportError_, import_tree_report
from ais.locking import check_precondition, etag
from ais.models import AuditKey, AuditLog, Node, NodeKind, Revision, Role, VariableDefinition
from ais.openapi import op
from ais.render import MOCK_HOSTNAME, render_templates
from ais.resolver import GROUP_SEP, build_export, current_revision, host_path, key_error_message, load_chain, load_snapshot, resolve
from ais import snapshots
from ais.snapshots import diff, get_snapshot, list_snapshots
from ais.tree import TreeExportError, dump_yaml, export_tree


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    init_db()
    if snapshots.enabled():
        snapshots.worker.start()  # catches up at once, then after every write
    try:
        yield
    finally:
        snapshots.worker.stop()


app = FastAPI(title="Ansible Inventory System", version=__version__, lifespan=_lifespan, docs_url=None)  # /docs: swagger_ui
openapi.install(app)
if oidc.configured():  # the OIDC login flow keeps its state in a signed cookie
    from starlette.middleware.sessions import SessionMiddleware

    app.add_middleware(SessionMiddleware, secret_key=os.environ["AIS_SECRET_KEY"], https_only=os.environ.get("AIS_COOKIE_SECURE", "1") == "1")
app.add_middleware(audit.RequestIdMiddleware)
app.include_router(api_auth.router)
app.include_router(api_write.router)
app.include_router(api_batch.router)
app.include_router(api_tags.router)
app.include_router(api_profiles.router)
app.include_router(api_revert.router)
app.include_router(api_consolidate.router)
app.include_router(oidc.router)

viewer = Depends(require(Role.viewer))
editor = Depends(require(Role.editor))
admin = Depends(require(Role.admin))

log = logging.getLogger(__name__)


class RenderRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"host": "web01"}, {"path": "all.commercial.prod.dc1.web", "overrides": {"timezone": "UTC"}}]})

    host: str | None = None
    path: str | None = Field(default=None, description="Mock host position, e.g. all.commercial.prod.dc1.web")
    overrides: dict[str, Any] | None = None
    facts: dict[str, Any] | None = Field(default=None, description="Mock facts (keys with or without the ansible_ prefix)")
    revision: RowId | None = None
    group_separator: str = GROUP_SEP
    template: bool = Field(default=True, description="Also evaluate Jinja (rendered + errors)")
    mock_hostname: str = MOCK_HOSTNAME


class ImportRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"examples": [{"tree": {"all": {"children": {"commercial": {"vars": {"timezone": "UTC", "ntp_servers": ["192.0.2.1"]}}}}}, "dry_run": True}]}
    )

    tree: dict[str, Any]
    message: str | None = None
    dry_run: bool = Field(default=False, description="Run the import and roll it back: report what it would change (counts and `impact`), write nothing")


@app.get("/healthz", **op("get_health", "Is the server up (no token needed)", "System", m.Health))
def healthz() -> dict[str, Any]:
    # ``oidc`` tells the login page whether to offer single sign-on.
    return {"status": "ok", "version": __version__, "oidc": oidc.configured()}


@app.get("/readyz", **op("get_readiness", "Can the server do its work: does the database answer (no token needed)", "System", m.Ready, errors=(503,)))
def readyz() -> dict[str, Any]:
    """For monitors and container health checks. `/healthz` only says that the process runs."""
    try:
        health.ready(get_engine())
    except SQLAlchemyError as exc:
        # The reason names the database's address and user: it goes to the log, not to anyone who asks.
        log.warning("not ready: %s", exc)
        raise HTTPException(503, "the database does not answer") from None
    return {"status": "ok"}


@app.get("/api/v1/system/health", **op("get_system_health", "Uptime, CPU, memory, database size and history of the server", "System", m.SystemHealth))
def system_health(principal: Principal = admin, session: Session = DbSession) -> dict[str, Any]:
    """The state of the server and its database, read now; not of the hosts in the inventory.
    When the database is down no token can be checked, so this fails too: ask `/readyz`."""
    return {"version": __version__, **health.report(session)}


# --------------------------------------------------------------------- export


def _check_revision(session: Session, revision: RowId | None) -> None:
    if revision is not None and session.get(Revision, revision) is None:
        raise HTTPException(404, f"revision {revision} does not exist")


def export_etag(revision: int, subtree: str | None, sep: str, emit_tags: bool) -> str:
    """Revision plus a digest of the parameters the export varies by."""
    params = hashlib.sha256(f"{subtree or ''}|{sep}|{int(emit_tags)}".encode()).hexdigest()[:8]
    return f'"{revision}.{params}"'


@app.get("/api/v1/export", **op("export_inventory", "The whole inventory, as the Ansible plugin reads it", "Render and export", m.Export))
def export(
    request: Request,
    revision: RowId | None = None,
    subtree: str | None = None,
    group_separator: str = Query(GROUP_SEP, max_length=4),
    emit_tags: bool = True,
    principal: Principal = viewer,
    session: Session = DbSession,
) -> Any:
    _check_revision(session, revision)
    rev = revision if revision is not None else current_revision(session)
    tag = export_etag(rev, subtree, group_separator, emit_tags)
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={"ETag": tag})
    try:
        snap = load_snapshot(session, rev, subtree)
        data = build_export(snap, sep=group_separator, emit_tags=emit_tags)
    except KeyError as exc:
        raise HTTPException(404, key_error_message(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    # Serialized here: the export is plain JSON already, and FastAPI's jsonable_encoder
    # walks it in Python (0.7 s of a 3.5 s export at 100k hosts, docs/scale.md).
    return Response(json.dumps(data, separators=(",", ":")), media_type="application/json", headers={"ETag": tag})


@app.get("/api/v1/tree", **op("export_tree", "The tree in the import format, for backups and clones", "Render and export", m.Vars))
def tree(
    request: Request,
    revision: RowId | None = None,
    subtree: str | None = None,
    as_path: str | None = Query(None, alias="as", description="Re-root the subtree at this path (a clone), e.g. all.commercial.prod.dc9"),
    ancestor_vars: bool = Query(False, description="Also export the ancestors' own variables (a self-contained subtree)"),
    hosts: bool = Query(True, description="false leaves the hosts out (a clone inside one inventory)"),
    fmt: str = Query("json", alias="format", pattern="^(json|yaml)$"),
    principal: Principal = viewer,
    session: Session = DbSession,
) -> Any:
    """The tree, or one subtree, in the import format (``POST /import``'s ``tree``, ``ais
    import``'s file) as of ``revision``: nodes with their kinds and own variables, the
    definitions those variables use, and tag memberships. Importing it reproduces what was
    exported, which makes backup, restore and cloning one call each (``ais.tree``)."""
    _check_revision(session, revision)
    rev = revision if revision is not None else current_revision(session)
    params = f"{subtree or ''}|{as_path or ''}|{int(ancestor_vars)}|{int(hosts)}|{fmt}"
    tag = f'"{rev}.{hashlib.sha256(params.encode()).hexdigest()[:8]}"'
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={"ETag": tag})
    try:
        data = export_tree(session, rev, subtree, as_path=as_path, ancestor_vars=ancestor_vars, hosts=hosts)
    except KeyError as exc:
        raise HTTPException(404, f"{key_error_message(exc)} at revision {rev}") from exc
    except TreeExportError as exc:
        raise HTTPException(422, str(exc)) from exc
    headers = {"ETag": tag, "X-AIS-Revision": str(rev)}
    if fmt == "yaml":
        return Response(dump_yaml(data), media_type="application/yaml", headers=headers)
    return Response(json.dumps(data, separators=(",", ":")), media_type="application/json", headers=headers)


# --------------------------------------------------------------------- render


@app.post("/api/v1/render", **op("render", "What one host gets, and where each value comes from", "Render and export", m.Rendered))
def render(req: RenderRequest, principal: Principal = viewer, session: Session = DbSession) -> dict[str, Any]:
    if not (req.host or req.path):
        raise HTTPException(422, "host or path is required")
    _check_revision(session, req.revision)
    try:
        snap = load_chain(session, req.revision, host=req.host, path=None if req.host else req.path)
        out = resolve(snap, host=req.host, path=req.path, overrides=req.overrides, sep=req.group_separator)
    except KeyError as exc:
        raise HTTPException(404, key_error_message(exc)) from exc
    # The profiles attached along the chain (issue #22), in application order, by path.
    out["profiles"] = {snap.nodes[nid].path: [name for name, _values in layers] for nid, layers in snap.profiles.items()}
    if req.template:
        hostname = req.host or req.mock_hostname
        out["rendered"], out["errors"] = render_templates(out["resolved"], facts=req.facts, hostname=hostname, group_names=out["group_names"])
    return out


# ---------------------------------------------------------------------- reads


@app.get("/api/v1/nodes", **op("list_nodes", "Find nodes, or list them all", "Nodes", list[m.NodeOut]))
def nodes(
    subtree: str | None = None,
    revision: RowId | None = None,
    q: str | None = Query(None, max_length=1500, description="Lookup: name or path, ignoring case; exact name, then name prefix, path prefix, name substring, path substring. Bounded by `limit`."),
    kind: list[NodeKind] | None = Query(None, description="Lookup: only these kinds (repeat the parameter for several)"),
    limit: int | None = Query(None, ge=1, le=nodesearch.MAX_LIMIT, description=f"Lookup: at most this many nodes (default {nodesearch.DEFAULT_LIMIT})"),
    principal: Principal = viewer,
    session: Session = DbSession,
) -> list[dict[str, Any]]:
    """Without ``q``, ``kind`` and ``limit``: every live node (or every node of ``subtree``)
    in path order, unbounded, as the plugin's callers and scripts expect. With any of them:
    the bounded lookup pickers use (``ais.nodesearch``), at most ``limit`` nodes."""
    _check_revision(session, revision)
    if q is not None or kind or limit is not None:
        found = nodesearch.search(session, q or "", kinds=kind, subtree=subtree or None, revision=revision, limit=limit or nodesearch.DEFAULT_LIMIT)
        return [api_write.node_out(n) for n in found]
    return [api_write.node_out(n) for n in nodesearch.all_nodes(session, subtree=subtree or None, revision=revision)]


@app.get("/api/v1/nodes/{ref}", **op("get_node", "Get a node with its own variables", "Nodes", m.NodeDetail))
def node(ref: api_write.NodeRef, principal: Principal = viewer, session: Session = DbSession) -> dict[str, Any]:
    """One node with its live variables, by id (any row, deleted included) or by
    path (``all.commercial.prod``, live rows only)."""
    n = api_write.find_node(session, ref)
    if n is None:
        raise HTTPException(404, f"node {ref!r} does not exist")
    out = api_write.node_out(n, api_write.live_vars(session, n.id))
    out["profiles"] = profiles.node_list(session, n.id) if n.deleted_rev is None else []
    return out


@app.get("/api/v1/nodes/{ref}/children", **op("list_children", "List a node's direct children", "Nodes", list[m.NodeOut]))
def children(
    ref: api_write.NodeRef,
    offset: int = Query(0, ge=0, description="Skip this many children (with `limit`)"),
    limit: int | None = Query(None, ge=1, le=1000, description="A page of at most this many, groups first, then hosts, each by name; default: every child, by name"),
    principal: Principal = viewer,
    session: Session = DbSession,
) -> list[dict[str, Any]]:
    """Every direct child by name, or with ``limit`` one page. A page that is not full is the
    last one."""
    parent = api_write.get_live_node(session, ref)
    if limit is not None:
        return [api_write.node_out(n) for n in nodemap.child_page(session, parent, offset=offset, limit=limit)]
    if offset:
        raise HTTPException(422, "offset needs a limit")
    rows = session.scalars(select(Node).where(Node.parent_id == parent.id, Node.deleted_rev.is_(None)).order_by(Node.name))
    return [api_write.node_out(n) for n in rows]


@app.get("/api/v1/nodes/{ref}/map", **op("get_node_map", "A node and a page of its children, with counts", "Nodes", m.NodeMap))
def node_map(
    ref: api_write.NodeRef,
    offset: int = Query(0, ge=0, description="Skip this many children (groups first, then hosts, each by name)"),
    limit: int = Query(nodemap.DEFAULT_LIMIT, ge=1, le=nodemap.MAX_LIMIT, description="At most this many children"),
    principal: Principal = viewer,
    session: Session = DbSession,
) -> dict[str, Any]:
    """A live node (id or path) and one page of its children, each with ``counts``: direct
    ``children``, ``groups`` and ``hosts`` anywhere below, ``vars`` and ``profiles`` set on the
    node itself. ``node.counts.children`` is the number of children over all pages."""
    n = api_write.get_live_node(session, ref)
    counts, page = nodemap.node_map(session, n, offset=offset, limit=limit)
    return {
        "revision": current_revision(session),
        "node": {**api_write.node_out(n), "counts": counts[n.id]},
        "children": [{**api_write.node_out(c), "counts": counts[c.id]} for c in page],
        "offset": offset,
        "limit": limit,
    }


@app.get("/api/v1/nodes/{ref}/vars/{key}", **op("get_node_variable", "Get a variable set on a node itself", "Variables", m.VarOut))
def get_var(ref: api_write.NodeRef, key: str, principal: Principal = viewer, session: Session = DbSession) -> dict[str, Any]:
    n = api_write.get_live_node(session, ref)
    values = api_write.live_vars(session, n.id)
    if key not in values:
        raise HTTPException(404, f"{key} is not set on {n.path}")
    return {"node_id": n.id, "key": key, "value": values[key]}


@app.get("/api/v1/variables", **op("list_definitions", "List variable definitions", "Variables", list[m.DefinitionOut]))
def variables(principal: Principal = viewer, session: Session = DbSession) -> list[dict[str, Any]]:
    return [api_write.definition_out(d) for d in session.scalars(select(VariableDefinition).order_by(VariableDefinition.name))]


@app.get("/api/v1/variables/{name}", **op("get_definition", "Get a variable's definition", "Variables", m.DefinitionOut))
def variable(name: str, principal: Principal = viewer, session: Session = DbSession) -> dict[str, Any]:
    d = session.get(VariableDefinition, name)
    if d is None:
        raise HTTPException(404, f"variable {name!r} is not declared")
    return api_write.definition_out(d)


# ------------------------------------------------------------- variable search

_VALUE_HELP = (
    "Only this value: JSON (550.90 is a number, \"550.90\" a string), or a plain string when it is "
    "not valid JSON. On /vars a node's own value; on /vars/hosts the whole resolved value (the fold, "
    "for merge/append strategies). With match=contains: a text to find anywhere in the value, ignoring case."
)


class Match(str, enum.Enum):
    exact = "exact"
    contains = "contains"


def _search_args(
    key: str = Query(..., min_length=1, max_length=255, description="The variable name"),
    value: str | None = Query(None, description=_VALUE_HELP),
    match: Match = Query(Match.exact, description="How `value` is compared. The name is always exact; `/vars/find` finds names by a part"),
    subtree: str | None = Query(None, description="Only this node and what is below it (plus, on /vars, the ancestors that set the key)"),
    revision: RowId | None = Query(None, description="As of this revision (default: current)"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return {"key": key, "wanted": varsearch.parse_value(value, match is Match.contains), "subtree": subtree or None, "revision": revision, "limit": limit, "offset": offset}


@app.get("/api/v1/vars", **op("find_where_set", "Which nodes set a variable", "Search", m.WhereSet))
def vars_where_set(args: dict[str, Any] = Depends(_search_args), principal: Principal = viewer, session: Session = DbSession) -> dict[str, Any]:
    """Where is a key set? The nodes that set it in their own variables, by path, with their
    values (and, for a fold strategy, the cumulative value each emits). ``ais.varsearch``."""
    _check_revision(session, args["revision"])
    try:
        return varsearch.where_set(session, args.pop("key"), **args)
    except KeyError as exc:
        raise HTTPException(404, key_error_message(exc)) from exc


@app.get("/api/v1/vars/hosts", **op("find_host_values", "Which hosts get which value of a variable", "Search", m.HostValues))
def vars_hosts(
    args: dict[str, Any] = Depends(_search_args),
    missing: bool = Query(False, description="List the hosts that do not have the variable instead (`host` and `path` only; not with `value`)"),
    principal: Principal = viewer,
    session: Session = DbSession,
) -> dict[str, Any]:
    """Which hosts have this value? Every host's resolved value of the key (as a playbook sees
    it), with the node it comes from, paged by path; counts and the value distribution cover
    the whole scope. Computed at the revision, not read from the stored snapshots."""
    _check_revision(session, args["revision"])
    if missing and args["wanted"].given:
        raise HTTPException(422, "missing=true lists hosts without the variable, so it takes no value")
    try:
        return varsearch.host_values(session, args.pop("key"), missing=missing, **args)
    except KeyError as exc:
        raise HTTPException(404, key_error_message(exc)) from exc


@app.get("/api/v1/vars/find", **op("find_variables", "Find variables by part of a name", "Search", m.FoundKeys))
def vars_find(
    q: str = Query(..., min_length=1, max_length=255, description="Part of the variable name, ignoring case"),
    value: str | None = Query(None, description="Only variables set to such a value somewhere (a node's or profile's own value, not the fold)"),
    match: Match = Query(Match.contains, description="How `value` is compared: as a text inside the value, ignoring case, or `exact` (typed JSON, as on `/vars`)"),
    subtree: str | None = Query(None, description="Only what this node, its ancestors and the nodes below it set"),
    revision: RowId | None = Query(None, description="As of this revision (default: current)"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    principal: Principal = viewer,
    session: Session = DbSession,
) -> dict[str, Any]:
    """Which variables have this text in their name? Each with how many nodes set it and its most
    common values: the variable of exactly that name first, then by name. Ask `/vars` and `/vars/hosts` about one of them."""
    _check_revision(session, revision)
    wanted = varsearch.parse_value(value, match is Match.contains)
    try:
        return varsearch.find_keys(session, q, revision, subtree=subtree or None, wanted=wanted, limit=limit, offset=offset)
    except KeyError as exc:
        raise HTTPException(404, key_error_message(exc)) from exc


@app.get("/api/v1/vars/keys", **op("list_variable_names", "Variable names in use", "Search", m.KeysInUse))
def vars_keys(
    limit: int = Query(5000, ge=1, le=5000), principal: Principal = viewer, session: Session = DbSession
) -> dict[str, Any]:
    """The variable names in use (set on a live node or in a live profile) or declared, the most
    used first: what the UI suggests while a name is typed. At the current revision."""
    return varsearch.keys_in_use(session, limit)


@app.get("/api/v1/vars/values", **op("list_variable_values", "Values in use for a variable", "Search", m.ValuesInUse))
def vars_values(
    key: str = Query(..., min_length=1, max_length=255, description="The variable name"),
    limit: int = Query(50, ge=1, le=500),
    principal: Principal = viewer,
    session: Session = DbSession,
) -> dict[str, Any]:
    """The distinct values nodes and profiles set for a key themselves, the most used first (for a
    merge/append key: the contributions, not the folds). At the current revision."""
    return varsearch.values_in_use(session, key, limit)


@app.get("/api/v1/vars/lint", **op("lint_variables", "Variable names that look like typos", "Search", m.Lint))
def vars_lint(principal: Principal = viewer, session: Session = DbSession) -> dict[str, Any]:
    """Undeclared keys in the tree that look like typos of a declared key or of a widely used
    one (the rule behind the write warnings, ``ais.keycheck``): each with its suggestion, how
    many nodes set it and the first paths. At the current revision; ``ais lint`` is the twin."""
    keys = keycheck.lint(session)
    return {"revision": current_revision(session), "total": len(keys), "keys": keys, "strict": keycheck.strict_keys()}


def revision_out(r: Revision) -> dict[str, Any]:
    return {"id": r.id, "actor": r.actor, "source": r.source, "ts": r.ts, "message": r.message, "change": r.change}


@app.get("/api/v1/revisions", **op("list_revisions", "List revisions, newest first", "History", list[m.RevisionOut]))
def revisions(
    limit: int = Query(50, ge=1, le=1000),
    before: RowId | None = None,
    change: str | None = Query(None, max_length=64, description="Only the revisions of this change id (X-AIS-Change)"),
    principal: Principal = viewer,
    session: Session = DbSession,
) -> list[dict[str, Any]]:
    stmt = select(Revision).order_by(Revision.id.desc()).limit(limit)
    if before is not None:
        stmt = stmt.where(Revision.id < before)
    if change is not None:
        stmt = stmt.where(Revision.change == change)
    return [revision_out(r) for r in session.scalars(stmt)]


# ---------------------------------------------------------------------- audit


@app.get("/api/v1/audit", **op("list_audit", "Who changed what (editor)", "History", list[m.AuditOut]))
def audit_log(
    actor: str | None = None,
    action: str | None = Query(None, description="Exact action, or a prefix ending in '.' such as 'node.'"),
    target_type: str | None = None,
    target_id: str | None = None,
    revision: RowId | None = None,
    request_id: str | None = None,
    change: str | None = Query(None, max_length=64, description="Only the rows of this change id (X-AIS-Change)"),
    since: dt.datetime | None = None,
    until: dt.datetime | None = None,
    limit: int = Query(50, ge=1, le=1000),
    before: RowId | None = Query(None, description="Only rows with an id below this (paging, newest first)"),
    node: str | None = Query(None, description="A node by id or path (nothing there now: the last one that was): its rows and its variables' rows under every id it had (moves change ids)"),
    key: str | None = Query(None, description="A variable's rows (set, unset, its definition, profile changes that touched it) anywhere; with node, only on that node (its own rows, and the imports, creates, deletes and restores that wrote it there)"),
    subtree: str | None = Query(None, description="Only rows whose recorded path (after, else before) is this path or below it: the path when the row was written"),
    principal: Principal = editor,
    session: Session = DbSession,
) -> list[dict[str, Any]]:
    """Audit rows, newest first. Editor or admin; viewers get 403."""
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if key is not None and node is None:
        # ix_audit_key (one-variable rows, migration 0007) or audit_key (rows that changed
        # several variables: profile writes, migration 0009).
        stmt = stmt.where(or_(AuditLog.key == key, AuditLog.id.in_(select(AuditKey.audit_id).where(AuditKey.key == key))))
    if subtree:
        # Variable and node rows carry the path they had then; definitions, tags and auth
        # events have none and drop out. Unindexed, so it narrows the other filters.
        recorded = func.coalesce(AuditLog.after["path"].as_string(), AuditLog.before["path"].as_string())
        stmt = stmt.where(or_(recorded == subtree, recorded.startswith(subtree + ".", autoescape=True)))
    if node is not None:
        n = api_write.find_node(session, node) or audit.last_node_at(session, node)
        if n is None:
            raise HTTPException(404, f"node {node!r} does not exist and never did")
        ids = audit.node_lineage(session, n.id)
        if key is not None:
            stmt = stmt.where(or_(and_(AuditLog.target_type == "node_variable", AuditLog.target_id.in_([f"{i}/{key}" for i in ids])), audit.wrote_key(session, ids, key)))
        else:
            # A variable's target_id is "<node id>/<key>"; the prefix is digits and "/" only.
            var_rows = or_(*[AuditLog.target_id.like(f"{i}/%") for i in ids])
            stmt = stmt.where(
                or_(
                    and_(AuditLog.target_type == "node", AuditLog.target_id.in_([str(i) for i in ids])),
                    and_(AuditLog.target_type == "node_variable", var_rows),
                )
            )
    if actor is not None:
        stmt = stmt.where(AuditLog.actor == actor)
    if action is not None:
        stmt = stmt.where(AuditLog.action.like(action + "%") if action.endswith(".") else AuditLog.action == action)
    if target_type is not None:
        stmt = stmt.where(AuditLog.target_type == target_type)
    if target_id is not None:
        stmt = stmt.where(AuditLog.target_id == target_id)
    if revision is not None:
        stmt = stmt.where(AuditLog.revision == revision)
    if request_id is not None:
        stmt = stmt.where(AuditLog.request_id == request_id)
    if change is not None:
        stmt = stmt.where(AuditLog.change == change)
    if since is not None:
        stmt = stmt.where(AuditLog.ts >= audit.as_utc(since))
    if until is not None:
        stmt = stmt.where(AuditLog.ts < audit.as_utc(until))
    if before is not None:
        stmt = stmt.where(AuditLog.id < before)
    return [audit.audit_out(r) for r in session.scalars(stmt)]


# ------------------------------------------------------------------ snapshots


@app.get("/api/v1/hosts/{name}/snapshots", **op("list_host_snapshots", "Revisions at which a host's variables changed", "History", list[m.SnapshotRow]))
def host_snapshots(name: str, principal: Principal = viewer, session: Session = DbSession) -> list[dict[str, Any]]:
    rows = list_snapshots(session, name)
    if not rows and host_path(session, name, current_revision(session)) is None:
        raise HTTPException(404, f"unknown host {name!r}")
    return rows


@app.get("/api/v1/hosts/{name}/snapshots/{revision}", **op("get_host_snapshot", "A host's variables at a revision", "History", m.SnapshotOut))
def host_snapshot(name: str, revision: RowId, principal: Principal = viewer, session: Session = DbSession) -> dict[str, Any]:
    view = get_snapshot(session, name, revision)
    if view is None:
        raise HTTPException(404, f"host {name!r} does not exist at revision {revision}")
    return {
        "host": name,
        "revision": view.revision,
        # the stored row this came from (the last change at or before ``revision``),
        # or null when it was computed on demand
        "stored_revision": view.stored_revision,
        "resolved_hash": view.resolved_hash,
        "resolved": view.resolved,
        "created_at": view.created_at,
    }


@app.get("/api/v1/snapshots/status", **op("get_snapshot_status", "How far the background snapshots have got", "History", m.SnapshotStatus))
def snapshot_status(principal: Principal = viewer, session: Session = DbSession) -> dict[str, Any]:
    """Where the background pass stands: newest revision, newest passed revision, the last
    pass's numbers and how many rows are stored."""
    return {**snapshots.status(session), "worker": snapshots.worker.running}


@app.get("/api/v1/diff", **op("diff_host", "What changed for a host between two revisions", "History", m.HostDiff))
def diff_(
    host: str,
    from_: int = Query(alias="from", ge=0, le=MAX_ID),
    to: int = Query(ge=0, le=MAX_ID),
    principal: Principal = viewer,
    session: Session = DbSession,
) -> dict[str, Any]:
    out = diff(session, host, from_, to)
    if out is None:
        raise HTTPException(404, f"host {host!r} does not exist at one of the revisions")
    return out


# --------------------------------------------------------------------- import


@app.post("/api/v1/import", **op("import_tree", "Import a tree: add nodes and set many variables at once", "Bulk changes", m.ImportResult, ok=(200, 201)))
def import_(
    req: ImportRequest,
    response: Response,
    if_match: str | None = api_write.IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    """Additive bulk import under one revision. 201 when it changed something; 200 with
    ``changed: false`` (and no revision, no audit row) when the tree already matched;
    ``dry_run`` reports the same counts and rolls back (no ``If-Match`` needed)."""
    preview = rev = None
    if req.dry_run:
        api_write.lock_preview(session, if_match)
        preview = impact.Preview(session)
        rev = preview.revision(actor=principal.actor, source="import", message=req.message or "bulk import")
    else:
        check_precondition(session, if_match)  # the importer opens its own revision
    try:
        result = import_tree_report(session, req.tree, actor=principal.actor, message=req.message, rev=rev)
    except ImportError_ as exc:
        raise HTTPException(422, str(exc)) from exc
    api_write.check_export(session)
    keys = api_write.review_keys(session, result.revision)
    summary = result.summary()
    if preview is not None and result.changed:
        return api_write.preview_answer(session, response, preview, result.revision.id, {**summary, **keys})
    if req.dry_run or not result.changed:
        session.rollback()
        rev_now = current_revision(session)
        response.headers["ETag"] = etag(rev_now)
        out = {"revision": rev_now, "changed": result.changed, "dry_run": req.dry_run, **summary, **keys}
        if req.dry_run:
            out["impact"] = impact.empty()
        return out
    rev = result.revision
    audit.record(
        session,
        actor=principal.actor,
        action="import",
        target_type="tree",
        target_id="all",
        before=result.before(),
        after={"revision": rev.id, **summary},
        source="import",
        revision=rev.id,
    )
    response.status_code = 201
    response.headers["ETag"] = etag(rev.id)
    return {"revision": rev.id, "changed": True, "dry_run": False, **summary, **keys}


# --------------------------------------------------------------------- web UI


def web_dir() -> pathlib.Path:
    """The built UI: ``AIS_WEB_DIR`` or ``ais/static`` (``npm run build`` in ``web/``
    writes there; the image bakes it in). Read per request, so a missing build only
    makes ``/`` answer 404 and the API runs regardless."""
    return pathlib.Path(os.environ.get("AIS_WEB_DIR") or pathlib.Path(__file__).parent / "static")


_NO_UI = "the web UI is not built: run `npm ci && npm run build` in web/ (writes server/ais/static) or set AIS_WEB_DIR"


@app.get("/docs", include_in_schema=False)
def swagger_ui() -> HTMLResponse:
    return HTMLResponse(openapi.swagger_page(app.title, ui_assets()), headers={"Cache-Control": "no-cache"})


@app.get("/", include_in_schema=False)
def ui_index() -> FileResponse:
    index = web_dir() / "index.html"
    if not index.is_file():
        raise HTTPException(404, _NO_UI)
    return FileResponse(index, headers={"Cache-Control": "no-cache"})


def ui_assets() -> dict[str, pathlib.Path]:
    """The built assets by file name. Vite writes them flat into ``assets/``."""
    root = web_dir() / "assets"
    if not root.is_dir():
        return {}
    return {p.name: p for p in root.iterdir() if p.is_file()}


@app.get("/assets/{name:path}", include_in_schema=False)
def ui_asset(name: str) -> FileResponse:
    # Look the request up by exact name in the directory listing instead of joining it
    # onto a path: no file path is ever built from the URL, so ``..``, encoded
    # separators and symlink tricks have nothing to act on.
    target = ui_assets().get(name)
    if target is None:
        raise HTTPException(404, "not found")
    # Vite content-hashes asset names, so they never change under one URL.
    return FileResponse(target, headers={"Cache-Control": "public, max-age=31536000, immutable"})
