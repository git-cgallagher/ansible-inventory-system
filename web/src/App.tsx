import { useCallback, useEffect, useState } from "react";
import { api, currentChange, currentSession, errorText, setChange, setSession, setUnauthorizedHandler, validChange } from "./api";
import { AppContext } from "./context";
import { flushLook, lookFromAccount, setLookErrorHandler } from "./look";
import { href, useRoute } from "./router";
import type { Definition, Role, Session } from "./types";
import { canEdit } from "./types";
import { Login } from "./views/Login";
import { TreeView } from "./views/Tree";
import { MapView } from "./views/MapView";
import { RenderView } from "./views/Render";
import { DiffView } from "./views/Diff";
import { RevisionsView } from "./views/Revisions";
import { AuditView } from "./views/Audit";
import { VariablesView } from "./views/Variables";
import { SearchView } from "./views/Search";
import { ConsolidateView } from "./views/Consolidate";
import { TagsView } from "./views/Tags";
import { ProfilesView } from "./views/Profiles";
import { TokensView } from "./views/Tokens";
import { SettingsView } from "./views/Settings";
import { Notice } from "./components";

const VIEWS: { id: string; label: string; editorOnly?: boolean }[] = [
  { id: "tree", label: "Tree" },
  { id: "map", label: "Map" },
  { id: "render", label: "Render" },
  { id: "variables", label: "Variables" },
  { id: "profiles", label: "Profiles" },
  { id: "search", label: "Search" },
  { id: "consolidate", label: "Consolidate" },
  { id: "tags", label: "Tags" },
  { id: "diff", label: "Diff" },
  { id: "revisions", label: "Revisions" },
  { id: "audit", label: "Audit", editorOnly: true },
  { id: "tokens", label: "Tokens" },
  { id: "settings", label: "Settings" },
];

export default function App() {
  const [session, setSess] = useState<Session | null>(currentSession);
  const [defs, setDefs] = useState<Map<string, Definition>>(new Map());
  const [error, setError] = useState("");
  const route = useRoute();

  const reloadDefs = useCallback(() => {
    api<Definition[]>("/api/v1/variables")
      .then((rows) => setDefs(new Map(rows.map((d) => [d.name, d]))))
      .catch((e) => setError(errorText(e)));
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => setSess(null));
    setLookErrorHandler(setError);
  }, []);

  const signIn = useCallback((s: Session) => {
    setSession(s);
    setSess(s);
  }, []);

  useEffect(() => {
    if (!session) return;
    // The token may carry a lower role than the user (a capped token); trust /auth/me.
    const showLook = lookFromAccount();
    api<{ role: Role; user: { email: string }; look: unknown }>("/api/v1/auth/me")
      .then((me) => {
        showLook(me.look);
        if (me.role !== session.role || me.user.email !== session.email) signIn({ ...session, role: me.role, email: me.user.email });
      })
      .catch((e) => setError(errorText(e)));
    reloadDefs();
  }, [session?.token]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!session) return <Login onLogin={signIn} />;

  const forget = () => {
    setChange("");
    setSession(null);
    setSess(null);
  };

  const signOut = async () => {
    await flushLook();
    try {
      await api("/api/v1/auth/logout", { method: "POST" });
    } catch {
      /* already expired: forget it locally anyway */
    }
    setChange("");
    setSession(null);
    setSess(null);
  };

  const views = VIEWS.filter((v) => !v.editorOnly || canEdit(session.role));
  let body;
  switch (route.view) {
    case "map":
      body = <MapView path={route.params.get("path")} root={route.params.get("root")} />;
      break;
    case "render":
      body = <RenderView params={route.params} />;
      break;
    case "diff":
      body = <DiffView params={route.params} />;
      break;
    case "revisions":
      body = <RevisionsView params={route.params} />;
      break;
    case "audit":
      body = <AuditView params={route.params} />;
      break;
    case "search":
      body = <SearchView params={route.params} />;
      break;
    case "consolidate":
      body = <ConsolidateView params={route.params} />;
      break;
    case "variables":
      body = <VariablesView />;
      break;
    case "tags":
      body = <TagsView />;
      break;
    case "profiles":
      body = <ProfilesView params={route.params} />;
      break;
    case "tokens":
      body = <TokensView onSignedOut={forget} />;
      break;
    case "settings":
      body = <SettingsView />;
      break;
    default:
      body = <TreeView path={route.params.get("path")} />;
  }

  return (
    <AppContext.Provider value={{ session, defs, reloadDefs }}>
      <header className="topbar">
        <a className="brand" href={href("tree")}>
          Ansible Inventory
        </a>
        <nav aria-label="Views">
          {views.map((v) => (
            <a key={v.id} href={href(v.id)} aria-current={route.view === v.id || (v.id === "tree" && !VIEWS.some((x) => x.id === route.view)) ? "page" : undefined}>
              {v.label}
            </a>
          ))}
          {/* The same tab on purpose: the page takes over this tab's session. */}
          <a href="/docs">API</a>
        </nav>
        {canEdit(session.role) && <ChangeBox />}
        <span className="who">
          {session.email} <span className="muted">({session.role})</span>
          <button type="button" className="link" onClick={signOut}>
            Sign out
          </button>
        </span>
      </header>
      {error && (
        <Notice kind="error" onClose={() => setError("")}>
          {error}
        </Notice>
      )}
      <main>{body}</main>
    </AppContext.Provider>
  );
}

/** A change id for everything this tab writes from here on, so that several edits can be found
 * and reverted together (Revisions page). Kept until it is cleared or the user signs out. */
function ChangeBox() {
  const [text, setText] = useState(currentChange);
  const ok = validChange(text);
  return (
    <span className="change-box">
      <label title="Every edit you make in this tab carries this id, so you can revert them together">
        Change <input value={text} size={12} placeholder="SRE-1234" aria-label="Change id" aria-invalid={!ok} onChange={(e) => {
          const next = e.target.value.trim();
          setText(next);
          setChange(validChange(next) ? next : "");
        }} />
      </label>
      {!ok && <span role="alert">not a change id: letters, digits and . _ : + @ -</span>}
      {ok && text && <a href={href("revisions", { change: text })}>show</a>}
    </span>
  );
}
