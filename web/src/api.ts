import type { Session } from "./types";

const STORAGE_KEY = "ais.session"; // also written by the OIDC callback page (ais/oidc.py)

export function loadSession(): Session | null {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    return raw ? (JSON.parse(raw) as Session) : null;
  } catch {
    return null;
  }
}

export function saveSession(session: Session | null): void {
  try {
    if (session) sessionStorage.setItem(STORAGE_KEY, JSON.stringify(session));
    else sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    /* storage blocked: the session lives only in memory for this page */
  }
}

/** A non-2xx answer. `detail` is FastAPI's `detail` (string, object or list). */
export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown) {
    super(describe(status, detail));
    this.status = status;
    this.detail = detail;
  }
  /** 409 from the If-Match check (as opposed to an exporter refusal). */
  get stale(): { expected: number; current: number } | null {
    const d = this.detail as { error?: string; expected?: number; current?: number } | null;
    return this.status === 409 && d && d.error === "stale revision" && typeof d.current === "number"
      ? { expected: d.expected ?? -1, current: d.current }
      : null;
  }
}

function describe(status: number, detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d: { loc?: unknown[]; msg?: string }) => `${(d.loc ?? []).slice(1).join(".")}: ${d.msg ?? ""}`)
      .join("; ");
  }
  if (detail && typeof detail === "object") {
    const message = (detail as { message?: unknown }).message;
    return typeof message === "string" ? message : JSON.stringify(detail);
  }
  return `HTTP ${status}`;
}

let session: Session | null = loadSession();
let onUnauthorized: () => void = () => {};

export function currentSession(): Session | null {
  return session;
}

export function setSession(next: Session | null): void {
  session = next;
  saveSession(next);
}

export function setUnauthorizedHandler(handler: () => void): void {
  onUnauthorized = handler;
}

const CHANGE_KEY = "ais.change";
/** The server's rule for a change id (`audit.CHANGE_RE`), without what looks like a token. */
const CHANGE_RULE = /^(?!ais_)[A-Za-z0-9][A-Za-z0-9._:+@-]{0,63}$/i;

export function validChange(text: string): boolean {
  return text === "" || CHANGE_RULE.test(text);
}

let change = "";
try {
  change = sessionStorage.getItem(CHANGE_KEY) ?? "";
} catch {
  /* storage blocked: it lasts as long as this page */
}

/** The change id this tab's writes carry (`X-AIS-Change`), or "". */
export function currentChange(): string {
  return change;
}

export function setChange(next: string): void {
  change = next;
  try {
    if (next) sessionStorage.setItem(CHANGE_KEY, next);
    else sessionStorage.removeItem(CHANGE_KEY);
  } catch {
    /* as above */
  }
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  /** Revision the change is based on; sent as `If-Match: "<n>"`. */
  ifMatch?: number;
  /** Let the request finish when the page is being closed. */
  keepalive?: boolean;
  /** An array value repeats the parameter (`kind=host&kind=group`). */
  query?: Record<string, string | number | boolean | readonly string[] | null | undefined>;
}

export async function api<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const url = new URL(path, window.location.origin);
  for (const [k, v] of Object.entries(opts.query ?? {})) {
    if (Array.isArray(v)) for (const item of v) url.searchParams.append(k, item);
    else if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v));
  }
  const headers: Record<string, string> = { Accept: "application/json", "X-AIS-Source": "ui" };
  if (session) headers.Authorization = `Bearer ${session.token}`;
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  // A revert is not part of the change it undoes, so it carries none.
  if (change && opts.method && opts.method !== "GET" && !path.endsWith("/revert")) headers["X-AIS-Change"] = change;
  if (opts.ifMatch !== undefined) headers["If-Match"] = `"${opts.ifMatch}"`;
  const resp = await fetch(url, {
    method: opts.method ?? "GET",
    headers,
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
    keepalive: opts.keepalive,
  });
  const text = await resp.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!resp.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? (data as { detail: unknown }).detail : data;
    if (resp.status === 401 && !path.endsWith("/auth/login")) {
      setSession(null);
      onUnauthorized();
    }
    throw new ApiError(resp.status, detail);
  }
  return data as T;
}

export function errorText(err: unknown): string {
  if (err instanceof ApiError) return `${err.message} (HTTP ${err.status})`;
  if (err instanceof Error) return err.message;
  return String(err);
}
