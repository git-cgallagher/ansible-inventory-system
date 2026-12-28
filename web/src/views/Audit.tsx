import { useEffect, useState, type FormEvent } from "react";
import { api, ApiError, errorText } from "../api";
import { ImpactSummary, Notice, Value } from "../components";
import { when } from "../hooks";
import { NodePicker, NON_HOST_KINDS } from "../NodePicker";
import { href, navigate } from "../router";
import type { AuditRow, RestoreResult, RevisionRow } from "../types";

const PAGE = 50;
// `node` (a path) + `key` follow a node through moves and renames (the server walks node.move rows).
// `key` alone finds a variable's rows on every node; `subtree` matches the path a row recorded when written.
const FILTERS = ["actor", "action", "target_type", "target_id", "node", "key", "subtree", "revision", "change", "since", "until"] as const;
type Filters = Record<(typeof FILTERS)[number], string>;

/** `GET /audit` (editor+). Filters live in the URL so "who changed this key" links work. */
export function AuditView({ params }: { params: URLSearchParams }) {
  const fromParams = (): Filters => Object.fromEntries(FILTERS.map((f) => [f, params.get(f) ?? ""])) as Filters;
  const [filters, setFilters] = useState<Filters>(fromParams);
  const [rows, setRows] = useState<AuditRow[]>([]);
  const [more, setMore] = useState(false);
  const [error, setError] = useState("");
  const [restoring, setRestoring] = useState<number | null>(null); // the audit row's id
  const [restored, setRestored] = useState<RestoreResult | null>(null);
  const key = params.toString();

  const load = async (before?: number) => {
    const active = fromParams();
    try {
      const page = await api<AuditRow[]>("/api/v1/audit", { query: { ...active, limit: PAGE, before } });
      setRows((r) => (before ? [...r, ...page] : page));
      setMore(page.length === PAGE);
      setError("");
    } catch (e) {
      setError(e instanceof ApiError && e.status === 403 ? "The audit log needs the editor role." : errorText(e));
    }
  };

  useEffect(() => {
    setRestoring(null);
    setFilters(fromParams());
    load();
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps

  const apply = (e: FormEvent) => {
    e.preventDefault();
    navigate("audit", filters);
  };

  return (
    <div className="page">
      <h1>Audit log</h1>
      <p className="muted">Every effective write and every sign-in or token event, newest first.</p>
      <form className="filters" onSubmit={apply}>
        {FILTERS.map((f) => (
          <label key={f}>
            {f.replace("_", " ")}
            {f === "node" || f === "subtree" ? (
              <NodePicker
                label={f}
                value={filters[f]}
                onChange={(v) => setFilters({ ...filters, [f]: v })}
                kinds={f === "subtree" ? NON_HOST_KINDS : undefined}
                placeholder="all.commercial.prod"
              />
            ) : (
              <input
                value={filters[f]}
                onChange={(e) => setFilters({ ...filters, [f]: e.target.value })}
                placeholder={f === "action" ? "node. or variable.set" : f === "key" ? "gpu_driver" : f === "change" ? "SRE-1234" : f === "since" || f === "until" ? "2026-11-01T00:00" : ""}
                aria-label={f}
              />
            )}
          </label>
        ))}
        <div className="inline">
          <button type="submit">Filter</button>
          <button type="button" className="secondary" onClick={() => navigate("audit")}>
            Clear
          </button>
        </div>
      </form>
      {error && <Notice kind="error">{error}</Notice>}
      {restored && (
        <Notice kind="ok" onClose={() => setRestored(null)}>
          Restored <a href={href("tree", { path: restored.path })}>{restored.path}</a> as revision {restored.revision}: {counted(restored)}.
        </Notice>
      )}
      <table className="list audit">
        <thead>
          <tr>
            <th>When</th>
            <th>Who</th>
            <th>Action</th>
            <th>Target</th>
            <th>Source</th>
            <th>Revision</th>
            <th>Change</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              <td>{when(r.ts)}</td>
              <td>{r.actor}</td>
              <td>
                <code>{r.action}</code>
              </td>
              <td>
                {r.target_type}
                {r.target_id ? ` ${r.target_id}` : ""}
                {(r.before != null || r.after != null) && (
                  <details>
                    <summary>details</summary>
                    <div className="two">
                      <div>
                        <div className="muted">before</div>
                        <Value value={r.before} block />
                      </div>
                      <div>
                        <div className="muted">after</div>
                        <Value value={r.after} block />
                      </div>
                    </div>
                    {r.request_id && <div className="muted">request {r.request_id}</div>}
                  </details>
                )}
                {r.action === "node.delete" && deletedPath(r) && restoring !== r.id && (
                  <button type="button" className="link" onClick={() => setRestoring(r.id)} aria-label={`Restore ${deletedPath(r)}`}>
                    restore {deletedPath(r)}
                  </button>
                )}
                {restoring === r.id && (
                  <RestorePanel
                    path={deletedPath(r)!}
                    deletedAt={r.revision!}
                    onCancel={() => setRestoring(null)}
                    onDone={(result) => {
                      setRestoring(null);
                      setRestored(result);
                      load();
                    }}
                  />
                )}
              </td>
              <td>{r.source}</td>
              <td>{r.revision}</td>
              <td>{r.change && <a href={href("audit", { change: r.change })}>{r.change}</a>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {!error && rows.length === 0 && <p className="muted">No matching rows.</p>}
      {more && (
        <button type="button" className="secondary" onClick={() => load(rows[rows.length - 1]?.id)}>
          Older
        </button>
      )}
    </div>
  );
}

function deletedPath(row: AuditRow): string | undefined {
  return (row.before as { path?: string } | null)?.path;
}

function counted(r: RestoreResult): string {
  return `${r.nodes} ${r.nodes === 1 ? "node" : "nodes"}, ${r.hosts} ${r.hosts === 1 ? "host" : "hosts"}`;
}

/** The dry run of `POST /nodes/restore`, then its confirmation. Restores what that very delete
 * took: the state at the revision before it, not before the path's latest delete. */
function RestorePanel({ path, deletedAt, onDone, onCancel }: { path: string; deletedAt: number; onDone: (r: RestoreResult) => void; onCancel: () => void }) {
  const [preview, setPreview] = useState<RestoreResult | null>(null);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    (async () => {
      try {
        const [before] = await api<RevisionRow[]>("/api/v1/revisions", { query: { before: deletedAt, limit: 1 } });
        setPreview(await api<RestoreResult>("/api/v1/nodes/restore", { method: "POST", body: { path, revision: before?.id, dry_run: true } }));
      } catch (e) {
        setProblem(errorText(e));
      }
    })();
  }, [path, deletedAt]);

  const confirm = async () => {
    if (!preview) return;
    setBusy(true);
    try {
      onDone(await api<RestoreResult>("/api/v1/nodes/restore", { method: "POST", body: { path, revision: preview.from_revision }, ifMatch: preview.revision }));
    } catch (e) {
      setProblem(e instanceof ApiError && e.stale ? `Someone wrote since this preview (revision ${e.stale.current}); cancel and open it again.` : errorText(e));
      setBusy(false);
    }
  };

  return (
    <section className="editor" aria-label={`Restore ${path}`}>
      <strong>Restore {path}</strong>
      {!preview && !problem && <p className="muted">Asking the server what would come back…</p>}
      {problem && (
        <p className="error" role="alert">
          {problem}
        </p>
      )}
      {preview && (
        <>
          <p>
            Brings back <strong data-testid="restore-count">{counted(preview)}</strong> as they were at revision {preview.from_revision}, with their variables and tags.
          </p>
          {preview.impact && <ImpactSummary impact={preview.impact} />}
        </>
      )}
      <div className="editor-foot">
        <button type="button" disabled={!preview || busy} onClick={confirm}>
          {busy ? "Working…" : "Confirm restore"}
        </button>
        <button type="button" className="secondary" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </section>
  );
}
