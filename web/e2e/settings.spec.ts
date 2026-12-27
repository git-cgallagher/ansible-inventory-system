import { expect, test, type Page } from "@playwright/test";
import { contrast, derive, MIN_SEPARATION, separation, THEMES } from "../src/theme";

// Settings: themes, light/dark and custom colors. Saved with the account, which opens
// no revision, so it may run before smoke.spec.ts (file name order), which counts them from 1. It
// ends on the default look, because the later specs sign in as the same user.
const EMAIL = process.env.E2E_EMAIL ?? "e2e@example.com";
const PASSWORD = process.env.E2E_PASSWORD ?? "example-not-secret";

const variable = (page: Page, selector: string, property: string) => page.locator(selector).first().evaluate((e, p) => getComputedStyle(e).getPropertyValue(p), property);
const rgb = (hex: string) => `rgb(${[1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)).join(", ")})`;

test("every theme is readable, and tells groups from hosts for color-blind readers too", () => {
  const surfaces = { light: ["#ffffff", "#f4f6f8"], dark: ["#15191e", "#1d232a"] } as const;
  for (const t of THEMES) {
    expect(separation(t.colors), t.id).toBeGreaterThanOrEqual(MIN_SEPARATION);
    for (const mode of ["light", "dark"] as const) {
      const d = derive(t.colors, mode);
      for (const s of surfaces[mode]) {
        expect(contrast(d.accent, s), `${t.id} accent ${mode}`).toBeGreaterThanOrEqual(4.5);
        expect(contrast(d.group, s), `${t.id} group ${mode}`).toBeGreaterThanOrEqual(3);
        expect(contrast(d.host, s), `${t.id} host ${mode}`).toBeGreaterThanOrEqual(3);
      }
      expect(contrast(d.accentFg, d.accent), `${t.id} button ${mode}`).toBeGreaterThanOrEqual(4.5);
    }
  }
});

const signIn = async (page: Page) => {
  await page.goto("/");
  await page.getByLabel("E-mail").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
};
const saved = (page: Page) => page.waitForResponse((r) => r.url().endsWith("/auth/me/look") && r.request().method() === "PUT" && r.ok());

test("a theme recolors the app at once, follows the account, and can be customized and shared", async ({ page, browser }) => {
  await signIn(page);
  await page.getByRole("navigation", { name: "Views" }).getByRole("link", { name: "Settings" }).click();
  const share = page.getByRole("textbox", { name: "Share this theme" });

  // --- pick a ready-made theme: the top bar and the map follow, also after a reload
  const plum = THEMES.find((t) => t.id === "plum")!.colors;
  await expect(page.getByRole("radio", { name: "Default" })).toBeChecked();
  const plumSaved = saved(page);
  await page.locator(".theme-card", { hasText: "Plum" }).click();
  expect(await variable(page, ".topbar", "background-color")).toBe(rgb(plum.bar));
  await plumSaved;
  await page.reload();
  await expect(page.getByRole("radio", { name: "Plum" })).toBeChecked();
  await page.goto("/#/map?path=all.commercial.prod.dc1.web");
  await expect(page.locator(".map-host").first()).toBeVisible();
  expect(await variable(page, ".map-card.map-host", "border-left-color")).toBe(rgb(plum.host));
  expect(await variable(page, ".map-card.map-group", "border-left-color")).toBe(rgb(plum.group));

  // --- dark, whatever the system says
  await page.goto("/#/settings");
  await page.getByRole("radio", { name: "Dark" }).check();
  expect(await variable(page, "body", "background-color")).toBe(rgb("#15191e"));
  await page.getByRole("radio", { name: "Light" }).check();
  expect(await variable(page, "body", "background-color")).toBe(rgb("#ffffff"));

  // --- an own host color starts a custom theme from Plum
  await page.getByRole("textbox", { name: "Hosts: hex color" }).fill("#0a7a3c");
  await expect(page.getByRole("radio", { name: "Custom" })).toBeChecked();
  expect(await variable(page, ".theme-sample .map-host", "border-left-color")).toBe(rgb("#0a7a3c"));
  await expect(share).toHaveValue(`${plum.bar},${plum.accent},${plum.group},#0a7a3c`);

  // --- the same color for both is allowed, with a warning
  const warning = page.getByText("Groups and hosts are hard to tell apart");
  await expect(warning).toHaveCount(0);
  await page.getByRole("textbox", { name: "Hosts: hex color" }).fill(plum.group);
  await expect(warning).toBeVisible();

  // --- paste a theme; a bad line changes nothing
  await share.fill("#123456, nope");
  await page.getByRole("button", { name: "Use these colors" }).click();
  await expect(page.getByText("Expected four hex colors")).toBeVisible();
  await share.fill("#123456 #0055aa #0055AA #c50");
  await page.getByRole("button", { name: "Use these colors" }).click();
  await expect(share).toHaveValue("#123456,#0055aa,#0055aa,#cc5500");
  expect(await variable(page, ".topbar", "background-color")).toBe(rgb("#123456"));

  // --- back to the default look; the custom theme stays available
  await page.locator(".theme-card", { hasText: "Default" }).click();
  expect(await variable(page, ".topbar", "background-color")).toBe(rgb("#f4f6f8"));
  await expect(page.getByRole("radio", { name: "Custom" })).toBeVisible();

  // --- one own color on the default look leaves its bar following light and dark
  await page.getByRole("textbox", { name: "Hosts: hex color" }).fill("#8a4fc4");
  await page.getByRole("radio", { name: "Dark" }).check();
  expect(await variable(page, ".topbar", "background-color")).toBe(rgb("#1d232a"));

  // --- signing out saves a change that is still waiting; another browser then shows it
  await page.getByRole("radio", { name: "Rose" }).check({ force: true });
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  const rose = THEMES.find((t) => t.id === "rose")!.colors;
  const other = await (await browser.newContext()).newPage();
  await signIn(other);
  await expect(other.locator(".topbar")).toHaveCSS("background-color", rgb(rose.bar));
  await other.goto("/#/settings");
  await expect(other.getByRole("radio", { name: "Rose" })).toBeChecked();
  await expect(other.getByRole("radio", { name: "Dark" })).toBeChecked();

  // --- a save that fails says so
  await other.route("**/auth/me/look", (r) => r.fulfill({ status: 500, json: { detail: "database is down" } }));
  await other.getByRole("radio", { name: "Light" }).check();
  await expect(other.getByText("Your theme was not saved to your account: database is down")).toBeVisible();
  await other.unroute("**/auth/me/look");

  const reset = other.waitForResponse((r) => r.url().endsWith("/auth/me/look") && (r.request().postDataJSON() as { theme: string }).theme === "default");
  await other.getByRole("radio", { name: "Same as the system" }).check();
  await other.locator(".theme-card", { hasText: "Default" }).click();
  await reset;
  await other.context().close();
});
