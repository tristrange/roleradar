import { describe, expect, it } from "vitest";
import { permittedApplyUrl, safeListingUrl, urlHost } from "./links";

/**
 * Task 11 — link safety tests. Malicious and malformed URLs must never be
 * followed; listing and application links are validated separately.
 */

describe("permittedApplyUrl", () => {
  it("accepts https URLs and normalizes them", () => {
    expect(permittedApplyUrl("https://example.com/apply/1")).toBe(
      "https://example.com/apply/1",
    );
    expect(permittedApplyUrl("HTTPS://EXAMPLE.COM/Apply")).toBe("https://example.com/Apply");
  });

  it("rejects plain http (application navigation is https-only)", () => {
    expect(permittedApplyUrl("http://example.com/apply")).toBeNull();
    expect(permittedApplyUrl("http://127.0.0.1:8000/apply")).toBeNull();
  });

  it("rejects malicious protocols", () => {
    expect(permittedApplyUrl("javascript:alert(1)")).toBeNull();
    expect(permittedApplyUrl("JaVaScRiPt:alert(1)")).toBeNull();
    expect(permittedApplyUrl("data:text/html;base64,PHNjcmlwdD4=")).toBeNull();
    expect(permittedApplyUrl("vbscript:msgbox(1)")).toBeNull();
    expect(permittedApplyUrl("file:///etc/passwd")).toBeNull();
    expect(permittedApplyUrl("ftp://example.com/apply")).toBeNull();
  });

  it("rejects protocol-relative, malformed, empty and null input", () => {
    expect(permittedApplyUrl("//evil.example/apply")).toBeNull();
    expect(permittedApplyUrl("not a url")).toBeNull();
    expect(permittedApplyUrl("https://")).toBeNull();
    expect(permittedApplyUrl("")).toBeNull();
    expect(permittedApplyUrl("   ")).toBeNull();
    expect(permittedApplyUrl(null)).toBeNull();
  });

  it("rejects URLs with embedded credentials", () => {
    expect(permittedApplyUrl("https://user:pass@example.com/apply")).toBeNull();
    expect(permittedApplyUrl("https://user@example.com/apply")).toBeNull();
  });
});

describe("safeListingUrl", () => {
  it("accepts http and https listing links", () => {
    expect(safeListingUrl("https://example.com/jobs/1")).toBe("https://example.com/jobs/1");
    expect(safeListingUrl("http://example.com/jobs/1")).toBe("http://example.com/jobs/1");
  });

  it("rejects non-web protocols, credentials and malformed input", () => {
    expect(safeListingUrl("javascript:alert(1)")).toBeNull();
    expect(safeListingUrl("data:text/html,x")).toBeNull();
    expect(safeListingUrl("https://user:pass@example.com/jobs/1")).toBeNull();
    expect(safeListingUrl("//evil.example")).toBeNull();
    expect(safeListingUrl("")).toBeNull();
    expect(safeListingUrl(null)).toBeNull();
  });
});

describe("urlHost", () => {
  it("returns the host for display, or null", () => {
    expect(urlHost("https://freehire.example/apply/synth-1")).toBe("freehire.example");
    expect(urlHost("javascript:alert(1)")).toBeNull();
    expect(urlHost(null)).toBeNull();
  });
});
