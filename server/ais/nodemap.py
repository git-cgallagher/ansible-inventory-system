"""One node and a page of its children with counts (``GET /api/v1/nodes/{ref}/map``).

What the web UI's Map page draws: per node its direct children, the groups and hosts below
it, and how many variables and profiles it sets itself. One level per call and at most
``limit`` children, so the answer stays small at any tree size (docs/scale.md).

The subtree counts come from one recursive walk over ``parent_id``. Its join condition is the
prefix of ``uq_node_parent_name_live`` (live rows only), so it reads the subtree and nothing
else, on SQLite and PostgreSQL alike. Only live rows: this is the tree as it is now.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ais.models import Node, NodeKind, NodeVariable, ProfileAttachment

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
_HOST_LAST = case((Node.kind == NodeKind.host, 1), else_=0)


def child_page(session: Session, node: Node, *, offset: int, limit: int) -> list[Node]:
    """A page of the live children: groups first, then hosts, each by name (like folders)."""
    stmt = select(Node).where(Node.parent_id == node.id, Node.deleted_rev.is_(None)).order_by(_HOST_LAST, Node.name, Node.id)
    return list(session.scalars(stmt.offset(offset).limit(limit)))


def _below(session: Session, node: Node) -> dict[int, tuple[int, int]]:
    """Child id -> (groups, hosts) strictly below it, for every non-host child of ``node``."""
    walk = (
        select(Node.id.label("top"), Node.id.label("id"), Node.kind.label("kind"))
        .where(Node.parent_id == node.id, Node.deleted_rev.is_(None), Node.kind != NodeKind.host)
        .cte("walk", recursive=True)
    )
    walk = walk.union_all(
        select(walk.c.top, Node.id, Node.kind).join(walk, Node.parent_id == walk.c.id).where(Node.deleted_rev.is_(None))
    )
    hosts = func.sum(case((walk.c.kind == NodeKind.host, 1), else_=0))
    rows = session.execute(select(walk.c.top, func.count(), hosts).group_by(walk.c.top))
    return {top: (total - n_hosts - 1, n_hosts) for top, total, n_hosts in rows}  # - 1: the child itself


def _per_node(session: Session, model: Any, ids: list[int]) -> dict[int, int]:
    stmt = select(model.node_id, func.count()).where(model.node_id.in_(ids), model.deleted_rev.is_(None)).group_by(model.node_id)
    return {node_id: n for node_id, n in session.execute(stmt)}


def node_map(session: Session, node: Node, *, offset: int = 0, limit: int = DEFAULT_LIMIT) -> tuple[dict[int, dict[str, int]], list[Node]]:
    """(counts by node id for ``node`` and the page, the page). Children come groups first,
    then hosts, each by name. ``limit`` is at most ``MAX_LIMIT``, so the id lists stay short."""
    live_child = (Node.parent_id == node.id, Node.deleted_rev.is_(None))
    page = child_page(session, node, offset=offset, limit=limit)
    by_kind = dict(session.execute(select(_HOST_LAST, func.count()).where(*live_child).group_by(_HOST_LAST)).all())
    below = _below(session, node)
    direct_groups, direct_hosts = by_kind.get(0, 0), by_kind.get(1, 0)

    ids = [node.id, *(n.id for n in page)]
    own_vars = _per_node(session, NodeVariable, ids)
    attached = _per_node(session, ProfileAttachment, ids)
    direct = dict(
        session.execute(
            select(Node.parent_id, func.count()).where(Node.parent_id.in_(ids), Node.deleted_rev.is_(None)).group_by(Node.parent_id)
        ).all()
    )
    subtree = {n.id: below.get(n.id, (0, 0)) for n in page}
    subtree[node.id] = (direct_groups + sum(g for g, _h in below.values()), direct_hosts + sum(h for _g, h in below.values()))
    counts = {
        i: {"children": direct.get(i, 0), "groups": subtree[i][0], "hosts": subtree[i][1], "vars": own_vars.get(i, 0), "profiles": attached.get(i, 0)}
        for i in ids
    }
    return counts, page
