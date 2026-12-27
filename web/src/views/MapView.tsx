import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { api, ApiError, errorText } from "../api";
import { Notice, Spinner } from "../components";
import { CARD_W, layoutMap, type MapItem, type MapPage } from "../mapLayout";
import { NodePicker } from "../NodePicker";
import { href, navigate } from "../router";
import type { MapNode, MapResult } from "../types";
import { NodeDetail } from "./NodeDetail";

const PAGE = 25; // children per request and per "show more"
const MAX_PAGE = 200; // the server's cap (ais.nodemap.MAX_LIMIT)
const ZOOMS = [0.4, 0.55, 0.7, 0.85, 1, 1.2, 1.4];

const prefixes = (path: string) => path.split(".").map((_, i, parts) => parts.slice(0, i + 1).join("."));
const within = (path: string, root: string) => path === root || path.startsWith(`${root}.`);
const plural = (n: number, one: string) => `${n.toLocaleString()} ${one}${n === 1 ? "" : "s"}`;

const fetchPage = (path: string, limit = PAGE, offset = 0) =>
  api<MapResult>(`/api/v1/nodes/${encodeURIComponent(path)}/map`, { query: { limit, offset } });

function facts(n: MapNode): string[] {
  const c = n.counts;
  return [
    ...(n.kind === "host" ? [] : [plural(c.hosts, "host")]),
    ...(c.vars || n.kind !== "host" ? [plural(c.vars, "var")] : []),
    ...(c.profiles ? [plural(c.profiles, "profile")] : []),
  ];
}

/** The inventory drawn as a map, one column per level, opened by clicking through it. The
 * selected node (`path`) and the node the map starts at (`root`) live in the URL by path.
 * Every level is one bounded request (`GET /nodes/{path}/map`), never the whole node list.
 * The selected node's page (`NodeDetail`, the same as in the tree) is below the map: that is
 * where groups, group_vars and variables are added.
 *
 * Keys: Right opens a node or enters its children, Left closes it or goes to its parent,
 * Up/Down move within a column, Home/End jump, Enter/Space select. */
export function MapView({ path, root: rootParam }: { path: string | null; root: string | null }) {
  const selected = path || "all";
  const root = rootParam && within(selected, rootParam) ? rootParam : "all";
  const [pages, setPages] = useState<Map<string, MapPage>>(new Map());
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [focusId, setFocusId] = useState(selected);
  const [zoom, setZoom] = useState(1);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [find, setFind] = useState("");
  // A write bumps `wanted`; pages loaded under an older number are read again.
  const [wanted, setWanted] = useState(0);
  const [reveal, setReveal] = useState(0); // bumped when the selected node should be scrolled into view
  const loadedAs = useRef(0);
  const revealed = useRef("");
  const pagesRef = useRef(pages);
  const expandedRef = useRef(expanded);
  pagesRef.current = pages;
  expandedRef.current = expanded;
  const viewport = useRef<HTMLDivElement>(null);
  const cards = useRef(new Map<string, HTMLDivElement>());
  const moveFocus = useRef(false);

  const go = useCallback((to: string, from = root) => navigate("map", { path: to, root: from === "all" ? undefined : from }), [root]);

  // Load the chain down to the selected node (and, after a write, everything that is open).
  useEffect(() => {
    let cancelled = false;
    const fresh = loadedAs.current !== wanted;
    const old = pagesRef.current;
    const chain = prefixes(selected).filter((p) => within(p, root));
    const open = fresh ? [...expandedRef.current].filter((p) => old.has(p)) : [];
    const need = [...new Set([...chain, ...open])].filter((p) => fresh || !old.has(p));
    const size = (p: string) => Math.min(MAX_PAGE, Math.max(PAGE, old.get(p)?.loaded ?? 0));
    Promise.allSettled(need.map((p) => fetchPage(p, size(p)))).then((results) => {
      if (cancelled) return;
      const next = fresh ? new Map<string, MapPage>() : new Map(pagesRef.current);
      const gone = new Set<string>();
      let problem = "";
      results.forEach((r, i) => {
        const p = need[i];
        if (r.status === "fulfilled") next.set(p, { node: r.value.node, children: r.value.children, loaded: r.value.children.length });
        else {
          if (r.reason instanceof ApiError && r.reason.status === 404) gone.add(p);
          // The first one in the chain is the reason the rest are missing too.
          if (!problem && (chain.includes(p) || !gone.has(p))) problem = `${p}: ${errorText(r.reason)}`;
        }
      });
      // A child beyond its parent's first page (a deep link, the search box) is added to it.
      for (let i = 1; i < chain.length; i++) {
        const parent = next.get(chain[i - 1]);
        const child = next.get(chain[i]);
        if (parent && child && !parent.children.some((c) => c.path === chain[i])) {
          next.set(chain[i - 1], { ...parent, children: [...parent.children, child.node] });
        }
      }
      loadedAs.current = wanted;
      setPages(next);
      setError(problem);
      // A value written on the node already shown must not reopen or scroll anything.
      const target = `${root} ${selected}`;
      const arrived = revealed.current !== target;
      revealed.current = target;
      setExpanded((s) => new Set([...s, ...(arrived ? chain : [])].filter((p) => !gone.has(p))));
      if (arrived) {
        setFocusId(next.has(selected) ? selected : root);
        setReveal((n) => n + 1);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [selected, root, wanted]);

  const open = useCallback(async (id: string) => {
    try {
      if (!pagesRef.current.has(id)) {
        const r = await fetchPage(id);
        setPages((m) => (m.has(id) ? m : new Map(m).set(id, { node: r.node, children: r.children, loaded: r.children.length })));
      }
      setExpanded((s) => new Set(s).add(id));
    } catch (e) {
      setError(`${id}: ${errorText(e)}`);
    }
  }, []);

  const close = useCallback((id: string) => {
    setExpanded((s) => {
      const n = new Set(s);
      n.delete(id);
      return n;
    });
  }, []);

  const showMore = useCallback(async (parent: string) => {
    const page = pagesRef.current.get(parent);
    if (!page) return;
    try {
      const r = await fetchPage(parent, PAGE, page.loaded);
      setPages((m) => {
        const cur = m.get(parent);
        if (!cur || cur.loaded !== page.loaded) return m;
        const inOrder = [...cur.children.slice(0, cur.loaded), ...r.children];
        const seen = new Set(inOrder.map((c) => c.path));
        const added = cur.children.slice(cur.loaded).filter((c) => !seen.has(c.path));
        return new Map(m).set(parent, { node: r.node, children: [...inOrder, ...added], loaded: inOrder.length });
      });
    } catch (e) {
      setError(`${parent}: ${errorText(e)}`);
    }
  }, []);

  const map = useMemo(() => layoutMap(root, pages, expanded), [root, pages, expanded]);
  const total = pages.get(root)?.node.counts.hosts ?? 0;
  const chosen = pages.get(selected)?.node ?? null; // also while one of its ancestors is closed
  const onPath = useMemo(() => new Set(prefixes(selected)), [selected]);

  const activate = (item: MapItem) => {
    setFocusId(item.id);
    if (!item.node) {
      // The card goes away when everything is shown: hand the focus to the parent.
      if (item.hidden <= PAGE) {
        moveFocus.current = true;
        setFocusId(item.parent!);
      }
      showMore(item.parent!);
    } else if (item.id !== selected) go(item.id);
    else if (item.open) close(item.id);
    else if (item.node.counts.children > 0) open(item.id);
  };

  /** After a create, move or delete ids have changed: read everything open again. */
  const onStructure = (next: string, message: string) => {
    setNotice(message);
    setWanted((n) => n + 1);
    if (next !== selected) go(next, within(next, root) ? root : "all");
  };

  // Scroll so that the selected card and the column it opened are both visible.
  useEffect(() => {
    const box = viewport.current;
    const item = map.byId.get(selected);
    if (!box || !item) return;
    const kids = map.items.some((i) => i.parent === item.id);
    const left = item.x * zoom;
    const right = (item.x + CARD_W + (kids ? CARD_W + 64 : 0) + 16) * zoom;
    const x = right > box.scrollLeft + box.clientWidth ? Math.min(right - box.clientWidth, left - 16) : left < box.scrollLeft ? left - 16 : box.scrollLeft;
    const y = (item.y + item.h / 2) * zoom - box.clientHeight / 2;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    box.scrollTo({ left: x, top: y, behavior: still ? "auto" : "smooth" });
  }, [reveal]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!moveFocus.current) return;
    moveFocus.current = false;
    cards.current.get(focusId)?.focus();
  }, [focusId, map]);

  const onKeyDown = (e: KeyboardEvent) => {
    const item = map.byId.get(focusId);
    if (!item) return;
    const focus = (next: MapItem | undefined) => {
      if (!next) return;
      moveFocus.current = true;
      setFocusId(next.id);
    };
    const column = map.items.filter((i) => i.level === item.level);
    const at = column.indexOf(item);
    switch (e.key) {
      case "ArrowDown":
        focus(column[at + 1]);
        break;
      case "ArrowUp":
        focus(column[at - 1]);
        break;
      case "Home":
        focus(map.items[0]);
        break;
      case "End":
        focus(map.items[map.items.length - 1]);
        break;
      case "ArrowRight":
        if (item.open) focus(map.items.find((i) => i.parent === item.id));
        else if (item.node && item.node.counts.children > 0) open(item.id);
        break;
      case "ArrowLeft":
        if (item.open) close(item.id);
        else if (item.parent) focus(map.byId.get(item.parent));
        break;
      case "Enter":
      case " ":
        activate(item);
        break;
      default:
        return;
    }
    e.preventDefault();
  };

  // Drag the background to pan (the scroll bars, wheel and touch work as usual).
  const drag = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    const box = e.currentTarget;
    const onScrollBar = e.nativeEvent.offsetX > box.clientWidth || e.nativeEvent.offsetY > box.clientHeight;
    if (e.pointerType !== "mouse" || e.button !== 0 || (e.target as Element).closest(".map-card") || (e.target === box && onScrollBar)) return;
    drag.current = { x: e.clientX, y: e.clientY, left: box.scrollLeft, top: box.scrollTop };
    box.setPointerCapture(e.pointerId);
  };
  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    if (!drag.current) return;
    e.currentTarget.scrollLeft = drag.current.left - (e.clientX - drag.current.x);
    e.currentTarget.scrollTop = drag.current.top - (e.clientY - drag.current.y);
  };

  const step = (by: 1 | -1) => setZoom((z) => (by > 0 ? ZOOMS.find((v) => v > z) : [...ZOOMS].reverse().find((v) => v < z)) ?? z);
  const fit = () => {
    const box = viewport.current;
    if (!box) return;
    setZoom(Math.min(1, Math.max(ZOOMS[0], Math.min(box.clientWidth / map.width, box.clientHeight / map.height))));
    box.scrollTo({ left: 0, top: 0 });
  };

  const siblings = (item: MapItem) => (item.parent ? map.items.filter((i) => i.parent === item.parent) : [item]);
  const tabStop = map.byId.has(focusId) ? focusId : root;

  return (
    <div className="map-page">
      <div className="map-bar">
        <form
          role="search"
          aria-label="Go to a node"
          onSubmit={(e) => {
            e.preventDefault();
            if (find.trim()) go(find.trim(), "all");
          }}
        >
          <NodePicker
            label="Go to a node"
            placeholder="Go to a group or host…"
            value={find}
            size={28}
            onChange={setFind}
            onPick={(n) => {
              setFind("");
              go(n.path, within(n.path, root) ? root : "all");
            }}
          />
        </form>
        {root !== "all" && (
          <nav aria-label="Map starts at" className="map-crumbs">
            {prefixes(root).map((p, i) => (
              <span key={p}>
                {i > 0 && <span className="muted"> › </span>}
                {p === root ? <strong>{p.split(".").pop()}</strong> : <a href={href("map", { path: selected, root: p === "all" ? undefined : p })}>{p.split(".").pop()}</a>}
              </span>
            ))}
          </nav>
        )}
        {chosen && chosen.path !== root && chosen.counts.children > 0 && (
          <button type="button" className="small secondary" onClick={() => go(selected, selected)}>
            Start the map at {chosen.name}
          </button>
        )}
        <span className="map-zoom" role="group" aria-label="Zoom">
          <button type="button" className="small secondary" onClick={() => step(-1)} disabled={zoom <= ZOOMS[0]} aria-label="Zoom out">
            −
          </button>
          <span className="muted">{Math.round(zoom * 100)}%</span>
          <button type="button" className="small secondary" onClick={() => step(1)} disabled={zoom >= ZOOMS[ZOOMS.length - 1]} aria-label="Zoom in">
            +
          </button>
          <button type="button" className="small secondary" onClick={fit}>
            Fit
          </button>
        </span>
      </div>

      {error && (
        <Notice kind="error" onClose={() => setError("")}>
          {error}
        </Notice>
      )}
      {map.items.length === 0 && !error && <Spinner />}
      {map.items.length > 0 && (
        <>
          <div
            className="map-viewport"
            ref={viewport}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={() => (drag.current = null)}
            onPointerCancel={() => (drag.current = null)}
          >
            <div style={{ width: map.width * zoom, height: map.height * zoom }}>
              <div className="map-canvas" role="tree" aria-label="Inventory map" onKeyDown={onKeyDown} style={{ width: map.width, height: map.height, transform: `scale(${zoom})` }}>
                <svg width={map.width} height={map.height} aria-hidden="true">
                  {map.items.map((i) => {
                    const p = i.parent && map.byId.get(i.parent);
                    if (!p) return null;
                    const [x1, y1, x2, y2] = [p.x + CARD_W, p.y + p.h / 2, i.x, i.y + i.h / 2];
                    return <path key={i.id} className={onPath.has(i.id) ? "on" : undefined} d={`M${x1} ${y1}C${x1 + 32} ${y1} ${x2 - 32} ${y2} ${x2} ${y2}`} />;
                  })}
                </svg>
                {map.items.map((i) => {
                  const n = i.node;
                  const peers = siblings(i);
                  const share = n && total > 0 ? n.counts.hosts / total : 0;
                  const label = n ? [n.name, n.kind, ...facts(n)].join(", ") : `Show more, ${i.hidden.toLocaleString()} not shown`;
                  return (
                    <div
                      key={i.id}
                      role="treeitem"
                      aria-level={i.level + 1}
                      aria-setsize={peers.length}
                      aria-posinset={peers.indexOf(i) + 1}
                      aria-expanded={n && n.counts.children > 0 ? i.open : undefined}
                      aria-selected={i.id === selected}
                      aria-label={label}
                      title={n ? `${n.path}${n.kind === "host" ? "" : `\n${plural(n.counts.groups, "group")} and ${plural(n.counts.hosts, "host")} below`}` : undefined}
                      data-path={n ? n.path : undefined}
                      tabIndex={i.id === tabStop ? 0 : -1}
                      ref={(el) => {
                        if (el) cards.current.set(i.id, el);
                        else cards.current.delete(i.id);
                      }}
                      onFocus={() => setFocusId(i.id)}
                      onClick={() => activate(i)}
                      className={`map-card${n ? ` map-${n.kind === "host" ? "host" : "group"}` : " map-more"}${i.id === selected ? " selected" : ""}`}
                      style={{ left: i.x, top: i.y, width: CARD_W, height: i.h }}
                    >
                      {n ? (
                        <>
                          <span className="map-name">
                            <span className="name">{n.name}</span>
                            {n.kind === "host" ? <span className="muted map-facts">{facts(n).join(" · ")}</span> : <span className="kind">{n.kind}</span>}
                          </span>
                          {n.kind !== "host" && <span className="muted map-facts">{facts(n).join(" · ")}</span>}
                          {n.counts.hosts > 0 && <span className="map-share" style={{ width: `${Math.max(share * 100, 1.5)}%` }} />}
                          {n.counts.children > 0 && (
                            <span
                              className="map-toggle"
                              aria-hidden="true"
                              onClick={(e) => {
                                e.stopPropagation();
                                if (i.open) close(i.id);
                                else open(i.id);
                              }}
                            >
                              {i.open ? "−" : n.counts.children > 999 ? "+" : `+${n.counts.children}`}
                            </span>
                          )}
                        </>
                      ) : (
                        <>Show more ({i.hidden.toLocaleString()} not shown)</>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
          <p className="muted hint map-hint">
            <span className="map-legend">
              <span className="map-key map-group" />
              Group
            </span>
            <span className="map-legend">
              <span className="map-key map-host" />
              Host
            </span>
            Click a node to open it, again to close it. The bar under a group is its share of the {plural(total, "host")} on this map; “vars” are the ones set on the node itself.
          </p>
        </>
      )}

      {notice && (
        <Notice kind="ok" onClose={() => setNotice("")}>
          {notice}
        </Notice>
      )}
      {chosen && <NodeDetail key={chosen.id} node={chosen} from="map" onStructure={onStructure} onValues={() => setWanted((n) => n + 1)} />}
    </div>
  );
}
