"""Consolidation: move a variable that several nodes repeat up to a node above them.

Read-only analysis; ``ais.api_consolidate`` applies it. Two questions:

* ``suggestions``: which (key, value) pairs are repeated in at least two branches below one
  node, so that setting the value there once takes fewer places than now.
* ``plan``: for one key and one target node, what moving it up means for every node below:

  - ``sources``: nodes that set exactly the value and lose it, because they then inherit it
    (no host below one changes, whatever the merge strategy);
  - ``keeps``: nodes that set the key and stay as they are (another value, or a profile
    attached there that would show through if the node's own value went);
  - ``gaps``: the topmost branches where nothing sets the key. They start inheriting the
    value, unless the caller gives them an override.

``replace`` keys: no host under a source or a keep changes; only hosts in gaps can. Ansible
cannot unset a variable, so a gap that has no value today either inherits the new one or gets
some value of its own.

Fold keys (``merge``, ``append``, ``unique_append``) add up down the path, so nothing below can
opt out: overrides are refused, and a keep gets the moved value *as well*. The order counts, so
a source is only ever the first contribution below the target: one that comes after another
node's or an attached profile's would move in front of it and change the result. When the
target contributes already, its value becomes the fold of both, unless their types differ in a
way that makes that another result (refused). ``suggestions`` offers a fold key only when every
branch below starts with the same contribution, which changes no host.

A profile's value is never moved: it belongs to the profile. It counts as setting the key at
every node the profile is attached to (``Snapshot.layers``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from ais.models import MergeStrategy, Node, NodeKind
from ais.resolver import Snapshot, _emitted, fold, load_snapshot
from ais.varsearch import NO_VALUE, Wanted, canonical

LIMIT = 200  # entries per list in an answer; the totals are always exact
MIN_SHARE = 0.5  # suggest a value only where at least this share of the hosts below has it


class ConsolidateError(ValueError):
    """A consolidation that makes no sense as asked (HTTP 422)."""


@dataclass
class _Setter:
    """What one node contributes for one key."""

    owns: bool = False
    own: Any = None
    profile: str | None = None  # the last attached profile that sets the key
    profile_value: Any = None

    @property
    def value(self) -> Any:
        return self.own if self.owns else self.profile_value


def _setters(snap: Snapshot) -> dict[str, dict[int, _Setter]]:
    """key -> node id -> what the node contributes, for every key in ``snap``."""
    out: dict[str, dict[int, _Setter]] = {}
    for node_id in snap.vars_by_node.keys() | snap.profiles.keys():
        for name, values in snap.layers(node_id):
            for key, value in values.items():
                s = out.setdefault(key, {}).setdefault(node_id, _Setter())
                if name is None:
                    s.owns, s.own = True, value
                else:
                    s.profile, s.profile_value = name, value
    return out


def _hosts_below(snap: Snapshot) -> Counter[int]:
    """Node id -> hosts at or below it."""
    out: Counter[int] = Counter()
    for node in snap.nodes.values():
        if node.kind is NodeKind.host:
            at: Node | None = node
            while at is not None:
                out[at.id] += 1
                at = snap.nodes.get(at.parent_id) if at.parent_id is not None else None
    return out


def _marked(snap: Snapshot, setters: dict[int, _Setter]) -> set[int]:
    """The setters and all their ancestors: a node outside has no setter at or below it."""
    out: set[int] = set()
    for node_id in setters:
        at: int | None = node_id
        while at is not None and at not in out:
            out.add(at)
            at = snap.nodes[at].parent_id
    return out


def _current(snap: Snapshot, node: Node, key: str) -> dict[str, Any] | None:
    """What a host directly under ``node`` gets for ``key`` today, and from where."""
    for anc in reversed(snap.chain(node)):
        if snap.sets(anc.id, key):
            return {"value": _emitted(snap, anc)[key], "from": anc.path}
    return None


def _folds_alike(snap: Snapshot, node: Node, key: str, own: Any, value: Any) -> bool:
    """Whether ``fold(own, value)`` stored on ``node`` gives what ``own`` there and ``value``
    right below gives. It does, except where a type mismatch makes ``fold`` replace: then
    folding the two first loses the replacement of what ``node`` inherits."""
    strategy = snap.strategy(key)
    acc = None
    for anc in snap.chain(node):
        for name, values in snap.layers(anc.id):
            if key in values and not (anc.id == node.id and name is None):
                acc = fold(strategy, acc, values[key])
    apart = fold(strategy, fold(strategy, acc, own), value)
    return canonical(apart) == canonical(fold(strategy, acc, fold(strategy, own, value)))


# --------------------------------------------------------------------- plan


@dataclass
class Plan:
    revision: int
    key: str
    strategy: MergeStrategy
    target: Node
    value: Any  # what the sources hold
    target_value: Any  # what the target's own value becomes (the fold of both for a fold key)
    writes_target: bool  # False when the target's hosts get the value already
    current: dict[str, Any] | None  # what the target's hosts get today (``value``, ``from``)
    values: list[dict[str, Any]]  # the values that could be moved, most used first
    sources: list[Node] = field(default_factory=list)
    keeps: list[dict[str, Any]] = field(default_factory=list)
    gaps: list[Node] = field(default_factory=list)
    hosts: Counter[int] = field(default_factory=Counter)

    @property
    def folds(self) -> bool:
        return self.strategy is not MergeStrategy.replace

    @property
    def suggest(self) -> str:
        """What to do with the gaps: ``override`` (keep today's value) when they have another
        value today, which the move would change; else ``inherit``."""
        if self.folds or self.current is None or canonical(self.current["value"]) == canonical(self.value):
            return "inherit"
        return "override"

    def body(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "strategy": self.strategy.value,
            "target": self.target.path,
            "kind": self.target.kind.value,
            "value": self.value,
            "target_value": self.target_value,
            "writes_target": self.writes_target,
            "current": self.current,
            "values": self.values[:LIMIT],
            "sources": [{"path": n.path, "kind": n.kind.value, "hosts": self.hosts[n.id]} for n in self.sources[:LIMIT]],
            "sources_total": len(self.sources),
            "keeps": self.keeps[:LIMIT],
            "keeps_total": len(self.keeps),
            "gaps": [{"path": n.path, "kind": n.kind.value, "hosts": self.hosts[n.id]} for n in self.gaps[:LIMIT]],
            "gaps_total": len(self.gaps),
            "gap_hosts": sum(self.hosts[n.id] for n in self.gaps),
            "can_override": not self.folds,
            "suggest": self.suggest,
            "limit": LIMIT,
        }


def plan(session: Session, key: str, target: str, wanted: Wanted = NO_VALUE) -> Plan:
    """What moving ``key`` up to ``target`` does at the current revision. Without ``wanted``
    the value most nodes below repeat. ``KeyError`` for an unknown target,
    ``ConsolidateError`` for a host or when nothing below could be moved."""
    snap = load_snapshot(session, None, target, keys=[key])
    top = snap.by_path[target]
    if top.kind is NodeKind.host:
        raise ConsolidateError(f"{target} is a host: nothing is below it. Choose a group")
    strategy = snap.strategy(key)
    folds = strategy is not MergeStrategy.replace
    setters = _setters(snap).get(key, {})
    marked = _marked(snap, setters)

    # Values that can be moved: the first setter on each way down, when it is the node's own.
    movable: Counter[str] = Counter()
    first: dict[str, Any] = {}
    stack = list(reversed(snap.children(top)))
    while stack:
        n = stack.pop()
        s = setters.get(n.id)
        if s is None:
            stack.extend(reversed(snap.children(n)) if n.id in marked else ())
        elif s.owns and s.profile is None:
            movable[canonical(s.own)] += 1
            first.setdefault(canonical(s.own), s.own)
    if not movable:
        raise ConsolidateError(f"nothing below {target} sets {key} itself, so there is nothing to move up")
    chosen = canonical(wanted.value) if wanted.given else movable.most_common(1)[0][0]
    if chosen not in movable:
        raise ConsolidateError(f"nothing directly movable below {target} sets {key} to {chosen}")
    value = first[chosen]

    current = _current(snap, top, key)
    own = setters.get(top.id)
    if folds:
        target_value = value
        if own is not None and own.owns:
            target_value = fold(strategy, own.own, value)
            if not _folds_alike(snap, top, key, own.own, value):
                raise ConsolidateError(f"{target} sets {key} itself, to a value of another type than {chosen}: adding the two there would change the hosts below")
        writes = own is None or not own.owns or canonical(target_value) != canonical(own.own)
    else:
        target_value = value
        writes = current is None or canonical(current["value"]) != chosen
    out = Plan(
        revision=snap.revision,
        key=key,
        strategy=strategy,
        target=top,
        value=value,
        target_value=target_value,
        writes_target=writes,
        current=current,
        values=[{"value": first[c], "nodes": n} for c, n in movable.most_common()],
        hosts=_hosts_below(snap),
    )

    # (node, the nearest setter above it below the target: "" none, "moved" or "kept")
    walk = [(n, "") for n in reversed(snap.children(top))]
    while walk:
        n, above = walk.pop()
        s = setters.get(n.id)
        if s is not None:
            if s.owns and canonical(s.own) == chosen and s.profile is None and (above == "" or (above == "moved" and not folds)):
                out.sources.append(n)
                above = "moved"
            else:
                out.keeps.append({"path": n.path, "kind": n.kind.value, "hosts": out.hosts[n.id], "value": s.value, "profile": s.profile})
                above = "kept"
        elif n.id not in marked:
            if not above:
                out.gaps.append(n)
            continue
        walk.extend((c, above) for c in reversed(snap.children(n)))
    return out


# -------------------------------------------------------------- suggestions


@dataclass
class _Below:
    """One key, everything at or below one node, by canonical value."""

    moves: Counter[str] = field(default_factory=Counter)  # own values that a move up could remove
    hosts: Counter[str] = field(default_factory=Counter)  # hosts by the value they get from below
    open_hosts: int = 0  # hosts that no node here gives a value
    gaps: int = 0  # topmost branches without a setter
    uniform: bool = True  # every first setter is a movable own value (fold keys)


def suggestions(
    session: Session, *, subtree: str | None = None, key: str | None = None, min_share: float = MIN_SHARE, limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    """Values worth moving up, the ones that change the fewest hosts first.

    A suggestion is a target node, a key and a value such that at least two of the target's
    branches repeat the value, the move ends with fewer places setting the key (``saves``,
    counting the overrides that would keep today's value in the gaps), and at least
    ``min_share`` of the hosts below the target have the value already. ``subtree`` limits the
    targets; ``KeyError`` when it does not exist."""
    snap = load_snapshot(session, None, subtree, keys=[key] if key else None)
    hosts = _hosts_below(snap)
    items: list[dict[str, Any]] = []
    for k, setters in _setters(snap).items():
        repeated = Counter(canonical(s.own) for s in setters.values() if s.owns)
        if not repeated or repeated.most_common(1)[0][1] < 2:
            continue
        items.extend(_suggest_key(snap, k, setters, hosts, min_share, subtree))
    items.sort(  # the least disturbing first, then the ones that save most
        key=lambda i: (-(i["hosts_with_value"] / i["hosts"] if i["hosts"] else 0.0), -i["saves"], i["key"], i["target"])
    )
    return {
        "revision": snap.revision,
        "subtree": subtree,
        "key": key,
        "min_share": min_share,
        "total": len(items),
        "limit": limit,
        "offset": offset,
        "suggestions": items[offset : offset + limit],
    }


def _suggest_key(snap: Snapshot, key: str, setters: dict[int, _Setter], hosts: Counter[int], min_share: float, subtree: str | None) -> Iterator[dict[str, Any]]:
    strategy = snap.strategy(key)
    folds = strategy is not MergeStrategy.replace
    marked = _marked(snap, setters)
    raw = {canonical(s.own): s.own for s in setters.values() if s.owns}
    below: dict[int, _Below] = {}
    # Deepest first, so the children are done; one pass, however many nodes set the key.
    for node in sorted((snap.nodes[i] for i in marked), key=lambda n: -n.path.count(".")):
        inside = subtree is None or node.path == subtree or node.path.startswith(subtree + ".")
        sum_ = _Below()
        branches: Counter[str] = Counter()
        for c in snap.children(node) if inside else ():
            got = below.pop(c.id, None)
            if got is None:  # nothing at or below this child sets the key
                sum_.gaps += 1
                sum_.open_hosts += hosts[c.id]
                continue
            sum_.moves.update(got.moves)
            sum_.hosts.update(got.hosts)
            branches.update(got.moves.keys())
            sum_.gaps += got.gaps
            sum_.open_hosts += got.open_hosts
            sum_.uniform = sum_.uniform and got.uniform
        repeated = [c for c, n in branches.items() if n >= 2]
        if repeated:
            current = _current(snap, node, key)
            now = canonical(current["value"]) if current is not None else None
            own = setters.get(node.id)
            for c in repeated:
                if folds:
                    if sum_.gaps or not sum_.uniform or len(sum_.moves) > 1:
                        continue
                    if own is not None and own.owns and not _folds_alike(snap, node, key, own.own, raw[c]):
                        continue
                    with_value, saves = hosts[node.id], sum_.moves[c] - (0 if own is not None and own.owns else 1)
                else:
                    applies = now == c
                    with_value = sum_.hosts[c] + (sum_.open_hosts if applies else 0)
                    saves = sum_.moves[c] - (0 if applies or (own is not None and own.owns) else 1)
                    if now is not None and not applies:
                        saves -= sum_.gaps  # each needs an override to keep today's value
                if saves < 1 or with_value < min_share * hosts[node.id]:
                    continue
                yield {
                    "key": key,
                    "strategy": strategy.value,
                    "declared": key in snap.strategies,
                    "value": raw[c],
                    "target": node.path,
                    "kind": node.kind.value,
                    "nodes": sum_.moves[c],
                    "saves": saves,
                    "hosts": hosts[node.id],
                    "hosts_with_value": with_value,
                    "gaps": sum_.gaps,
                }
        s = setters.get(node.id)
        if s is not None:
            c = canonical(s.value)
            movable = s.owns and s.profile is None
            if node.kind is NodeKind.host:
                sum_.open_hosts = 1
            sum_.hosts[c] += sum_.open_hosts
            sum_.open_hosts = sum_.gaps = 0
            sum_.uniform = movable
            # Below a setter only the same value could go too; for a fold key the first one only.
            sum_.moves = Counter({c: 1 + (0 if folds else sum_.moves[c])}) if movable else Counter()
        below[node.id] = sum_

