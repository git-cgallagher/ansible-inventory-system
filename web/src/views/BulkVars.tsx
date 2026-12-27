import { useState, type FormEvent } from "react";
import { api } from "../api";
import { ImpactSummary } from "../components";
import { Suggest } from "../Suggest";
import type { ImportResult, InvNode } from "../types";
import { KEY_RE, parseObject } from "../value";
import { completeVars, keyAt, useVarSuggestions } from "../varSuggest";

/** Variables as a YAML mapping (a group_vars or host_vars file; JSON works too). Throws an
 * Error naming the first key Ansible would not accept. */
export function parseVars(text: string): Record<string, unknown> {
  const vars = parseObject(text, "Variables") ?? {};
  const bad = Object.keys(vars).find((k) => !KEY_RE.test(k));
  if (bad !== undefined) throw new Error(`${JSON.stringify(bad)} is not a valid Ansible variable name (letters, digits, _; not starting with a digit).`);
  return vars;
}

/** A text area for variables as YAML, suggesting names and values already in use. */
export function VarsArea(props: { label: string; value: string; onChange: (text: string) => void; rows: number; placeholder: string; autoFocus?: boolean }) {
  const suggest = useVarSuggestions();
  return (
    <Suggest
      {...props}
      multiline
      noWrap
      complete={(text, caret, asked) => completeVars(suggest, text, caret, asked)}
      load={(text, caret) => {
        const key = keyAt(text, caret);
        if (key) suggest.load(key);
      }}
    />
  );
}

/** The import tree that sets `vars` on `node` and names its ancestors only as structure: an
 * import checks every kind on the way, so each ancestor's real one is read first. */
async function importTree(node: InvNode, vars: Record<string, unknown>): Promise<unknown> {
  const parts = node.path.split(".");
  const above = await Promise.all(parts.slice(1, -1).map((_, i) => api<InvNode>(`/api/v1/nodes/${encodeURIComponent(parts.slice(0, i + 2).join("."))}`)));
  if (parts.length === 1) return { all: { vars } };
  let level: Record<string, unknown> = node.kind === "host" ? { hosts: { [node.name]: vars } } : { children: { [node.name]: { kind: node.kind, vars } } };
  for (const a of above.reverse()) level = { children: { [a.name]: { kind: a.kind, ...level } } };
  return { all: level };
}

/** Add a whole group_vars (or host_vars) block to one node: paste YAML, see how many hosts it
 * changes, confirm. It is one additive `POST /import`, so it is one revision, all or nothing:
 * keys in the block are set, keys left out stay. The preview carries the page's revision as
 * `If-Match` and the confirmation the preview's, like every other write here; without that an
 * import would re-create a node deleted in between. Any edit drops the preview. */
export function BulkVars(props: {
  node: InvNode;
  own: Record<string, unknown>;
  revision: number;
  onSaved: (r: ImportResult) => void;
  onError: (e: unknown) => void;
  onCancel: () => void;
}) {
  const { node, own, revision } = props;
  const what = node.kind === "host" ? "host_vars" : "group_vars";
  const [text, setText] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const [ready, setReady] = useState<{ preview: ImportResult; tree: unknown; keys: string[] } | null>(null);

  const run = async (e: FormEvent) => {
    e.preventDefault();
    let vars: Record<string, unknown>;
    try {
      vars = parseVars(text);
      if (Object.keys(vars).length === 0) throw new Error("Nothing to add: write at least one “key: value” line.");
    } catch (err) {
      setProblem((err as Error).message);
      return;
    }
    setProblem("");
    setBusy(true);
    const message = `set ${what} on ${node.path}`;
    try {
      if (ready) {
        props.onSaved(await api<ImportResult>("/api/v1/import", { method: "POST", body: { tree: ready.tree, message }, ifMatch: ready.preview.revision }));
      } else {
        const tree = await importTree(node, vars);
        const preview = await api<ImportResult>("/api/v1/import", { method: "POST", body: { tree, message, dry_run: true }, ifMatch: revision });
        if (preview.changed) setReady({ preview, tree, keys: Object.keys(vars) });
        else props.onSaved(preview); // every value is already there: nothing to confirm
      }
    } catch (err) {
      setReady(null);
      props.onError(err);
    } finally {
      setBusy(false);
    }
  };

  const replaced = ready?.keys.filter((k) => k in own) ?? [];
  return (
    <form className="editor" onSubmit={run} onKeyDown={(e) => e.key === "Escape" && props.onCancel()} aria-label={`Add ${what}`}>
      <p className="muted hint">
        Paste a <code>{what}</code> file. Its keys are set on <code>{node.path}</code> in one revision; keys you leave out stay as they are.
        Names and values already in use are suggested as you type (Alt+↓ shows them all).
      </p>
      <VarsArea
        label={`${what} (YAML)`}
        value={text}
        onChange={(v) => {
          setText(v);
          setReady(null);
        }}
        rows={Math.min(20, Math.max(6, text.split("\n").length + 1))}
        placeholder={"http_port: 8080\npackages:\n  - nginx"}
        autoFocus
      />
      {problem && (
        <p className="error" role="alert">
          {problem}
        </p>
      )}
      {ready && (
        <>
          <p>
            Sets {ready.preview.variables_set} variable{ready.preview.variables_set === 1 ? "" : "s"}
            {replaced.length > 0 && (
              <>
                ; already set here: <code>{replaced.join(", ")}</code>
              </>
            )}
            .
          </p>
          {ready.preview.impact && <ImpactSummary impact={ready.preview.impact} />}
          {ready.preview.warnings?.map((w) => (
            <p key={w.key} className="muted hint">
              {w.message}
            </p>
          ))}
        </>
      )}
      <div className="editor-foot">
        <button type="submit" disabled={busy}>
          {busy ? "Working…" : ready ? "Confirm" : "Preview"}
        </button>
        <button type="button" className="secondary" onClick={props.onCancel}>
          Cancel
        </button>
        <span className="muted">based on revision {ready?.preview.revision ?? revision}</span>
      </div>
    </form>
  );
}
