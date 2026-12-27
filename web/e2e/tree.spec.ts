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
