"""Write routes with optimistic locking (``If-Match``), editor role.

Every write: ``begin_write`` (lock, precondition, new ``Revision``) → change →
``check_export`` (re-run the exporter on the live snapshot and map its errors to
409, so group-name and tag-group collisions are rejected at write time by the same
code that would reject them at export) → ``audit.record`` (one row per effective
write, in the same transaction) → respond with the new revision and ETag.
Nothing is updated in place: nodes and variables are closed (``deleted_rev``) and
reopened under the new revision. A move/rename closes the whole subtree and
reopens it under new ids (``POST /nodes/{id}/move``).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ais import apimodels as m
from ais import audit, impact, keycheck, profiles, schema
from ais.apimodels import MAX_ID, RowId
from ais.auth import Principal, require
from ais.db import DbSession
from ais.importer import ImportError_, check_kind, check_name, check_position, definition_doc, infer_kind, live_node_by_path
from ais.audit import current_source
from ais.locking import IfMatch, begin_write, check_precondition, etag, lock_for_write
from ais.models import PATH_SEP, MergeStrategy, Node, NodeKind, NodeVariable, ProfileAttachment, Revision, Role, TagMember, VariableDefinition, close_row
from ais.openapi import op
from ais.resolver import _under, check_live_names, current_revision
from ais.restore import RestoreError, restore_subtree

router = APIRouter(prefix="/api/v1")
editor = Depends(require(Role.editor))


# --------------------------------------------------------------------- helpers


def node_out(n: Node, live_vars: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {
        "id": n.id,
        "parent_id": n.parent_id,
        "kind": n.kind.value,
        "name": n.name,
        "inventory_name": n.inventory_name,
        "path": n.path,
        "depth": n.depth,
        "meta": n.meta or {},
        "created_rev": n.created_rev,
        "deleted_rev": n.deleted_rev,
    }
    if live_vars is not None:
        out["vars"] = live_vars
    return out


def live_vars(session: Session, node_id: int) -> dict[str, Any]:
    rows = session.scalars(select(NodeVariable).where(NodeVariable.node_id == node_id, NodeVariable.deleted_rev.is_(None)))
    return {r.key: r.value for r in rows}


NodeRef = Annotated[str, Path(description="A node's path, such as all.commercial.prod, or its id", examples=["all.commercial.prod"])]


def node_id_of(ref: str) -> int | None:
    """The id in a ``NodeRef``, or None when it is a path (paths start with ``all``)."""
    return int(ref) if ref.isascii() and ref.isdigit() and len(ref) <= 10 else None  # 10 digits: MAX_ID


def find_node(session: Session, ref: str) -> Node | None:
    """The node ``ref`` names: any row by id (deleted ones too), a live one by path."""
    node_id = node_id_of(ref)
    if node_id is None:
        return live_node_by_path(session, ref)
    return session.get(Node, node_id) if node_id <= MAX_ID else None


def get_live_node(session: Session, ref: str | int) -> Node:
    node = find_node(session, str(ref))
    if node is None or node.deleted_rev is not None:
        raise HTTPException(404, f"node {ref} does not exist")
    return node


def live_subtree(session: Session, node: Node) -> list[Node]:
    """``node`` and every live descendant, shallowest first."""
    rows = session.scalars(select(Node).where(Node.deleted_rev.is_(None), or_(Node.id == node.id, _under(session, node.path))))
    return sorted(rows, key=lambda n: (n.depth, n.path))


def check_export(session: Session) -> None:
    """Reject the pending write if the live tree no longer exports: its names must stay apart
    (``resolver.check_names``, all that ``build_export`` can refuse)."""
    try:
        check_live_names(session)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def _finish(response: Response, rev: Revision, body: dict[str, Any]) -> dict[str, Any]:
    response.headers["ETag"] = etag(rev.id)
    return {"revision": rev.id, "changed": True, **body}


DRY_RUN = "Preview: run every check the write runs, report what it would change (`impact`), write nothing. No If-Match needed; one that is sent must be current (409 otherwise)"


def lock_preview(session: Session, if_match: str | None) -> None:
    """A dry run's lock: the write lock (so the base revision cannot move while the write is
    applied, measured and rolled back), and ``If-Match`` checked only when the client sent
    one, so a preview of a page that is out of date refuses like the write would (409)."""
    if if_match is not None:
        check_precondition(session, if_match)
    else:
        lock_for_write(session)


def begin(session: Session, if_match: str | None, dry_run: bool, *, actor: str, message: str | None) -> tuple[Revision, impact.Preview | None]:
    """``begin_write`` for a real write; for a dry run ``lock_preview``, an
    ``impact.Preview`` taken before anything changes, and a revision that is rolled back."""
    if not dry_run:
        return begin_write(session, if_match, actor=actor, message=message), None
    lock_preview(session, if_match)
    preview = impact.Preview(session)
    return preview.revision(actor=actor, source=current_source(), message=message), preview


def answer(session: Session, response: Response, rev: Revision, preview: impact.Preview | None, body: dict[str, Any]) -> dict[str, Any]:
    """The tail of every write route: commit (the dependency does) and answer the new
    revision, or, in a dry run, measure the impact, roll back and answer the base revision
    with the same body plus ``impact``."""
    if preview is None:
        return _finish(response, rev, {"dry_run": False, **body})
    return preview_answer(session, response, preview, rev.id, body)


def preview_answer(session: Session, response: Response, preview: impact.Preview, rev_id: int, body: dict[str, Any]) -> dict[str, Any]:
    found = preview.impact(rev_id)
    session.rollback()
    response.status_code = 200
    response.headers["ETag"] = etag(preview.base)
    return {"revision": preview.base, "changed": True, "dry_run": True, **body, "impact": found}


def unchanged(response: Response, session: Session, dry_run: bool, body: dict[str, Any]) -> dict[str, Any]:
    """A no-op ``PUT``: no revision, no precondition, no audit row; a dry run says so too."""
    rev_now = current_revision(session)
    response.headers["ETag"] = etag(rev_now)
    out = {"revision": rev_now, "changed": False, "dry_run": dry_run, **body}
    if dry_run:
        out["impact"] = impact.empty()
    return out


def phantom(out: dict[str, Any]) -> dict[str, Any]:
    """A node a dry run created: its id and revision were rolled back, so they are null."""
    return {**out, "id": None, "created_rev": None}


def _audit(
    session: Session, principal: Principal, rev: Revision, action: str, target_type: str, target_id: Any, before: Any, after: Any, keys: list[str] | None = None
) -> None:
    audit.record(
        session,
        actor=principal.actor,
        action=action,
        target_type=target_type,
        target_id=target_id,
        before=before,
        after=after,
        source=rev.source,
        revision=rev.id,
        keys=keys,
    )


def _set_var(session: Session, node: Node, key: str, value: Any, rev: Revision) -> bool:
    current = session.scalar(
        select(NodeVariable).where(NodeVariable.node_id == node.id, NodeVariable.key == key, NodeVariable.deleted_rev.is_(None))
    )
    if current is not None and schema.same_value(current.value, value):
        return False
    if current is not None:
        close_row(session, current, rev.id)
    session.add(NodeVariable(node_id=node.id, key=key, value=value, created_rev=rev.id))
    return True


def review_keys(session: Session, rev: Revision, *, strict: bool | None = None) -> dict[str, Any]:
    """``warnings``/``warnings_total`` for the undeclared keys ``rev`` wrote that look like
    typos (``ais.keycheck``). In strict mode (``AIS_STRICT_KEYS``, unless ``strict`` says
    otherwise: restores and reverts pass False) a new undeclared key refuses the write (422)."""
    try:
        return keycheck.review(session, rev.id, strict=keycheck.strict_keys() if strict is None else strict).body()
    except keycheck.UndeclaredKeys as exc:
        raise HTTPException(422, exc.detail) from exc


def _check_value(session: Session, key: str, value: Any, path: str) -> None:
    try:
        schema.check_value(session, key, value, path)
    except schema.SchemaViolation as exc:
        raise HTTPException(422, str(exc)) from exc


def _resolve_parent(session: Session, parent_id: int | None, parent_path: str | None) -> Node:
    if parent_id is not None:
        return get_live_node(session, parent_id)
    parent = live_node_by_path(session, parent_path or "")
    if parent is None:
        raise HTTPException(404, f"parent {parent_path!r} does not exist")
    return parent


# ---------------------------------------------------------------------- nodes


class NodeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"parent_path": "all.commercial.prod.dc1.web", "name": "web09", "kind": "host", "vars": {"ansible_host": "192.0.2.9"}}]})

    parent_id: RowId | None = None
    parent_path: str | None = Field(default=None, description="Alternative to parent_id, e.g. all.commercial.prod")
    name: str = Field(max_length=255)
    kind: NodeKind | None = Field(default=None, description="Inferred from depth when omitted")
    inventory_name: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    vars: dict[str, Any] = Field(default_factory=dict)
    profiles: list[str] = Field(default_factory=list, description="Profiles to attach, in application order (first = lowest precedence); not for a host")
    message: str | None = None


class NodePatch(BaseModel):
    """Only non-temporal metadata; renames and moves go through ``move``."""

    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"meta": {"asset": "A-1042"}}]})

    inventory_name: str | None = None
    clear_inventory_name: bool = False
    meta: dict[str, Any] | None = None
    message: str | None = None


class NodeMove(BaseModel):
    """New parent (``parent_id`` or ``parent_path``), new ``name``, or both."""

    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"parent_path": "all.commercial.lab.dc1"}]})

    parent_id: RowId | None = None
    parent_path: str | None = None
    name: str | None = Field(default=None, max_length=255)
    message: str | None = None


@router.post("/nodes", status_code=201, **op("create_node", "Create a group or host", "Nodes", m.NodeWritten, ok=(200, 201)))
def create_node(
    req: NodeCreate,
    response: Response,
    dry_run: bool = Query(False, description=DRY_RUN),
    if_match: str | None = IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    if (req.parent_id is None) == (req.parent_path is None):
        raise HTTPException(422, "exactly one of parent_id or parent_path is required")
    rev, preview = begin(session, if_match, dry_run, actor=principal.actor, message=req.message or f"create node {req.name}")
    parent = _resolve_parent(session, req.parent_id, req.parent_path)
    node = make_node(session, rev, parent, req.name, req.kind, inventory_name=req.inventory_name, meta=req.meta, values=req.vars, attach=req.profiles)
    check_export(session)
    keys = review_keys(session, rev)
    out = {**node_out(node, req.vars), "profiles": req.profiles}
    if preview is not None:
        return preview_answer(session, response, preview, rev.id, {"node": phantom(out), **keys})
    _audit(session, principal, rev, "node.create", "node", node.id, None, out)
    return answer(session, response, rev, None, {"node": out, **keys})


def make_node(
    session: Session,
    rev: Revision,
    parent: Node,
    name: str,
    kind: NodeKind | None,
    *,
    inventory_name: str | None,
    meta: dict[str, Any],
    values: dict[str, Any],
    attach: list[str],
) -> Node:
    """Create ``name`` below ``parent`` under ``rev``, with its own variables and the profiles in
    ``attach``. Refuses (422/409/404) a bad name, kind or value, a node that would be too deep, a
    taken path, and a profile that does not exist or is listed twice, or any on a host. Shared by
    ``POST /nodes`` and ``POST /batch``; the caller runs ``check_export`` and ``review_keys``."""
    kind = kind or infer_kind(parent.depth + 1, None)
    path = f"{parent.path}{PATH_SEP}{name}"
    try:
        check_name(name)
        check_kind(parent, kind)
        check_position(path, parent.depth + 1)
    except ImportError_ as exc:
        raise HTTPException(422, str(exc)) from exc
    if kind is NodeKind.host and inventory_name:
        raise HTTPException(422, "hosts have no inventory_name")
    if live_node_by_path(session, path) is not None:
        raise HTTPException(409, f"node {path} already exists")
    for key, value in values.items():
        _check_value(session, key, value, path)
    node = Node(
        parent_id=parent.id,
        kind=kind,
        name=name,
        path=path,
        depth=parent.depth + 1,
        inventory_name=inventory_name,
        meta=meta,
        created_rev=rev.id,
    )
    session.add(node)
    session.flush()
    for key, value in values.items():
        _set_var(session, node, key, value, rev)
    if attach:
        try:
            profiles.set_node_profiles(session, rev, node, attach)
        except profiles.ProfileError as exc:
            raise HTTPException(exc.status, exc.detail) from exc
    return node


@router.patch("/nodes/{ref}", **op("update_node", "Change a node's inventory name or meta", "Nodes", m.NodeWritten))
def patch_node(
    ref: NodeRef,
    req: NodePatch,
    response: Response,
    dry_run: bool = Query(False, description=DRY_RUN),
    if_match: str | None = IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    """``meta`` replaces the whole object. Nothing to change answers ``changed: false`` without
    a revision, like the idempotent PUTs."""
    node = get_live_node(session, ref)
    if node.kind is NodeKind.host and req.inventory_name:
        raise HTTPException(422, "hosts have no inventory_name")
    name = None if req.clear_inventory_name else node.inventory_name if req.inventory_name is None else req.inventory_name
    if name == node.inventory_name and (req.meta is None or schema.same_value(node.meta or {}, req.meta)):
        return unchanged(response, session, dry_run, {"node": node_out(node, live_vars(session, node.id))})
    rev, preview = begin(session, if_match, dry_run, actor=principal.actor, message=req.message or f"patch node {ref}")
    session.refresh(node)  # another write may have landed before the lock
    if node.deleted_rev is not None:
        raise HTTPException(404, f"node {ref} does not exist")
    before = node_out(node)
    node.inventory_name = name
    if req.meta is not None:
        node.meta = req.meta
    session.flush()
    check_export(session)
    out = node_out(node, live_vars(session, node.id))
    _audit(session, principal, rev, "node.update", "node", node.id, before, node_out(node))
    return answer(session, response, rev, preview, {"node": out})


@router.post("/nodes/{ref}/move", **op("move_node", "Move or rename a node with everything below it", "Nodes", m.NodeMoved))
def move_node(
    ref: NodeRef,
    req: NodeMove,
    response: Response,
    dry_run: bool = Query(False, description=DRY_RUN),
    if_match: str | None = IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    """Move and/or rename a node with its whole subtree.

    The old rows are closed and new ones opened under the new revision (new ids;
    variables and tag memberships are carried over), so a pinned revision still
    shows the old tree. Refused: the root, a move under the node's own subtree,
    a child kind the new parent cannot have, and a live node at the new path.
    """
    if req.parent_id is not None and req.parent_path is not None:
        raise HTTPException(422, "give parent_id or parent_path, not both")
    if req.parent_id is None and req.parent_path is None and req.name is None:
        raise HTTPException(422, "nothing to do: give a new parent, a new name, or both")
    rev, preview = begin(session, if_match, dry_run, actor=principal.actor, message=req.message or f"move node {ref}")
    node = get_live_node(session, ref)
    if node.kind is NodeKind.all:
        raise HTTPException(422, "the root cannot be moved or renamed")
    if req.parent_id is None and req.parent_path is None:
        new_parent = get_live_node(session, node.parent_id)  # type: ignore[arg-type]
    else:
        new_parent = _resolve_parent(session, req.parent_id, req.parent_path)
    before, out, moved = move_subtree(session, rev, node, new_parent, req.name or node.name)
    check_export(session)
    if preview is not None:  # the new ids were rolled back
        return preview_answer(session, response, preview, rev.id, {"node": phantom(out), "moved": [{**m, "id": None} for m in moved]})
    _audit(session, principal, rev, "node.move", "node", node.id, before, {**out, "moved": moved})
    return answer(session, response, rev, None, {"node": out, "moved": moved})


def move_subtree(session: Session, rev: Revision, node: Node, new_parent: Node, new_name: str) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Close ``node``'s live subtree and reopen it as ``new_parent``/``new_name`` under ``rev``
    (new ids; values, ``meta``, tag memberships and profile attachments carried over). Returns the ``node.move``
    audit row's ``before``, the new root (``node_out``) and the ``moved`` map. Refuses (422/409)
    the root, a no-op, a move under its own subtree, a bad name or kind, a taken path, a node
    that would be too deep. Shared by ``POST /nodes/{id}/move`` and ``ais.revert``."""
    if node.kind is NodeKind.all:
        raise HTTPException(422, "the root cannot be moved or renamed")
    if new_parent.id == node.parent_id and new_name == node.name:
        raise HTTPException(422, f"{node.path} is already there under that name")
    if new_parent.path == node.path or new_parent.path.startswith(node.path + PATH_SEP):
        raise HTTPException(422, f"cannot move {node.path} under its own subtree ({new_parent.path})")
    try:
        check_name(new_name)
        check_kind(new_parent, node.kind)
    except ImportError_ as exc:
        raise HTTPException(422, str(exc)) from exc
    new_path = f"{new_parent.path}{PATH_SEP}{new_name}"
    if live_node_by_path(session, new_path) is not None:
        raise HTTPException(409, f"node {new_path} already exists")

    old_rows = live_subtree(session, node)
    # Every relocated node must still fit: check the whole subtree before touching a row.
    try:
        for n in old_rows:
            check_position(new_path + n.path[len(node.path) :], new_parent.depth + 1 + (n.depth - node.depth))
    except ImportError_ as exc:
        raise HTTPException(422, str(exc)) from exc
    old_ids = [n.id for n in old_rows]
    old_vars = session.scalars(select(NodeVariable).where(NodeVariable.node_id.in_(old_ids), NodeVariable.deleted_rev.is_(None))).all()
    old_members = session.scalars(select(TagMember).where(TagMember.node_id.in_(old_ids))).all()
    old_attached = profiles.live_attachment_rows(session, old_ids)
    before = {**node_out(node, live_vars(session, node.id)), "subtree": [n.path for n in old_rows]}

    for n in old_rows:
        n.deleted_rev = rev.id
    for nv in old_vars:
        close_row(session, nv, rev.id)
    for pa in old_attached:
        close_row(session, pa, rev.id)
    session.flush()  # close before reopening, so the live unique indexes never see both

    id_map: dict[int, int] = {}
    new_rows: list[Node] = []
    for n in old_rows:
        is_root = n.id == node.id
        new = Node(
            parent_id=new_parent.id if is_root else id_map[n.parent_id],  # type: ignore[index]
            kind=n.kind,
            name=new_name if is_root else n.name,
            inventory_name=n.inventory_name,
            path=new_path + n.path[len(node.path) :],
            depth=new_parent.depth + 1 + (n.depth - node.depth),
            meta=dict(n.meta or {}),
            created_rev=rev.id,
        )
        session.add(new)
        session.flush()
        id_map[n.id] = new.id
        new_rows.append(new)
    for nv in old_vars:
        session.add(NodeVariable(node_id=id_map[nv.node_id], key=nv.key, value=nv.value, created_rev=rev.id))
    for tm in old_members:
        session.add(TagMember(tag_id=tm.tag_id, node_id=id_map[tm.node_id]))
    for pa in old_attached:
        session.add(ProfileAttachment(node_id=id_map[pa.node_id], profile=pa.profile, position=pa.position, created_rev=rev.id))
    session.flush()

    moved = [{"old_id": o.id, "id": n.id, "from": o.path, "to": n.path} for o, n in zip(old_rows, new_rows)]
    root = new_rows[0]
    return before, node_out(root, live_vars(session, root.id)), moved


def _delete_guard(node: Node, subtree: list[Node], recursive: bool, expect_count: int | None) -> None:
    """Refuse to delete a node with live descendants unless the caller confirmed it:
    ``recursive=true``, or ``expect_count`` equal to the subtree size (the node included).
    A wrong ``expect_count`` refuses even with ``recursive``: the tree is not what the
    caller looked at. A leaf (a host, an empty group) needs neither."""
    nodes = len(subtree)
    hosts = sum(1 for n in subtree if n.kind is NodeKind.host)
    counts = {"path": node.path, "nodes": nodes, "hosts": hosts}
    if expect_count is not None and expect_count != nodes:
        raise HTTPException(
            409,
            {
                "error": "count mismatch",
                "message": (
                    f"deleting {node.path} would delete {nodes} node(s) ({hosts} host(s)), "
                    f"not the {expect_count} expect_count says. Nothing was deleted; look again, then send expect_count={nodes}"
                ),
                **counts,
            },
        )
    if nodes > 1 and not recursive and expect_count is None:
        raise HTTPException(
            409,
            {
                "error": "subtree not empty",
                "message": (
                    f"{node.path} has {nodes - 1} node(s) below it; deleting it deletes {nodes} node(s) in all, "
                    f"{hosts} of them host(s). Nothing was deleted. To confirm, send recursive=true or expect_count={nodes}"
                ),
                **counts,
            },
        )


@router.delete("/nodes/{ref}", **op("delete_node", "Delete a node and everything below it", "Nodes", m.NodeDeleted))
def delete_node(
    ref: NodeRef,
    response: Response,
    recursive: bool = Query(False, description="Confirm deleting a node that has descendants (the whole subtree goes)"),
    expect_count: int | None = Query(None, ge=1, description="Confirm by size: must equal the number of nodes deleted, the node included"),
    dry_run: bool = Query(False, description=DRY_RUN),
    if_match: str | None = IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    """Delete a node and its subtree (closed under one revision; earlier revisions keep them,
    and ``POST /nodes/restore`` brings them back). A node with live descendants is refused
    (409, with the counts) unless ``recursive`` or a matching ``expect_count`` confirms it."""
    rev, preview = begin(session, if_match, dry_run, actor=principal.actor, message=f"delete node {ref}")
    node = get_live_node(session, ref)
    if node.kind is NodeKind.all:
        raise HTTPException(422, "the root cannot be deleted")
    subtree = live_subtree(session, node)
    _delete_guard(node, subtree, recursive, expect_count)
    counts = {"nodes": len(subtree), "hosts": sum(1 for n in subtree if n.kind is NodeKind.host)}
    paths = [n.path for n in subtree]
    before = delete_subtree(session, rev, node, subtree)
    _audit(session, principal, rev, "node.delete", "node", node.id, before, None)
    return answer(session, response, rev, preview, {"deleted": paths, **counts})


def delete_subtree(session: Session, rev: Revision, node: Node, subtree: list[Node] | None = None) -> dict[str, Any]:
    """Close ``node``'s live subtree and its live values under ``rev``; returns the
    ``node.delete`` audit row's ``before``. The caller applied ``_delete_guard`` (or, in a
    revert, knows the subtree is exactly what the reverted write created)."""
    subtree = live_subtree(session, node) if subtree is None else subtree
    ids = [n.id for n in subtree]
    before = {**node_out(node, live_vars(session, node.id)), "subtree": [n.path for n in subtree]}
    for n in subtree:
        n.deleted_rev = rev.id
    for nv in session.scalars(select(NodeVariable).where(NodeVariable.node_id.in_(ids), NodeVariable.deleted_rev.is_(None))).all():
        close_row(session, nv, rev.id)
    profiles.close_attachments(session, rev, ids)  # a restore re-attaches them (the tree export carries them)
    session.flush()
    return before


class NodeRestore(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"path": "all.commercial.prod.dc1", "dry_run": True}]})

    path: str = Field(description="Path of the deleted subtree, e.g. all.commercial.prod.dc1")
    revision: RowId | None = Field(default=None, description="Restore it as it was at this revision (default: the last one before its latest delete)")
    dry_run: bool = Field(default=False, description="Report what the restore would bring back, write nothing (no If-Match needed)")
    message: str | None = None


@router.post("/nodes/restore", **op("restore_node", "Bring a deleted node back", "Nodes", m.NodeRestored, ok=(200, 201)))
def restore_node(
    req: NodeRestore,
    response: Response,
    if_match: str | None = IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    """Bring a deleted subtree back as it was at ``revision``: nodes, own variables, node
    ``meta`` and tag memberships, under one new revision (201). The restored nodes get new
    ids; the ``node.restore`` audit row maps every old id to its new one, so ``GET
    /audit?node=<path>`` keeps the history from before the delete. Refused: the root (422), a
    live node at ``path`` or a parent that is not live (409), a host name live elsewhere now
    (409), a value its definition now rejects (422). ``dry_run`` reports the same and rolls back."""
    rev = None
    if req.dry_run:
        lock_preview(session, if_match)
        preview = impact.Preview(session)
        rev = preview.revision(actor=principal.actor, source=audit.current_source(), message=req.message or f"restore {req.path}")
    else:
        check_precondition(session, if_match)  # the importer opens the revision
    try:
        result = restore_subtree(session, req.path, req.revision, actor=principal.actor, source=audit.current_source(), message=req.message, rev=rev)
    except RestoreError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except ImportError_ as exc:
        raise HTTPException(422, str(exc)) from exc
    check_export(session)
    keys = review_keys(session, result.revision, strict=False)  # a restore puts back what was there
    summary = result.summary()
    root = session.get(Node, result.restored[0]["id"])
    out = node_out(root, live_vars(session, root.id))  # type: ignore[arg-type]
    if req.dry_run:  # the new ids were rolled back
        restored = [{"path": r["path"], "old_id": r["old_id"]} for r in result.restored]
        return preview_answer(session, response, preview, result.revision.id, {"node": phantom(out), **summary, "restored": restored, **keys})
    rev = result.revision
    _audit(
        session,
        principal,
        rev,
        "node.restore",
        "node",
        root.id,  # type: ignore[union-attr]
        {"path": result.path, "id": result.restored[0]["old_id"], "revision": result.from_revision},
        {**out, **summary, "restored": result.restored},
    )
    response.status_code = 201
    return _finish(response, rev, {"dry_run": False, "node": out, **summary, "restored": result.restored, **keys})


# ------------------------------------------------------------------ variables


class VarPut(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"value": "UTC", "message": "SRE-1234 set the time zone"}]})

    value: Any
    message: str | None = None


def _var_target(node: Node, key: str) -> str:
    return f"{node.id}/{key}"


@router.put("/nodes/{ref}/vars/{key}", **op("set_node_variable", "Set a variable on a node", "Variables", m.VarWritten))
def put_var(
    ref: NodeRef,
    key: str,
    req: VarPut,
    response: Response,
    dry_run: bool = Query(False, description=DRY_RUN),
    if_match: str | None = IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    if not key or len(key) > 255:
        raise HTTPException(422, "invalid key")
    # No-op check happens before the precondition so idempotent re-runs (modules)
    # never need a new revision; a real change still needs a fresh If-Match.
    node = get_live_node(session, ref)
    current = live_vars(session, node.id)
    if key in current and schema.same_value(current[key], req.value):
        return unchanged(response, session, dry_run, {"node_id": node.id, "key": key, "value": req.value})
    _check_value(session, key, req.value, node.path)
    rev, preview = begin(session, if_match, dry_run, actor=principal.actor, message=req.message or f"set {key} on {node.path}")
    _set_var(session, node, key, req.value, rev)
    session.flush()
    check_export(session)
    keys = review_keys(session, rev)
    before = {"path": node.path, "key": key, "value": current[key]} if key in current else None
    _audit(session, principal, rev, "variable.set", "node_variable", _var_target(node, key), before, {"path": node.path, "key": key, "value": req.value})
    return answer(session, response, rev, preview, {"node_id": node.id, "key": key, "value": req.value, **keys})


@router.delete("/nodes/{ref}/vars/{key}", **op("unset_node_variable", "Remove a variable from a node", "Variables", m.VarDeleted))
def delete_var(
    ref: NodeRef,
    key: str,
    response: Response,
    dry_run: bool = Query(False, description=DRY_RUN),
    if_match: str | None = IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    rev, preview = begin(session, if_match, dry_run, actor=principal.actor, message=f"unset {key} on node {ref}")
    node = get_live_node(session, ref)
    current = session.scalar(
        select(NodeVariable).where(NodeVariable.node_id == node.id, NodeVariable.key == key, NodeVariable.deleted_rev.is_(None))
    )
    if current is None:
        raise HTTPException(404, f"{key} is not set on {node.path}")
    current.deleted_rev = rev.id
    session.flush()
    _audit(session, principal, rev, "variable.unset", "node_variable", _var_target(node, key), {"path": node.path, "key": key, "value": current.value}, None)
    return answer(session, response, rev, preview, {"node_id": node.id, "key": key})


# ------------------------------------------------------- variable definitions


class DefinitionPut(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"merge_strategy": "append", "description": "Packages on every host", "json_schema": {"type": "array", "items": {"type": "string"}}}]})

    merge_strategy: MergeStrategy = MergeStrategy.replace
    description: str | None = None
    json_schema: dict[str, Any] | None = None
    message: str | None = None


def definition_out(d: VariableDefinition) -> dict[str, Any]:
    return definition_doc(d)  # type: ignore[return-value]


@router.put("/variables/{name}", **op("set_definition", "Declare a variable: how it merges and what it may hold", "Variables", m.DefinitionWritten))
def put_definition(
    name: str,
    req: DefinitionPut,
    response: Response,
    dry_run: bool = Query(False, description=DRY_RUN),
    if_match: str | None = IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    if req.json_schema is not None:
        try:
            schema.check_schema(req.json_schema)
        except schema.SchemaViolation as exc:
            raise HTTPException(422, str(exc)) from exc
    definition = session.get(VariableDefinition, name)
    before = definition_out(definition) if definition is not None else None
    wanted = {"name": name, "merge_strategy": req.merge_strategy.value, "description": req.description, "json_schema": req.json_schema}
    if before == wanted:  # idempotent re-put: no revision, no precondition, no audit row
        return unchanged(response, session, dry_run, {"definition": before})
    rev, preview = begin(session, if_match, dry_run, actor=principal.actor, message=req.message or f"declare variable {name}")
    out = set_definition(session, name, wanted)
    _audit(session, principal, rev, "definition.set", "variable_definition", name, before, out)
    return answer(session, response, rev, preview, {"definition": out})


def set_definition(session: Session, name: str, wanted: dict[str, Any] | None) -> dict[str, Any] | None:
    """Declare ``name`` as ``wanted`` (``definition_out``'s shape), or undeclare it when
    ``wanted`` is None; every live value of the key must satisfy the new schema (422).
    Returns the definition as it now is. Shared by the routes and ``ais.revert``."""
    definition = session.get(VariableDefinition, name)
    if wanted is None:
        if definition is not None:
            session.delete(definition)
            session.flush()
        return None
    definition = definition or VariableDefinition(name=name)
    definition.merge_strategy = MergeStrategy(wanted["merge_strategy"])
    definition.description = wanted.get("description")
    definition.json_schema = wanted.get("json_schema")
    session.add(definition)
    session.flush()
    try:
        schema.check_live(session, keys={name})  # a new schema must accept every live value
    except schema.SchemaViolation as exc:
        raise HTTPException(422, str(exc)) from exc
    return definition_out(definition)


@router.delete("/variables/{name}", **op("delete_definition", "Remove a variable's definition (its values stay)", "Variables", m.NameDeleted))
def delete_definition(
    name: str,
    response: Response,
    dry_run: bool = Query(False, description=DRY_RUN),
    if_match: str | None = IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    rev, preview = begin(session, if_match, dry_run, actor=principal.actor, message=f"undeclare variable {name}")
    definition = session.get(VariableDefinition, name)
    if definition is None:
        raise HTTPException(404, f"variable {name!r} is not declared")
    before = definition_out(definition)
    set_definition(session, name, None)
    _audit(session, principal, rev, "definition.delete", "variable_definition", name, before, None)
    return answer(session, response, rev, preview, {"name": name})
