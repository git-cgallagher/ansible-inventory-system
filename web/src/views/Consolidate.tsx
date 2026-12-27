import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, ApiError, errorText } from "../api";
import { ImpactSummary, Notice, Spinner, StrategyBadge, Value } from "../components";
import { useApp } from "../context";
import { NodePicker, NON_HOST_KINDS } from "../NodePicker";
import { href, navigate } from "../router";
import { Suggest } from "../Suggest";
import type { ConsolidationPlan, ConsolidationResult, Suggestions } from "../types";
import { canEdit } from "../types";
import { formatValue, parseValue, same, short } from "../value";
import { usedBy, useVarSuggestions } from "../varSuggest";

const PAGE = 50;

const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function NodeLink({ path }: { path: string }) {
  return <a href={href("tree", { path })}>{path}</a>;
}

/** Values that several branches repeat, and the prompt that moves one of them up. Everything is
 * in the URL (`key`, `target`, `value` as JSON), so node and search pages can link to a move. */
export function ConsolidateView({ params }: { params: URLSearchParams }) {
  const [done, setDone] = useState<{ text: string; revision: number } | null>(null);
  const key = params.get("key") ?? "";
  const target = params.get("target") ?? "";
  return (
    <div className="page">
      <h1>Consolidate variables</h1>
      <p className="muted">When several groups or hosts set a variable to the same value, set it once on a group above them. Everything below then inherits it, unless you give it an override.</p>
      {done && (
        <Notice kind="ok" onClose={() => setDone(null)}>
          {done.text} <a href={href("revisions")}>Undo it on the Revisions page</a> by reverting revision {done.revision}.
        </Notice>
      )}
      <Choose key={`choose?${params}`} params={params} />
      {key && target ? (
        <Prompt
          key={`move?${params}`}
          name={key}
          target={target}
          value={params.get("value") ?? undefined}
          onDone={(text, revision) => {
            setDone({ text, revision });
            navigate("consolidate");
          }}
        />
      ) : (
        <SuggestionList name={key} subtree={params.get("subtree") ?? ""} />
      )}
    </div>
  );
}

function Choose({ params }: { params: URLSearchParams }) {
  const suggest = useVarSuggestions();
  const [name, setName] = useState(params.get("key") ?? "");
  const [target, setTarget] = useState(params.get("target") ?? "");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    navigate("consolidate", { key: name, target });
  };
  return (
    <form className="filters choose" onSubmit={submit} aria-label="Choose a variable">
      <label>
        variable
        <Suggest
          label="Variable"
          value={name}
          onChange={(v) => setName(v.trim())}
          complete={(typed) =>
            suggest
              .names(typed)
              .filter((k) => k.key !== typed)
              .map((k) => ({ label: k.key, detail: usedBy(k), text: k.key }))
          }
          placeholder="any"
        />
      </label>
      <label>
        move up to
        <NodePicker label="Move up to" value={target} onChange={(v) => setTarget(v.trim())} kinds={NON_HOST_KINDS} placeholder="suggest a level" />
      </label>
      <div className="inline">
        <button type="submit" disabled={Boolean(target && !name)}>
          {target ? "Look" : "Find repeated values"}
        </button>
        <button type="button" className="secondary" onClick={() => navigate("consolidate")}>
          Clear
        </button>
      </div>
    </form>
  );
}

function SuggestionList({ name, subtree }: { name: string; subtree: string }) {
  const [data, setData] = useState<Suggestions | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(
    (offset: number) =>
      api<Suggestions>("/api/v1/consolidations", { query: { key: name, subtree, limit: PAGE, offset } })
        .then((page) => setData((old) => (offset && old ? { ...page, suggestions: [...old.suggestions, ...page.suggestions] } : page)))
        .catch((e) => setError(errorText(e))),
    [name, subtree],
  );
  useEffect(() => {
    load(0);
  }, [load]);

  if (error) return <Notice kind="error">{error}</Notice>;
  if (!data) return <Spinner />;
  if (data.total === 0)
    return (
      <p className="muted" data-testid="no-suggestions">
        No repeated value{name && ` of ${name}`} worth moving up: a suggestion needs two branches with the same value, and at least half of the hosts below the new level must have it already. You can still choose a variable and a level above.
      </p>
    );
  return (
    <section aria-labelledby="sugg-title">
      <h2 id="sugg-title">{count(data.total, "suggestion")}</h2>
      <table className="list" aria-labelledby="sugg-title">
        <thead>
          <tr>
            <th>Variable</th>
            <th>Value</th>
            <th>Set now on</th>
            <th>Move up to</th>
            <th>Hosts with it already</th>
            <th aria-label="Actions" />
          </tr>
        </thead>
        <tbody>
          {data.suggestions.map((s) => {
            const value = JSON.stringify(s.value);
            return (
              <tr key={`${s.key} ${s.target} ${value}`} data-key={s.key} data-target={s.target}>
                <th scope="row">
                  <code>{s.key}</code> <StrategyBadge name={s.key} />
                </th>
                <td>
                  <Value value={s.value} />
                </td>
                <td>{count(s.nodes, "node")}</td>
                <td>
                  <NodeLink path={s.target} />
                </td>
                <td>
                  {s.hosts_with_value} of {s.hosts}
                </td>
                <td className="actions">
                  <a className="button small" href={href("consolidate", { key: s.key, target: s.target, value })} aria-label={`Review moving ${s.key} to ${s.target}`}>
                    Review
                  </a>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {data.suggestions.length < data.total && (
        <button type="button" className="secondary" onClick={() => load(data.suggestions.length)}>
          More ({data.total - data.suggestions.length} left)
        </button>
      )}
    </section>
  );
}

/** One gap's answer: it inherits, or it gets `text` (YAML) as its own value. */
interface Choice {
  override: boolean;
  text: string;
}

/** The question for one move: what goes, what stays, and for each branch without the variable
 * whether it inherits the value or keeps out with an override. Like every write here, the dry run
 * carries the plan's revision as `If-Match` and the confirmation the preview's; any change to an
 * answer drops the preview. */
function Prompt({ name, target, value, onDone }: { name: string; target: string; value?: string; onDone: (text: string, revision: number) => void }) {
  const { session } = useApp();
  const editable = canEdit(session.role);
  const [plan, setPlan] = useState<ConsolidationPlan | null>(null);
  const [choices, setChoices] = useState<Record<string, Choice>>({});
  const [preview, setPreview] = useState<{ result: ConsolidationResult; body: unknown } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const p = await api<ConsolidationPlan>("/api/v1/consolidations/plan", { query: { key: name, target, value } });
      const text = p.current ? formatValue(p.current.value, "yaml") : "";
      setPlan(p);
      setChoices(Object.fromEntries(p.gaps.map((g) => [g.path, { override: p.suggest === "override", text }])));
    } catch (e) {
      setPlan(null);
      setError(errorText(e));
    }
  }, [name, target, value]);
  useEffect(() => {
    load();
  }, [load]);

  if (!plan) return error ? <Notice kind="error">{error}</Notice> : <Spinner />;

  const choose = (path: string, change: Partial<Choice>) => {
    setChoices((c) => ({ ...c, [path]: { ...c[path], ...change } }));
    setPreview(null);
  };
  const chooseAll = (override: boolean) => {
    setChoices((c) => Object.fromEntries(Object.entries(c).map(([p, v]) => [p, { ...v, override }])));
    setPreview(null);
  };

  const run = async (e: FormEvent) => {
    e.preventDefault();
    setError("");
    let body = preview?.body;
    if (!preview) {
      const overrides: { path: string; value: unknown }[] = [];
      for (const g of plan.gaps) {
        const c = choices[g.path];
        if (!c.override) continue;
        try {
          overrides.push({ path: g.path, value: parseValue(c.text, "yaml") });
        } catch (err) {
          setError(`Override for ${g.path}: ${(err as Error).message}`);
          return;
        }
      }
      body = { key: name, target, value: plan.value, overrides };
    }
    setBusy(true);
    try {
      if (preview) {
        const r = await api<ConsolidationResult>("/api/v1/consolidations", { method: "POST", body, ifMatch: preview.result.revision });
        onDone(`${name} is now set on ${target} and removed from ${count(r.removed_total, "node")} below: revision ${r.revision}.`, r.revision);
        return;
      }
      setPreview({ body, result: await api<ConsolidationResult>("/api/v1/consolidations", { method: "POST", body: { ...(body as object), dry_run: true }, ifMatch: plan.revision }) });
    } catch (err) {
      setPreview(null);
      if (err instanceof ApiError && err.stale) {
        await load();
        setError("Someone else changed the inventory. The branches below are up to date now; check your answers again.");
      } else setError(`Refused: ${errorText(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const adds = !plan.can_override;
  const overridden = plan.gaps.filter((g) => choices[g.path]?.override).length;
  return (
    <form className="editor consolidate" onSubmit={run} aria-label={`Move ${name} up to ${target}`}>
      <h2>
        Set <code>{name}</code> once on <NodeLink path={target} />?
      </h2>
      {plan.values.length > 1 && (
        <label>
          Value to move{" "}
          <select aria-label="Value to move" value={JSON.stringify(plan.value)} onChange={(e) => navigate("consolidate", { key: name, target, value: e.target.value })}>
            {plan.values.map((v) => (
              <option key={JSON.stringify(v.value)} value={JSON.stringify(v.value)}>
                {short(v.value)} ({count(v.nodes, "node")})
              </option>
            ))}
          </select>
        </label>
      )}
      {(plan.values.length === 1 || typeof plan.value === "object") && <Value value={plan.value} />}
      {!plan.writes_target ? (
        <p className="hint">
          {target} has this value already{plan.current && plan.current.from !== target && <> (from {plan.current.from})</>}, so only the copies below go.
        </p>
      ) : adds ? (
        !same(plan.target_value, plan.value) && (
          <p className="hint">
            {target} adds to {name} already. Its own value becomes <code>{short(plan.target_value)}</code>.
          </p>
        )
      ) : (
        plan.current && (
          <p className="hint">
            Today it is <code>{short(plan.current.value)}</code> there, from {plan.current.from}.
          </p>
        )
      )}

      <h3>Remove it from {count(plan.sources_total, "node")}</h3>
      <PathList label="Removed from" paths={plan.sources.map((s) => s.path)} total={plan.sources_total} />

      {plan.keeps_total > 0 && (
        <>
          <h3>
            {count(plan.keeps_total, "node")} {plan.keeps_total === 1 ? "keeps its" : "keep their"} own value
          </h3>
          {adds && <p className="hint">{name} adds up down the tree, so these get the moved value as well.</p>}
          <ul className="ops" aria-label="Keep their own value">
            {plan.keeps.map((k) => (
              <li key={k.path}>
                <NodeLink path={k.path} /> <code>{short(k.value)}</code>
                {k.profile && <span className="muted"> (profile {k.profile} sets it there too)</span>}
              </li>
            ))}
            {plan.keeps.length < plan.keeps_total && <li className="muted">… and {plan.keeps_total - plan.keeps.length} more</li>}
          </ul>
        </>
      )}

      {plan.gaps_total > 0 && (
        <>
          <h3>{count(plan.gaps_total, "branch", "branches")} below without it: inherit or override?</h3>
          <p className="hint" data-testid="suggest">
            {adds
              ? `These start getting the value too. ${name} adds up down the tree, so a branch cannot opt out; choose a lower level if one must not have it.`
              : plan.suggest === "override"
                ? `Suggested: override. These get ${short(plan.current!.value)} today, so inheriting would change them.`
                : plan.current
                  ? "Suggested: inherit. They get the same value today."
                  : "Suggested: inherit. They have no value today. Give one an override if the value is wrong there."}
          </p>
          {!adds && plan.gaps.length > 1 && (
            <p className="inline">
              <button type="button" className="small secondary" onClick={() => chooseAll(false)}>
                All inherit
              </button>
              <button type="button" className="small secondary" onClick={() => chooseAll(true)}>
                All override
              </button>
            </p>
          )}
          <table className="list gaps" aria-label="Branches without it">
            <tbody>
              {plan.gaps.map((g) => {
                const c = choices[g.path];
                return (
                  <tr key={g.path} data-path={g.path}>
                    <td>
                      <NodeLink path={g.path} /> <span className="muted">{g.kind === "host" ? "host" : count(g.hosts, "host")}</span>
                    </td>
                    {!adds && (
                      <td>
                        <label>
                          <input type="radio" name={g.path} checked={!c.override} onChange={() => choose(g.path, { override: false })} aria-label={`${g.path} inherits`} /> Inherit
                        </label>{" "}
                        <label>
                          <input type="radio" name={g.path} checked={c.override} onChange={() => choose(g.path, { override: true })} aria-label={`${g.path} gets an override`} /> Override
                        </label>{" "}
                        {c.override && (
                          <textarea rows={Math.min(8, c.text.split("\n").length)} value={c.text} onChange={(e) => choose(g.path, { text: e.target.value })} spellCheck={false} placeholder="value (YAML)" aria-label={`Override for ${g.path}`} />
                        )}
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
          {plan.gaps.length < plan.gaps_total && (
            <p className="hint">
              {plan.gaps_total - plan.gaps.length} more branches are not listed and will inherit the value. Choose a lower level to decide about each.
            </p>
          )}
        </>
      )}

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {preview?.result.impact && <ImpactSummary impact={preview.result.impact} />}
      {editable ? (
        <div className="editor-foot">
          <button type="submit" disabled={busy}>
            {busy ? "Working…" : preview ? "Confirm move" : "Preview"}
          </button>
          <button type="button" className="secondary" onClick={() => navigate("consolidate")}>
            Cancel
          </button>
          <span className="muted">
            {!adds && plan.gaps_total > 0 && `${count(plan.gaps_total - overridden, "branch", "branches")} will inherit, ${overridden} overridden · `}
            based on revision {preview?.result.revision ?? plan.revision}
          </span>
        </div>
      ) : (
        <p className="muted">Your role can look at this but not change it.</p>
      )}
    </form>
  );
}

function PathList({ label, paths, total }: { label: string; paths: string[]; total: number }) {
  return (
    <ul className="ops" aria-label={label}>
      {paths.map((p) => (
        <li key={p}>
          <NodeLink path={p} />
        </li>
      ))}
      {paths.length < total && <li className="muted">… and {total - paths.length} more</li>}
    </ul>
  );
}

/** After a value was saved on a node: the best suggestion that would move exactly that value up
 * from there, or null. It looks one and two levels up only, which keeps the lookup small in a
 * large tree (the page itself covers every level). It is a hint, so a failure is silent. */
export async function repeatedAbove(path: string, key: string, value: unknown): Promise<{ target: string; nodes: number } | null> {
  const subtree = path.split(".").slice(0, -2).join(".") || "all";
  try {
    const got = await api<Suggestions>("/api/v1/consolidations", { query: { key, subtree, limit: 200 } });
    return got.suggestions.find((s) => path.startsWith(`${s.target}.`) && same(s.value, value)) ?? null;
  } catch {
    return null;
  }
}
