import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { sessionPatch } from "../../services/auth/sessionClient";
import DesignPreferenceCard from "../account/DesignPreferenceCard";

vi.mock("../../services/auth/sessionClient", () => ({
  sessionPatch: vi.fn(),
}));

function Settings() {
  const [enabled, setEnabled] = useState(false);
  return (
    <DesignPreferenceCard
      checked={enabled}
      onUpdated={(data) => setEnabled(data.prefer_legacy_design)}
    />
  );
}

afterEach(cleanup);

it("saves both choices and preserves the last choice on failure", async () => {
  sessionPatch.mockImplementation(async (_, data) => ({ data }));
  render(<Settings />);
  const toggle = screen.getByLabelText("Показывать старый дизайн");
  fireEvent.click(toggle);
  await waitFor(() => expect(toggle.checked).toBe(true));
  expect(sessionPatch).toHaveBeenCalledWith("/account/design", {
    prefer_legacy_design: true,
  });
  sessionPatch.mockRejectedValueOnce(new Error("offline"));
  fireEvent.click(toggle);
  await screen.findByText(/Не удалось сохранить/);
  expect(toggle.checked).toBe(true);
  fireEvent.click(toggle);
  await waitFor(() => expect(toggle.checked).toBe(false));
  expect(screen.queryByText(/Не удалось сохранить/)).toBeNull();
});
