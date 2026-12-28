"""Consolidation routes: find repeated values, look at one move, do it (``ais.consolidate``).

``GET /consolidations`` lists values worth moving up; ``GET /consolidations/plan`` answers what
one move means for every branch below the target; ``POST /consolidations`` does it under one
revision, with the caller's overrides. The write records the ordinary ``variable.unset`` and
``variable.set`` rows of its parts, not a kind of its own, so ``GET /audit?node=&key=`` shows it
at every node it touched and a revert of the revision undoes it as it is.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ais import apimodels as m
from ais import consolidate
from ais.api_write import _audit, _check_value, _var_target, answer, begin, review_keys
from ais.auth import Principal, require
from ais.db import DbSession
from ais.importer import live_node_by_path
from ais.locking import IfMatch
from ais.models import Node, NodeVariable, Role
from ais.openapi import op
from ais.resolver import key_error_message
from ais.varsearch import NO_VALUE, Wanted, canonical, parse_value

router = APIRouter(prefix="/api/v1")
viewer = Depends(require(Role.viewer))
editor = Depends(require(Role.editor))


def _plan(session: Session, key: str, target: str, wanted: Wanted) -> consolidate.Plan:
    try:
        return consolidate.plan(session, key, target, wanted)
    except KeyError as exc:
        raise HTTPException(404, key_error_message(exc)) from exc
    except consolidate.ConsolidateError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/consolidations", **op("list_consolidations", "Find repeated values that one node could set once", "Import and tidy up", m.Suggestions))
def list_suggestions(
    key: str | None = Query(None, description="Only this variable"),
    subtree: str | None = Query(None, description="Only targets at or below this node"),
    min_share: float = Query(consolidate.MIN_SHARE, ge=0, le=1, description="Share of the hosts below the target that must have the value already"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    principal: Principal = viewer,
    session: Session = DbSession,
) -> dict[str, Any]:
    """Values that two or more branches repeat and that one node above could set once."""
    try:
        return consolidate.suggestions(session, subtree=subtree, key=key, min_share=min_share, limit=limit, offset=offset)
    except KeyError as exc:
        raise HTTPException(404, key_error_message(exc)) from exc


@router.get("/consolidations/plan", **op("plan_consolidation", "What moving a value up would do", "Import and tidy up", m.ConsolidatePlan))
def show_plan(
    key: str = Query(min_length=1),
    target: str = Query(description="Path of the node to move the value up to"),
    value: str | None = Query(None, description="The value to move, as JSON (text that is not JSON is a string); default: the one most nodes repeat"),
    principal: Principal = viewer,
    session: Session = DbSession,
) -> dict[str, Any]:
    """What would move, what stays, and which branches would start inheriting the value."""
    plan = _plan(session, key, target, parse_value(value))
    return {"revision": plan.revision, **plan.body()}


class Override(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    value: Any


class Consolidate(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"key": "timezone", "target": "all.commercial.prod", "dry_run": True}]})

    key: str = Field(min_length=1, max_length=255)
    target: str = Field(description="Path of the node to move the value up to")
    value: Any = Field(default=None, description="The value to move (default when left out: the one most nodes repeat)")
    overrides: list[Override] = Field(default_factory=list, description="Values for branches that must not inherit it; every other branch does")
    dry_run: bool = Field(default=False, description="Report what the move would change, write nothing (no If-Match needed)")
    message: str | None = None


def _override_nodes(session: Session, plan: consolidate.Plan, overrides: list[Override]) -> list[tuple[Node, Any]]:
    """The overrides' nodes. Each must lie in a gap: anywhere else the key is set already, and
    an override would silently replace a value the plan says it keeps."""
    if overrides and plan.folds:
        raise HTTPException(
            422, f"{plan.key} is a {plan.strategy.value} variable: values add up down the tree, so a node below cannot opt out with an override"
        )
    gaps = {n.path for n in plan.gaps}
    out: list[tuple[Node, Any]] = []
    seen: set[str] = set()
    for o in overrides:
        node = live_node_by_path(session, o.path)
        if node is None:
            raise HTTPException(404, f"override {o.path!r} does not exist")
        if not gaps.intersection(node.ancestors_paths()):
            raise HTTPException(422, f"{o.path} would not start inheriting {plan.key} from {plan.target.path}, so it takes no override")
        if o.path in seen:
            raise HTTPException(422, f"{o.path} has two overrides")
        if canonical(o.value) == canonical(plan.value):
            raise HTTPException(422, f"the override for {o.path} is the value it would inherit; leave it out")
        seen.add(o.path)
        out.append((node, o.value))
    return out


@router.post("/consolidations", **op("consolidate", "Move a repeated value up the tree", "Import and tidy up", m.Consolidated))
def move_up(
    req: Consolidate,
    response: Response,
    if_match: str | None = IfMatch(),
    principal: Principal = editor,
    session: Session = DbSession,
) -> dict[str, Any]:
    """Set ``key`` once on ``target``, remove it from the nodes below that repeat the value,
    and set the overrides, all under one revision."""
    rev, preview = begin(session, if_match, req.dry_run, actor=principal.actor, message=req.message or f"consolidate {req.key} on {req.target}")
    wanted = Wanted(True, req.value) if "value" in req.model_fields_set else NO_VALUE
    plan = _plan(session, req.key, req.target, wanted)
    overrides = _override_nodes(session, plan, req.overrides)

    key = req.key
    writes = ([(plan.target, plan.target_value)] if plan.writes_target else []) + overrides
    for node, value in writes:
        _check_value(session, key, value, node.path)
    live = {r.node_id: r for r in session.scalars(select(NodeVariable).where(NodeVariable.key == key, NodeVariable.deleted_rev.is_(None)))}

    def doc(node: Node, value: Any) -> dict[str, Any]:
        return {"path": node.path, "key": key, "value": value}

    old = live.get(plan.target.id)
    before = doc(plan.target, old.value) if old is not None else None
    for node in plan.sources:
        live[node.id].deleted_rev = rev.id
    if plan.writes_target and old is not None:
        old.deleted_rev = rev.id
    session.flush()  # close before reopening
    for node, value in writes:
        session.add(NodeVariable(node_id=node.id, key=key, value=value, created_rev=rev.id))
    session.flush()
    keys = review_keys(session, rev)  # no check_export: a value cannot make group or host names collide

    for node in plan.sources:
        _audit(session, principal, rev, "variable.unset", "node_variable", _var_target(node, key), doc(node, live[node.id].value), None)
    for node, value in writes:
        _audit(session, principal, rev, "variable.set", "node_variable", _var_target(node, key), before if node is plan.target else None, doc(node, value))

    own = {o.path for o in req.overrides}
    inherits = [n.path for n in plan.gaps if n.path not in own]
    body = {
        "key": key,
        "target": plan.target.path,
        "value": plan.value,
        "target_value": plan.target_value,
        "writes_target": plan.writes_target,
        "removed": [n.path for n in plan.sources[: consolidate.LIMIT]],
        "removed_total": len(plan.sources),
        "overrides": [o.model_dump() for o in req.overrides],
        "inherits": inherits[: consolidate.LIMIT],
        "inherits_total": len(inherits),
        **keys,
    }
    return answer(session, response, rev, preview, body)
