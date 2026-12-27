import { useEffect, useState } from "react";
import { api, errorText } from "../api";
import { KindIcon } from "../KindIcon";
import { href } from "../router";
import type { InvNode, MapNode, MapResult } from "../types";

const count = (n: number, what: string) => `${n} ${what}${n === 1 ? "" : "s"}`;

/** What is directly in a group, like a folder's contents: groups first, then hosts, each a link
 * to go there. A page of `GET /nodes/{ref}/map` at a time, never the whole level. */
export function Contents({ node }: { node: InvNode }) {
  const [items, setItems] = useState<MapNode[] | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState("");

  const load = (offset: number) =>
    api<MapResult>(`/api/v1/nodes/${node.id}/map`, { query: { offset } })
      .then((r) => {
        setItems((shown) => (offset === 0 ? r.children : [...(shown ?? []), ...r.children]));
        setTotal(r.node.counts.children);
      })
      .catch((e) => setError(errorText(e)));

  useEffect(() => {
    load(0);
  }, [node.id]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <section aria-labelledby="contents-title">
      <h2 id="contents-title">Contents</h2>
      {error && <p className="error">{error}</p>}
      {items?.length === 0 && <p className="muted">This group is empty.</p>}
      {items && items.length > 0 && (
        <ul className="contents">
          {items.map((n) => (
            <li key={n.id}>
              <a href={href("tree", { path: n.path })}>
                <KindIcon kind={n.kind} />
                <span className="name">{n.name}</span>
                <span className="muted">{n.kind === "host" ? count(n.counts.vars, "var") : count(n.counts.hosts, "host")}</span>
              </a>
            </li>
          ))}
        </ul>
      )}
      {items && items.length < total && (
        <button type="button" className="small secondary" onClick={() => load(items.length)}>
          Show more ({total - items.length} not shown)
        </button>
      )}
    </section>
  );
}

/** The way from the root to a node, each step a link: a file manager's address bar. */
export function PathBar({ path }: { path: string }) {
  const parts = path.split(".");
  return (
    <nav className="path-bar" aria-label="Path">
      <ol>
        {parts.map((name, i) => {
          const last = i === parts.length - 1;
          return (
            <li key={i}>
              {last ? <span aria-current="page">{name}</span> : <a href={href("tree", { path: parts.slice(0, i + 1).join(".") })}>{name}</a>}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
