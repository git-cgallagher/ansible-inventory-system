import { expect, test, type Page } from "@playwright/test";

// The tree as a folder pane. Read-only.
const EMAIL = process.env.E2E_EMAIL ?? "e2e@example.com";
const PASSWORD = process.env.E2E_PASSWORD ?? "example-not-secret";

const item = (page: Page, name: string) => page.getByRole("tree", { name: "Inventory tree" }).getByRole("treeitem", { name, exact: true });
const row = (page: Page, name: string) => item(page, name).locator(":scope > .row");
const heading = (page: Page, name: string) => page.getByRole("heading", { level: 1, name, exact: true });

test("groups open and close like folders, and the contents and the path lead through them", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("E-mail").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();

  // --- a click selects and opens nothing; a double-click opens, and closes again
  await row(page, "commercial").click();
  await expect(heading(page, "commercial")).toBeVisible();
  await expect(item(page, "commercial")).toHaveAttribute("aria-expanded", "false");
  await row(page, "commercial").dblclick();
  await expect(item(page, "commercial")).toHaveAttribute("aria-expanded", "true");
  await expect(item(page, "prod")).toBeVisible();
  await row(page, "commercial").dblclick();
  await expect(item(page, "commercial")).toHaveAttribute("aria-expanded", "false");

  // --- the arrow opens without selecting; two quick clicks on it open and close
  await row(page, "federal").locator(".twisty").click();
  await expect(item(page, "federal")).toHaveAttribute("aria-expanded", "true");
  await expect(heading(page, "commercial")).toBeVisible();
  await row(page, "federal").locator(".twisty").dblclick();
  await expect(item(page, "federal")).toHaveAttribute("aria-expanded", "true");
  await row(page, "federal").locator(".twisty").click();
  await expect(item(page, "federal")).toHaveAttribute("aria-expanded", "false");

  // --- the contents go deeper, and the tree opens along
  const contents = page.getByRole("region", { name: "Contents" });
  for (const name of ["prod", "dc1", "web"]) {
    await contents.getByRole("link", { name: new RegExp(`^${name} \\d+ hosts?$`) }).click();
    await expect(heading(page, name)).toBeVisible();
    await expect(item(page, name)).toHaveAttribute("aria-selected", "true");
  }
  await contents.getByRole("link", { name: /^web01 \d+ vars?$/ }).click();
  await expect(heading(page, "web01")).toBeVisible();
  await expect(contents).toHaveCount(0); // a host holds nothing

  // --- the path leads back up
  await page.getByRole("navigation", { name: "Path" }).getByRole("link", { name: "prod" }).click();
  await expect(heading(page, "prod")).toBeVisible();
});

// Issue 43: a flat group of many hosts is loaded a page at a time.
test("a large group loads its children a page at a time", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("E-mail").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(item(page, "all")).toBeVisible();
  // the server's answers with a flat group of 450 hosts in place of the lab's children
  const lab = await page.evaluate(async () => {
    const s = JSON.parse(sessionStorage.getItem("ais.session")!);
    return (await fetch("/api/v1/nodes/all.commercial.lab", { headers: { Authorization: `Bearer ${s.token}` } })).json();
  });
  const host = (i: number) => ({ ...lab, id: 900000 + i, parent_id: lab.id, kind: "host", name: `flat${String(i).padStart(3, "0")}`, path: `${lab.path}.flat${String(i).padStart(3, "0")}`, depth: lab.depth + 1, vars: {} });
  const asked: string[] = [];
  await page.route(`**/api/v1/nodes/${lab.id}/children?*`, (route) => {
    const q = new URL(route.request().url()).searchParams;
    asked.push(`${q.get("offset")}+${q.get("limit")}`);
    const from = Number(q.get("offset"));
    return route.fulfill({ json: Array.from({ length: Math.max(0, Math.min(Number(q.get("limit")), 450 - from)) }, (_, i) => host(from + i)) });
  });
  await page.route(`**/api/v1/nodes/${lab.path}.flat420`, (route) => route.fulfill({ json: host(420) }));

  await page.goto(`/#/tree?path=${lab.path}.flat420`); // on the third page
  const hosts = page.locator('.tree li[role="treeitem"]').filter({ hasText: /^flat\d+host$/ });
  await expect(hosts).toHaveCount(201); // the first page and the linked one
  await expect(item(page, "flat420")).toHaveAttribute("aria-selected", "true");
  const more = item(page, "Show more of lab");
  await more.click();
  await expect(hosts).toHaveCount(401);
  await expect(item(page, "flat200")).toBeFocused(); // the first new one
  await more.focus();
  await page.keyboard.press("Enter");
  await expect(hosts).toHaveCount(450); // each once
  await expect(more).toHaveCount(0);
  expect(asked).toEqual(["0+200", "200+200", "400+200"]);
  await item(page, "flat449").focus();
  await page.keyboard.press("ArrowUp");
  await expect(item(page, "flat448")).toBeFocused();
});
