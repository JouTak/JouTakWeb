import { expect, test } from "@playwright/test";

test("Nextcloud returns to the same tab and requires explicit confirmation", async ({
  page,
  baseURL,
}, testInfo) => {
  const id = "91fecc44-b3dd-45fa-b395-49ce8351c944";
  const cloud = "https://cloud.joutak.ru/apps/oidc/authorize?state=fixture";
  const session = "fixture-session";
  const account = {
    sub: "cloud-user",
    name: "Алиса",
    username: "alice",
    groups: ["develop", "EVENTS"],
  };
  const actions = [];
  let linked = false;
  await page.setViewportSize({ width: 320, height: 860 });
  await page.route("**/*", async (route) => {
    const request = route.request();
    const { origin, pathname } = new URL(request.url());
    if (origin === baseURL && pathname === "/fixture")
      return route.fulfill({
        contentType: "text/html",
        body: "<title>JouTak</title>",
      });
    if (origin === baseURL) return route.continue();
    if (request.url() === "https://cloud.joutak.ru/avatar") {
      expect(request.headers().referer).toBeUndefined();
      return route.fulfill({
        contentType: "image/svg+xml",
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48"><circle cx="24" cy="24" r="24" fill="#1760a5"/><text x="24" y="32" font-family="sans-serif" font-size="22" text-anchor="middle" fill="white">A</text></svg>',
      });
    }
    if (request.url() === cloud) {
      expect(request.headers()["x-session-token"]).toBeUndefined();
      return route.fulfill({
        contentType: "text/html",
        body:
          '<a href="' +
          baseURL +
          "/account/security?link=confirm&attempt=" +
          id +
          '#linked">Allow</a>',
      });
    }
    if (origin !== "http://127.0.0.1:8000") return route.abort();
    const headers = {
      "access-control-allow-origin": baseURL,
      "access-control-allow-credentials": "true",
      "access-control-allow-headers": "*",
    };
    if (request.method() === "OPTIONS")
      return route.fulfill({ status: 204, headers });
    let json = { data: [] };
    if (pathname.endsWith("/auth/me"))
      json = {
        username: "tester",
        email: "tester@example.org",
        profile_complete: true,
        registration_completed: true,
      };
    if (pathname.startsWith("/api/integrations/nextcloud")) {
      expect(request.headers()["x-session-token"]).toBe(session);
      if (request.method() === "POST")
        actions.push([pathname.split("/").pop(), request.postDataJSON()]);
      if (pathname.endsWith("/start")) json = { authorization_url: cloud };
      if (pathname.endsWith("/preview"))
        json = {
          ...account,
          operation: "connect",
          expires_at: new Date(Date.now() + 600000).toISOString(),
        };
      if (pathname.endsWith("/confirm")) {
        linked = true;
        json = { ok: true };
      }
      if (pathname.endsWith("/nextcloud"))
        json = linked
          ? {
              ...account,
              account_id: 42,
              avatar_url: "https://cloud.joutak.ru/avatar",
              synced_at: new Date().toISOString(),
              groups_expires_at: new Date(Date.now() + 3600000).toISOString(),
              linked: true,
              status: "fresh",
              feature_groups: [{ slug: "testers", name: "Тестировщики" }],
            }
          : { linked: false, status: "unlinked" };
    }
    return route.fulfill({ headers, json });
  });
  // Seed the JouTak session just once. A redirect must preserve it.
  await page.goto("/fixture");
  await page.evaluate(
    (token) =>
      sessionStorage.setItem(
        "joutak_auth",
        JSON.stringify({ session_token: token }),
      ),
    session,
  );
  await page.goto("/account/security");
  await page.getByRole("button", { name: "Привязать Nextcloud" }).click();
  await page.getByRole("link", { name: "Allow" }).click();
  const card = page.locator("#linked");
  await expect(card.getByText("Алиса")).toBeVisible();
  await expect(card.getByRole("heading")).toBeInViewport();
  await card.screenshot({ path: testInfo.outputPath("confirmation.png") });
  expect(actions).toEqual([
    ["start", { operation: "connect" }],
    ["preview", { attempt_id: id }],
  ]);
  await card.getByRole("button", { name: "Подтвердить привязку" }).click();
  await expect(card.getByText("Тестировщики")).toBeVisible();
  await expect(page).toHaveURL("/account/security#linked");
  expect(actions.slice(2)).toEqual([["confirm", { attempt_id: id }]]);
  for (const width of [320, 1280]) {
    await page.setViewportSize({ width, height: 860 });
    await card.screenshot({
      path: testInfo.outputPath("linked-" + width + ".png"),
    });
    expect(await card.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(
      true,
    );
  }
});
