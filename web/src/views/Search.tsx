import { useEffect, useState, type FormEvent } from "react";
import { api, errorText } from "../api";
import { Notice, SourceLabel, SourceLink, Spinner, StrategyBadge, Value } from "../components";
import { useApp } from "../context";
import { NodePicker, NON_HOST_KINDS } from "../NodePicker";
import { href, navigate } from "../router";
import type { FoundVars, VarHosts, VarNodes } from "../types";
import { canEdit } from "../types";
import { parseValue } from "../value";

const PAGE = 100;
const MAX_FOUND = 200; // variables listed for a part of a name
const MAX_OTHERS = 12; // names linked beside the one shown
const FIELDS = ["key", "value", "subtree", "revision", "exact"] as const;
type Fields = Record<(typeof FIELDS)[number], string>;

/** A value as JSON, so the string "550.90" and the number 550.9 look different. */
function Json({ value }: { value: unknown }) {
  if (value !== null && typeof value === "object") return <Value value={value} block />;
  return <code className="value">{JSON.stringify(value)}</code>;
}

/** A value on one line, cut when long: an example in the list of variables. */
function short(value: unknown): string {
  const text = JSON.stringify(value);
  return text.length > 60 ? `${text.slice(0, 60)}…` : text;
}

/** Without "exact match" the value is a text to find in the values, sent as typed. With it the
 * value box is YAML (JSON is YAML): `550.90` is a number, `"550.90"` a string, `nvidia-550`
 * a string, `[a, b]` a list. Sent to the server as JSON, which compares with the type. */
function queryValue(f: Fields): string | undefined {
  const text = f.value.trim();
  if (!text) return undefined;
  return f.exact ? JSON.stringify(parseValue(text, "yaml")) : text;
}

/** The variables whose name contains the text (`GET /vars/find`), then for one of them (the one
 * of exactly that name, or the only one) `GET /vars` (where a key is set) and `GET /vars/hosts` (every host's resolved value).
 * The search lives in the URL, so "where set" links from the Variables and node pages work. */
export function SearchView({ params }: { params: URLSearchParams }) {
  const { session, defs } = useApp();
  const fromParams = (): Fields => Object.fromEntries(FIELDS.map((f) => [f, params.get(f) ?? ""])) as Fields;
  const [fields, setFields] = useState<Fields>(fromParams);
  const [found, setFound] = useState<FoundVars | null>(null);
  const [nodes, setNodes] = useState<VarNodes | null>(null);
  const [hosts, setHosts] = useState<VarHosts | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const query = params.toString();

  const base = (f: Fields): Record<string, string | number | undefined> => ({
    value: queryValue(f),
    match: f.exact ? "exact" : "contains",
    subtree: f.subtree || undefined,
    revision: f.revision || undefined,
  });

  useEffect(() => {
    const f = fromParams();
    setFields(f);
    setFound(null);
    setNodes(null);
    setHosts(null);
    setError("");
    if (!f.key) return;
    let q: Record<string, string | number | undefined>;
    try {
      q = base(f);
    } catch (e) {
      setError(`Value: ${(e as Error).message}`);
      return;
    }
    let current = true; // false once another search has started: its answers win
    setBusy(true);
    (async () => {
      try {
        let key = f.key;
        if (!f.exact) {
          const all = await api<FoundVars>("/api/v1/vars/find", { query: { ...q, q: f.key, limit: MAX_FOUND } });
          if (!current) return;
          setFound(all);
          q = { ...q, revision: all.revision };
          if (all.total > 0 && !all.keys.some((k) => k.key === f.key)) {
            if (all.total > 1) return; // several: the list is the answer
            key = all.keys[0].key;
          }
        }
        q = { ...q, key };
        const n = await api<VarNodes>("/api/v1/vars", { query: { ...q, limit: PAGE } });
        // Hosts at the revision the nodes were read at, so both lists describe one state.
        const h = await api<VarHosts>("/api/v1/vars/hosts", { query: { ...q, revision: n.revision, limit: PAGE } });
        if (!current) return;
        setNodes(n);
        setHosts(h);
      } catch (e) {
        if (current) setError(errorText(e));
      } finally {
        if (current) setBusy(false);
      }
    })();
    return () => {
      current = false;
    };
  }, [query]); // eslint-disable-line react-hooks/exhaustive-deps

  const submit = (e: FormEvent) => {
    e.preventDefault();
    try {
      queryValue(fields);
    } catch (err) {
      setError(`Value: ${(err as Error).message}`);
      return;
    }
    navigate("search", fields);
  };

  const active = fromParams();

  const moreNodes = async () => {
    if (!nodes) return;
    try {
      const page = await api<VarNodes>("/api/v1/vars", { query: { ...base(active), key: nodes.key, revision: nodes.revision, limit: PAGE, offset: nodes.nodes.length } });
      setNodes({ ...nodes, nodes: [...nodes.nodes, ...page.nodes] });
    } catch (e) {
      setError(errorText(e));
    }
  };

  const moreHosts = async () => {
    if (!hosts) return;
    try {
      const page = await api<VarHosts>("/api/v1/vars/hosts", { query: { ...base(active), key: hosts.key, revision: hosts.revision, limit: PAGE, offset: hosts.hosts.length } });
      setHosts({ ...hosts, hosts: [...hosts.hosts, ...page.hosts] });
    } catch (e) {
      setError(errorText(e));
    }
  };

  const others = found ? found.keys.filter((k) => k.key !== nodes?.key) : [];
  const listed = found !== null && found.total > 1 && !nodes && !busy; // no single variable to show: the list is the answer
  const fold = nodes ? nodes.strategy !== "replace" : false;

  return (
    <div className="page">
      <div className="section-head">
        <h1>Search variables</h1>
        {nodes && <span className="rev">revision {nodes.revision}</span>}
      </div>
      <p className="muted">
        Where a variable is set, and which hosts end up with which value. Part of a name or of a value is enough, in any case. A node matches on its own value; a host on its resolved value (for merge and append
        variables, the folded result).
      </p>
      <form className="filters" onSubmit={submit} aria-label="Variable search">
        <label>
          variable
          <input value={fields.key} onChange={(e) => setFields({ ...fields, key: e.target.value.trim() })} list="search-vars" required aria-label="Variable key" placeholder="gpu_driver or driver" />
          <datalist id="search-vars">
            {[...defs.keys()].map((d) => (
              <option key={d} value={d} />
            ))}
          </datalist>
        </label>
        <label>
          value
          <input value={fields.value} onChange={(e) => setFields({ ...fields, value: e.target.value })} aria-label="Value" placeholder={fields.exact ? '"550.90" (YAML/JSON)' : "550"} title={fields.exact ? 'YAML or JSON: 550.90 is a number, "550.90" a string' : "Any part of the value"} />
        </label>
        <label>
          subtree
          <NodePicker label="Subtree" value={fields.subtree} onChange={(v) => setFields({ ...fields, subtree: v.trim() })} kinds={NON_HOST_KINDS} placeholder="all.commercial.prod" />
        </label>
        <label>
          revision
          <input value={fields.revision} onChange={(e) => setFields({ ...fields, revision: e.target.value.trim() })} aria-label="Revision" inputMode="numeric" placeholder="current" />
        </label>
        <div className="inline">
          <label title="The whole name, and the whole value with its type">
            <input type="checkbox" checked={fields.exact !== ""} onChange={(e) => setFields({ ...fields, exact: e.target.checked ? "1" : "" })} />
            Exact match
          </label>
        </div>
        <div className="inline">
          <button type="submit">Search</button>
          <button type="button" className="secondary" onClick={() => navigate("search")}>
            Clear
          </button>
        </div>
      </form>
      {error && <Notice kind="error">{error}</Notice>}
      {busy && <Spinner />}

      {listed && (
        <section aria-labelledby="found-title">
          <h2 id="found-title" data-testid="found-count">
            {found.total} variables match
          </h2>
          <table className="list found-vars">
            <thead>
              <tr>
                <th>Variable</th>
                <th>Set on</th>
                <th>Most common values</th>
              </tr>
            </thead>
            <tbody>
              {found.keys.map((k) => (
                <tr key={k.key} data-key={k.key}>
                  <td>
                    <a href={href("search", { ...active, key: k.key })}>{k.key}</a> <StrategyBadge name={k.key} />
                  </td>
                  <td>
                    {k.nodes} node{k.nodes === 1 ? "" : "s"}
                  </td>
                  <td>
                    {k.values.map((v, i) => (
                      <span key={JSON.stringify(v)}>
                        {i > 0 && ", "}
                        <code title={JSON.stringify(v)}>{short(v)}</code>
                      </span>
                    ))}
                    {k.values_total > k.values.length && <span className="muted"> and {k.values_total - k.values.length} more</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {found.total > found.keys.length && (
            <p className="muted">
              The first {found.keys.length} of {found.total}. Type more of the name to narrow it.
            </p>
          )}
        </section>
      )}

      {nodes && hosts && (
        <>
          {found?.total === 0 && (
            <p data-testid="found-none">
              No variable with <code>{active.key}</code> in its name{active.value && " has a matching value"}
              {active.subtree && " there"}.
            </p>
          )}
          {others.length > 0 && (
            <p className="muted" data-testid="found-others">
              Also matching:{" "}
              {others.slice(0, MAX_OTHERS).map((k, i) => (
                <span key={k.key}>
                  {i > 0 && ", "}
                  <a href={href("search", { ...active, key: k.key })}>{k.key}</a>
                </span>
              ))}
              {found!.total - 1 > MAX_OTHERS && ` and ${found!.total - 1 - MAX_OTHERS} more`}
            </p>
          )}
          <p>
            <code>{nodes.key}</code> <StrategyBadge name={nodes.key} />
            {!nodes.declared && <span className="muted"> (not declared: plain replace)</span>}
            {nodes.total > 1 && (
              <>
                {" · "}
                <a href={href("consolidate", { key: nodes.key })}>consolidate</a>
              </>
            )}
            {canEdit(session.role) && (
              <>
                {" · "}
                <a href={href("audit", { key: nodes.key, subtree: active.subtree })}>history</a>
              </>
            )}
          </p>

          <section aria-labelledby="set-title">
            <h2 id="set-title" data-testid="set-count">
              Set on {nodes.total} node{nodes.total === 1 ? "" : "s"}
            </h2>
            {nodes.total === 0 ? (
              <p className="muted">No node sets {nodes.key}{active.value ? (active.exact ? " to that value" : " to a value like that") : ""}.</p>
            ) : (
              <table className="list setters">
                <thead>
                  <tr>
                    <th>Path</th>
                    <th>Kind</th>
                    <th>Value here</th>
                    {fold && <th>Emits (folded)</th>}
                  </tr>
                </thead>
                <tbody>
                  {nodes.nodes.map((n) => (
                    <tr key={`${n.path}#${n.profile ?? ""}`} data-path={n.path} data-profile={n.profile}>
                      <td>
                        <SourceLink path={n.path} profile={n.profile} />
                        {n.above_subtree && <span className="muted"> (above the subtree)</span>}
                      </td>
                      <td>{n.kind}</td>
                      <td>
                        <Json value={n.value} />
                      </td>
                      {fold && (
                        <td>
                          <Json value={n.effective} />
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {(nodes.profiles ?? []).length > 0 && (
              <p className="muted" data-testid="key-profiles">
                Held by profile{nodes.profiles!.length === 1 ? "" : "s"}{" "}
                {nodes.profiles!.map((p, i) => (
                  <span key={p.name}>
                    {i > 0 && ", "}
                    <a href={href("profiles", { name: p.name })}>{p.name}</a>
                  </span>
                ))}
                : the value applies wherever the profile is attached (listed above with <code>profile:</code>).
              </p>
            )}
            {nodes.nodes.length < nodes.total && (
              <button type="button" className="secondary" onClick={moreNodes}>
                More nodes ({nodes.total - nodes.nodes.length} left)
              </button>
            )}
          </section>

          <section aria-labelledby="hosts-title">
            <h2 id="hosts-title" data-testid="host-count">
              {active.value ? `${hosts.total} of ${hosts.with_key} hosts match` : `${hosts.with_key} hosts have it`}
              {hosts.without_key > 0 && <span className="muted"> · {hosts.without_key} without it</span>}
            </h2>
            {hosts.without_key > 0 && (
              <MissingHosts key={`${hosts.key}@${hosts.revision}/${active.subtree}`} variable={hosts.key} revision={hosts.revision} subtree={active.subtree} total={hosts.without_key} />
            )}
            {hosts.values.length > 0 && (
              <ul className="ops" aria-label="Values">
                {hosts.values.map((v) => (
                  <li key={JSON.stringify(v.value)}>
                    <a href={href("search", { ...active, key: nodes.key, value: JSON.stringify(v.value), exact: "1" })} title="Only the hosts with this value">
                      <Json value={v.value} />
                    </a>{" "}
                    <span className="muted">
                      on {v.hosts} host{v.hosts === 1 ? "" : "s"}
                    </span>
                  </li>
                ))}
                {hosts.values_truncated && <li className="muted">… and less common values</li>}
              </ul>
            )}
            {hosts.hosts.length > 0 && (
              <table className="list host-values">
                <thead>
                  <tr>
                    <th>Host</th>
                    <th>Value</th>
                    <th>From</th>
                  </tr>
                </thead>
                <tbody>
                  {hosts.hosts.map((h) => (
                    <tr key={h.path} data-host={h.host}>
                      <td>
                        <a href={href("tree", { path: h.path })} title={h.path}>
                          {h.host}
                        </a>
                      </td>
                      <td>
                        <Json value={h.value} />
                      </td>
                      <td>
                        {(h.sources ?? [h.source ?? h.from]).map((p, i) => (
                          <span key={p}>
                            {i > 0 && <span className="muted"> + </span>}
                            <SourceLabel label={p} />
                          </span>
                        ))}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {hosts.hosts.length < hosts.total && (
              <button type="button" className="secondary" onClick={moreHosts}>
                More hosts ({hosts.total - hosts.hosts.length} left)
              </button>
            )}
          </section>
        </>
      )}
    </div>
  );
}

/** The hosts that do not have the variable, fetched when opened. */
function MissingHosts(props: { variable: string; revision: number; subtree: string; total: number }) {
  const [rows, setRows] = useState<{ host: string; path: string }[]>([]);
  const [error, setError] = useState("");

  const more = async () => {
    try {
      const page = await api<VarHosts>("/api/v1/vars/hosts", {
        query: { key: props.variable, revision: props.revision, subtree: props.subtree || undefined, missing: "true", limit: PAGE, offset: rows.length },
      });
      setRows([...rows, ...page.hosts]);
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <details onToggle={(e) => e.currentTarget.open && rows.length === 0 && more()} data-testid="missing-hosts">
      <summary>Hosts without it</summary>
      {error && <Notice kind="error">{error}</Notice>}
      <ul className="ops" aria-label="Hosts without it">
        {rows.map((r) => (
          <li key={r.path}>
            <a href={href("tree", { path: r.path })}>{r.host}</a> <span className="muted">{r.path}</span>
          </li>
        ))}
      </ul>
      {rows.length > 0 && rows.length < props.total && (
        <button type="button" className="secondary" onClick={more}>
          More hosts ({props.total - rows.length} left)
        </button>
      )}
    </details>
  );
}
