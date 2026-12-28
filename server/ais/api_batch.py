"""``POST /api/v1/batch``: many changes as one write.

Each operation does what its own route does, through the same functions, and leaves the same
audit row; what a write does once (the lock, ``If-Match``, the revision, ``check_export``, the
review of undeclared keys, the impact of a dry run) happens once for all of them. So a sync of
500 values costs one export check instead of 500, other writers are refused at most once, and
one revert undoes it with no code of its own. All or nothing: the first operation that is
refused refuses the batch, and the answer says which one it was.

Operations run in order and see the ones before them (create a group, then a host in it). The
one thing they cannot do is delete a node the same batch created: such a node was never there
at any revision, so a revert would have nothing to bring back.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ais import apimodels as m
from ais import schema
from ais.api_tags import check_tag_name, converge_tag, tag_out
from ais.api_write import (
    _audit,
    _check_value,
    _delete_guard,
    _set_var,
    _var_target,
    answer,
    begin,
    check_export,
    delete_subtree,
    live_subtree,
    live_vars,
    make_node,
    node_out,
    review_keys,
    unchanged,
)
from ais.auth import Principal, require
from ais.db import DbSession
from ais.importer import live_node_by_path
from ais.locking import IfMatch
from ais.models import PATH_SEP, Node, NodeKind, NodeVariable, Revision, Role, Tag, close_row
from ais.openapi import op

router = APIRouter(prefix="/api/v1")
editor = Depends(require(Role.editor))

MAX_OPERATIONS = 1000

NodePath = Annotated[str, Field(min_length=1, description="The node's path, such as all.commercial.prod")]
Key = Annotated[str, Field(min_length=1, max_length=255)]


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateNode(_Op):
    """Like `POST /nodes`. The parent must exist, or be created earlier in the batch."""

    op: Literal["create_node"]
    path: NodePath
    kind: NodeKind | None = Field(default=None, description="Inferred from the depth when left out")
    inventory_name: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    vars: dict[str, Any] = Field(default_factory=dict)
    profiles: list[str] = Field(default_factory=list, description="Profiles to attach, in application order; not for a host")


class UpdateNode(_Op):
    """Like `PATCH /nodes/{ref}`. A field that is left out stays; `inventory_name: null` clears it."""

    op: Literal["update_node"]
    path: NodePath
    inventory_name: str | None = None
    meta: dict[str, Any] | None = Field(default=None, description="Replaces the whole object")


class DeleteNode(_Op):
    """Like `DELETE /nodes/{ref}`: a node with anything below it needs one of the confirmations."""

    op: Literal["delete_node"]
    path: NodePath
    recursive: bool = False
    expect_count: int | None = Field(default=None, ge=1)


class SetVariable(_Op):
    op: Literal["set_variable"]
    path: NodePath
    key: Key
    value: Any


class UnsetVariable(_Op):
    op: Literal["unset_variable"]
    path: NodePath
    key: Key


class TagNodes(_Op):
    """Add nodes to a tag, which is created when it does not exist. Other members stay."""

    op: Literal["tag_nodes"]
    tag: str
    paths: list[NodePath] = Field(min_length=1)


class UntagNodes(_Op):
    """Take nodes out of a tag. Other members stay."""

    op: Literal["untag_nodes"]
    tag: str
    paths: list[NodePath] = Field(min_length=1)


Operation = Annotated[CreateNode | UpdateNode | DeleteNode | SetVariable | UnsetVariable | TagNodes | UntagNodes, Field(discriminator="op")]


class Batch(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "operations": [
                        {"op": "create_node", "path": "all.commercial.prod.dc1.web.web09", "kind": "host", "vars": {"ansible_host": "192.0.2.9"}},
                        {"op": "set_variable", "path": "all.commercial.prod", "key": "timezone", "value": "UTC"},
                        {"op": "tag_nodes", "tag": "canary", "paths": ["all.commercial.prod.dc1.web.web09"]},
                    ],
                    "dry_run": True,
                }
            ]
        },
    )

    operations: list[Operation] = Field(min_length=1, max_length=MAX_OPERATIONS)
    dry_run: bool = Field(default=False, description="Run every check, report what would change (`impact`), write nothing (no If-Match needed)")
    message: str | None = None


class _Run:
    """One batch being applied under ``rev``. Every method returns its operation's result."""

    def __init__(self, session: Session, principal: Principal, rev: Revision):
        self.session, self.principal, self.rev = session, principal, rev

    def apply(self, o: Any) -> dict[str, Any]:
        out: dict[str, Any] = {"op": o.op}
        for field in ("path", "key", "tag"):
            if hasattr(o, field):
                out[field] = getattr(o, field)
        return {**out, **getattr(self, o.op)(o)}

    def _node(self, path: str) -> Node:
        node = live_node_by_path(self.session, path)
        if node is None:
            raise HTTPException(404, f"node {path} does not exist")
        return node

    def _record(self, action: str, target_type: str, target_id: Any, before: Any, after: Any) -> None:
        _audit(self.session, self.principal, self.rev, action, target_type, target_id, before, after)

    def create_node(self, o: CreateNode) -> dict[str, Any]:
        parent_path, _, name = o.path.rpartition(PATH_SEP)
        if not parent_path:
            raise HTTPException(422, f"{o.path!r} has no parent: a path starts with all, such as all.commercial")
        node = make_node(self.session, self.rev, self._node(parent_path), name, o.kind, inventory_name=o.inventory_name, meta=o.meta, values=o.vars, attach=o.profiles)
        if node.kind is NodeKind.host:
            # check_export would only see this at the end. Refused here so that a host changes
            # place by delete, then create: a revert goes backwards and must never meet both.
            other = self.session.scalar(select(Node.path).where(Node.kind == NodeKind.host, Node.name == name, Node.deleted_rev.is_(None), Node.id != node.id))
            if other is not None:
                raise HTTPException(409, f"host {name} exists at {other}: host names are unique. To move it, delete that one earlier in the batch")
        self._record("node.create", "node", node.id, None, {**node_out(node, o.vars), "profiles": o.profiles})
        return {"changed": True, "id": node.id}

    def update_node(self, o: UpdateNode) -> dict[str, Any]:
        node = self._node(o.path)
        if node.kind is NodeKind.host and o.inventory_name:
            raise HTTPException(422, "hosts have no inventory_name")
        name = o.inventory_name if "inventory_name" in o.model_fields_set else node.inventory_name
        if name == node.inventory_name and (o.meta is None or schema.same_value(node.meta or {}, o.meta)):
            return {"changed": False}
        before = node_out(node)
        node.inventory_name = name
        if o.meta is not None:
            node.meta = o.meta
        self.session.flush()
        self._record("node.update", "node", node.id, before, node_out(node))
        return {"changed": True}

    def delete_node(self, o: DeleteNode) -> dict[str, Any]:
        node = self._node(o.path)
        if node.kind is NodeKind.all:
            raise HTTPException(422, "the root cannot be deleted")
        subtree = live_subtree(self.session, node)
        new = [n.path for n in subtree if n.created_rev == self.rev.id]
        if new:
            raise HTTPException(422, f"this batch created {new[0]}, so it cannot also delete it: leave both out")
        _delete_guard(node, subtree, o.recursive, o.expect_count)
        before = delete_subtree(self.session, self.rev, node, subtree)
        self._record("node.delete", "node", node.id, before, None)
        return {"changed": True, "nodes": len(subtree)}

    def set_variable(self, o: SetVariable) -> dict[str, Any]:
        node = self._node(o.path)
        _check_value(self.session, o.key, o.value, node.path)
        own = live_vars(self.session, node.id)
        if not _set_var(self.session, node, o.key, o.value, self.rev):
            return {"changed": False}
        self.session.flush()
        before = {"path": node.path, "key": o.key, "value": own[o.key]} if o.key in own else None
        self._record("variable.set", "node_variable", _var_target(node, o.key), before, {"path": node.path, "key": o.key, "value": o.value})
        return {"changed": True}

    def unset_variable(self, o: UnsetVariable) -> dict[str, Any]:
        node = self._node(o.path)
        row = self.session.scalar(select(NodeVariable).where(NodeVariable.node_id == node.id, NodeVariable.key == o.key, NodeVariable.deleted_rev.is_(None)))
        if row is None:
            raise HTTPException(404, f"{o.key} is not set on {node.path}")
        before = {"path": node.path, "key": o.key, "value": row.value}
        close_row(self.session, row, self.rev.id)
        self.session.flush()
        self._record("variable.unset", "node_variable", _var_target(node, o.key), before, None)
        return {"changed": True}

    def _members(self, name: str, change: Any, *, create: bool) -> dict[str, Any]:
        tag = self.session.scalar(select(Tag).where(Tag.name == name))
        if tag is None and not create:
            raise HTTPException(404, f"tag {name!r} does not exist")
        before = tag_out(self.session, tag) if tag is not None else None
        had = set(before["members"]) if before else set()
        members = change(had)
        if before is not None and members == had:
            return {"changed": False}
        after = converge_tag(self.session, name, before["description"] if before else None, sorted(members))
        self._record("tag.set", "tag", name, before, after)
        return {"changed": True}

    def tag_nodes(self, o: TagNodes) -> dict[str, Any]:
        check_tag_name(o.tag)
        return self._members(o.tag, lambda had: had | set(o.paths), create=True)

    def untag_nodes(self, o: UntagNodes) -> dict[str, Any]:
        for path in o.paths:
            self._node(path)  # a mistyped path must not look like "already out"
        return self._members(o.tag, lambda had: had - set(o.paths), create=False)


def _refused(index: int, o: Any, exc: HTTPException) -> HTTPException:
    """``exc`` with the operation it came from; the refusal's own fields (counts, …) stay."""
    detail = exc.detail if isinstance(exc.detail, dict) else {"error": "refused", "message": str(exc.detail)}
    message = detail.get("message") or detail.get("error")
    return HTTPException(exc.status_code, {**detail, "message": f"operations[{index}] ({o.op}): {message}. Nothing was written", "operation": index})


@router.post("/batch", **op("apply_batch", "Apply many changes at once, all or nothing", "Bulk changes", m.BatchWritten))
def apply_batch(
    req: Batch,
    response: Response,
    if_match: str | None = IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    """Create, update and delete nodes, set and unset variables, and add and remove tag members,
    in order, under one revision. Each operation follows the rules of its own endpoint. If one is
    refused nothing is written, and `detail.operation` is its index. A batch that changes nothing
    answers `changed: false` without a revision."""
    count = len(req.operations)
    rev, preview = begin(session, if_match, req.dry_run, actor=principal.actor, message=req.message or f"batch of {count} operation{'s' if count != 1 else ''}")
    run = _Run(session, principal, rev)
    results: list[dict[str, Any]] = []
    for i, o in enumerate(req.operations):
        try:
            results.append(run.apply(o))
        except HTTPException as exc:
            raise _refused(i, o, exc) from exc
    body = {"results": results, "operations_changed": sum(r["changed"] for r in results)}
    if not body["operations_changed"]:
        session.rollback()
        return unchanged(response, session, req.dry_run, body)
    check_export(session)
    body.update(review_keys(session, rev))
    if preview is not None:
        for r in results:
            if "id" in r:
                r["id"] = None  # rolled back
    return answer(session, response, rev, preview, body)
