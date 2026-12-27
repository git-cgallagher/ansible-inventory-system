import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";

export interface Option {
  /** Accessible name, unique in the list. */
  label: string;
  /** What the row shows beside the label. */
  detail?: ReactNode;
  /** The whole text after picking it, and where the caret goes (default: the end). */
  text: string;
  caret?: number;
  /** Keep suggesting after the pick (a key was picked: its values are next). */
  next?: boolean;
}

/** A text box or text area that suggests while you type. What to suggest is the caller's:
 * `complete(text, caret, asked)` is called on every render while the list is open (`asked`: opened
 * without typing), and `load` once per change of text or caret to fetch what it needs, so
 * suggestions that arrive late simply appear. The text stays free; nothing is picked unless highlighted.
 *
 * Keys, as in `NodePicker`: Down/Up move through an open list, Enter picks the highlighted
 * option (with none highlighted it does what it always does), Escape closes only the list, Tab
 * leaves. Alt+Down opens the list without typing (in a text box, Down alone does too). */
export function Suggest(props: {
  label: string;
  value: string;
  onChange: (text: string) => void;
  complete: (text: string, caret: number, asked: boolean) => Option[];
  load?: (text: string, caret: number) => void;
  multiline?: boolean;
  /** Open on focus when this is true (an empty value: show what there is). */
  openOnFocus?: boolean;
  /** Long lines scroll instead of wrapping (YAML). */
  noWrap?: boolean;
  rows?: number;
  placeholder?: string;
  required?: boolean;
  autoFocus?: boolean;
}) {
  const { label, value, onChange, multiline, load } = props;
  const listId = `${useId()}-list`;
  const optionId = (i: number) => `${listId}-${i}`;
  const [open, setOpen] = useState(false);
  const [asked, setAsked] = useState(false);
  const [active, setActive] = useState(-1);
  const [caret, setCaret] = useState(0);
  const [top, setTop] = useState<number>();
  const box = useRef<HTMLInputElement & HTMLTextAreaElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const moveTo = useRef<number | null>(null);

  const options = open ? props.complete(value, caret, asked) : [];
  const shown = options.length > 0;
  const current = active < options.length ? active : -1;

  useEffect(() => {
    if (open) load?.(value, caret);
  }, [open, value, caret]); // eslint-disable-line react-hooks/exhaustive-deps

  // After a pick the text comes back through `value`; only then can the caret be placed.
  useLayoutEffect(() => {
    if (moveTo.current === null) return;
    box.current?.setSelectionRange(moveTo.current, moveTo.current);
    moveTo.current = null;
  }, [value]);

  // In a text area the list hangs under the caret's line, not under the whole box.
  useLayoutEffect(() => {
    const el = box.current;
    if (!shown || !multiline || !el) return;
    const css = getComputedStyle(el);
    const line = value.slice(0, caret).split("\n").length;
    const height = parseFloat(css.lineHeight) || parseFloat(css.fontSize) * 1.4;
    setTop(Math.min(el.offsetHeight, parseFloat(css.borderTopWidth) + parseFloat(css.paddingTop) + line * height - el.scrollTop));
  }, [shown, multiline, value, caret]);

  useEffect(() => {
    if (current >= 0) listRef.current?.children[current]?.scrollIntoView({ block: "nearest" });
  }, [current]);

  const show = (at: number, ask: boolean) => {
    setAsked(ask);
    setCaret(at);
    setActive(-1);
    setOpen(true);
  };
  const close = () => {
    setOpen(false);
    setActive(-1);
  };

  const pick = (o: Option) => {
    const at = o.caret ?? o.text.length;
    if (o.text !== value) moveTo.current = at;
    onChange(o.text);
    if (o.next) show(at, false);
    else close();
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>) => {
    const step = e.key === "ArrowDown" ? 1 : e.key === "ArrowUp" ? -1 : 0;
    if (step !== 0 && shown) {
      e.preventDefault();
      setActive(current < 0 ? (step > 0 ? 0 : options.length - 1) : (current + step + options.length) % options.length);
    } else if (step === 1 && (e.altKey || !multiline)) {
      e.preventDefault();
      show(e.currentTarget.selectionStart ?? value.length, true);
    } else if (e.key === "Enter" && current >= 0 && !e.metaKey && !e.ctrlKey) {
      e.preventDefault();
      pick(options[current]);
    } else if (e.key === "Escape" && shown) {
      e.preventDefault();
      e.stopPropagation(); // close the list, not the form around it
      close();
    } else if (["ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown"].includes(e.key)) {
      close(); // the caret leaves the word being completed
    }
  };

  const shared = {
    ref: box,
    value,
    placeholder: props.placeholder,
    required: props.required,
    autoFocus: props.autoFocus,
    spellCheck: false,
    autoComplete: "off",
    "aria-label": label,
    "aria-autocomplete": "list" as const,
    "aria-controls": listId,
    "aria-activedescendant": current >= 0 ? optionId(current) : undefined,
    onChange: (e: { target: HTMLInputElement | HTMLTextAreaElement }) => {
      onChange(e.target.value);
      show(e.target.selectionStart ?? e.target.value.length, false);
    },
    onFocus: () => props.openOnFocus && show(value.length, true),
    onClick: () => !props.openOnFocus && close(),
    onBlur: close,
    onKeyDown,
  };
  return (
    <div className="combo">
      {multiline ? <textarea {...shared} rows={props.rows} wrap={props.noWrap ? "off" : undefined} /> : <input {...shared} role="combobox" aria-expanded={shown} />}
      <ul id={listId} ref={listRef} role="listbox" aria-label={`${label} suggestions`} className="combo-list" hidden={!shown} style={multiline ? { top } : undefined}>
        {options.map((o, i) => (
          <li
            key={o.label}
            id={optionId(i)}
            role="option"
            aria-selected={i === current}
            aria-label={o.label}
            className={i === current ? "active" : undefined}
            // mousedown would blur the box (and close the list) before the click lands
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => pick(o)}
            onMouseMove={() => i !== current && setActive(i)}
          >
            <code className="combo-value">{o.label}</code>
            {o.detail && <span className="combo-path">{o.detail}</span>}
          </li>
        ))}
      </ul>
      <span aria-live="polite" className="visually-hidden">
        {shown ? `${options.length} suggestion${options.length === 1 ? "" : "s"}.` : ""}
      </span>
    </div>
  );
}
