/** The signed-in user's look, kept with their account (`PUT /auth/me/look`). The copy in this
 * browser (`theme.ts`) is a cache: it paints the first frame and the sign-in page. */
import { api, errorText } from "./api";
import { applyLook, parseLook, saveLook, type Look } from "./theme";

/** Fired on `window` when the account's look replaces the one shown. */
export const LOOK_EVENT = "ais.look";

const SAVE_DELAY = 400; // ms: dragging in a color picker is one change, not fifty

let changes = 0;
let unsaved: Look | null = null;
let timer: number | undefined;
let sending: Promise<void> | null = null;
let onError: (message: string) => void = () => {};

export function setLookErrorHandler(handler: (message: string) => void): void {
  onError = handler;
}

/** Shows `look` at once and saves it to the account shortly after. */
export function changeLook(look: Look): void {
  changes++;
  applyLook(look);
  saveLook(look);
  unsaved = look;
  window.clearTimeout(timer);
  timer = window.setTimeout(flushLook, SAVE_DELAY);
}

/** Saves a waiting change now. One request at a time, so an older choice never lands last. */
export function flushLook(): Promise<void> {
  window.clearTimeout(timer);
  sending ??= send().finally(() => (sending = null));
  return sending;
}

async function send(): Promise<void> {
  while (unsaved) {
    const look = unsaved;
    unsaved = null;
    try {
      await api("/api/v1/auth/me/look", { method: "PUT", body: look, keepalive: true });
    } catch (e) {
      onError(`Your theme was not saved to your account: ${errorText(e)}`);
    }
  }
}

window.addEventListener("pagehide", () => void flushLook());

/** Call before asking for `/auth/me`; pass its `look` to the result. An account without one gets
 * the default, not what the last person on this browser used. A choice made meanwhile wins. */
export function lookFromAccount(): (stored: unknown) => void {
  const before = changes;
  return (stored) => {
    if (changes !== before) return;
    const look = parseLook(stored);
    applyLook(look);
    saveLook(look);
    window.dispatchEvent(new Event(LOOK_EVENT));
  };
}
