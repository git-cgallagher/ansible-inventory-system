export type Role = "viewer" | "editor" | "admin";
export type Strategy = "replace" | "merge" | "append" | "unique_append";

export interface Session {
  token: string;
  email: string;
  role: Role;
  expires_at?: string | null;
}

export interface InvNode {
  id: number;
  parent_id: number | null;
  kind: "all" | "business" | "tier" | "datacenter" | "group" | "host";
  name: string;
  inventory_name: string | null;
  path: string;
  depth: number;
  meta: Record<string, unknown>;
  created_rev: number | null;
  deleted_rev: number | null;
  vars?: Record<string, unknown>;
  profiles?: string[]; // in application order (`GET /nodes/{ref}` only)
}

export interface Definition {
  name: string;
  merge_strategy: Strategy;
  description: string | null;
  json_schema: unknown;
}

/** `GET /vars/keys`: a variable name some node or profile sets, or that is declared. */
export interface KeyInUse {
  key: string;
  nodes: number;
  profiles: number;
  declared: boolean;
}

/** `GET /vars/values?key=`: a value as nodes and profiles set it (not the fold). */
export interface ValueInUse {
  value: unknown;
  nodes: number;
  profiles: number;
}

export interface Contribution {
  path: string | null;
  group: string;
  strategy: Strategy;
  value: unknown;
  /** Set when the value is an attached profile's, applied at `path` (issue 22). */
  profile?: string;
  source?: string; // "profile:<name> @ <path>"
}

export interface RenderResult {
  revision: number;
  host: string | null;
  path: string;
  chain: string[];
  resolved: Record<string, unknown>;
  provenance: Record<string, Contribution[]>;
  /** The profiles attached along the chain, by node path, in application order. */
  profiles?: Record<string, string[]>;
  rendered?: Record<string, unknown>;
  errors?: Record<string, { type: string; message: string }>;
}

/** One host a write would affect (`impact.hosts`, server issue 25). */
export interface ImpactHost {
  host: string;
  path: string;
  status: "changed" | "added" | "removed";
  added?: Record<string, unknown>;
  removed?: Record<string, unknown>;
  changed?: Record<string, { from: unknown; to: unknown }>;
  joined?: string[];
  left?: string[];
  moved_from?: string;
}

/** What a dry run says a write would do to the hosts. Counts are exact; the lists are capped. */
export interface Impact {
  total: number;
  vars_changed: number;
  added: number;
  removed: number;
  regrouped: number;
  moved: number;
  hosts: ImpactHost[];
  groups: { group: string; joined: number; left: number }[];
  groups_total: number;
  limit: number;
  truncated: boolean;
}

export interface WriteResult {
  revision: number;
  changed: boolean;
  /** True for a preview (`?dry_run=true`): nothing was written, `revision` is the one it is based on. */
  dry_run?: boolean;
  impact?: Impact;
  /** Undeclared keys the write stored that look like typos of known ones (server issue 24). */
  warnings?: KeyWarning[];
  warnings_total?: number;
}

export interface KeyWarning {
  key: string;
  path: string;
  did_you_mean: string;
  declared: boolean;
  message: string;
}

export interface RevisionRow {
  id: number;
  actor: string;
  source: string;
  ts: string;
  message: string | null;
  /** The writer's change id (`X-AIS-Change`), if it gave one. */
  change: string | null;
}

/** One inverse operation of a revert: the audit row it records (or would, in a dry run). */
export interface RevertOperation {
  reverts: number;
  action: string;
  target_type: string;
  target_id: string;
  summary: string;
  before: unknown;
  after: unknown;
}

export interface RevertConflict {
  revision: number;
  action: string;
  target: string;
  actor: string;
  reverting: number;
  on: string;
  already_reverted: boolean;
}

/** `POST /revisions/{id}/revert` and `/changes/{change}/revert` (dry run: `hosts` too). */
export interface RevertResult {
  revision: number;
  dry_run: boolean;
  reverted: number[];
  operations: RevertOperation[];
  forced_over: RevertConflict[];
  notes: string[];
  impact?: Impact;
}

/** `GET /vars/lint`: an undeclared name that looks like a typo of a known one. */
export interface LintKey {
  key: string;
  did_you_mean: string;
  declared: boolean; // the suggestion is declared (else it is only widely used)
  nodes: number;
  paths: string[];
}

/** A revision where a host's resolved variables changed (`GET /hosts/{name}/snapshots`). */
export interface SnapshotRow {
  revision: number; // where the background pass stored it
  changed_revision: number | null; // the write that made it; null when that cannot be told
  changed_after: number | null;
  resolved_hash: string;
  created_at: string;
  absent: { from: number; to: number | null }[]; // when the host did not exist, after this state
}

export interface DiffResult {
  host: string;
  from: number;
  to: number;
  identical: boolean;
  added: Record<string, unknown>;
  removed: Record<string, unknown>;
  changed: Record<string, { from: unknown; to: unknown }>;
}

export interface AuditRow {
  id: number;
  ts: string;
  actor: string;
  action: string;
  target_type: string | null;
  target_id: string | null;
  before: unknown;
  after: unknown;
  source: string | null;
  request_id: string | null;
  revision: number | null;
  change: string | null;
  key: string | null; // the variable a node_variable / variable_definition row is about
}

/** `GET /vars` and `/vars/hosts`: what every variable search answers with. */
interface VarSearchHead {
  revision: number;
  key: string;
  strategy: Strategy;
  declared: boolean;
  subtree: string | null;
  value?: unknown;
  total: number;
  limit: number;
  offset: number;
}

/** `GET /vars/find`: a variable whose name contains the text searched for. */
export interface FoundVar {
  key: string;
  strategy: Strategy;
  declared: boolean;
  nodes: number;
  values: unknown[]; // the most common ones, of `values_total`
  values_total: number;
}

export interface FoundVars {
  revision: number;
  total: number;
  keys: FoundVar[];
}

export interface SettingNode {
  id: number;
  path: string;
  kind: InvNode["kind"];
  value: unknown; // the node's own value
  effective?: unknown; // fold strategies: the cumulative value the node emits
  above_subtree?: boolean;
  profile?: string; // the value is this attached profile's
  source?: string;
}

export interface VarNodes extends VarSearchHead {
  nodes: SettingNode[];
  profiles?: { name: string; value: unknown }[]; // every profile that holds the key
}

export interface HostValue {
  host: string;
  path: string;
  value: unknown; // resolved
  from: string; // the deepest node that sets it
  profile?: string; // ... through this attached profile
  source?: string;
  sources?: string[]; // fold strategies: every contributor, root first ("profile:<name> @ <path>" for a profile's)
}

export interface VarHosts extends VarSearchHead {
  with_key: number;
  without_key: number;
  values: { value: unknown; hosts: number }[];
  values_truncated: boolean;
  hosts: HostValue[];
}

/** Inventory keys the server adds itself; never shown as a variable. */
export const SYNTHETIC_KEYS = new Set(["inventory_revision"]);

export function canEdit(role: Role | undefined): boolean {
  return role === "editor" || role === "admin";
}

/** `GET /profiles` (issue 22). */
export interface ProfileRow {
  name: string;
  description: string | null;
  keys: string[];
  attached: number;
}

/** `GET /profiles/{name}`. */
export interface ProfileDoc {
  name: string;
  description: string | null;
  vars: Record<string, unknown>;
  revision: number;
  attached: { path: string; kind: InvNode["kind"]; position: number }[];
}

export interface TagRow {
  name: string;
  description: string | null;
  members: string[];
}

export interface TokenRow {
  id: number;
  user_id: number;
  name: string;
  prefix: string;
  kind: "personal" | "session";
  role: Role | null;
  expires_at: string | null;
  last_used: string | null;
  revoked_at: string | null;
  created_at: string;
}

/** `DELETE /nodes/{id}` (and its `dry_run`): what goes, counted. */
export interface DeleteResult extends WriteResult {
  dry_run: boolean;
  deleted: string[];
  nodes: number;
  hosts: number;
}

/** `POST /nodes/restore`: a deleted subtree, back as it was at `from_revision`. */
export interface RestoreResult extends WriteResult {
  path: string;
  from_revision: number;
  nodes: number;
  hosts: number;
}

export interface MoveResult extends WriteResult {
  node: InvNode;
  moved: { old_id: number; id: number; from: string; to: string }[];
}

export const STRATEGIES: Strategy[] = ["replace", "merge", "append", "unique_append"];
export const CHILD_KINDS: InvNode["kind"][] = ["business", "tier", "datacenter", "group", "host"];

/** The latest revision, for pages whose values have no revision of their own (definitions,
 * tags): writes from them carry the revision read together with the values on screen. */
export interface Revisioned<T> {
  revision: number;
  rows: T;
}

/** `counts` in `GET /nodes/{ref}/map`: direct children, groups and hosts anywhere below,
 * variables and profiles set on the node itself. */
export interface NodeCounts {
  children: number;
  groups: number;
  hosts: number;
  vars: number;
  profiles: number;
}

export type MapNode = InvNode & { counts: NodeCounts };

/** One node and a page of its children (`node.counts.children` = all of them). */
export interface MapResult {
  revision: number;
  node: MapNode;
  children: MapNode[];
  offset: number;
  limit: number;
}

/** `POST /import`: one revision for everything in the tree. */
export interface ImportResult extends WriteResult {
  nodes_created: number;
  variables_set: number;
}

/** `GET /consolidations`: a value that branches below `target` repeat. */
export interface Suggestion {
  key: string;
  strategy: Strategy;
  value: unknown;
  target: string;
  kind: InvNode["kind"];
  nodes: number; // nodes that would lose their copy
  saves: number;
  hosts: number; // below the target
  hosts_with_value: number;
  gaps: number;
}

export interface Suggestions {
  revision: number;
  total: number;
  suggestions: Suggestion[];
}

interface PlanNode {
  path: string;
  kind: InvNode["kind"];
  hosts: number;
}

/** `GET /consolidations/plan`: what moving `value` up to `target` means below it. */
export interface ConsolidationPlan {
  revision: number;
  key: string;
  strategy: Strategy;
  target: string;
  value: unknown;
  target_value: unknown;
  writes_target: boolean;
  current: { value: unknown; from: string } | null;
  values: { value: unknown; nodes: number }[];
  sources: PlanNode[];
  sources_total: number;
  keeps: (PlanNode & { value: unknown; profile: string | null })[];
  keeps_total: number;
  gaps: PlanNode[];
  gaps_total: number;
  gap_hosts: number;
  can_override: boolean;
  suggest: "inherit" | "override";
}

/** `POST /consolidations`. */
export interface ConsolidationResult extends WriteResult {
  target: string;
  removed: string[];
  removed_total: number;
  inherits: string[];
  inherits_total: number;
}
