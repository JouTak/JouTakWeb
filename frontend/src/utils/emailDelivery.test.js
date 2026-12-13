import { describe, expect, it } from "vitest";

import { deliveryMessage, isQueued } from "./emailDelivery";

describe("confirmation mail status", () => {
  it.each([
    ["waiting", null, true, "ожидает отправки"],
    [
      "retrying",
      "smtp_unavailable",
      true,
      "Почтовый сервис временно недоступен",
    ],
    ["retrying", "internal_error", true, "ожидает отправки"],
    ["error", "smtp_unavailable", false, "Не удалось отправить письмо"],
    ["sent", null, false, "Проверь входящие"],
    ["cancelled", null, false, "Отправка письма отменена"],
  ])(
    "%s (%s) reflects the delivery result",
    (status, error_category, queued, notice) => {
      const delivery = { status, error_category };
      expect(isQueued(delivery)).toBe(queued);
      expect(deliveryMessage(delivery, true)).toContain(notice);
    },
  );

  it("does not imply a delivery attempt without a tracker", () => {
    expect(deliveryMessage(null, true)).toBe(
      "Ты можешь подтвердить адрес позже в профиле.",
    );
    expect(deliveryMessage(null)).toBe("");
  });
});
