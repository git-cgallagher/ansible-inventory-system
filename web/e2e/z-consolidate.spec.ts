import { expect, test, type Page } from "@playwright/test";

// Consolidation. Runs after smoke.spec.ts on the same server (file name order): it writes, pins no
// revision number, uses its own key and removes it again.
const EMAIL = process.env.E2E_EMAIL ?? "e2e@example.com";
const PASSWORD = process.env.E2E_PASSWORD ?? "example-not-secret";
const PROD = "all.commercial.prod";
const WEB = `${PROD}.dc1.web`;
const KEY = "e2e_zone";

async function signIn(page: Page) {
  await page.goto("/");
  await page.getByLabel("E-mail").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("tree", { name: "Inventory tree" })).toBeVisible();
}

async function setHere(page: Page, path: string, value: string) {
  await page.goto(`/#/tree?path=${path}`);
  await expect(page.getByRole("heading", { level: 1, name: path.split(".").pop(), exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Add variable" }).click();
  await page.getByRole("combobox", { name: "Key" }).fill(KEY);
  await page.getByRole("textbox", { name: "Value" }).fill(value);
  await page.getByRole("button", { name: "Save" }).click();
  await page.getByRole("button", { name: "Confirm save" }).click();
  await expect(page.getByText(`Saved ${KEY}`)).toBeVisible();
}

const resolved = (page: Page, path: string) =>
  page.evaluate(
    async ([p, k]) => {
      const s = JSON.parse(sessionStorage.getItem("ais.session")!);
      const r = await fetch("/api/v1/render", { method: "POST", headers: { Authorization: `Bearer ${s.token}`, "Content-Type": "application/json" }, body: JSON.stringify({ path: p, template: false }) });
      return (await r.json()).resolved[k];
    },
    [path, KEY],
  );

test("a repeated value is offered, moved up, and a branch is kept out with an override", async ({ page }) => {
  await signIn(page);
  await setHere(page, `${WEB}.web01`, '"UTC"');
  await expect(page.getByRole("link", { name: /Set it once on/ })).toHaveCount(0);
  await setHere(page, `${WEB}.web02`, '"UTC"');

  // --- the second copy triggers the prompt; both hosts of web have it, so nothing would change
  await page.getByRole("link", { name: `Set it once on ${WEB}?` }).click();
  const form = page.getByRole("form", { name: `Move ${KEY} up to ${WEB}` });
  await expect(form.getByRole("list", { name: "Removed from" }).getByRole("listitem")).toHaveText([`${WEB}.web01`, `${WEB}.web02`]);
  await expect(form.getByRole("table", { name: "Branches without it" })).toHaveCount(0);

  // --- the list has it too; one level higher, db would inherit it: say no with an override
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.locator(`tr[data-key="${KEY}"][data-target="${WEB}"]`)).toContainText("2 of 2");
  await page.getByRole("combobox", { name: "Variable" }).fill(KEY);
  await page.getByRole("combobox", { name: "Move up to" }).fill(`${PROD}.dc1`);
  await page.getByRole("button", { name: "Look" }).click();
  const higher = page.getByRole("form", { name: `Move ${KEY} up to ${PROD}.dc1` });
  await expect(higher.getByTestId("suggest")).toContainText("Suggested: inherit");
  const db = `${PROD}.dc1.db`;
  await expect(higher.getByRole("radio", { name: `${db} inherits` })).toBeChecked();
  await higher.getByRole("radio", { name: `${db} gets an override` }).check();
  await higher.getByRole("button", { name: "Preview" }).click();
  await expect(higher.getByRole("alert")).toContainText(`Override for ${db}: empty value`);
  await higher.getByRole("textbox", { name: `Override for ${db}` }).fill("CET");
  await higher.getByRole("button", { name: "Preview" }).click();
  await expect(higher.getByTestId("impact-total")).toHaveText("This changes 1 host");
  // changing an answer drops the preview
  await higher.getByRole("radio", { name: `${db} inherits` }).check();
  await expect(higher.getByTestId("impact-total")).toHaveCount(0);
  await higher.getByRole("radio", { name: `${db} gets an override` }).check();
  await higher.getByRole("button", { name: "Preview" }).click();
  await higher.getByRole("button", { name: "Confirm move" }).click();
  await expect(page.getByRole("status")).toContainText(`${KEY} is now set on ${PROD}.dc1 and removed from 2 nodes below`);
  expect([await resolved(page, `${WEB}.web01`), await resolved(page, `${db}.db01`)]).toEqual(["UTC", "CET"]);
});

test("a stale prompt reloads and asks again; the values are removed", async ({ page }) => {
  await signIn(page);
  await page.goto(`/#/consolidate?key=${KEY}&target=${PROD}`);
  const form = page.getByRole("form", { name: `Move ${KEY} up to ${PROD}` });
  await expect(form).toBeVisible();
  // someone else writes meanwhile
  await page.evaluate(async (path) => {
    const s = JSON.parse(sessionStorage.getItem("ais.session")!);
    const h = { Authorization: `Bearer ${s.token}`, "Content-Type": "application/json" };
    const cur = (await (await fetch("/api/v1/revisions?limit=1", { headers: h })).json())[0].id;
    const id = (await (await fetch(`/api/v1/nodes/${path}`, { headers: h })).json()).id;
    await fetch(`/api/v1/nodes/${id}/vars/e2e_other`, { method: "PUT", headers: { ...h, "If-Match": `"${cur}"` }, body: JSON.stringify({ value: 1 }) });
  }, PROD);
  await form.getByRole("button", { name: "Preview" }).click();
  await expect(form.getByRole("alert")).toContainText("Someone else changed the inventory");
  await form.getByRole("button", { name: "Preview" }).click();
  await expect(form.getByTestId("impact-total")).toHaveText("This changes no host.");

  for (const [path, key] of [[PROD, "e2e_other"], [`${PROD}.dc1`, KEY], [`${PROD}.dc1.db`, KEY]]) {
    await page.goto(`/#/tree?path=${path}`);
    await page.getByRole("button", { name: `Remove ${key}` }).click();
    await page.getByRole("button", { name: `Confirm removing ${key}` }).click();
    await expect(page.getByText(`Removed ${key} from ${path}`)).toBeVisible();
  }
});
