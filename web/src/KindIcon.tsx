import type { InvNode } from "./types";

/** A folder for anything that has children (open or closed), a server box for a host, in the
 * theme's group and host colors. Decoration: the kind is always written beside it. */
export function KindIcon({ kind, open }: { kind: InvNode["kind"]; open?: boolean }) {
  return (
    <svg className={`kind-icon ${kind === "host" ? "icon-host" : "icon-group"}`} viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      {kind === "host" ? (
        <>
          <rect x="2" y="2.5" width="12" height="4.75" rx="1" />
          <rect x="2" y="8.75" width="12" height="4.75" rx="1" />
          <path className="mark" d="M4.5 4.9h.01M4.5 11.1h.01M7.5 4.9h4M7.5 11.1h4" />
        </>
      ) : open ? (
        <>
          <path className="back" d="M1.5 12.5v-9a1 1 0 0 1 1-1h3.6l1.5 1.75h5.4a1 1 0 0 1 1 1V7H4z" />
          <path d="M1.6 13.5 3.9 7.4a.8.8 0 0 1 .75-.5h10.2a.5.5 0 0 1 .47.67l-2 5.4a.8.8 0 0 1-.75.53z" />
        </>
      ) : (
        <path d="M1.5 12.5v-9a1 1 0 0 1 1-1h3.6l1.5 1.75h5.9a1 1 0 0 1 1 1v7.25a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1z" />
      )}
    </svg>
  );
}
