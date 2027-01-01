import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { sessionGet, sessionPost } from "../../services/auth/sessionClient";
import NextcloudCard from "../account/nextcloud/NextcloudCard";

vi.mock("../../services/auth/sessionClient", () => ({
  sessionGet: vi.fn(),
  sessionPost: vi.fn(),
}));

const path = "/integrations/nextcloud";
const attempt = "9ea93223-707f-47ea-9fe2-d6ece225597e";
const callback = "?tab=profile&link=confirm&attempt=" + attempt;
const account = {
  linked: true,
  status: "fresh",
  account_id: 23,
  username: "alice",
  name: "Alice",
  sub: "nc-alice",
  groups: ["develop", "EVENTS"],
  feature_groups: [{ slug: "qa", name: "Тестировщики" }],
  avatar_url: "https://cloud.joutak.ru/avatar",
};

function Address() {
  const { search, hash } = useLocation();
  return <output>{search + hash}</output>;
}
function show(query = "") {
  render(
    <MemoryRouter initialEntries={["/account/security" + query + "#linked"]}>
      <NextcloudCard />
      <Address />
    </MemoryRouter>,
  );
}
function preview(operation = "connect", offset = 60000) {
  sessionPost.mockResolvedValueOnce({
    data: {
      operation,
      sub: account.sub,
      username: account.username,
      name: account.name,
      groups: account.groups,
      previous_sub: operation === "replace" ? "old-id" : null,
      expires_at: new Date(Date.now() + offset).toISOString(),
    },
  });
}

describe("Nextcloud account linking", () => {
  beforeEach(() => {
    sessionGet.mockReset().mockResolvedValue({ data: account });
    sessionPost.mockReset().mockResolvedValue({ data: { ok: true } });
  });
  afterEach(cleanup);

  it("only previews on return and confirms the server attempt on click", async () => {
    preview();
    show(callback);
    const button = await screen.findByRole("button", {
      name: "Подтвердить привязку",
    });
    expect(screen.getByText("Alice")).toBeInTheDocument();
    expect(screen.getByText("develop")).toBeInTheDocument();
    expect(sessionPost).toHaveBeenCalledExactlyOnceWith(path + "/preview", {
      attempt_id: attempt,
    });
    fireEvent.click(button);
    await screen.findByText("Тестировщики");
    expect(sessionPost).toHaveBeenCalledTimes(2);
    expect(sessionPost).toHaveBeenLastCalledWith(path + "/confirm", {
      attempt_id: attempt,
    });
    expect(screen.getByText("?tab=profile#linked")).toBeInTheDocument();
    expect(sessionGet).toHaveBeenCalledWith(path);
  });

  it("shows previous ID and cancels replacement without unlinking", async () => {
    preview("replace");
    show(callback);
    await screen.findByText(/old-id/);
    expect(screen.getByText("Подтвердить замену")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Отмена"));
    await screen.findByText("Привязка отменена.");
    expect(sessionPost).toHaveBeenCalledTimes(2);
    expect(sessionPost).toHaveBeenLastCalledWith(path + "/cancel", {
      attempt_id: attempt,
    });
  });

  it("disables confirmation of expired previews", async () => {
    preview("connect", -1000);
    show(callback);
    await screen.findByText(/Время подтверждения истекло/);
    expect(screen.queryByText("Подтвердить привязку")).toBeNull();
    expect(sessionPost).toHaveBeenCalledTimes(1);
  });

  it.each(["?link=error", "?link=confirm&attempt=bad"])(
    "handles %s without using a callback as proof",
    async (query) => {
      show(query);
      await screen.findByText("Данные актуальны");
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Не удалось завершить",
      );
      expect(sessionPost).not.toHaveBeenCalled();
    },
  );

  it("handles server conflict without repeating confirmation", async () => {
    preview("replace");
    sessionPost.mockRejectedValueOnce({ response: { status: 409 } });
    show(callback);
    fireEvent.click(await screen.findByText("Подтвердить замену"));
    fireEvent.click(await screen.findByText("К текущей привязке"));
    await screen.findByText("Данные актуальны");
    expect(sessionPost).toHaveBeenCalledTimes(2);
  });

  it("confirms unlink using the displayed account ID", async () => {
    show();
    fireEvent.click(await screen.findByText("Отвязать"));
    expect(sessionPost).not.toHaveBeenCalled();
    sessionGet.mockResolvedValue({
      data: { linked: false, status: "unlinked" },
    });
    fireEvent.click(screen.getByText("Подтвердить отвязку"));
    await screen.findByText("Привязать Nextcloud");
    expect(sessionPost).toHaveBeenCalledExactlyOnceWith(path + "/unlink", {
      account_id: 23,
    });
  });

  it.each([
    ["connect", "Привязать Nextcloud", { linked: false }],
    ["replace", "Сменить аккаунт", account],
    [
      "reconnect",
      "Восстановить доступ",
      { ...account, status: "authorization_required" },
    ],
  ])(
    "starts %s and handles unavailable service",
    async (operation, label, data) => {
      sessionGet.mockResolvedValue({ data });
      sessionPost.mockRejectedValueOnce({ response: { status: 503 } });
      show();
      fireEvent.click(await screen.findByText(label));
      await screen.findByText(/временно недоступна/);
      expect(sessionPost).toHaveBeenCalledExactlyOnceWith(path + "/start", {
        operation,
      });
    },
  );

  it("reconnect reads the updated account without a second confirmation", async () => {
    show("?link=reconnected");
    await screen.findByText("Доступ к Nextcloud восстановлен.");
    expect(sessionPost).not.toHaveBeenCalled();
  });

  it("hides expired groups even when the tab stays open", async () => {
    sessionGet.mockResolvedValue({
      data: {
        ...account,
        groups_expires_at: new Date(Date.now() + 350).toISOString(),
        sync_delayed: true,
      },
    });
    show();
    await screen.findByText("Обновление задерживается");
    expect(screen.getByText("Тестировщики")).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByText("Данные устарели")).toBeInTheDocument(),
    );
    expect(screen.queryByText("develop")).toBeNull();
    expect(screen.queryByText("Тестировщики")).toBeNull();
  });
});
