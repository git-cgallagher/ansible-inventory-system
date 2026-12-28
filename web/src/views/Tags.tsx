import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, ApiError, errorText } from "../api";
import { ImpactSummary, Notice, Spinner } from "../components";
import { useApp } from "../context";
import { latestRevision } from "../hooks";
import { NodePicker } from "../NodePicker";
import { href } from "../router";
import type { Revisioned, TagRow, WriteResult } from "../types";
import { canEdit } from "../types";

// The node name rule; the group is the name with '-' turned into '_' (gpu-canary -> gpu_canary).
const TAG_RE = /^[A-Za-z0-9_-]{1,255}$/;
const groupOf = (name: string) => name.replace(/[^A-Za-z0-9_]/g, "_");
type Msg = { kind: "ok" | "warn" | "error"; text: string } | null;

/** Tags (`/tags`): extra var-less groups under `all` for targeting (`--limit canary`). A member
 * is a node path; a group member contributes every host under it. Not temporal, so previews carry
 * the revision read together with the list, and confirmations the preview's. */
export function TagsView() {
  const { session } = useApp();
  const editable = canEdit(session.role);
  const [data, setData] = useState<Revisioned<TagRow[]> | null>(null);
  const [error, setError] = useState("");
  const [msg, setMsg] = useState<Msg>(null);
  const [editing, setEditing] = useState<TagRow | "new" | null>(null);
  const [removing, setRemoving] = useState<{ name: string; preview: WriteResult | null } | null>(null);

  const load = useCallback(async () => {
    try {
      const [revision, rows] = await Promise.all([latestRevision(), api<TagRow[]>("/api/v1/tags")]);
      setData({ revision, rows });
      setError("");
    } catch (e) {
      setError(errorText(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const onError = (e: unknown) => {
    if (e instanceof ApiError && e.stale) {
      setMsg({ kind: "warn", text: `Someone else changed the inventory (this page showed revision ${e.stale.expected}, the server is at ${e.stale.current}). Reloaded; apply your change again.` });
      load();
    } else setMsg({ kind: "error", text: `Refused: ${errorText(e)}` });
  };

  const done = (text: string) => {
    setEditing(null);
    setRemoving(null);
    setMsg({ kind: "ok", text });
    load();
  };

  const askRemove = async (name: string) => {
    if (!data) return;
    setRemoving({ name, preview: null });
    try {
      const preview = await api<WriteResult>(`/api/v1/tags/${encodeURIComponent(name)}`, { method: "DELETE", ifMatch: data.revision, query: { dry_run: true } });
      setRemoving({ name, preview });
    } catch (e) {
      setRemoving(null);
      onError(e);
    }
  };

  const remove = async () => {
    if (!removing?.preview) return;
    const { name, preview } = removing;
    setRemoving(null);
    try {
      const r = await api<WriteResult>(`/api/v1/tags/${encodeURIComponent(name)}`, { method: "DELETE", ifMatch: preview.revision });
      done(`Deleted tag ${name}: revision ${r.revision}.`);
    } catch (e) {
      onError(e);
    }
  };

  if (error) return <Notice kind="error">{error}</Notice>;
  if (!data) return <Spinner />;
  return (
    <div className="page">
      <div className="section-head">
        <h1>Tags</h1>
        <span className="rev">revision {data.revision}</span>
      </div>
      <p className="muted">
        Extra groups for targeting only: they never carry variables. A <code>-</code> in a name becomes <code>_</code> in its group, as in node names. The automatic <code>business_</code>, <code>tier_</code> and <code>datacenter_</code> groups are not listed here.
      </p>
      {msg && (
        <Notice kind={msg.kind} onClose={() => setMsg(null)}>
          {msg.text}
        </Notice>
      )}
      {editable && editing === null && (
        <button type="button" onClick={() => setEditing("new")}>
          New tag
        </button>
      )}
      {editing === "new" && <TagForm revision={data.revision} onDone={done} onError={onError} onCancel={() => setEditing(null)} />}
      <table className="list tags">
        <thead>
          <tr>
            <th>Tag</th>
            <th>Description</th>
            <th>Members</th>
            {editable && <th aria-label="Actions" />}
          </tr>
        </thead>
        <tbody>
          {data.rows.map((t) =>
            editing !== "new" && editing?.name === t.name ? (
              <tr key={t.name}>
                <td colSpan={4}>
                  <TagForm initial={t} revision={data.revision} onDone={done} onError={onError} onCancel={() => setEditing(null)} />
                </td>
              </tr>
            ) : (
              <tr key={t.name} data-name={t.name}>
                <th scope="row">
                  <code>{t.name}</code>
                  {groupOf(t.name) !== t.name && (
                    <div className="muted">
                      group <code>{groupOf(t.name)}</code>
                    </div>
                  )}
                </th>
                <td>{t.description}</td>
                <td>
                  {t.members.length === 0 && <span className="muted">none (not emitted)</span>}
                  {t.members.map((m) => (
                    <div key={m}>
                      <a href={href("tree", { path: m })}>{m}</a>
                    </div>
                  ))}
                </td>
                {editable && (
                  <td className="actions">
                    <button type="button" className="small" onClick={() => setEditing(t)} aria-label={`Edit tag ${t.name}`}>
                      Edit
                    </button>
                    {removing?.name === t.name ? (
                      <div className="preview-row" aria-label={`Deleting tag ${t.name}`}>
                        {removing.preview?.impact ? <ImpactSummary impact={removing.preview.impact} /> : <span className="muted">Asking the server what this would change…</span>}
                        <button type="button" className="small danger" disabled={!removing.preview} onClick={remove} aria-label={`Confirm deleting tag ${t.name}`}>
                          Confirm
                        </button>{" "}
                        <button type="button" className="small secondary" onClick={() => setRemoving(null)}>
                          Cancel
                        </button>
                      </div>
                    ) : (
                      <button type="button" className="small secondary" onClick={() => askRemove(t.name)} aria-label={`Delete tag ${t.name}`}>
                        Delete
                      </button>
                    )}
                  </td>
                )}
              </tr>
            ),
          )}
        </tbody>
      </table>
      {data.rows.length === 0 && <p className="muted">No tags yet.</p>}
    </div>
  );
}

function TagForm(props: { initial?: TagRow; revision: number; onDone: (text: string) => void; onError: (e: unknown) => void; onCancel: () => void }) {
  const init = props.initial;
  const [name, setName] = useState(init?.name ?? "");
  const [description, setDescription] = useState(init?.description ?? "");
  const [members, setMembers] = useState((init?.members ?? []).join("\n"));
  const [adding, setAdding] = useState("");
  const [preview, setPreview] = useState<WriteResult | null>(null);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!TAG_RE.test(name)) {
      setProblem("Tag names are letters, digits, '_' and '-' only.");
      return;
    }
    const paths = members
      .split(/[\s,]+/)
      .map((m) => m.trim())
      .filter(Boolean);
    const url = `/api/v1/tags/${encodeURIComponent(name)}`;
    const body = { description: description.trim() || null, members: paths };
    setBusy(true);
    setProblem("");
    try {
      if (!preview) {
        const dry = await api<WriteResult>(url, { method: "PUT", body, ifMatch: props.revision, query: { dry_run: true } });
        if (dry.changed) setPreview(dry);
        else props.onDone(`No change to tag ${name}.`);
      } else {
        const r = await api<WriteResult>(url, { method: "PUT", body, ifMatch: preview.revision });
        props.onDone(`Saved tag ${name}: revision ${r.revision}.`);
      }
    } catch (err) {
      setPreview(null);
      if (err instanceof ApiError && !err.stale) setProblem(errorText(err)); // the form stays, with what it says
      else props.onError(err);
    } finally {
      setBusy(false);
    }
  };

  /** Any edit drops the preview: it no longer describes what would be saved. */
  const edit = (set: (text: string) => void) => (text: string) => {
    set(text);
    setPreview(null);
  };
  const addMember = (path: string) => {
    if (!members.split(/[\s,]+/).includes(path)) edit(setMembers)(`${members.trimEnd()}${members.trim() ? "\n" : ""}${path}\n`);
    setAdding("");
  };

  return (
    <form className="editor" onSubmit={save} onKeyDown={(e) => e.key === "Escape" && props.onCancel()} aria-label={init ? `Edit tag ${init.name}` : "New tag"}>
      <div className="editor-head">
        {init ? (
          <code className="key">{init.name}</code>
        ) : (
          <label>
            Name <input value={name} onChange={(e) => edit(setName)(e.target.value.trim())} required autoFocus aria-label="Tag name" />
          </label>
        )}
      </div>
      <label>
        Description
        <input value={description} onChange={(e) => edit(setDescription)(e.target.value)} aria-label="Description" />
      </label>
      <label>
        Members (node paths, one per line; a group brings every host under it)
        <textarea value={members} onChange={(e) => edit(setMembers)(e.target.value)} rows={4} spellCheck={false} aria-label="Members" placeholder="all.commercial.prod.dc1.web" />
      </label>
      <label>
        Add a member
        <NodePicker label="Add a member" value={adding} onChange={setAdding} onPick={(n) => addMember(n.path)} placeholder="part of a name or path" />
      </label>
      {preview?.impact && <ImpactSummary impact={preview.impact} />}
      {problem && (
        <p className="error" role="alert">
          {problem}
        </p>
      )}
      <div className="editor-foot">
        <button type="submit" disabled={busy}>
          {busy ? "Working…" : preview ? "Confirm save" : "Save"}
        </button>
        <button type="button" className="secondary" onClick={props.onCancel}>
          Cancel
        </button>
        <span className="muted">based on revision {preview?.revision ?? props.revision}</span>
      </div>
    </form>
  );
}
