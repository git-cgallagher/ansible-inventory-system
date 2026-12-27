import { expect, test, type Page } from "@playwright/test";

// Names and values already in use are suggested while a variable is typed. Runs late (file name
// order) and writes one variable; it pins no revision.
const EMAIL = process.env.E2E_EMAIL ?? "e2e@example.com";
const PASSWORD = process.env.E2E_PASSWORD ?? "example-not-secret";
const WEB = "all.commercial.prod.dc1.web";

const options = (page: Page) => page.getByRole("option");
const option = (page: Page, name: string) => page.getByRole("option", { name, exact: true });

test.beforeEach(async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("E-mail").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.goto(`/#/tree?path=${WEB}`);
});

test("Add variable suggests names, then the values that name has elsewhere", async ({ page }) => {
  await page.getByRole("button", { name: "Add variable" }).click();
  const key = page.getByRole("combobox", { name: "Key" });
  const value = page.getByRole("textbox", { name: "Value" });

  // --- a part of the name is enough; Escape closes the list and keeps the form
  await key.pressSequentially("level");
  await expect(option(page, "log_level")).toContainText("node");
  await key.press("Escape");
  await expect(options(page)).toHaveCount(0);
  await expect(key).toHaveValue("level");
  await key.press("ArrowDown");
  await key.press("ArrowDown");
  await key.press("Enter");
  await expect(key).toHaveValue("log_level");

  // --- the empty value shows what is in use; typing narrows it; a pick is written as JSON
  await value.focus();
  await expect(option(page, '"warning"')).toBeVisible();
  await value.fill("warn");
  await expect(options(page)).toHaveCount(1);
  await option(page, '"warning"').click();
  await expect(value).toHaveValue('"warning"');
  await expect(options(page)).toHaveCount(0);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("form", { name: "Edit variable log_level" })).toContainText("This changes");
});

test("Add group_vars completes names and values, nested ones too, and leaves other lines alone", async ({ page }) => {
  await page.getByRole("button", { name: "Add group_vars" }).click();
  const area = page.getByRole("textbox", { name: "group_vars (YAML)" });

  // --- name, then value, from the keyboard
  await area.pressSequentially("log_l");
  await expect(option(page, "log_level")).toBeVisible();
  await area.press("ArrowDown");
  await area.press("Enter");
  await expect(area).toHaveValue("log_level: ");
  await expect(option(page, "warning")).toBeVisible();
  await area.pressSequentially("warn");
  await area.press("ArrowDown");
  await area.press("Enter");
  await expect(area).toHaveValue("log_level: warning");

  // --- Enter with nothing highlighted is a new line; a name already in the block is not offered
  await area.press("Enter");
  await area.press("Alt+ArrowDown");
  await expect(option(page, "sysctl")).toBeVisible();
  await expect(option(page, "log_level")).toHaveCount(0);

  // --- a list comes as a block
  await area.pressSequentially("dns_servers: ");
  await option(page, '["10.0.0.2","10.0.0.3"]').click();
  await expect(area).toHaveValue("log_level: warning\ndns_servers:\n  - 10.0.0.2\n  - 10.0.0.3");

  // --- nothing is suggested inside a nested block
  await area.press("Enter");
  await area.pressSequentially("  log");
  await expect(options(page)).toHaveCount(0);
});

test("a failed lookup only means no suggestions", async ({ page }) => {
  await page.route("**/api/v1/vars/keys", (r) => r.fulfill({ status: 500, json: { detail: "no" } }));
  await page.getByRole("button", { name: "Add variable" }).click();
  await page.getByRole("combobox", { name: "Key" }).fill("log_level");
  await page.getByRole("textbox", { name: "Value" }).fill('"info"');
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByTestId("impact-total")).toBeVisible();
});
