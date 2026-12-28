import { expect, test } from "@playwright/test";

const EMAIL = process.env.E2E_EMAIL ?? "e2e@example.com";
const PASSWORD = process.env.E2E_PASSWORD ?? "example-not-secret";

// Read-only: runs before the smoke, which counts revisions from 1.
test("Swagger works offline and takes over the UI's session", async ({ page }) => {
  const outside: string[] = [];
  page.on("request", (r) => {
    if (!r.url().startsWith("data:") && new URL(r.url()).hostname !== "127.0.0.1") outside.push(r.url());
  });

  await page.goto("/");
  await page.getByLabel("E-mail").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.getByRole("link", { name: "API", exact: true }).click();

  await expect(page.getByRole("heading", { name: /Ansible Inventory System/ })).toBeVisible();
  await page.locator("#operations-tag-Nodes").click();
  const operation = page.locator("#operations-Nodes-get_node");
  await operation.getByRole("button", { name: /Get a node with its own variables/ }).click();
  await operation.getByRole("button", { name: "Try it out" }).click();
  await operation.getByPlaceholder("ref").fill("all.commercial.prod");
  await operation.getByRole("button", { name: "Execute" }).click();
  await expect(operation.locator(".live-responses-table .response-col_status").last()).toHaveText(/200/);
  await expect(operation.locator(".live-responses-table")).toContainText('"path": "all.commercial.prod"');

  expect(outside).toEqual([]);
});
