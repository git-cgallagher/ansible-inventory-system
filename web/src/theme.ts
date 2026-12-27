/** The look of the app: light/dark/system plus a theme of four colors. It belongs to the
 * user's account (`look.ts`); this browser keeps a copy (localStorage) for the first paint.
 *
 * A theme names one color per job. What is drawn is derived from it for light and for dark:
 * each color is moved toward black or white just far enough to be readable there, so a theme
 * (a custom one too) cannot make text or the map unreadable. styles.css holds the default
 * look and reads the derived colors as CSS variables. */
export interface Colors {
  bar: string;
  accent: string;
  group: string;
  host: string;
}

export type Mode = "system" | "light" | "dark";

export interface Theme {
  id: string;
  name: string;
  colors: Colors;
}

export interface Look {
  mode: Mode;
  /** A theme's id, or "custom" (then `custom` holds the colors). */
  theme: string;
  custom?: Colors;
}

/** What `styles.css` uses with no theme set (its light values); the bar follows the page. */
export const DEFAULT_COLORS: Colors = { bar: "#f4f6f8", accent: "#2f6fb0", group: "#2f6fb0", host: "#c2560c" };

export const THEMES: Theme[] = [
  { id: "default", name: "Default", colors: DEFAULT_COLORS },
  { id: "plum", name: "Plum", colors: { bar: "#43204f", accent: "#7d3f98", group: "#7d3f98", host: "#b07a00" } },
  { id: "ocean", name: "Ocean", colors: { bar: "#0b3c5d", accent: "#0f7391", group: "#1b7fa8", host: "#c4501b" } },
  { id: "forest", name: "Forest", colors: { bar: "#1f4030", accent: "#2b7a4b", group: "#2b7a4b", host: "#8a4fc4" } },
  { id: "ember", name: "Ember", colors: { bar: "#5a1f16", accent: "#b23a22", group: "#c4472b", host: "#2673b8" } },
  { id: "rose", name: "Rose", colors: { bar: "#7a1f45", accent: "#b83268", group: "#c23a72", host: "#2468c8" } },
  { id: "graphite", name: "Graphite", colors: { bar: "#24292f", accent: "#3d5a80", group: "#3f6fb5", host: "#b8621b" } },
  { id: "midnight", name: "Midnight", colors: { bar: "#141a33", accent: "#4b57c4", group: "#4b57c4", host: "#b5650a" } },
];

const KEY = "ais.look";
const HEX = /^#[0-9a-f]{6}$/;
const FIELDS = ["bar", "accent", "group", "host"] as const;

/** `#ABC`, `abc123` … → `#aabbcc`, or null. */
export function parseHex(text: string): string | null {
  let t = text.trim().toLowerCase().replace(/^#?/, "#");
  if (/^#[0-9a-f]{3}$/.test(t)) t = `#${[...t.slice(1)].map((c) => c + c).join("")}`;
  return HEX.test(t) ? t : null;
}

/** A theme as one line to share: top bar, accent, groups, hosts. */
export const formatColors = (c: Colors): string => FIELDS.map((f) => c[f]).join(",");

export function parseColors(text: string): Colors | null {
  const parts = text.split(/[\s,]+/).filter(Boolean).map(parseHex);
  if (parts.length !== FIELDS.length || parts.includes(null)) return null;
  const [bar, accent, group, host] = parts as string[];
  return { bar, accent, group, host };
}

/** A stored look, with the default for whatever is missing or unknown (a theme since removed). */
export function parseLook(stored: unknown): Look {
  const raw = (stored && typeof stored === "object" ? stored : {}) as Partial<Look>;
  const mode = raw.mode === "light" || raw.mode === "dark" ? raw.mode : "system";
  const custom = raw.custom ? (parseColors(FIELDS.map((f) => String(raw.custom![f])).join(",")) ?? undefined) : undefined;
  const known = raw.theme === "custom" ? custom !== undefined : THEMES.some((t) => t.id === raw.theme);
  return { mode, theme: known ? raw.theme! : "default", custom };
}

/** This browser's copy. */
export function loadLook(): Look {
  try {
    return parseLook(JSON.parse(localStorage.getItem(KEY) ?? "null"));
  } catch {
    return parseLook(null); // storage blocked or not ours
  }
}

export function saveLook(look: Look): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(look));
  } catch {
    /* storage blocked: the look lasts for this page */
  }
}

export const colorsOf = (look: Look): Colors => (look.theme === "custom" && look.custom) || THEMES.find((t) => t.id === look.theme)?.colors || DEFAULT_COLORS;

// ------------------------------------------------------------------ color math

type RGB = [number, number, number];
const rgb = (hex: string): RGB => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255) as RGB;
const linear = (hex: string): RGB => rgb(hex).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)) as RGB;
const luminance = (hex: string) => {
  const [r, g, b] = linear(hex);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};

/** WCAG contrast ratio, 1 to 21. */
export function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const mix = (a: string, b: string, t: number) => {
  const [x, y] = [rgb(a), rgb(b)];
  return `#${x.map((v, i) => Math.round((v + (y[i] - v) * t) * 255).toString(16).padStart(2, "0")).join("")}`;
};

/** `color`, moved toward black or white until it reaches `min` contrast on `surface`. */
export function readable(color: string, surface: string, min: number): string {
  const end = luminance(surface) > 0.18 ? "#000000" : "#ffffff";
  for (let t = 0; t < 1; t += 0.04) {
    const c = mix(color, end, t);
    if (contrast(c, surface) >= min) return c;
  }
  return end;
}

const inkOn = (surface: string) => (contrast("#ffffff", surface) >= contrast("#101418", surface) ? "#ffffff" : "#101418");

// styles.css: --bg-soft, the harder of the two page backgrounds in each mode.
const SOFT = { light: "#f4f6f8", dark: "#1d232a" };

/** A theme's colors as they are drawn in one mode. */
export function derive(c: Colors, mode: "light" | "dark") {
  const s = SOFT[mode];
  const accent = readable(c.accent, s, 4.5); // links and button outlines are text
  return { accent, accentFg: inkOn(accent), group: readable(c.group, s, 3), host: readable(c.host, s, 3) };
}

/** How far apart groups and hosts look (OKLab × 100), at worst over normal, protan and deutan
 * vision (Machado 2009, severity 1) and both modes. */
export function separation(c: Colors): number {
  const views: RGB[][] = [
    [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
    [[0.152286, 1.052583, -0.204868], [0.114503, 0.786281, 0.099216], [-0.003882, -0.048116, 1.051998]],
    [[0.367322, 0.860646, -0.227968], [0.280085, 0.672501, 0.047413], [-0.01182, 0.04294, 0.968881]],
  ];
  const lab = (v: RGB): RGB => {
    const [r, g, b] = v.map((x) => Math.max(0, Math.min(1, x)));
    const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
    const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
    const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
    return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s, 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s];
  };
  let worst = Infinity;
  for (const mode of ["light", "dark"] as const) {
    const d = derive(c, mode);
    for (const view of views) {
      const [a, b] = [d.group, d.host].map((h) => lab(view.map((row) => row.reduce((sum, k, i) => sum + k * linear(h)[i], 0)) as RGB));
      worst = Math.min(worst, 100 * Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]));
    }
  }
  return worst;
}

/** Below this, groups and hosts are hard to tell apart for some readers. */
export const MIN_SEPARATION = 12;

// ----------------------------------------------------------------------- apply

/** The CSS variables a theme sets; none for the default, which is styles.css as written. */
export function themeVars(look: Look): Record<string, string> {
  const c = colorsOf(look);
  if (formatColors(c) === formatColors(DEFAULT_COLORS)) return {};
  const [l, d] = [derive(c, "light"), derive(c, "dark")];
  const both = (a: string, b: string) => `light-dark(${a}, ${b})`;
  const barFg = inkOn(c.bar);
  return {
    "--accent": both(l.accent, d.accent),
    "--accent-fg": both(l.accentFg, d.accentFg),
    "--sel": both(mix("#ffffff", l.accent, 0.14), mix("#15191e", d.accent, 0.26)),
    "--c-group": both(l.group, d.group),
    "--c-host": both(l.host, d.host),
    // The default bar follows the page (light or dark), also under otherwise custom colors.
    ...(c.bar === DEFAULT_COLORS.bar ? {} : { "--bar": c.bar, "--bar-fg": barFg, "--bar-sel": mix(c.bar, barFg, 0.18), "--bar-sel-fg": barFg }),
  };
}

const VARS = ["--accent", "--accent-fg", "--sel", "--c-group", "--c-host", "--bar", "--bar-fg", "--bar-sel", "--bar-sel-fg"];

export function applyLook(look: Look): void {
  const root = document.documentElement;
  if (look.mode === "system") delete root.dataset.mode;
  else root.dataset.mode = look.mode;
  const vars = themeVars(look);
  for (const v of VARS) {
    if (vars[v]) root.style.setProperty(v, vars[v]);
    else root.style.removeProperty(v);
  }
}

/** At start, and again when another tab of this browser changes it. */
export function startLook(): void {
  applyLook(loadLook());
  window.addEventListener("storage", (e) => {
    if (e.key === KEY || e.key === null) applyLook(loadLook());
  });
}
