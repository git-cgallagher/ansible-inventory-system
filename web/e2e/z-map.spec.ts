import { expect, test, type Page } from "@playwright/test";

// The Map page. Runs after smoke.spec.ts on the same server (file name order): it writes, pins
// no revision number, only uses all.commercial.prod.dc1.web of the seed, and deletes what it adds.
const EMAIL = process.env.E2E_EMAIL ?? "e2e@example.com";
const PASSWORD = process.env.E2E_PASSWORD ?? "example-not-secret";
const DC1 = "all.commercial.prod.dc1";

async function signIn(page: Page) {
  await page.goto("/");
  await page.getByLabel("E-mail").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("tree", { name: "Inventory tree" })).toBeVisible();
}

const card = (page: Page, path: string) => page.locator(`.map-card[data-path="${path}"]`);

test("the map opens level by level by click and by keyboard, without the whole node list", async ({ page }) => {
  await signIn(page);
  const unbounded: string[] = [];
  page.on("request", (r) => {
    const u = new URL(r.url());
    if (u.pathname === "/api/v1/nodes" && !u.searchParams.has("limit")) unbounded.push(r.url());
  });
  await page.getByRole("navigation", { name: "Views" }).getByRole("link", { name: "Map" }).click();

  // --- click through: all is open, each click opens the next level and shows that node below
  await expect(card(page, "all.commercial")).toBeVisible();
  await expect(card(page, "all.commercial.prod")).toHaveCount(0);
  for (const path of ["all.commercial", "all.commercial.prod", DC1, `${DC1}.web`]) {
    await card(page, path).click();
    await expect(page.getByRole("heading", { level: 1, name: path.split(".").pop(), exact: true })).toBeVisible();
    await expect(card(page, path)).toHaveAttribute("aria-expanded", "true");
  }
  await expect(card(page, `${DC1}.web`)).toContainText("2 hosts");
  // --- hosts and groups are told apart by color, and the legend says which is which
  const color = (l: ReturnType<typeof card>) => l.evaluate((e) => getComputedStyle(e).borderLeftColor);
  expect(await color(card(page, `${DC1}.web.web01`))).not.toBe(await color(card(page, `${DC1}.db`)));
  await expect(page.locator(".map-legend")).toHaveText(["Group", "Host"]);
  await card(page, `${DC1}.web.web01`).click();
  await expect(page).toHaveURL(/#\/map\?path=all\.commercial\.prod\.dc1\.web\.web01/);
  await expect(page.locator('table.vars.inherited tr[data-key="http_port"]')).toContainText("8080");

  // --- the selected node closes on a second click; closing an ancestor keeps the page below
  await card(page, `${DC1}.web`).click();
  await card(page, `${DC1}.web`).click();
  await expect(card(page, `${DC1}.web.web01`)).toHaveCount(0);
  await card(page, "all.commercial").locator(".map-toggle").click();
  await expect(card(page, `${DC1}.web`)).toHaveCount(0);
  await expect(page.getByRole("heading", { level: 1, name: "web", exact: true })).toBeVisible();

  // --- keyboard: Right opens and enters, Left goes back, Enter selects
  await card(page, "all.commercial").focus();
  await page.keyboard.press("ArrowRight");
  await expect(card(page, "all.commercial.prod")).toBeVisible();
  await page.keyboard.press("ArrowRight");
  await expect(card(page, "all.commercial.lab")).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(card(page, "all.commercial.prod")).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "prod", exact: true })).toBeVisible();
  await page.keyboard.press("ArrowLeft"); // closes prod (still open from before)
  await page.keyboard.press("ArrowLeft");
  await expect(card(page, "all.commercial")).toBeFocused();

  // --- start the map lower down, and back up through the crumbs
  await page.getByRole("button", { name: "Start the map at prod" }).click();
  await expect(card(page, "all")).toHaveCount(0);
  await expect(card(page, "all.commercial.prod")).toHaveAttribute("aria-level", "1");
  await page.getByRole("navigation", { name: "Map starts at" }).getByRole("link", { name: "all" }).click();
  await expect(card(page, "all")).toBeVisible();
  expect(unbounded).toEqual([]);
});

test("a group with group_vars, more of them, and one variable are added from the map", async ({ page }) => {
  await signIn(page);
  await page.goto(`/#/map?path=${DC1}`);
  await page.getByRole("button", { name: "Add child" }).click();
  await page.getByRole("textbox", { name: "Child name" }).fill("e2e_map");
  await page.getByRole("textbox", { name: "Child variables" }).fill("bad-key: 1");
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page.getByRole("alert")).toContainText('"bad-key" is not a valid Ansible variable name');
  await page.getByRole("textbox", { name: "Child variables" }).fill("e2e_port: 6379\ne2e_opts: {a: 1}");
  await page.getByRole("button", { name: "Create" }).click();

  // --- it is on the map, selected, with its count
  const added = card(page, `${DC1}.e2e_map`);
  await expect(added).toHaveAttribute("aria-selected", "true");
  await expect(added).toContainText("0 hosts · 2 vars");

  // --- a group_vars block: previewed, one revision, other keys kept
  const own = page.locator("table.vars:not(.inherited)");
  const revision = async () => Number((await page.locator(".rev").textContent())?.replace("revision ", ""));
  await expect(own.locator('tr[data-key="e2e_port"]')).toContainText("6379");
  const before = await revision();
  await page.getByRole("button", { name: "Add group_vars" }).click();
  await page.getByRole("textbox", { name: "group_vars (YAML)" }).fill("e2e_port: 6380\ne2e_users:\n  - ann\n  - bob\n");
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByRole("form", { name: "Add group_vars" })).toContainText("Sets 2 variables; already set here: e2e_port");
  await expect(page.getByTestId("impact-total")).toHaveText("This changes no host.");
  await page.getByRole("button", { name: "Confirm" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Set 2 variable(s)" })).toBeVisible();
  await expect(own.locator('tr[data-key="e2e_port"]')).toContainText("6380");
  await expect(own.locator('tr[data-key="e2e_users"]')).toContainText("ann");
  await expect(own.locator('tr[data-key="e2e_opts"]')).toContainText("a: 1");
  await expect(added).toContainText("3 vars");
  expect(await revision()).toBe(before + 1);

  // --- one more variable the usual way: the map's count follows
  await page.getByRole("button", { name: "Add variable" }).click();
  await page.getByRole("combobox", { name: "Key" }).fill("e2e_one");
  await page.getByRole("textbox", { name: "Value" }).fill("true");
  await page.getByRole("button", { name: "Save" }).click();
  await page.getByRole("button", { name: "Confirm save" }).click();
  await expect(added).toContainText("4 vars");

  // --- a host, with host_vars, then the host's own block
  await page.getByRole("button", { name: "Add child" }).click();
  await page.getByRole("textbox", { name: "Child name" }).fill("e2e-map01");
  await page.getByRole("combobox", { name: "Child kind" }).selectOption("host");
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "e2e-map01" })).toBeVisible();
  await page.getByRole("button", { name: "Add host_vars" }).click();
  await page.getByRole("textbox", { name: "host_vars (YAML)" }).fill("ansible_host: 10.1.9.9");
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByTestId("impact-total")).toHaveText("This changes 1 host");
  await page.getByRole("button", { name: "Confirm" }).click();
  await expect(own.locator('tr[data-key="ansible_host"]')).toContainText("10.1.9.9");
  await expect(added).toContainText("1 host ·");

  // --- delete the group: the map shows the parent, without it
  await added.click();
  await expect(page.getByRole("heading", { level: 1, name: "e2e_map" })).toBeVisible();
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await page.getByRole("button", { name: "Delete 2 nodes" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "dc1" })).toBeVisible();
  await expect(added).toHaveCount(0);
});

test("many children come a page at a time; a deep link shows one from further down", async ({ page }) => {
  await signIn(page);
  await page.evaluate(async () => {
    const s = JSON.parse(sessionStorage.getItem("ais.session")!);
    const auth = { Authorization: `Bearer ${s.token}`, "Content-Type": "application/json" };
    const cur = (await (await fetch("/api/v1/revisions?limit=1", { headers: auth })).json())[0].id;
    const hosts = Object.fromEntries(Array.from({ length: 60 }, (_, i) => [`e2e-many${String(i).padStart(2, "0")}`, {}]));
    const tree = { all: { children: { commercial: { children: { prod: { children: { dc1: { children: { e2e_many: { hosts } } } } } } } } } };
    const r = await fetch("/api/v1/import", { method: "POST", headers: { ...auth, "If-Match": `"${cur}"` }, body: JSON.stringify({ tree }) });
    if (!r.ok) throw new Error(`import failed: ${r.status} ${await r.text()}`);
  });
  const many = `${DC1}.e2e_many`;
  const hosts = page.locator(`.map-card[data-path^="${many}."]`);
  await page.goto(`/#/map?path=${many}.e2e-many55`);
  await expect(card(page, `${many}.e2e-many55`)).toHaveAttribute("aria-selected", "true");
  await expect(hosts).toHaveCount(26); // the first page and the linked one
  await page.getByRole("treeitem", { name: "Show more, 34 not shown" }).click();
  await expect(hosts).toHaveCount(51);
  await page.getByRole("treeitem", { name: "Show more, 9 not shown" }).click();
  await expect(hosts).toHaveCount(60); // every host once
  await expect(page.locator(".map-more")).toHaveCount(0);

  await page.goto("/#/map?path=all.nope");
  await expect(page.getByRole("alert")).toContainText("all.nope");
  await page.goto(`/#/map?path=${many}`);
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await page.getByRole("button", { name: "Delete 61 nodes" }).click();
  await expect(card(page, many)).toHaveCount(0);
});
