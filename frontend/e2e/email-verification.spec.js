import { expect, test } from "@playwright/test";

const email = "player@example.com";
const headers = {
  "access-control-allow-origin": "http://127.0.0.1:4173",
  "access-control-allow-credentials": "true",
  "access-control-allow-headers": "*",
};

for (const width of [320, 768, 1280]) {
  test(`deferred verification unlocks a manual payment at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await page.addInitScript(() =>
      sessionStorage.setItem(
        "joutak_auth",
        JSON.stringify({ session_token: "test-session" }),
      ),
    );
    let verified = false;
    let blockedByApi = false;
    let delivery = { email, status: "waiting" };
    let resends = 0;
    await page
      .context()
      .route("http://127.0.0.1:8000/api/**", async (route) => {
        const request = route.request();
        const path = new URL(request.url()).pathname;
        if (request.method() === "OPTIONS")
          return route.fulfill({ status: 204, headers });
        let json = { data: [] };
        if (path.endsWith("/auth/me") && blockedByApi)
          return route.fulfill({
            status: 403,
            headers,
            json: { error_code: "EMAIL_VERIFICATION_REQUIRED" },
          });
        if (path.endsWith("/auth/me"))
          json = {
            email,
            email_verified: verified,
            email_delivery: delivery,
            profile_state: "personalized",
          };
        if (path.endsWith("/account/email"))
          json = { data: [{ email, primary: true, verified }] };
        if (path.endsWith("/account/email/resend")) {
          resends++;
          expect(request.method()).toBe("POST");
          if (resends === 1)
            return route.fulfill({
              status: 429,
              headers,
              json: {
                error_code: "EMAIL_RESEND_COOLDOWN",
                retry_after_seconds: 2,
              },
            });
          delivery = { email, status: "waiting" };
          json = { delivery };
        }
        if (path.endsWith("/auth/email/verify")) {
          json = { data: { email } };
          if (request.method() === "POST") {
            verified = true;
            delivery = {
              email: "next@example.com",
              status: "retrying",
              error_category: "smtp_unavailable",
            };
          }
        }
        return route.fulfill({ headers, json });
      });
    await page.route("https://forms.yandex.ru/**", (route) =>
      route.fulfill({ body: "Payment fixture" }),
    );
    const button = (name) => page.getByRole("button", { name, exact: true });
    const card = page.locator("#email");
    const resend = button("Отправить повторно");
    await page.goto("/joutak/pay");
    await expect(
      page.getByText("Для оформления проходки нужно подтвердить почту"),
    ).toBeVisible();
    await expect(page.locator("iframe.pay, .pay-external-link")).toHaveCount(0);
    await button("Перейти в профиль").click();
    await expect(card).toContainText("ожидает отправки");
    await expect(resend).toBeDisabled();
    delivery = {
      email,
      status: "retrying",
      error_category: "smtp_unavailable",
    };
    await page.reload();
    await expect(card).toContainText("Почтовый сервис временно недоступен");
    await expect(resend).toBeDisabled();
    delivery = { email, status: "error", error_category: "smtp_unavailable" };
    await button("Обновить статус").click();
    await expect(card).toContainText("Не удалось отправить письмо");
    expect(resends).toBe(0);
    if (width === 768)
      await card.screenshot({
        path: testInfo.outputPath("delivery-error.jpg"),
        quality: 90,
      });
    await resend.click();
    await expect(card).toContainText("Повторная отправка через");
    await expect(resend).toBeDisabled();
    await expect(resend).toBeEnabled();
    await resend.press("Enter");
    await expect(card).toContainText("ожидает отправки");
    await expect(resend).toBeDisabled();
    expect(
      await card.evaluate(
        (node) =>
          node.scrollWidth <= node.clientWidth &&
          node.getBoundingClientRect().right <= innerWidth,
      ),
    ).toBe(true);
    delivery = { email, status: "sent" };
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await expect(card).toContainText("Письмо с подтверждением отправлено");
    expect(resends).toBe(2);

    blockedByApi = true;
    await page.goBack();
    await expect(button("Перейти в профиль")).toBeVisible();
    blockedByApi = false;
    const confirm = await page.context().newPage();
    await confirm.goto("/confirm-email?key=test");
    await confirm.getByRole("button", { name: "Подтвердить email" }).click();
    await expect(button("Оформить проходку")).toBeVisible();
    await expect(page.locator("iframe.pay, .pay-external-link")).toHaveCount(0);
    await button("Оформить проходку").click();
    await expect(
      page.getByRole("link", { name: "Открыть форму отдельно" }),
    ).toHaveAttribute(
      "href",
      "https://forms.yandex.ru/u/6515e3dcd04688fca3cc271b",
    );
    expect(
      await page.locator("iframe.pay").evaluate((frame) => frame.clientHeight),
    ).toBeGreaterThanOrEqual(1500);
  });
}

test("signup can defer profile setup and return to the requested action", async ({
  page,
}) => {
  const target = "/joutak/pay?from=hero#form";
  let signups = 0;
  let profileFailed = false;
  await page.route("http://127.0.0.1:8000/api/**", async (route) => {
    const request = route.request();
    if (request.method() === "OPTIONS")
      return route.fulfill({ status: 204, headers });
    const path = new URL(request.url()).pathname;
    let json = { data: {} };
    if (path.endsWith("/auth/signup")) {
      signups++;
      json = { meta: { session_token: "signup" } };
    }
    if (path.endsWith("/auth/jwt/from_session"))
      json = { access: "test-access" };
    if (path.endsWith("/auth/me")) {
      if (!profileFailed) {
        profileFailed = true;
        return route.abort();
      }
      expect(request.headers()["x-session-token"]).toBe("signup");
      json = {
        username: "new-player",
        email,
        email_verified: false,
        profile_state: "basic",
        personalization_context: "new_registration",
        email_delivery: {
          email,
          status: "retrying",
          error_category: "smtp_unavailable",
        },
      };
    }
    return route.fulfill({ headers, json });
  });
  const button = (name) => page.getByRole("button", { name, exact: true });
  await page.goto(target);
  await button("Войти в аккаунт").click();
  await button("Нет аккаунта? Зарегистрируйтесь").click();
  await page.getByLabel("Email", { exact: true }).fill(email);
  for (const label of ["Пароль", "Повторите пароль"])
    await page.getByLabel(label, { exact: true }).fill("StrongPass123!");
  await button("Создать аккаунт").click();
  await expect(page.getByText(/Не удалось загрузить профиль/)).toBeVisible();
  await expect(
    page.getByText(/Почтовый сервис временно недоступен/),
  ).toHaveCount(0);
  await button("Загрузить профиль снова").click();
  await expect(
    page.getByText(/Почтовый сервис временно недоступен/),
  ).toBeVisible();
  await button("Продолжить").click();
  await button("Заполнить позже").click();
  await expect(page).toHaveURL(target);
  await expect(button("Перейти в профиль")).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(signups).toBe(1);
});
