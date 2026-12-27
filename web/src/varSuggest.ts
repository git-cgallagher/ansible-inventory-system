/** Suggestions for variable names and values: what the inventory already uses. Names come once
 * per open editor (`GET /vars/keys`), a name's values when the caret reaches them
 * (`GET /vars/values?key=`). Both are a help only: when a lookup fails nothing is suggested. */
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Option } from "./Suggest";
import type { KeyInUse, ValueInUse } from "./types";
import { formatValue, KEY_RE, type Format } from "./value";

const SHOWN = 20;

export interface VarSuggestions {
  names: (typed: string, taken?: ReadonlySet<string>) => KeyInUse[];
  /** Fetches the key's values, once; unknown names cost no request. */
  load: (key: string) => void;
  /** The key's values in use, empty until loaded. */
  values: (key: string) => ValueInUse[];
}

export function useVarSuggestions(): VarSuggestions {
  const [keys, setKeys] = useState<KeyInUse[]>([]);
  const [values, setValues] = useState<ReadonlyMap<string, ValueInUse[]>>(new Map());
  const asked = useRef(new Set<string>());

  useEffect(() => {
    api<{ keys: KeyInUse[] }>("/api/v1/vars/keys")
      .then((r) => setKeys(r.keys))
      .catch(() => {});
  }, []);

  const names = useCallback(
    (typed: string, taken?: ReadonlySet<string>) => {
      const t = typed.toLowerCase();
      const hits = keys.filter((k) => k.key.toLowerCase().includes(t) && !taken?.has(k.key));
      const starts = (k: KeyInUse) => k.key.toLowerCase().startsWith(t);
      return [...hits.filter(starts), ...hits.filter((k) => !starts(k))].slice(0, SHOWN); // each part stays most used first
    },
    [keys],
  );

  const load = (key: string) => {
    if (asked.current.has(key) || !keys.some((k) => k.key === key && k.nodes + k.profiles > 0)) return;
    asked.current.add(key);
    api<{ values: ValueInUse[] }>("/api/v1/vars/values", { query: { key } })
      .then((r) => setValues((m) => new Map(m).set(key, r.values)))
      .catch(() => {});
  };
  return { names, load, values: (key) => values.get(key) ?? [] };
}

const count = (n: number, what: string) => `${n} ${what}${n === 1 ? "" : "s"}`;

export function usedBy(u: { nodes: number; profiles: number }): string {
  const parts = [u.nodes > 0 && count(u.nodes, "node"), u.profiles > 0 && count(u.profiles, "profile")].filter(Boolean);
  return parts.length ? `set on ${parts.join(" and ")}` : "declared, not set yet";
}

/** One line for a value, as it is written in `format`: `"8080"` and `8080` stay different. */
const oneLine = (value: unknown, format: Format) => (format === "json" || (value !== null && typeof value === "object") ? JSON.stringify(value) : formatValue(value, "yaml"));

const bare = (text: string) => text.toLowerCase().replace(/["'\s]/g, "");

/** Values in use that contain what is typed (quotes and spaces aside), without the one that is
 * already written in full. */
export function matchingValues(values: ValueInUse[], typed: string, format: Format): (ValueInUse & { label: string })[] {
  const t = bare(typed);
  return values
    .map((v) => ({ ...v, label: oneLine(v.value, format) }))
    .filter((v) => bare(v.label).includes(t) && v.label !== typed.trim())
    .slice(0, SHOWN);
}

const PAIR_RE = /^([A-Za-z_][A-Za-z0-9_]*):\s+(.*)$/;

const lineAt = (text: string, caret: number) => text.slice(text.lastIndexOf("\n", caret - 1) + 1, caret);

/** The top-level name whose value the caret is in, if any. */
export const keyAt = (text: string, caret: number): string | undefined => PAIR_RE.exec(lineAt(text, caret))?.[1];

/** Suggestions in a YAML mapping of variables: names at the start of a line, and after `name:`
 * the values that name has elsewhere. Only top-level lines; what is nested is left alone. An
 * empty line suggests every name only when `asked`, so a finished block has no list over it. */
export function completeVars(s: VarSuggestions, text: string, caret: number, asked: boolean): Option[] {
  const line = lineAt(text, caret);
  const from = caret - line.length;
  const nl = text.indexOf("\n", caret);
  const to = nl < 0 ? text.length : nl;
  if (text.slice(caret, to).trim()) return []; // in the middle of a line
  const put = (insert: string, next = false) => ({ text: text.slice(0, from) + insert + text.slice(to), caret: from + insert.length, next });

  if (KEY_RE.test(line) || (line === "" && asked)) {
    const others = text.slice(0, from) + text.slice(to);
    const taken = new Set([...others.matchAll(/^([A-Za-z_][A-Za-z0-9_]*)\s*:/gm)].map((m) => m[1]));
    return s.names(line, taken).map((k) => ({ label: k.key, detail: usedBy(k), ...put(`${k.key}: `, true) }));
  }
  const pair = PAIR_RE.exec(line);
  if (!pair || /^\s+\S/.test(text.slice(to + 1).split("\n")[0])) return []; // not a pair, or its value is the block below
  return matchingValues(s.values(pair[1]), pair[2], "yaml").map((v) => ({ label: v.label, detail: usedBy(v), ...put(formatValue({ [pair[1]]: v.value }, "yaml")) }));
}
