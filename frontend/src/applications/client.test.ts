/**
 * Focused tests for createApplicationClient (task 12).
 *
 * Covers: route/method/body mapping for every port method, the UTF-8 byte
 * preflight on the ACTUAL serialized bytes (nothing oversized is sent),
 * the M07B error envelope plus the FastAPI detail shape, frozen-code
 * validation with status fallbacks, network-failure mapping, list query
 * building/clamping, and local-ID guards. All data is synthetic; fetch is
 * stubbed, so no request ever leaves the process.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createApplicationClient } from "./client";
import {
  ApplicationClientError,
  MAX_REQUEST_BYTES,
  type CareerProfilePut,
} from "./contracts";
import {
  APPLICATION_NORMAL,
  ENTRY_CONTEXT,
  PROFILE_NORMAL,
} from "./fixtures";

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? "OK" : "Error",
    json: async () => body,
  } as unknown as Response;
}

const fetchMock = vi.fn();

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("createApplicationClient routes", () => {
  it("GETs the career profile", async () => {
    fetchMock.mockResolvedValue(jsonResponse(PROFILE_NORMAL));
    const client = createApplicationClient();
    const profile = await client.getProfile();
    expect(profile).toEqual(PROFILE_NORMAL);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/career-profile");
    expect((init.headers as Record<string, string>).Accept).toBe("application/json");
    expect(init.cache).toBe("no-store");
    expect(init.redirect).toBe("error");
  });

  it("PUTs the career profile with a JSON body", async () => {
    fetchMock.mockResolvedValue(jsonResponse(PROFILE_NORMAL));
    const client = createApplicationClient();
    const body: CareerProfilePut = {
      revision: 3,
      display_name: "Ada Example",
      contact_email: null,
      contact_phone: null,
      summary: null,
      education: [],
      experience: [],
      skills: [],
      confirmed_clear: false,
    };
    await client.putProfile(body);
    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/career-profile");
    expect(init.method).toBe("PUT");
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/json");
    expect(JSON.parse(init.body as string)).toEqual(body);
  });

  it("GETs the entry context for the exact handle", async () => {
    fetchMock.mockResolvedValue(jsonResponse(ENTRY_CONTEXT));
    const client = createApplicationClient();
    const entry = await client.getEntryContext(5001);
    expect(entry).toEqual(ENTRY_CONTEXT);
    expect(fetchMock.mock.calls[0][0]).toBe("/applications/entry/5001");
  });

  it("builds a bounded list query with defaults and clamping", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ items: [], total: 0, limit: 20, offset: 0, counts: {} }));
    const client = createApplicationClient();
    await client.listApplications({});
    expect(fetchMock.mock.calls[0][0]).toBe("/applications?limit=20&offset=0");

    await client.listApplications({ status: "applied", limit: 999, offset: -5 });
    const url = new URL(fetchMock.mock.calls[1][0] as string, "http://x.test");
    expect(url.pathname).toBe("/applications");
    expect(url.searchParams.get("status")).toBe("applied");
    expect(url.searchParams.get("limit")).toBe("50");
    expect(url.searchParams.get("offset")).toBe("0");
  });

  it("POSTs create-or-resume with handle and basis only", async () => {
    fetchMock.mockResolvedValue(jsonResponse(APPLICATION_NORMAL));
    const client = createApplicationClient();
    await client.createOrResume({ target_handle: 5001, basis: "v1.example" });
    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/applications");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ target_handle: 5001, basis: "v1.example" });
  });

  it("GETs, PUTs, transitions and deletes a single application", async () => {
    fetchMock.mockResolvedValue(jsonResponse(APPLICATION_NORMAL));
    const client = createApplicationClient();
    await client.getApplication(101);
    expect(fetchMock.mock.calls[0][0]).toBe("/applications/101");

    await client.updateApplication(101, { revision: 2, notes: "n" });
    let [path, init] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(path).toBe("/applications/101");
    expect(init.method).toBe("PUT");

    await client.transitionStatus(101, {
      revision: 2,
      to_status: "applied",
      basis: "v1.example",
      confirm_submit: true,
      acknowledge_missing_cv: false,
      acknowledge_missing_letter: false,
    });
    [path, init] = fetchMock.mock.calls[2] as [string, RequestInit];
    expect(path).toBe("/applications/101/status");
    expect(init.method).toBe("POST");

    fetchMock.mockResolvedValue(jsonResponse({ deleted: true, id: 101 }));
    const result = await client.deleteApplication(101, { revision: 2, confirm: true });
    [path, init] = fetchMock.mock.calls[3] as [string, RequestInit];
    expect(path).toBe("/applications/101/delete");
    expect(init.method).toBe("POST");
    expect(result).toEqual({ deleted: true, id: 101 });
  });

  it("rejects invalid local IDs before any request", async () => {
    const client = createApplicationClient();
    await expect(client.getApplication(0)).rejects.toMatchObject({
      name: "ApplicationClientError",
      code: "validation_error",
    });
    await expect(client.getEntryContext(-1)).rejects.toMatchObject({ code: "validation_error" });
    await expect(
      client.createOrResume({ target_handle: 1.5, basis: "x" }),
    ).rejects.toMatchObject({ code: "validation_error" });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("UTF-8 byte preflight", () => {
  it("sends a body within the budget", async () => {
    fetchMock.mockResolvedValue(jsonResponse(APPLICATION_NORMAL));
    const client = createApplicationClient();
    await client.updateApplication(101, { revision: 2, notes: "small note" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("rejects an oversized body WITHOUT sending it", async () => {
    const client = createApplicationClient();
    const huge = "x".repeat(MAX_REQUEST_BYTES);
    await expect(
      client.updateApplication(101, { revision: 2, notes: huge }),
    ).rejects.toMatchObject({
      name: "ApplicationClientError",
      status: 413,
      code: "body_too_large",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("counts actual UTF-8 bytes, not string length (multibyte text)", async () => {
    const client = createApplicationClient();
    // 9000 two-byte characters: string length 9000 < 16384, but encoded
    // size ~18000 bytes > 16384 — must be rejected on the serialized bytes.
    const multibyte = "é".repeat(9000);
    expect(multibyte.length).toBeLessThan(MAX_REQUEST_BYTES);
    await expect(
      client.updateApplication(101, { revision: 2, notes: multibyte }),
    ).rejects.toMatchObject({ code: "body_too_large" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("preflights profile writes too", async () => {
    const client = createApplicationClient();
    const body: CareerProfilePut = {
      revision: 1,
      display_name: null,
      contact_email: null,
      contact_phone: null,
      summary: "y".repeat(MAX_REQUEST_BYTES),
      education: [],
      experience: [],
      skills: [],
      confirmed_clear: false,
    };
    await expect(client.putProfile(body)).rejects.toMatchObject({ code: "body_too_large" });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("error envelope handling", () => {
  it("maps the M07B top-level envelope to a frozen code", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ error: "stale_revision", message: "the record changed since it was read; refresh and retry" }, 409),
    );
    const client = createApplicationClient();
    const failure = await client.getApplication(101).catch((e: unknown) => e);
    expect(failure).toBeInstanceOf(ApplicationClientError);
    expect(failure).toMatchObject({
      status: 409,
      code: "stale_revision",
      message: "the record changed since it was read; refresh and retry",
    });
  });

  it("maps the FastAPI detail shape as well", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ detail: { error: "writer_busy", message: "another catalog writer holds the database lock; retry shortly" } }, 503),
    );
    const client = createApplicationClient();
    await expect(client.getProfile()).rejects.toMatchObject({
      status: 503,
      code: "writer_busy",
    });
  });

  it("falls back to a status-derived code outside the envelope", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "Not Found" }, 404));
    const client = createApplicationClient();
    await expect(client.getApplication(999)).rejects.toMatchObject({
      status: 404,
      code: "not_found",
    });
  });

  it("treats unknown envelope codes via the status fallback", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ error: "something_new", message: "m" }, 409));
    const client = createApplicationClient();
    await expect(client.getApplication(1)).rejects.toMatchObject({ code: "conflict" });
  });

  it("maps network failure to unavailable", async () => {
    fetchMock.mockRejectedValue(new TypeError("fetch failed"));
    const client = createApplicationClient();
    await expect(client.getProfile()).rejects.toMatchObject({
      status: 0,
      code: "unavailable",
    });
  });

  it("keeps the static message and never echoes input", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ error: "validation_error", message: "bounded input validation failed" }, 422),
    );
    const client = createApplicationClient();
    const failure = await client
      .updateApplication(101, { revision: 2, notes: "SECRET-USER-TEXT" })
      .catch((e: unknown) => e);
    expect(failure).toMatchObject({ code: "validation_error" });
    expect((failure as Error).message).not.toContain("SECRET-USER-TEXT");
  });
});
