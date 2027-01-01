import { describe, expect, it, vi } from "vitest";

vi.mock("../http/client", () => ({
  BACKEND_ROOT_URL: "https://api.example.test",
}));

import { BACKEND_ROOT_URL } from "../http/client";
import {
  isSafeInternalPath,
  nextcloudAuthorizationUrl,
  sanitizeUrl,
} from "../urlSafety";

describe("sanitizeUrl", () => {
  it("allows backend-relative urls", () => {
    expect(sanitizeUrl("/oauth/link")).toBe(`${BACKEND_ROOT_URL}/oauth/link`);
  });

  it("rejects dangerous and unknown absolute urls", () => {
    expect(sanitizeUrl("javascript:alert(1)")).toBe("");
    expect(sanitizeUrl("JAVASCRIPT:alert(1)")).toBe("");
    expect(sanitizeUrl("data:text/html,alert")).toBe("");
    expect(sanitizeUrl("vbscript:msgbox")).toBe("");
    expect(sanitizeUrl("https://evil.example/path")).toBe("");
  });

  it("rejects protocol-relative and non-string inputs", () => {
    expect(sanitizeUrl("//evil.example/path")).toBe("");
    expect(sanitizeUrl("")).toBe("");
    expect(sanitizeUrl(null)).toBe("");
    expect(sanitizeUrl(undefined)).toBe("");
  });

  it("accepts absolute urls that match the backend origin", () => {
    const backendOrigin = new URL(BACKEND_ROOT_URL).origin;
    const target = `${backendOrigin}/accounts/yandex/login/?process=connect`;
    expect(sanitizeUrl(target)).toBe(target);
  });
});

describe("internal return paths", () => {
  it.each(["/", "/account/security?tab=sessions#current", "/minigames"])(
    "preserves %s",
    (path) => expect(isSafeInternalPath(path)).toBe(true),
  );

  it.each([
    null,
    "",
    "https://evil.example",
    "//evil.example",
    "/\\evil.example",
    "/\n/evil.example",
    "/\t/evil.example",
  ])("rejects %s", (path) => expect(isSafeInternalPath(path)).toBe(false));
});

describe("nextcloudAuthorizationUrl", () => {
  it("preserves the OIDC query on the configured endpoint", () => {
    const url =
      "https://cloud.joutak.ru/apps/oidc/authorize?state=a%2Fb&code_challenge=abc";
    expect(nextcloudAuthorizationUrl(url)).toBe(url);
  });

  it.each([
    "https://cloud.joutak.ru.example.org/apps/oidc/authorize",
    "https://cloud.joutak.ru@evil.test/apps/oidc/authorize",
    "http://cloud.joutak.ru/apps/oidc/authorize",
    "https://cloud.joutak.ru/apps/oidc/token",
    "javascript:alert(1)",
    "/apps/oidc/authorize",
  ])("rejects %s", (url) => {
    expect(() => nextcloudAuthorizationUrl(url)).toThrow();
  });
});
