import { useEffect, useState } from "react";
import { changeLook, LOOK_EVENT } from "../look";
import { colorsOf, formatColors, loadLook, MIN_SEPARATION, parseColors, parseHex, separation, THEMES, type Colors, type Look, type Mode } from "../theme";

const MODES: { id: Mode; label: string }[] = [
  { id: "system", label: "Same as the system" },
  { id: "light", label: "Light" },
  { id: "dark", label: "Dark" },
];

const FIELDS: { id: keyof Colors; label: string }[] = [
  { id: "bar", label: "Top bar" },
  { id: "accent", label: "Buttons and links" },
  { id: "group", label: "Groups" },
  { id: "host", label: "Hosts" },
];

/** Settings: how the app looks for the signed-in user. Every change applies at once and is saved
 * with the account (`look.ts`). */
export function SettingsView() {
  const [look, setLook] = useState<Look>(loadLook);
  const colors = colorsOf(look);

  useEffect(() => {
    const reload = () => setLook(loadLook());
    window.addEventListener("storage", reload); // another tab changed it
    window.addEventListener(LOOK_EVENT, reload); // the account's look arrived
    return () => {
      window.removeEventListener("storage", reload);
      window.removeEventListener(LOOK_EVENT, reload);
    };
  }, []);

  const change = (next: Look) => {
    setLook(next);
    changeLook(next);
  };
  const customize = (custom: Colors) => change({ ...look, theme: "custom", custom });

  const choices = [...THEMES, ...(look.custom ? [{ id: "custom", name: "Custom", colors: look.custom }] : [])];

  return (
    <div className="page settings">
      <h1>Settings</h1>
      <p className="muted hint">How the app looks for you, on every computer you sign in on. Changes apply at once and are saved with your account.</p>

      <h2 id="mode-title">Appearance</h2>
      <div className="mode-choice" role="radiogroup" aria-labelledby="mode-title">
        {MODES.map((m) => (
          <label key={m.id}>
            <input type="radio" name="mode" checked={look.mode === m.id} onChange={() => change({ ...look, mode: m.id })} />
            {m.label}
          </label>
        ))}
      </div>

      <h2 id="theme-title">Theme</h2>
      <div className="theme-grid" role="radiogroup" aria-labelledby="theme-title">
        {choices.map((t) => (
          <label key={t.id} className={`theme-card${look.theme === t.id ? " selected" : ""}`}>
            <input type="radio" name="theme" className="visually-hidden" checked={look.theme === t.id} onChange={() => change({ ...look, theme: t.id })} />
            <span className="theme-bar" style={{ background: t.colors.bar }} aria-hidden="true" />
            <span className="theme-dots" aria-hidden="true">
              {(["accent", "group", "host"] as const).map((f) => (
                <span key={f} style={{ background: t.colors[f] }} />
              ))}
            </span>
            <span>{t.name}</span>
          </label>
        ))}
      </div>

      <h2>Your own colors</h2>
      <p className="muted hint">Changing one starts a custom theme from the one selected. Colors are lightened or darkened where they would be hard to read.</p>
      <div className="color-fields">
        {FIELDS.map((f) => (
          <ColorField key={f.id} label={f.label} value={colors[f.id]} onChange={(v) => customize({ ...colors, [f.id]: v })} />
        ))}
      </div>
      {separation(colors) < MIN_SEPARATION && (
        <p className="notice notice-warn" role="status">
          Groups and hosts are hard to tell apart in these colors, at least for color-blind readers. Pick colors that differ more, also in brightness.
        </p>
      )}

      <div className="theme-sample" aria-hidden="true">
        <div className="map-card map-group selected">
          <span className="map-name">
            <span className="name">web</span>
            <span className="kind">group</span>
          </span>
          <span className="muted map-facts">2 hosts · 3 vars</span>
          <span className="map-share" style={{ width: "60%" }} />
        </div>
        <div className="map-card map-host">
          <span className="map-name">
            <span className="name">web01</span>
            <span className="muted map-facts">1 var</span>
          </span>
        </div>
      </div>

      <h2 id="share-title">Share this theme</h2>
      <ShareField colors={colors} onApply={customize} />
    </div>
  );
}

function ColorField({ label, value, onChange }: { label: string; value: string; onChange: (hex: string) => void }) {
  const [text, setText] = useState(value);
  useEffect(() => setText(value), [value]);
  return (
    <div className="color-field" role="group" aria-label={label}>
      <span>{label}</span>
      <span className="inline">
        <input type="color" value={value} onChange={(e) => onChange(e.target.value)} aria-label={`${label}: pick a color`} />
        <input
          value={text}
          size={8}
          spellCheck={false}
          aria-label={`${label}: hex color`}
          aria-invalid={parseHex(text) === null}
          onChange={(e) => {
            setText(e.target.value);
            // Six digits only while typing: #abc is also the start of #abcdef.
            if (/^#?[0-9a-f]{6}$/i.test(e.target.value.trim())) onChange(parseHex(e.target.value)!);
          }}
          onBlur={() => {
            const hex = parseHex(text);
            if (hex && hex !== value) onChange(hex);
            else setText(value);
          }}
        />
      </span>
    </div>
  );
}

/** The four colors on one line, to copy to someone else or paste from them. */
function ShareField({ colors, onApply }: { colors: Colors; onApply: (c: Colors) => void }) {
  const line = formatColors(colors);
  const [text, setText] = useState(line);
  const [note, setNote] = useState("");
  useEffect(() => {
    setText(line);
    setNote("");
  }, [line]);
  const parsed = parseColors(text);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(line);
      setNote("Copied.");
    } catch {
      setNote("Copying was blocked: select the text and copy it.");
    }
  };
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (parsed) onApply(parsed);
        else setNote("Expected four hex colors: top bar, buttons and links, groups, hosts.");
      }}
    >
      <p className="muted hint">Copy this line for someone else, or paste theirs here.</p>
      <div className="inline share">
        <input value={text} onChange={(e) => setText(e.target.value)} size={36} spellCheck={false} aria-labelledby="share-title" />
        {text.trim() === line ? (
          <button type="button" className="secondary" onClick={copy}>
            Copy
          </button>
        ) : (
          <button type="submit">Use these colors</button>
        )}
        <span role="status" className="muted">
          {note}
        </span>
      </div>
    </form>
  );
}
