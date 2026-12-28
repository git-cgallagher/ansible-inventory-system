"""What the API answers, for the OpenAPI document (``/openapi.json``, Swagger at ``/docs``).

These models **describe** the answers; they never touch them. Routes keep returning plain
dicts (``ais.openapi.op`` attaches a model as documentation only), so a large export is not
validated on its way out and an answer never loses a field a model forgot. What keeps the two
together is the test suite: ``tests/conftest.py``'s ``AuthClient`` checks every answer of every
test against the document, unknown fields included.

A field with a default may be absent from an answer; ``| None`` without one is always there and
may be null.
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from ais.models import MergeStrategy, NodeKind, Role

# The largest node or revision id (PostgreSQL's integer). Anything outside is refused with a 422
# instead of failing inside the database.
MAX_ID = 2**31 - 1
RowId = Annotated[int, Field(ge=0, le=MAX_ID)]

Vars = dict[str, Any]


# ---------------------------------------------------------------------- errors


class ValidationIssue(BaseModel):
    """One invalid field of a request."""

    type: str
    loc: list[str | int] = Field(description="Where: `body`, `query`, `path` or `header`, then the field")
    msg: str
    input: Any = None
    ctx: Vars | None = None


class ErrorDetail(BaseModel):
    """A refusal a program can act on. More fields depend on `error`: `expected` and `current`
    for `stale revision`, `nodes` and `hosts` for `subtree not empty`, `conflicts` for a refused revert."""

    model_config = {"extra": "allow"}

    error: str = Field(description="What kind of refusal, such as `stale revision`")
    message: str | None = Field(default=None, description="The same for people")


class Error(BaseModel):
    detail: str | ErrorDetail | list[ValidationIssue]


# ---------------------------------------------------------------------- system


class Health(BaseModel):
    status: Literal["ok"]
    version: str
    oidc: bool = Field(description="Single sign-on is configured")


class Ready(BaseModel):
    status: Literal["ok"]


class HealthCheck(BaseModel):
    name: Literal["database", "memory", "disk", "history"]
    status: Literal["ok", "warning", "failed", "unknown"] = Field(description="`unknown`: the server cannot see this")
    message: str


class ProcessHealth(BaseModel):
    """The API process only, not the machine and not PostgreSQL."""

    started_at: dt.datetime
    uptime_seconds: int
    cpu_percent: float = Field(description="Percent of one core, over the last `cpu_window_seconds`; can exceed 100")
    cpu_window_seconds: float = Field(description="Time since the reading before this one (or since the start)")
    cpu_seconds: float = Field(description="CPU time used since the start")
    cpu_count: int | None
    memory_bytes: int = Field(description="Resident memory")
    memory_limit_bytes: int | None = Field(description="The container's limit; null without one")
    memory_percent: float | None = Field(description="Of the limit; null without one")


class TableSize(BaseModel):
    name: str
    size_bytes: int = Field(description="With its indexes")


class DatabaseHealth(BaseModel):
    kind: Literal["postgresql", "sqlite"]
    version: str
    started_at: dt.datetime | None = Field(description="Null on SQLite, which has no server")
    uptime_seconds: int | None
    size_bytes: int = Field(description="On disk, history included")
    tables: list[TableSize] = Field(description="Largest first; empty on SQLite")
    disk_total_bytes: int | None = Field(description="Of the disk the database is on; null on PostgreSQL, whose disk the API cannot see")
    disk_free_bytes: int | None


class HistoryHealth(BaseModel):
    """The background task that stores each host's history."""

    enabled: bool
    running: bool
    revision: int = Field(description="The newest revision")
    passed: int = Field(description="The newest revision the task has handled")
    behind_seconds: int = Field(description="Age of the oldest revision still to handle; 0 when there is none")


class SystemHealth(BaseModel):
    status: Literal["ok", "warning", "failed"] = Field(description="The worst of `checks`; `unknown` does not count")
    version: str
    checks: list[HealthCheck]
    process: ProcessHealth
    database: DatabaseHealth
    history: HistoryHealth


# ------------------------------------------------------------------------ auth


class SessionOut(BaseModel):
    token: str = Field(description="Send it as `Authorization: Bearer <token>`")
    expires_at: dt.datetime | None
    role: Role
    email: str


class UserOut(BaseModel):
    id: int
    email: str
    display_name: str | None
    auth_source: str
    role: Role
    is_active: bool
    created_at: dt.datetime | None


class TokenOut(BaseModel):
    id: int
    user_id: int
    name: str
    prefix: str = Field(description="The token's first characters, to recognize it by")
    kind: str = Field(description="`personal` or `session` (from a login)")
    role: Role | None = Field(description="Caps the token below its user's role")
    expires_at: dt.datetime | None
    last_used: dt.datetime | None
    revoked_at: dt.datetime | None
    created_at: dt.datetime | None


class NewToken(TokenOut):
    token: str = Field(description="The token itself, shown only in this answer")


class LookOut(BaseModel):
    mode: str
    theme: str
    custom: dict[str, str] | None = None


class Me(BaseModel):
    user: UserOut
    role: Role = Field(description="What this token may do")
    token: TokenOut | None
    look: LookOut | None


# ----------------------------------------------------------------------- nodes


class NodeOut(BaseModel):
    id: int | None = Field(description="Changes whenever the node is moved or renamed, so prefer the path. Null in a dry run that would create it")
    parent_id: int | None
    kind: NodeKind
    name: str
    inventory_name: str | None = Field(description="Group name to use instead of the one made from the path")
    path: str
    depth: int
    meta: Vars = Field(description="Free-form data for other tools; never sent to Ansible")
    created_rev: int | None
    deleted_rev: int | None


class NodeWithVars(NodeOut):
    vars: Vars = Field(description="The node's own variables, without inherited ones")


class NodeDetail(NodeWithVars):
    profiles: list[str] = Field(description="Attached profiles, lowest precedence first")


class NodeCounts(BaseModel):
    children: int
    groups: int = Field(description="Groups anywhere below")
    hosts: int = Field(description="Hosts anywhere below")
    vars: int
    profiles: int


class MapNode(NodeOut):
    counts: NodeCounts


class NodeMap(BaseModel):
    revision: int
    node: MapNode
    children: list[MapNode]
    offset: int
    limit: int


# --------------------------------------------------------------- write answers


class ImpactChange(BaseModel):
    from_: Any = Field(alias="from")
    to: Any


class ImpactHost(BaseModel):
    host: str
    path: str
    status: Literal["added", "removed", "changed"]
    added: Vars | None = Field(default=None, description="Variables the host gains")
    removed: Vars | None = Field(default=None, description="Variables the host loses")
    changed: dict[str, ImpactChange] | None = None
    joined: list[str] | None = Field(default=None, description="Groups the host joins")
    left: list[str] | None = Field(default=None, description="Groups the host leaves")
    moved_from: str | None = None


class ImpactGroup(BaseModel):
    group: str
    joined: int
    left: int


class Impact(BaseModel):
    """What a write would do to the hosts. Lists are cut at `limit`, counts never."""

    total: int = Field(description="Hosts affected")
    vars_changed: int
    added: int
    removed: int
    regrouped: int
    moved: int
    hosts: list[ImpactHost]
    groups: list[ImpactGroup]
    groups_total: int
    limit: int
    truncated: bool


class KeyWarning(BaseModel):
    key: str
    path: str
    did_you_mean: str
    declared: bool
    message: str


class Written(BaseModel):
    revision: int = Field(description="The inventory's revision now: the next write's `If-Match`")
    changed: bool = Field(description="False when everything was already as asked; no revision was made")
    dry_run: bool
    impact: Impact | None = Field(default=None, description="Only in a dry run")


class WrittenKeys(Written):
    warnings: list[KeyWarning] | None = Field(default=None, description="Undeclared variables that look like typos")
    warnings_total: int | None = None


class WrittenNode(NodeWithVars):
    profiles: list[str] | None = Field(default=None, description="The profiles attached with it, lowest precedence first (only when it was just created)")


class NodeWritten(WrittenKeys):
    node: WrittenNode


class MovedNode(BaseModel):
    old_id: int
    id: int | None
    from_: str = Field(alias="from")
    to: str


class NodeMoved(Written):
    node: NodeWithVars
    moved: list[MovedNode] = Field(description="Every node of the subtree, with its old and new id")


class NodeDeleted(Written):
    deleted: list[str] = Field(description="Paths")
    nodes: int
    hosts: int


class RestoredNode(BaseModel):
    path: str
    old_id: int | None
    id: int | None = None


class NodeRestored(WrittenKeys):
    node: NodeWithVars
    path: str
    from_revision: int
    nodes: int
    hosts: int
    variables_set: int
    tags: list[str]
    restored: list[RestoredNode]


class VarOut(BaseModel):
    node_id: int
    key: str
    value: Any


class VarWritten(WrittenKeys):
    node_id: int
    key: str
    value: Any


class VarDeleted(Written):
    node_id: int
    key: str


class ImportResult(WrittenKeys):
    nodes_created: int
    variables_set: int
    definitions: list[str] = Field(description="Names of the definitions that changed")
    tags: list[str]
    profiles: list[str]
    attachments: int


class BatchResult(BaseModel):
    op: str
    path: str | None = Field(default=None, description="The node, for operations on one")
    key: str | None = None
    tag: str | None = None
    changed: bool = Field(description="False when it was already so")
    id: int | None = Field(default=None, description="The new node's id (`create_node`; null in a dry run)")
    nodes: int | None = Field(default=None, description="How many nodes went (`delete_node`)")


class BatchWritten(WrittenKeys):
    results: list[BatchResult] = Field(description="One per operation, in the order sent")
    operations_changed: int


# ----------------------------------------------------------------- definitions


class DefinitionOut(BaseModel):
    name: str
    merge_strategy: MergeStrategy
    description: str | None
    json_schema: Vars | None


class DefinitionWritten(Written):
    definition: DefinitionOut


class NameDeleted(Written):
    name: str


# ------------------------------------------------------------------------ tags


class TagOut(BaseModel):
    name: str
    description: str | None
    members: list[str] = Field(description="Paths; a group brings in every host below it")


class TagWritten(Written):
    tag: TagOut


# -------------------------------------------------------------------- profiles


class ProfileSummary(BaseModel):
    name: str
    description: str | None
    keys: list[str]
    attached: int = Field(description="How many nodes it is attached to")


class ProfileDoc(BaseModel):
    name: str
    description: str | None
    vars: Vars


class Attachment(BaseModel):
    path: str
    kind: NodeKind
    position: int


class ProfileOut(ProfileDoc):
    revision: int
    attached: list[Attachment]


class ProfileWritten(WrittenKeys):
    profile: ProfileDoc


class ProfileDeleted(Written):
    name: str
    detached: list[str]


class NodeProfilesWritten(Written):
    node_id: int
    path: str
    profiles: list[str]


# ----------------------------------------------------------- render and export


class ExportGroup(BaseModel):
    path: str
    children: list[str]
    hosts: list[str]
    vars: Vars


class ExportHost(BaseModel):
    path: str
    vars: Vars


class Export(BaseModel):
    """The whole inventory as the Ansible plugin reads it: variables sit where they are set."""

    revision: int
    groups: dict[str, ExportGroup]
    hosts: dict[str, ExportHost]
    tags: dict[str, list[str]]


class Provenance(BaseModel):
    path: str | None
    group: str
    strategy: MergeStrategy
    value: Any
    profile: str | None = None
    source: str | None = None


class TemplateError(BaseModel):
    model_config = {"extra": "allow"}

    message: str


class Rendered(BaseModel):
    revision: int
    host: str | None
    path: str
    group_names: list[str]
    chain: list[str]
    resolved: Vars = Field(description="Every variable the host gets, templates as written")
    provenance: dict[str, list[Provenance]] = Field(description="Which nodes set each variable, root first")
    profiles: dict[str, list[str]]
    rendered: Vars | None = Field(default=None, description="The variables with their templates evaluated")
    errors: dict[str, TemplateError] | None = Field(default=None, description="Templates that could not be evaluated")


# ---------------------------------------------------------------------- search


class SearchHead(BaseModel):
    revision: int
    key: str
    strategy: MergeStrategy
    declared: bool
    subtree: str | None
    value: Any = None
    total: int
    limit: int
    offset: int


class WhereSetNode(BaseModel):
    id: int
    path: str
    kind: NodeKind
    value: Any
    profile: str | None = None
    source: str | None = None
    effective: Any = None
    above_subtree: bool | None = None


class ProfileValue(BaseModel):
    name: str
    value: Any


class WhereSet(SearchHead):
    nodes: list[WhereSetNode]
    profiles: list[ProfileValue]


class HostValue(BaseModel):
    host: str
    path: str
    value: Any = None
    from_: str | None = Field(default=None, alias="from", description="The deepest node that sets it (absent, like `value`, with `missing`)")
    profile: str | None = None
    source: str | None = None
    sources: list[str] | None = None


class ValueCount(BaseModel):
    value: Any
    hosts: int


class HostValues(SearchHead):
    with_key: int
    without_key: int
    values: list[ValueCount]
    values_truncated: bool
    hosts: list[HostValue]


class FoundKey(BaseModel):
    key: str
    strategy: MergeStrategy
    declared: bool
    nodes: int = Field(description="How many nodes set it, themselves or through an attached profile (`total` of `GET /vars`)")
    values: list[Any] = Field(description="The most common of the values they set")
    values_total: int = Field(description="How many distinct values they set")


class FoundKeys(BaseModel):
    revision: int
    q: str
    subtree: str | None
    value: Any = None
    total: int
    limit: int
    offset: int
    keys: list[FoundKey]


class KeyUse(BaseModel):
    key: str
    nodes: int
    profiles: int
    declared: bool


class KeysInUse(BaseModel):
    revision: int
    total: int
    keys: list[KeyUse]


class ValueUse(BaseModel):
    value: Any
    nodes: int
    profiles: int


class ValuesInUse(BaseModel):
    revision: int
    key: str
    total: int
    values: list[ValueUse]


class LintKey(BaseModel):
    key: str
    did_you_mean: str
    declared: bool
    nodes: int
    paths: list[str]


class Lint(BaseModel):
    revision: int
    total: int
    keys: list[LintKey]
    strict: bool


# --------------------------------------------------------------------- history


class RevisionOut(BaseModel):
    id: int
    actor: str
    source: str
    ts: dt.datetime | None
    message: str | None
    change: str | None


class AuditOut(BaseModel):
    id: int
    ts: dt.datetime | None
    actor: str
    action: str
    target_type: str
    target_id: str
    before: Any
    after: Any
    source: str
    request_id: str | None
    revision: int | None
    change: str | None
    key: str | None


class Absence(BaseModel):
    from_: int = Field(alias="from", description="The revision that deleted the host")
    to: int | None = Field(description="The revision that brought it back; null while it is gone")


class SnapshotRow(BaseModel):
    revision: int = Field(description="Where the state was stored: the newest revision when the background pass ran")
    changed_revision: int | None = Field(description="The revision that made the change; null when it cannot be told")
    changed_after: int | None = Field(description="The change is after this revision (the pass before), and at or before `revision`")
    resolved_hash: str
    created_at: dt.datetime | None
    absent: list[Absence] = Field(description="When the host did not exist, after this state and before the next")


class SnapshotOut(BaseModel):
    host: str
    revision: int
    stored_revision: int | None
    resolved_hash: str
    resolved: Vars
    created_at: dt.datetime | None


class SnapshotPassOut(BaseModel):
    revision: int
    finished_at: dt.datetime | None
    hosts_checked: int
    rows_written: int
    seconds: float


class SnapshotStatus(BaseModel):
    revision: int
    passed: int
    behind: bool
    last_pass: SnapshotPassOut | None
    rows: int
    worker: bool


class HostDiff(BaseModel):
    host: str
    from_: int = Field(alias="from")
    to: int
    from_hash: str
    to_hash: str
    added: Vars
    removed: Vars
    changed: dict[str, ImpactChange]
    identical: bool


# ---------------------------------------------------------------------- revert


class RevertOperation(BaseModel):
    reverts: int
    action: str
    target_type: str
    target_id: str
    summary: str
    before: Any
    after: Any


class RevertConflict(BaseModel):
    revision: int
    action: str
    target: str
    actor: str
    ts: str | None
    change: str | None
    reverting: int
    reverting_action: str
    on: str
    already_reverted: bool


class Reverted(WrittenKeys):
    reverted: list[int]
    operations: list[RevertOperation]
    forced_over: list[RevertConflict]
    notes: list[str]
    hosts_changed: int | None = Field(default=None, description="Older name of `impact.total`")
    hosts: list[ImpactHost] | None = Field(default=None, description="Older name of `impact.hosts`")


# ----------------------------------------------------------------- consolidate


class Suggestion(BaseModel):
    key: str
    strategy: MergeStrategy
    declared: bool
    value: Any
    target: str
    kind: NodeKind
    nodes: int
    saves: int
    hosts: int
    hosts_with_value: int
    gaps: int


class Suggestions(BaseModel):
    revision: int
    subtree: str | None
    key: str | None
    min_share: float
    total: int
    limit: int
    offset: int
    suggestions: list[Suggestion]


class PlanCurrent(BaseModel):
    value: Any
    from_: str = Field(alias="from")


class PlanValue(BaseModel):
    value: Any
    nodes: int


class PlanNode(BaseModel):
    path: str
    kind: NodeKind
    hosts: int


class PlanKeep(PlanNode):
    value: Any
    profile: str | None


class ConsolidatePlan(BaseModel):
    revision: int
    key: str
    strategy: MergeStrategy
    target: str
    kind: NodeKind
    value: Any
    target_value: Any
    writes_target: bool
    current: PlanCurrent | None
    values: list[PlanValue]
    sources: list[PlanNode]
    sources_total: int
    keeps: list[PlanKeep]
    keeps_total: int
    gaps: list[PlanNode]
    gaps_total: int
    gap_hosts: int
    can_override: bool
    suggest: Literal["inherit", "override"]
    limit: int


class OverrideOut(BaseModel):
    path: str
    value: Any


class Consolidated(WrittenKeys):
    key: str
    target: str
    value: Any
    target_value: Any
    writes_target: bool
    removed: list[str]
    removed_total: int
    overrides: list[OverrideOut]
    inherits: list[str]
    inherits_total: int
