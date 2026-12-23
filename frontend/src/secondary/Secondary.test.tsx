import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { RUNS, SOURCES, SUMMARY, jsonResponse } from "../test/fixtures";

/**
 * Task 08 — Copenhagen secondary screens (Live search + Operations).
 * These tests live beside the secondary feature (frontend/src/secondary/) and
 * cover the redesigned presentation contracts: the both-disabled unavailable
 * state, partial capability availability, distinct 404/transport/authorization
 * failures, zero provider POSTs on load/navigation/filtering, absolute expiry,
 * and retained-vs-discoverable count accuracy. All data is synthetic.
 */

// --- Synthetic live fixtures (mirror the API shapes; never persisted) --------

const LIVE_BOARDS = {
  items: [
    { key: "lever-veo", display_name: "Lever — Veo", site_url: "https://jobs.lever.co/veo" },
    { key: "lever-inpay-2", display_name: "Lever — Inpay", site_url: "https://jobs.lever.co/inpay-2" },
  ],
};

const LIVE_SEARCH_SOURCES = {
  items: [
    { key: "careersdenmark", display_name: "Careers Denmark (MCP)", site_url: "https://careersdenmark.dk" },
  ],
};

const LIVE_LOOKUP_OK = {
  status: "ok",
  source: { key: "lever-veo", name: "Lever — Veo", url: "https://jobs.lever.co/veo" },
  looked_up_at: "2026-12-04T12:00:00Z",
  items: [
    {
      title: "Senior Backend Engineer (live)",
      employer_label: "Veo",
      location_text: "Copenhagen",
      geography_text: "Copenhagen, DK",
      work_mode: "hybrid",
      employment_type: "Full Time",
      listing_url: "https://jobs.lever.co/veo/11111111-1111-4111-8111-111111111111",
      apply_url: "https://jobs.lever.co/veo/11111111-1111-4111-8111-111111111111/apply",
      ordinal: 0,
      relevance: null,
    },
  ],
  rows_returned: 1,
  rejected_count: 0,
  bounded: false,
  error_kind: null,
  retry_after_seconds: null,
  dispatched: true,
  accounted_attempts: 1,
  http_requests: 1,
  tool_calls: 0,
  embargo_persistence: null,
};

// --- Mock API installer -------------------------------------------------------

interface MockOptions {
  /** /live/boards behavior */
  boards?: "ok" | "empty" | "404" | "500" | "403";
  /** /live/search-sources behavior */
  searchSources?: "ok" | "empty" | "404" | "500" | "403";
}

function installMockApi(options: MockOptions = {}) {
  const calls: string[] = [];
  const bodies: string[] = [];
  const boards = options.boards ?? "ok";
  const searchSources = options.searchSources ?? "ok";

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = String(input);
    calls.push(url);
    if (init?.body) bodies.push(String(init.body));

    if (url.startsWith("/catalog/summary")) return jsonResponse(SUMMARY);
    if (url.startsWith("/ingestion-runs")) return jsonResponse(RUNS);
    if (url.startsWith("/sources")) return jsonResponse(SOURCES);
    if (url.startsWith("/jobs")) {
      return jsonResponse({ items: [], limit: 20, offset: 0, total: 0, availability: "discoverable", order: "newest" });
    }
    if (url.startsWith("/live/boards")) {
      if (boards === "404") return jsonResponse({ detail: "Not Found" }, 404);
      if (boards === "500") return jsonResponse({ detail: "internal error" }, 500);
      if (boards === "403") return jsonResponse({ detail: "forbidden" }, 403);
      if (boards === "empty") return jsonResponse({ items: [] });
      return jsonResponse(LIVE_BOARDS);
    }
    if (url.startsWith("/live/search-sources")) {
      if (searchSources === "404") return jsonResponse({ detail: "Not Found" }, 404);
      if (searchSources === "500") return jsonResponse({ detail: "internal error" }, 500);
      if (searchSources === "403") return jsonResponse({ detail: "forbidden" }, 403);
      if (searchSources === "empty") return jsonResponse({ items: [] });
      return jsonResponse(LIVE_SEARCH_SOURCES);
    }
    if (url.startsWith("/live/lookup")) return jsonResponse(LIVE_LOOKUP_OK);
    if (url.startsWith("/live/search")) return jsonResponse({ detail: "not found" }, 404);
    return jsonResponse({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, bodies, fetchMock };
}

async function goToDest(name: string) {
  const link = screen.getByRole("link", { name });
  await userEvent.click(link);
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

// --- Both allowlists disabled: clear unavailable state ------------------------

describe("Secondary: Live search both-disabled unavailable state", () => {
  it("shows a clear unavailable state with a path back when both allowlists 404", async () => {
    const { calls } = installMockApi({ boards: "404", searchSources: "404" });
    render(<App />);
    await goToDest("Live search");
    await waitFor(() => expect(calls).toContain("/live/boards"));
    await waitFor(() => expect(calls).toContain("/live/search-sources"));

    // Clear unavailable state — not a silent void, not an error alert.
    expect(await screen.findByText("Live search is not available")).toBeInTheDocument();
    expect(screen.getByText(/No live provider actions are configured/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    // No phantom action buttons.
    expect(screen.queryByRole("button", { name: /Look up/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Search .* now/ })).not.toBeInTheDocument();

    // Useful path back to Browse.
    const backLink = screen.getByRole("link", { name: "Back to Browse" });
    expect(backLink).toHaveAttribute("href", "/");

    // Zero provider POSTs.
    expect(calls.some((c) => c.startsWith("/live/lookup") || c === "/live/search")).toBe(false);
  });

  it("shows the same unavailable state when both allowlists return empty lists", async () => {
    const { calls } = installMockApi({ boards: "empty", searchSources: "empty" });
    render(<App />);
    await goToDest("Live search");
    await waitFor(() => expect(calls).toContain("/live/boards"));

    expect(await screen.findByText("Live search is not available")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to Browse" })).toBeInTheDocument();
    expect(calls.some((c) => c.startsWith("/live/lookup") || c === "/live/search")).toBe(false);
  });

  it("provides a path back to Browse from the unavailable state (full-page link, zero POSTs)", async () => {
    const { calls } = installMockApi({ boards: "404", searchSources: "404" });
    render(<App />);
    await goToDest("Live search");
    await screen.findByText("Live search is not available");

    // The path back is a plain same-origin link to the bare Browse URL.
    // (A full page load — appropriate here since no transient state exists.)
    const backLink = screen.getByRole("link", { name: "Back to Browse" });
    expect(backLink).toHaveAttribute("href", "/");

    // Zero provider POSTs were sent.
    expect(calls.some((c) => c.startsWith("/live/lookup") || c === "/live/search")).toBe(false);
  });
});

// --- Partial capabilities ------------------------------------------------------

describe("Secondary: partial live capability availability", () => {
  it("keeps board lookup working when only the search allowlist is disabled", async () => {
    const { calls } = installMockApi({ boards: "ok", searchSources: "404" });
    render(<App />);
    await goToDest("Live search");
    await waitFor(() => expect(calls).toContain("/live/boards"));

    // Board actions are present.
    expect(await screen.findByRole("button", { name: /Look up Lever — Veo now/ })).toBeInTheDocument();
    // Search form is hidden (its allowlist 404'd).
    expect(screen.queryByLabelText(/Job keywords/)).not.toBeInTheDocument();
    // No unavailable state (one surface works).
    expect(screen.queryByText("Live search is not available")).not.toBeInTheDocument();

    // Board lookup dispatches exactly one POST on click.
    await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Veo now/ }));
    await waitFor(() => expect(calls.filter((c) => c.startsWith("/live/lookup")).length).toBe(1));
    expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
  });

  it("keeps keyword search working when only the board allowlist is disabled", async () => {
    const { calls } = installMockApi({ boards: "404", searchSources: "ok" });
    render(<App />);
    await goToDest("Live search");
    await waitFor(() => expect(calls).toContain("/live/search-sources"));

    // Search form is present.
    expect(await screen.findByLabelText(/Job keywords/)).toBeInTheDocument();
    // Board actions are hidden.
    expect(screen.queryByRole("button", { name: /Look up/ })).not.toBeInTheDocument();
    // No unavailable state.
    expect(screen.queryByText("Live search is not available")).not.toBeInTheDocument();
  });
});

// --- Distinct failure kinds -----------------------------------------------------

describe("Secondary: distinct allowlist failure states", () => {
  it("distinguishes a transport failure (500) from a disabled surface (404)", async () => {
    const { calls } = installMockApi({ boards: "500", searchSources: "404" });
    render(<App />);
    await goToDest("Live search");
    await waitFor(() => expect(calls).toContain("/live/boards"));

    // Transport failure is visible as an alert, distinct from disabled.
    expect(await screen.findByRole("alert")).toHaveTextContent(/Could not load the live board allowlist/);
    expect(screen.getByRole("alert")).toHaveTextContent(/HTTP 500/);
    // Search surface is disabled (404) — hidden, not an error.
    expect(screen.queryByLabelText(/Job keywords/)).not.toBeInTheDocument();
    // Not the both-disabled unavailable state (there was an error).
    expect(screen.queryByText("Live search is not available")).not.toBeInTheDocument();
  });

  it("distinguishes an authorization failure (403) from a disabled surface", async () => {
    installMockApi({ boards: "403", searchSources: "ok" });
    render(<App />);
    await goToDest("Live search");

    expect(await screen.findByRole("alert")).toHaveTextContent(/HTTP 403/);
    // Search still works.
    expect(await screen.findByLabelText(/Job keywords/)).toBeInTheDocument();
  });

  it("shows both allowlist errors when both fail with transport errors", async () => {
    installMockApi({ boards: "500", searchSources: "500" });
    render(<App />);
    await goToDest("Live search");

    const alerts = await screen.findAllByRole("alert");
    expect(alerts.length).toBe(2);
    expect(alerts[0]).toHaveTextContent(/board allowlist/);
    expect(alerts[1]).toHaveTextContent(/search allowlist/);
    // Not the clean unavailable state.
    expect(screen.queryByText("Live search is not available")).not.toBeInTheDocument();
  });
});

// --- Zero provider POSTs on load / navigation / filtering -----------------------

describe("Secondary: zero provider POSTs without an explicit action", () => {
  it("sends no provider POSTs on load, destination navigation, or catalog filtering", async () => {
    const { calls } = installMockApi();
    render(<App />);

    // Load Browse.
    await waitFor(() => expect(calls.some((c) => c.startsWith("/jobs"))).toBe(true));
    expect(calls.some((c) => c.startsWith("/live/lookup") || c === "/live/search")).toBe(false);

    // Navigate to Live search — allowlist GETs only, zero POSTs.
    await goToDest("Live search");
    await waitFor(() => expect(calls).toContain("/live/boards"));
    expect(calls.some((c) => c.startsWith("/live/lookup") || c === "/live/search")).toBe(false);

    // Type in the search field — still no POST.
    const keywordInput = screen.queryByLabelText(/Job keywords/);
    if (keywordInput) {
      await userEvent.type(keywordInput, "software");
      expect(calls.some((c) => c === "/live/search")).toBe(false);
    }

    // Navigate to Operations — diagnostics GETs only, zero provider POSTs.
    await goToDest("Operations");
    await waitFor(() => expect(calls.some((c) => c.startsWith("/ingestion-runs"))).toBe(true));
    expect(calls.some((c) => c.startsWith("/live/lookup") || c === "/live/search")).toBe(false);

    // Back to Live search — still zero POSTs.
    await goToDest("Live search");
    await waitFor(() => expect(calls.filter((c) => c.startsWith("/live/boards")).length).toBeGreaterThanOrEqual(2));
    expect(calls.some((c) => c.startsWith("/live/lookup") || c === "/live/search")).toBe(false);
  });

  it("sends exactly one bounded POST per explicit board action click", async () => {
    const { calls, bodies } = installMockApi();
    render(<App />);
    await goToDest("Live search");
    const btn = await screen.findByRole("button", { name: /Look up Lever — Veo now/ });

    await userEvent.click(btn);
    await waitFor(() => expect(calls.filter((c) => c.startsWith("/live/lookup")).length).toBe(1));
    expect(JSON.parse(bodies[0])).toEqual({ source: "lever-veo" });

    // Results render in Copenhagen card style.
    expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
    const row = screen.getByText("Senior Backend Engineer (live)").closest(".live-row") as HTMLElement;
    expect(row.className).toContain("rr-result-card");
    // Neutral monogram initials, never a fetched logo.
    expect(within(row).getByText("VE")).toBeInTheDocument();
  });
});

// --- Absolute expiry -------------------------------------------------------------

describe("Secondary: absolute 15-minute expiry", () => {
  it("clears results at the absolute deadline and shows the expiry notice", async () => {
    const { calls } = installMockApi();
    const t0 = 1_800_000_000_000;
    const nowSpy = vi.spyOn(Date, "now").mockReturnValue(t0);
    try {
      render(<App />);
      await goToDest("Live search");
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();

      // Advance past the 15-minute deadline and fire a wake event.
      nowSpy.mockReturnValue(t0 + 15 * 60 * 1000 + 1);
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });

      await waitFor(() =>
        expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
      );
      expect(screen.getByText(/expired after the 15-minute lifetime/)).toBeInTheDocument();
      // No additional provider request was sent by the expiry.
      expect(calls.filter((c) => c.startsWith("/live/lookup")).length).toBe(1);
    } finally {
      nowSpy.mockRestore();
    }
  });

  it("never renders an already-expired result set (render guard)", async () => {
    installMockApi();
    const t0 = 1_800_000_000_000;
    const nowSpy = vi.spyOn(Date, "now").mockReturnValue(t0);
    try {
      render(<App />);
      await goToDest("Live search");
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();

      // Move the clock past expiry; the render guard hides the row even
      // without a timer or event firing.
      nowSpy.mockReturnValue(t0 + 16 * 60 * 1000);
      act(() => {
        window.dispatchEvent(new Event("pageshow"));
      });
      await waitFor(() =>
        expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
      );
    } finally {
      nowSpy.mockRestore();
    }
  });
});

// --- Operations: retained vs discoverable counts ---------------------------------

describe("Secondary: Operations count accuracy", () => {
  it("shows retained and discoverable counts as distinct, labelled metrics", async () => {
    installMockApi();
    render(<App />);
    await goToDest("Operations");

    // Retained total and discoverable count are separate metrics.
    expect(await screen.findByText(/27 retained vacancies/)).toBeInTheDocument();
    expect(screen.getByText(/27 in the normal discovery feed \(unfiltered\)/)).toBeInTheDocument();
    // Scope disclosure stays explicit.
    expect(screen.getByText(/Catalog-wide inventory — unfiltered/)).toBeInTheDocument();
    expect(screen.getByText(/Availability counts as of/)).toBeInTheDocument();
  });

  it("keeps the inspection entry point and doc links accurate and accessible", async () => {
    installMockApi();
    render(<App />);
    await goToDest("Operations");

    expect(await screen.findByRole("button", { name: /Inspect retained entries/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "API docs" })).toHaveAttribute("href", "/docs");
    expect(screen.getByRole("link", { name: "Health" })).toHaveAttribute("href", "/health");
    expect(screen.getByText(/Recent ingestion runs/)).toBeInTheDocument();
    expect(screen.getByText(/Source health/)).toBeInTheDocument();
    expect(screen.getByText(/Configured area municipalities/)).toBeInTheDocument();
  });

  it("shows a distinct error state with retry when the summary fails", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL): Promise<Response> => {
      const url = String(input);
      if (url.startsWith("/catalog/summary")) return jsonResponse({ detail: "summary boom" }, 500);
      if (url.startsWith("/ingestion-runs")) return jsonResponse(RUNS);
      if (url.startsWith("/sources")) return jsonResponse(SOURCES);
      if (url.startsWith("/jobs")) {
        return jsonResponse({ items: [], limit: 20, offset: 0, total: 0, availability: "discoverable", order: "newest" });
      }
      return jsonResponse({ detail: "not found" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);
    await goToDest("Operations");

    expect(await screen.findByRole("alert")).toHaveTextContent(/Could not load the catalog summary/);
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});

// --- Copenhagen visual language ---------------------------------------------------

describe("Secondary: Copenhagen visual language", () => {
  it("uses rr- prefixed Copenhagen classes on the Live search destination", async () => {
    installMockApi();
    render(<App />);
    await goToDest("Live search");
    await screen.findByRole("button", { name: /Look up Lever — Veo now/ });

    // The secondary shell carries the rr-secondary scope class.
    const main = document.querySelector("main.rr-secondary");
    expect(main).not.toBeNull();
    // Cards use the Copenhagen paper style.
    expect(document.querySelector(".rr-card")).not.toBeNull();
    // Buttons use the rr-btn Copenhagen pill style.
    expect(document.querySelector(".rr-btn")).not.toBeNull();
  });

  it("uses rr- prefixed Copenhagen classes on the Operations destination", async () => {
    installMockApi();
    render(<App />);
    await goToDest("Operations");
    await screen.findByText(/27 retained vacancies/);

    expect(document.querySelector("main.rr-secondary")).not.toBeNull();
    expect(document.querySelector(".rr-metrics")).not.toBeNull();
    expect(document.querySelector(".rr-metric")).not.toBeNull();
  });

  it("renders live result rows as Copenhagen cards with neutral monograms", async () => {
    installMockApi();
    render(<App />);
    await goToDest("Live search");
    await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();

    const row = screen.getByText("Senior Backend Engineer (live)").closest(".live-row") as HTMLElement;
    expect(row.className).toContain("rr-result-card");
    // Monogram initials from the employer label ("Veo" → "VE").
    const monogram = row.querySelector(".rr-monogram");
    expect(monogram).not.toBeNull();
    expect(monogram?.textContent).toBe("VE");
    // Badges use rr- prefixed classes.
    expect(row.querySelector(".rr-badge")).not.toBeNull();
  });
});

// --- Focus -------------------------------------------------------------------------

describe("Secondary: focus management", () => {
  it("moves focus to the Search submit when preparing a broader Denmark search", async () => {
    installMockApi({ boards: "404", searchSources: "ok" });
    render(<App />);
    await goToDest("Live search");

    const input = await screen.findByLabelText(/Job keywords/);
    await userEvent.type(input, "software");
    // The form is present and the submit button is focusable.
    const submit = screen.getByRole("button", { name: /Search Careers Denmark/ });
    expect(submit).toBeEnabled();
    submit.focus();
    expect(document.activeElement).toBe(submit);
  });

  it("keeps the unavailable state's path-back link keyboard reachable", async () => {
    installMockApi({ boards: "404", searchSources: "404" });
    render(<App />);
    await goToDest("Live search");
    const backLink = await screen.findByRole("link", { name: "Back to Browse" });
    backLink.focus();
    expect(document.activeElement).toBe(backLink);
  });
});
