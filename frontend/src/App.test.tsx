import { StrictMode } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { jobsPath } from "./api";
import { formatDateTime } from "./format";
import {
  ALL_JOBS,
  LISTING_ONLY_JOB,
  RELEVANCE_UNCERTAIN,
  RUNS,
  SOURCES,
  SUMMARY,
  jsonResponse,
  queryJobs,
} from "./test/fixtures";
import type { CatalogSummary, Relevance } from "./types";

/** Mock fetch serving the synthetic catalog with backend-like filtering. */
function installMockApi(
  options: {
    failJobsOnce?: boolean;
    summary?: CatalogSummary;
    liveDisabled?: boolean;
    // M05A: answer the list-presentation detail with the 409
    // not-in-discovery-feed state until availability=inspect is requested.
    detail409?: boolean;
    // Relevance explanation attached to rows without their own (For You copy).
    fallbackRelevance?: Relevance;
    // Hold every /jobs response after the first (slow-response test).
    holdJobsAfterFirst?: boolean;
    // Empty catalog: /jobs returns zero rows (no-catalog empty state).
    emptyCatalog?: boolean;
    // Report the neutral profile on every relevance explanation (For You copy).
    neutralProfile?: boolean;
    // M05C follow-up: /catalog/summary fails (must NOT read as "no catalog").
    summaryFails?: boolean;
  } = {},
) {
  const calls: string[] = [];
  let jobsFailed = false;
  let jobsCalls = 0;
  let releaseJobs: (() => void) | null = null;
  const summary = options.summary ?? SUMMARY;
  const bodies: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = String(input);
    calls.push(url);
    if (init?.body) bodies.push(String(init.body));
    if (url.startsWith("/catalog/summary")) {
      if (options.summaryFails) return jsonResponse({ detail: "summary boom" }, 500);
      return jsonResponse(summary);
    }
    if (url.startsWith("/ingestion-runs")) return jsonResponse(RUNS);
    if (url.startsWith("/sources")) return jsonResponse(SOURCES);
    if (url.startsWith("/jobs/")) {
      const id = Number(url.slice("/jobs/".length).split("?")[0]);
      if (
        options.detail409 &&
        url.includes("presentation=list") &&
        !url.includes("availability=inspect")
      ) {
        return jsonResponse(
          {
            detail: {
              error: "not_in_discovery_feed",
              message:
                "This vacancy is not in the current discovery feed at this clock (no qualifying occurrence). Retained evidence may still be inspectable.",
              inspect_path: `/jobs/${id}?availability=inspect`,
              inspect_note:
                "Open with availability=inspect (presentation=inspect) to see the retained evidence labelled with its scope and availability.",
            },
          },
          409,
        );
      }
      const found =
        ALL_JOBS.find((j) => j.id === id) ?? (id === LISTING_ONLY_JOB.id ? LISTING_ONLY_JOB : undefined);
      let body = null;
      if (found) {
        let relevance: Relevance | null = null;
        if (url.includes("order=relevance")) {
          const r = found.relevance ?? options.fallbackRelevance ?? RELEVANCE_UNCERTAIN;
          relevance = options.neutralProfile ? { ...r, profile_source: "default" } : r;
        }
        body = { ...found, relevance };
      }
      return body ? jsonResponse(body) : jsonResponse({ detail: "unknown job id" }, 404);
    }
    if (url.startsWith("/jobs")) {
      if (options.failJobsOnce && !jobsFailed) {
        jobsFailed = true;
        throw new Error("network down");
      }
      jobsCalls += 1;
      if (options.holdJobsAfterFirst && jobsCalls > 1 && releaseJobs === null) {
        await new Promise<void>((resolve) => {
          releaseJobs = resolve;
        });
      }
      const [path, qs] = url.split("?");
      void path;
      if (options.emptyCatalog) {
        return jsonResponse({
          items: [],
          limit: 20,
          offset: 0,
          total: 0,
          availability: "discoverable",
          order: "newest",
        });
      }
      const list = queryJobs(new URLSearchParams(qs ?? ""), options.fallbackRelevance);
      if (options.neutralProfile) {
        list.items = list.items.map((j) => ({
          ...j,
          relevance: j.relevance ? { ...j.relevance, profile_source: "default" } : j.relevance,
        }));
      }
      return jsonResponse(list);
    }
    if (url.startsWith("/live/boards"))
      return options.liveDisabled
        ? jsonResponse({ detail: "Not Found" }, 404)
        : jsonResponse(LIVE_BOARDS);
    if (url.startsWith("/live/search-sources"))
      return options.liveDisabled
        ? jsonResponse({ detail: "Not Found" }, 404)
        : jsonResponse(LIVE_SEARCH_SOURCES);
    if (url.startsWith("/live/lookup")) return liveLookupResponse();
    if (url.startsWith("/live/search")) return liveSearchResponse();
    return jsonResponse({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return {
    calls,
    bodies,
    fetchMock,
    releaseJobs: () => releaseJobs?.(),
  };
}

/** Synthetic live-lookup boards (allowlist) for the mock API. */
const LIVE_BOARDS = {
  items: [
    { key: "lever-veo", display_name: "Lever — Veo", site_url: "https://jobs.lever.co/veo" },
    { key: "lever-inpay-2", display_name: "Lever — Inpay", site_url: "https://jobs.lever.co/inpay-2" },
  ],
};

/** Synthetic live-search allowlist (M04F). */
const LIVE_SEARCH_SOURCES = {
  items: [
    {
      key: "careersdenmark",
      display_name: "Careers Denmark (MCP)",
      site_url: "https://careersdenmark.dk",
    },
  ],
};

let liveSearchCalls = 0;
let liveSearchScript:
  | ((call: number) => { body: unknown; status?: number; hold?: Promise<void> })
  | null = null;

// M06A.1 synthetic transient assessments attached to live rows (mirror the
// API shape; never persisted).
const LIVE_RELEVANCE_LOOKUP = {
  rules_version: "m06a.8-2026-12-06",
  profile_version: 1,
  profile_source: "file",
  order: "relevance",
  scope: "live",
  sort_key: [0, 2, 0, 0, 0, 0, 0],
  role_match: "preferred_family",
  suitability: "plausible",
  uncertainty: "medium",
  reasons: [
    'role software (title "Senior Backend Engineer (live)")',
    'seniority senior (title signal "Senior")',
    'full-time (explicit provider claim or title signal)',
    "geography local_area",
  ],
  unknowns: ["technical"],
  dimensions: [
    {
      dimension: "occupation",
      value: "software",
      rank: 0,
      evidence: ['title "Backend" (field title, source lever-veo, field text)'],
      unknown: false,
    },
    {
      dimension: "seniority",
      value: "senior",
      rank: 2,
      evidence: ['title "Senior" (title signal)'],
      unknown: false,
    },
    {
      dimension: "employment",
      value: "full_time",
      rank: 0,
      evidence: ['employment_type "Full Time" (provider claim, source lever-veo, field categories.commitment)'],
      unknown: false,
    },
    {
      dimension: "geography",
      value: "local_area",
      rank: 0,
      evidence: ['work_mode hybrid + workplace match "Copenhagen" in field location_text, source lever-veo'],
      unknown: false,
    },
    { dimension: "technical", value: "none", rank: 0, evidence: [], unknown: false },
  ],
};

const LIVE_RELEVANCE_SEARCH = {
  ...LIVE_RELEVANCE_LOOKUP,
  sort_key: [0, 2, 0, 1, 0, 0, 0],
  reasons: [
    'role adjacent (title "Senior Platform Engineer (live search)")',
    'seniority senior (title signal "Senior")',
    "geography local_area_mode_unknown",
  ],
  dimensions: [
    { dimension: "occupation", value: "adjacent", rank: 3, evidence: ['title "Platform Engineer"'], unknown: false },
    { dimension: "seniority", value: "senior", rank: 2, evidence: ['title "Senior" (title signal)'], unknown: false },
    { dimension: "employment", value: "full_time", rank: 0, evidence: ['employment_type "Full-time"'], unknown: false },
    {
      dimension: "geography",
      value: "local_area_mode_unknown",
      rank: 1,
      evidence: ['work_mode unknown + workplace match "Copenhagen" in field location_text, source careersdenmark'],
      unknown: false,
    },
    { dimension: "technical", value: "none", rank: 0, evidence: [], unknown: false },
  ],
};

const LIVE_SEARCH_OK = {
  status: "ok",
  source: { key: "careersdenmark", name: "Careers Denmark (MCP)", url: "https://careersdenmark.dk" },
  looked_up_at: "2026-12-04T12:00:00Z",
  items: [
    {
      title: "Senior Platform Engineer (live search)",
      employer_label: "Synthetic ApS",
      upstream_source: "Synthetic ATS",
      location_text: "Copenhagen",
      work_mode: "unknown",
      employment_type: "Full-time",
      published_at: "2026-12-01",
      listing_url: "https://employer.example/jobs/1",
      apply_url: null, // original_url is listing evidence, not an apply URL
      area_label: "area",
      ordinal: 0,
      relevance: LIVE_RELEVANCE_SEARCH,
    },
  ],
  raw_rows: 1,
  rows_returned: 1,
  rejected_count: 0,
  duplicate_count: 0,
  filtered_count: 0,
  pages_fetched: 1,
  capped: false,
  later_page_failed: false,
  stop_reason: "exhausted",
  error_kind: null,
  retry_after_seconds: null,
  accounted_attempts: 3,
  http_requests: 3,
  tool_calls: 1,
  dispatched: true,
  embargo_persistence: null,
};

function liveSearchResponse() {
  liveSearchCalls += 1;
  const call = liveSearchCalls;
  if (liveSearchScript) {
    const r = liveSearchScript(call);
    const respond = () => jsonResponse(r.body, r.status ?? 200);
    return r.hold ? r.hold.then(respond) : respond();
  }
  return jsonResponse(LIVE_SEARCH_OK);
}

let liveLookupCalls = 0;
let liveLookupScript:
  | ((call: number) => { body: unknown; status?: number; hold?: Promise<void> })
  | null = null;

function liveLookupResponse() {
  liveLookupCalls += 1;
  const call = liveLookupCalls;
  if (liveLookupScript) {
    const r = liveLookupScript(call);
    const respond = () => jsonResponse(r.body, r.status ?? 200);
    return r.hold ? r.hold.then(respond) : respond();
  }
  return jsonResponse(LIVE_LOOKUP_OK);
}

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
      relevance: LIVE_RELEVANCE_LOOKUP,
    },
  ],
  rows_returned: 1,
  rejected_count: 0,
  bounded: false,
  error_kind: null,
  retry_after_seconds: null,
  dispatched: true,
  embargo_persistence: null,
};

function jobsCalls(calls: string[]): string[] {
  return calls.filter((c) => c.startsWith("/jobs?") || c === "/jobs");
}

/** Open the collapsed Filters disclosure (jsdom exposes no implicit summary
 * role, so query the summary element by its text). */
async function findResultText(text: string) {
  const list = await screen.findByRole("list", { name: "Vacancy results" });
  return within(list).findByText(text);
}

function resultText(text: string) {
  return within(screen.getByRole("list", { name: "Vacancy results" })).getByText(text);
}

function stubPhoneLayout(phone: boolean) {
  const listeners = new Set<(event: MediaQueryListEvent) => void>();
  const make = (query: string, matches: boolean): MediaQueryList =>
    ({
      matches,
      media: query,
      onchange: null,
      addEventListener: (_: string, callback: (event: MediaQueryListEvent) => void) =>
        listeners.add(callback),
      removeEventListener: (_: string, callback: (event: MediaQueryListEvent) => void) =>
        listeners.delete(callback),
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => true,
    }) as unknown as MediaQueryList;
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => make(query, query === "(max-width: 780px)" ? phone : false)),
  );
}

async function openFilters() {
  await userEvent.click(screen.getByText(/^Filters/));
}

async function goTo(dest: string) {
  await userEvent.click(screen.getByRole("link", { name: dest }));
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-appearance");
  liveLookupCalls = 0;
  liveLookupScript = null;
  liveSearchCalls = 0;
  liveSearchScript = null;
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("App shell and destinations", () => {
  it("renders Browse at the bare URL with the four destinations and no diagnostics fetches", async () => {
    const { calls } = installMockApi();
    render(<App />);
    // Destination navigation with real links and a visible current page.
    const nav = screen.getByRole("navigation", { name: "Destinations" });
    for (const name of ["Browse", "For You", "Live search", "Operations"]) {
      expect(within(nav).getByRole("link", { name })).toBeInTheDocument();
    }
    expect(within(nav).getByRole("link", { name: "Browse" })).toHaveAttribute("aria-current", "page");
    // Populated default list, newest first, one active-query count.
    expect(await findResultText("Engineer Role 25")).toBeInTheDocument();
    expect(screen.getByText("1–20 of 27 matching jobs")).toBeInTheDocument();
    expect(screen.getByText(/Page 1 of 2 · 27 total/)).toBeInTheDocument();
    // Routine Browse fetches only /jobs and /catalog/summary — never the
    // operational diagnostics or the live allowlists.
    await waitFor(() => expect(jobsCalls(calls).length).toBeGreaterThan(0));
    expect(calls.some((c) => c.startsWith("/ingestion-runs"))).toBe(false);
    expect(calls.some((c) => c.startsWith("/sources"))).toBe(false);
    expect(calls.some((c) => c.startsWith("/live/"))).toBe(false);
    // No provider POSTs anywhere on load or navigation.
    expect(calls.some((c) => c.startsWith("/live/lookup") || c === "/live/search")).toBe(false);
  });

  it("navigates to Operations, which loads inventory, runs, source health and doc links only there", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    expect(calls.some((c) => c.startsWith("/ingestion-runs"))).toBe(false);
    await goTo("Operations");
    await waitFor(() => expect(window.location.search).toContain("dest=ops"));
    // Global counts are labelled unfiltered with their as-of information.
    expect(await screen.findByText("27 retained vacancies")).toBeInTheDocument();
    expect(screen.getByText(/27 in the normal discovery feed \(unfiltered\)/)).toBeInTheDocument();
    expect(screen.getByText(/Catalog-wide inventory — unfiltered/)).toBeInTheDocument();
    expect(screen.getByText(/Availability counts as of/)).toBeInTheDocument();
    // Diagnostics are fetched only now.
    await waitFor(() => expect(calls.some((c) => c.startsWith("/ingestion-runs"))).toBe(true));
    expect(calls.some((c) => c.startsWith("/sources"))).toBe(true);
    // Runs, source health, API docs, health and retained inspection.
    expect(await screen.findByText(/Recent ingestion runs/)).toBeInTheDocument();
    expect(screen.getByText(/Source health/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "API docs" })).toHaveAttribute("href", "/docs");
    expect(screen.getByRole("link", { name: "Health" })).toHaveAttribute("href", "/health");
    expect(screen.getByText(/Configured area municipalities/)).toBeInTheDocument();
    // Retained inspection is reachable from Operations.
    await userEvent.click(screen.getByRole("button", { name: /Inspect retained entries/ }));
    await waitFor(() => expect(window.location.search).toContain("inspect=1"));
    expect(window.location.search).not.toContain("dest=ops");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("availability=inspect"));
    expect(await findResultText("Closed Platform Role")).toBeInTheDocument();
  });

  it("visits every destination with zero provider POSTs on mounting or navigation", async () => {
    const { calls, bodies } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await goTo("Live search");
    await waitFor(() => expect(calls).toContain("/live/boards"));
    await goTo("For You");
    await waitFor(() => expect(window.location.search).toContain("dest=foryou"));
    await goTo("Operations");
    await waitFor(() => expect(calls.some((c) => c.startsWith("/sources"))).toBe(true));
    await goTo("Browse");
    await findResultText("Engineer Role 25");
    // Navigation and mounting dispatched nothing: no POST bodies at all.
    expect(bodies).toEqual([]);
    expect(calls.some((c) => c.startsWith("/live/lookup") || c === "/live/search")).toBe(false);
  });

  it("resets pagination when switching destinations (click handler and nav URL)", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    await waitFor(() => expect(window.location.search).toContain("page=2"));
    const forYouLink = screen.getByRole("link", { name: "For You" });
    expect(forYouLink.getAttribute("href")).not.toContain("page=");
    await userEvent.click(forYouLink);
    await waitFor(() => expect(window.location.search).toBe("?dest=foryou"));
    // The For You request starts at offset 0 with the combined+relevance query.
    await waitFor(() => {
      const last = jobsCalls(calls).at(-1) ?? "";
      expect(last).toContain("view=combined");
      expect(last).toContain("order=relevance");
      expect(last).toContain("offset=0");
    });
  });

  it("keeps exactly one history entry per navigation update even under StrictMode", async () => {
    installMockApi();
    render(
      <StrictMode>
        <App />
      </StrictMode>,
    );
    await findResultText("Engineer Role 25");
    const before = window.history.length;
    await goTo("For You");
    await waitFor(() => expect(window.location.search).toContain("dest=foryou"));
    expect(window.history.length).toBe(before + 1);
  });

  it("stores only the validated appearance enum and applies it to <html>", async () => {
    installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    // System default: attribute applied, nothing stored yet.
    expect(document.documentElement.dataset.appearance).toBe("system");
    await userEvent.selectOptions(screen.getByLabelText("Appearance"), "dark");
    expect(document.documentElement.dataset.appearance).toBe("dark");
    expect(window.localStorage.getItem("roleradar:appearance")).toBe("dark");
    await userEvent.selectOptions(screen.getByLabelText("Appearance"), "light");
    expect(document.documentElement.dataset.appearance).toBe("light");
    expect(window.localStorage.getItem("roleradar:appearance")).toBe("light");
    // A rerender restores the stored choice; an invalid stored value falls
    // back to system.
    window.localStorage.setItem("roleradar:appearance", "neon");
    render(<App />);
    await screen.findAllByText("Engineer Role 25");
    expect(document.documentElement.dataset.appearance).toBe("system");
  });
});

describe("Browse discovery", () => {
  it("switches geographic scope: All / Copenhagen area / Remote / Combined", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    // Copenhagen area (local).
    await userEvent.click(screen.getByRole("button", { name: "Copenhagen area" }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=local"));
    expect(await findResultText("Backend Engineer")).toBeInTheDocument();
    expect(screen.getByText("1–13 of 13 matching jobs")).toBeInTheDocument();
    expect(screen.queryByText("Platform Engineer")).not.toBeInTheDocument(); // Berlin onsite
    // M05D follow-up (M05C finding 3): routine discovery notes carry a concise
    // scope explanation only — no global population counts (those live in
    // Operations, asserted in the shell test above).
    expect(screen.getByText(/this scope shows only vacancies with a supported in-area workplace/)).toBeInTheDocument();
    expect(screen.queryByText(/Catalog-wide/)).not.toBeInTheDocument();
    expect(screen.queryByText(/unfiltered normal-discovery totals/)).not.toBeInTheDocument();
    // Remote.
    await userEvent.click(screen.getByRole("button", { name: "Remote" }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=remote"));
    expect(await findResultText("Remote Python Developer")).toBeInTheDocument();
    expect(screen.getAllByText("DK eligibility unknown").length).toBeGreaterThan(0);
    // Combined = union of both groups.
    await userEvent.click(screen.getByRole("button", { name: "Combined" }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=combined"));
    expect(await screen.findByText("Engineer Role 24")).toBeInTheDocument(); // local member (even id)
    expect(resultText("Engineer Role 25")).toBeInTheDocument(); // remote member (odd id)
    expect(screen.getByText("1–20 of 25 matching jobs")).toBeInTheDocument();
    expect(screen.getByText(/Combined = Copenhagen area \+ Remote/)).toBeInTheDocument();
    // Back to All.
    await userEvent.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("view="));
    expect(await findResultText("Engineer Role 25")).toBeInTheDocument();
  });

  it("debounces the search box into q and syncs it with browser back", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    const input = screen.getByLabelText("Search text");
    await userEvent.type(input, "python");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=python"));
    expect(window.location.search).toContain("q=python");
    expect(await findResultText("Remote Python Developer")).toBeInTheDocument();
    expect(screen.getByText("1–1 of 1 matching jobs")).toBeInTheDocument();
    window.history.back();
    await waitFor(() => expect(window.location.search).not.toContain("q="));
    await waitFor(() => expect((input as HTMLInputElement).value).toBe(""));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("q=python"));
  });

  it("paginates with offset, page range, and moves focus to the results heading", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("offset=20"));
    expect(await screen.findByText(/Page 2 of 2 · 27 total/)).toBeInTheDocument();
    expect(screen.getByText("21–27 of 27 matching jobs")).toBeInTheDocument();
    expect(resultText("Backend Engineer")).toBeInTheDocument(); // id 1 on page 2
    // Focus moved to the results heading after the explicit page change.
    const heading = screen.getByText(/Browse — results/);
    await waitFor(() => expect(heading).toHaveFocus());
  });

  it("resets page and selection when the result query changes", async () => {
    installMockApi();
    window.history.replaceState(null, "", "/?page=2&job=1");
    render(<App />);
    expect((await screen.findAllByText("Backend Engineer")).length).toBeGreaterThan(0);
    expect(window.location.search).toContain("page=2");
    expect(window.location.search).toContain("job=1");
    await userEvent.click(screen.getByRole("button", { name: "Remote" }));
    await waitFor(() => expect(window.location.search).toContain("view=remote"));
    expect(window.location.search).not.toContain("page=");
    expect(window.location.search).not.toContain("job=");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("recovers a stale out-of-range page via URL replacement at the last valid page", async () => {
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?page=5");
    render(<App />);
    // 25 jobs, page size 20: page 5 is out of range, so the URL is replaced
    // with the last valid page (2) without a new history entry.
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("offset=20"));
    await waitFor(() => expect(window.location.search).toBe("?page=2"));
    expect(await findResultText("Backend Engineer")).toBeInTheDocument(); // id 1 on page 2
    expect(screen.getByText("21–27 of 27 matching jobs")).toBeInTheDocument();
  });

  it("does not clobber a restored history page with the previous query's total", async () => {
    // Codex review: after Browse page 2 -> a smaller scope -> Back, the
    // recovery effect must wait for the restored query's own response, not
    // replace the restored page using the smaller scope's stale total.
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?page=2");
    render(<App />);
    expect((await screen.findAllByText("Backend Engineer")).length).toBeGreaterThan(0);
    await userEvent.click(screen.getByRole("button", { name: "Copenhagen area" }));
    await waitFor(() => expect(window.location.search).toBe("?view=local"));
    expect(await screen.findByText("1–13 of 13 matching jobs")).toBeInTheDocument();
    window.history.back();
    await waitFor(() => expect(window.location.search).toBe("?page=2"));
    // The restored Browse page-2 query refetches at offset 20 and the URL is
    // NOT rewritten to page one from the local scope's stale total (12).
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("offset=20"));
    expect(window.location.search).toBe("?page=2");
    expect(await screen.findByText("21–27 of 27 matching jobs")).toBeInTheDocument();
  });

  it("resets to page one when the result set becomes empty", async () => {
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?page=2");
    render(<App />);
    await findResultText("Backend Engineer");
    await userEvent.type(screen.getByLabelText("Search text"), "zzz-no-match");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=zzz-no-match"));
    await waitFor(() => expect(window.location.search).not.toContain("page="));
    expect(await screen.findByText("No vacancies match the current filters.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Clear search and filters/ })).toBeInTheDocument();
  });

  it("does not display the previous query as new results while a slow response is pending", async () => {
    const { calls, releaseJobs } = installMockApi({ holdJobsAfterFirst: true });
    render(<App />);
    await findResultText("Engineer Role 25");
    expect(screen.getByText("1–20 of 27 matching jobs")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Search text"), "python");
    // The new query is in flight: loading state, no stale rows, no stale count.
    expect(await screen.findByText(/Loading vacancies/)).toBeInTheDocument();
    expect(screen.queryByText("Engineer Role 25")).not.toBeInTheDocument();
    expect(screen.queryByText(/of 27 matching/)).not.toBeInTheDocument();
    releaseJobs();
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=python"));
    expect(await findResultText("Remote Python Developer")).toBeInTheDocument();
    expect(screen.getByText("1–1 of 1 matching jobs")).toBeInTheDocument();
  });

  it("toggles retained inspection (availability=inspect) from the collapsed Filters", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    expect(screen.queryByText("Closed Platform Role")).not.toBeInTheDocument();
    await openFilters();
    await userEvent.click(screen.getByRole("checkbox", { name: /Inspect retained/i }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("availability=inspect"));
    expect(await findResultText("Closed Platform Role")).toBeInTheDocument();
    expect(resultText("listing closed")).toBeInTheDocument();
    // M05D follow-up (M05C finding 3): the inspect note explains the mode
    // concisely without global population counts; the authoritative count is
    // the active query's total below.
    expect(screen.getByText(/Inspection mode: retained entries are shown with their availability labels/)).toBeInTheDocument();
    expect(screen.queryByText(/catalog-wide, unfiltered/)).not.toBeInTheDocument();
    expect(screen.getByText("1–20 of 28 matching retained entries")).toBeInTheDocument();
    // The Filters control carries the active count.
    expect(screen.getByText("Filters (1)")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: /Inspect retained/i }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("availability=inspect"));
    await waitFor(() =>
      expect(screen.queryByText("Closed Platform Role")).not.toBeInTheDocument(),
    );
  });

  it("shows an error state with retry when the catalog API fails", async () => {
    installMockApi({ failJobsOnce: true });
    render(<App />);
    expect(await screen.findByRole("alert")).toHaveTextContent("network down");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await findResultText("Engineer Role 25")).toBeInTheDocument();
  });

  it("shows the no-catalog empty state with a useful next action", async () => {
    const summary: CatalogSummary = { ...SUMMARY, total_vacancies: 0, total_occurrences: 0, discoverable_vacancies: 0 };
    installMockApi({ summary, emptyCatalog: true });
    render(<App />);
    expect(
      await screen.findByText(/No vacancies collected yet\. Run `roleradar ingest/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/No vacancies match the current filters/)).not.toBeInTheDocument();
  });

  it("keeps old URL links working (bare, view=..., order=...)", async () => {
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?view=remote&order=relevance&q=python");
    render(<App />);
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=remote"));
    expect(jobsCalls(calls).at(-1)).toContain("order=relevance");
    expect(jobsCalls(calls).at(-1)).toContain("q=python");
    expect(await findResultText("Remote Python Developer")).toBeInTheDocument();
  });

  it("labels out-of-area locations and genuinely unresolved locations distinctly", async () => {
    installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await userEvent.type(screen.getByLabelText("Search text"), "platform");
    expect(await screen.findByText("Berlin, Germany")).toBeInTheDocument();
    expect(screen.getByText("outside area")).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("Search text"));
    await userEvent.type(screen.getByLabelText("Search text"), "mystery");
    expect(await screen.findByText("workplace unresolved")).toBeInTheDocument();
    expect(screen.queryByText("outside area")).not.toBeInTheDocument();
  });

  it("shows a day-precision publication stamp as a date, not a midnight instant", async () => {
    installMockApi();
    window.history.replaceState(null, "", "/?q=Data%20Engineer");
    render(<App />);
    // Card shows the compact form; the full precision label is in the tooltip.
    expect(await screen.findByText(/Published 2026-11-30 \(day\)/)).toBeInTheDocument();
    expect(screen.queryByText("2026-11-30 00:00 UTC")).not.toBeInTheDocument();
  });

  it("M06A: keeps newest-first by default and offers opt-in relevance in the Filters", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    expect(jobsCalls(calls).every((c) => !c.includes("order="))).toBe(true);
    expect(screen.queryByText("preferred role family")).not.toBeInTheDocument();
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Order"), "relevance");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
    expect(window.location.search).toContain("order=relevance");
    expect(await findResultText("Backend Engineer")).toBeInTheDocument(); // strong row leads
    expect(screen.getByText("preferred role family")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Order"), "newest");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("order="));
    expect(await findResultText("Engineer Role 25")).toBeInTheDocument();
  });
});

describe("For You", () => {
  it("opens Combined in relevance order by default and discloses the personalized profile", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await goTo("For You");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=combined"));
    expect(jobsCalls(calls).at(-1)).toContain("order=relevance");
    expect(window.location.search).toBe("?dest=foryou");
    expect(
      await screen.findByText(/personalized by your private profile/),
    ).toBeInTheDocument();
    // The strong synthetic row leads the combined relevance list.
    expect(await findResultText("Backend Engineer")).toBeInTheDocument();
    expect(screen.getByText("preferred role family")).toBeInTheDocument();
    expect(screen.getByText("1–20 of 25 matching jobs")).toBeInTheDocument();
  });

  it("discloses standard relevance ordering when the assessment reports the neutral profile", async () => {
    const { calls } = installMockApi({ neutralProfile: true });
    render(<App />);
    await findResultText("Engineer Role 25");
    await goTo("For You");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
    expect(await screen.findByText(/standard relevance ordering/)).toBeInTheDocument();
    expect(screen.queryByText(/personalized/)).not.toBeInTheDocument();
  });

  it("uses generic relevance copy for an empty result (no row assessment)", async () => {
    installMockApi();
    window.history.replaceState(null, "", "/?dest=foryou&q=zzz-no-match");
    render(<App />);
    expect(
      await screen.findByText("For You shows Combined ordered by relevance."),
    ).toBeInTheDocument();
    expect(await screen.findByText("No vacancies match the current filters.")).toBeInTheDocument();
    expect(screen.queryByText(/personalized/)).not.toBeInTheDocument();
    expect(screen.queryByText(/standard relevance ordering/)).not.toBeInTheDocument();
  });

  it("honours an explicit scope in a For You URL over the initial Combined scope", async () => {
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?dest=foryou&view=local");
    render(<App />);
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=local"));
    expect(jobsCalls(calls).at(-1)).toContain("order=relevance");
    expect(await findResultText("Backend Engineer")).toBeInTheDocument();
    expect(screen.queryByText("Remote Python Developer")).not.toBeInTheDocument();
  });

  it("links to Browse in the same scope, newest first (explicit order=newest override)", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await goTo("For You");
    await screen.findByText(/personalized by your private profile/);
    await userEvent.click(screen.getByRole("link", { name: /Browse the same scope newest-first/ }));
    // M05D follow-up (M05C finding 2): the shortcut sets the EXPLICIT
    // order=newest override — dropping `order` would fall back to the saved
    // Browse preference, which may be relevance.
    await waitFor(() => {
      expect(window.location.search).toContain("view=combined");
      expect(window.location.search).toContain("order=newest");
    });
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=combined"));
    // The explicit order=newest lives in the URL (overriding any saved
    // preference); the API request keeps the bare newest default.
    expect(jobsCalls(calls).at(-1)).not.toContain("order=");
    // Newest-first again: id 25 leads.
    expect(await findResultText("Engineer Role 25")).toBeInTheDocument();
  });

  it("resets page and selection when using the newest-first Browse shortcut from page two", async () => {
    // Codex review: changing the order alters the result set, so the
    // shortcut must not carry a stale page into newest-first Browse.
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?dest=foryou&page=2");
    render(<App />);
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("offset=20"));
    await userEvent.click(
      await screen.findByRole("link", { name: /Browse the same scope newest-first/ }),
    );
    await waitFor(() => {
      expect(window.location.search).toContain("view=combined");
      expect(window.location.search).toContain("order=newest");
    });
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("offset=0"));
    expect(jobsCalls(calls).at(-1)).not.toContain("order=");
    expect(await findResultText("Engineer Role 25")).toBeInTheDocument(); // page 1, newest
  });
});

describe("Detail modal", () => {
  beforeEach(() => {
    stubPhoneLayout(true);
  });

  it("opens from a row on page two with actions on top, focus inside, inert background", async () => {
    const { calls } = installMockApi();
    const { container } = render(<App />);
    await findResultText("Engineer Role 25");
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    const rowButton = await screen.findByRole("button", { name: "Backend Engineer" });
    await userEvent.click(rowButton);
    // The query is kept with the detail open; presentation=list is requested.
    await waitFor(() => expect(calls).toContain("/jobs/1?presentation=list"));
    expect(window.location.search).toContain("job=1");
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveFocus();
    // The background app is inert while the modal is open.
    expect(container.querySelector(".app")).toHaveAttribute("inert");
    expect(dialog.textContent).toContain("Example ApS");
    // Original listing and apply use only their corresponding supported URLs.
    const listing = within(dialog).getByRole("link", { name: "Open original listing" });
    expect(listing).toHaveAttribute("href", "https://ats.example.com/jobs/001");
    const apply = within(dialog).getByRole("link", { name: "Apply on the source site" });
    expect(apply).toHaveAttribute("href", "https://freehire.example/go/fh-1");
    // Raw claims and dates are behind disclosures.
    expect(within(dialog).getByText(/Dates, provenance and raw evidence/)).toBeInTheDocument();
    expect(within(dialog).getByText(/Source occurrences — raw retained evidence/)).toBeInTheDocument();
    // Escape closes and restores focus to the same visible row.
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(window.location.search).not.toContain("job=");
    expect(rowButton).toHaveFocus();
    expect(container.querySelector(".app")).not.toHaveAttribute("inert");
  });

  it("contains Tab focus within the dialog", async () => {
    installMockApi();
    window.history.replaceState(null, "", "/?job=1");
    render(<App />);
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveFocus();
    // Same selector, DOM order and closed-disclosure filtering the dialog's
    // Tab handler uses: contents of a closed <details> are not tabbable.
    const focusableOf = () =>
      Array.from(
        dialog.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), select:not([disabled]), input:not([disabled]), summary, [tabindex]:not([tabindex="-1"])',
        ),
      ).filter((el) => {
        const disclosure = el.closest("details");
        return disclosure === null || disclosure.open || el.tagName === "SUMMARY";
      });
    let focusable = focusableOf();
    // Hidden disclosure contents (occurrence links) are not in the trap, but
    // the closed disclosures' summaries stay tabbable.
    const hiddenLink = dialog.querySelector(".occurrence a");
    if (hiddenLink) expect(focusable).not.toContain(hiddenLink);
    const closedSummary = [...dialog.querySelectorAll("details:not([open]) > summary")][0] as HTMLElement | undefined;
    if (closedSummary) expect(focusable).toContain(closedSummary);
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    act(() => {
      last.focus();
    });
    // Tab on the last focusable element wraps to the first (focus contained).
    fireEvent.keyDown(dialog, { key: "Tab" });
    expect(first).toHaveFocus();
    act(() => {
      first.focus();
    });
    // Shift+Tab on the first wraps to the last.
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(last).toHaveFocus();
    // Traversal starting from the dialog container itself enters the trap.
    act(() => {
      dialog.focus();
    });
    fireEvent.keyDown(dialog, { key: "Tab" });
    expect(focusableOf()[0]).toHaveFocus();
    act(() => {
      dialog.focus();
    });
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(focusableOf()[focusableOf().length - 1]).toHaveFocus();
    // Opening the disclosure makes its links tabbable (and they join the trap).
    const occSummary = [...dialog.querySelectorAll("details summary")].find((s) =>
      s.textContent?.includes("Source occurrences"),
    ) as HTMLElement;
    await userEvent.click(occSummary);
    focusable = focusableOf();
    expect(focusable).toContain(hiddenLink);
  });

  it("supports direct detail links and falls back to the results heading on close", async () => {
    installMockApi();
    window.history.replaceState(null, "", "/?job=1");
    render(<App />);
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Backend Engineer")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Close detail" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(window.location.search).not.toContain("job=");
    // No originating row existed: focus falls back to the results heading.
    expect(screen.getByText(/Browse — results/)).toHaveFocus();
  });

  it("offers no false apply action for listing-only evidence", async () => {
    installMockApi();
    window.history.replaceState(null, "", "/?job=30");
    render(<App />);
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Listing Only Role")).toBeInTheDocument();
    const listing = within(dialog).getByRole("link", { name: "Open original listing" });
    expect(listing).toHaveAttribute("href", "https://ats.example.com/jobs/030");
    expect(within(dialog).queryByRole("link", { name: "Apply on the source site" })).not.toBeInTheDocument();
    expect(within(dialog).getByText(/Apply: no supported application link recorded/)).toBeInTheDocument();
  });

  it("M05A: a list row that no longer qualifies shows the 409 state with a retained-inspection action", async () => {
    const { calls } = installMockApi({ detail409: true });
    render(<App />);
    await findResultText("Engineer Role 25");
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Backend Engineer" }));
    await waitFor(() => expect(calls).toContain("/jobs/1?presentation=list"));
    const dialog = await screen.findByRole("dialog");
    expect(
      await within(dialog).findByText(/not in the current discovery feed/),
    ).toBeInTheDocument();
    await userEvent.click(
      within(dialog).getByRole("button", { name: /Open retained inspection/ }),
    );
    await waitFor(() => expect(window.location.search).toContain("inspect=1"));
    await waitFor(() =>
      expect(calls).toContain("/jobs/1?availability=inspect&presentation=list"),
    );
    const dialogAfter = await screen.findByRole("dialog");
    expect(await within(dialogAfter).findByText(/Example ApS/)).toBeInTheDocument();
  });

  it("M06A: carries order=relevance to the detail and shows 'Why ranked here'", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    // Order is an always-visible control in the Copenhagen result row.
    await userEvent.selectOptions(screen.getByLabelText("Order"), "relevance");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
    await userEvent.click(await screen.findByRole("button", { name: "Backend Engineer" }));
    await waitFor(() =>
      expect(calls).toContain("/jobs/1?order=relevance&presentation=list"),
    );
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Why ranked here")).toBeInTheDocument();
    // Raw dimensions and rule metadata are behind a disclosure (pre-PR
    // correction: compact hierarchy, raw fields in disclosures).
    expect(
      within(dialog).getByText(/Ranking detail — dimensions, evidence and rule metadata/),
    ).toBeInTheDocument();
  });

  it("keeps the committed query in the URL while a detail is open", async () => {
    installMockApi();
    window.history.replaceState(null, "", "/?q=platform");
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Platform Engineer" }));
    await screen.findByRole("dialog");
    expect(window.location.search).toContain("q=platform");
    expect(window.location.search).toContain("job=2");
    // Browser Back closes the detail and keeps the query.
    window.history.back();
    await waitFor(() => expect(window.location.search).not.toContain("job="));
    expect(window.location.search).toContain("q=platform");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
});

describe("jobsPath", () => {
  const base = {
    view: "all" as const,
    q: "",
    source: "",
    workMode: "" as const,
    eligibility: "" as const,
    family: "" as const,
    seniority: "" as const,
    employment: "" as const,
    age: "" as const,
    limit: 20,
    offset: 0,
    availability: "discoverable" as const,
    order: "newest" as const,
  };
  it("builds the query string and omits empty filters", () => {
    expect(jobsPath({ ...base, q: "  " })).toBe("/jobs?limit=20&offset=0");
    expect(
      jobsPath({ ...base, view: "local", q: "backend engineer", source: "freehire", offset: 40 }),
    ).toBe("/jobs?view=local&q=backend+engineer&source=freehire&limit=20&offset=40");
    expect(jobsPath({ ...base, q: "x", workMode: "remote" })).toBe(
      "/jobs?q=x&work_mode=remote&limit=20&offset=0",
    );
    // Inspection mode is an explicit availability parameter, independent of view.
    expect(jobsPath({ ...base, availability: "inspect" })).toBe(
      "/jobs?availability=inspect&limit=20&offset=0",
    );
    // M06A: relevance ordering is an explicit order parameter, omitted by default.
    expect(jobsPath({ ...base, order: "relevance" })).toBe("/jobs?order=relevance&limit=20&offset=0");
    // M05B: combined is an explicit view parameter.
    expect(jobsPath({ ...base, view: "combined", order: "relevance" })).toBe(
      "/jobs?view=combined&order=relevance&limit=20&offset=0",
    );
    // M05C: the new evidence/eligibility/age filters map to the API parameters.
    expect(
      jobsPath({
        ...base,
        eligibility: "eligible",
        family: "software",
        seniority: "unknown",
        employment: "full_time",
        age: "7",
        workMode: "remote",
      }),
    ).toBe(
      "/jobs?work_mode=remote&eligibility=eligible&role_family=software&seniority_signal=unknown" +
        "&employment_signal=full_time&discovered_within_days=7&limit=20&offset=0",
    );
    expect(jobsPath({ ...base, age: "30", family: "unknown" })).toBe(
      "/jobs?role_family=unknown&discovered_within_days=30&limit=20&offset=0",
    );
  });
});

describe("M04E live lookup (Live search destination)", () => {
  function liveCalls(calls: string[]): string[] {
    return calls.filter((c) => c.startsWith("/live/lookup"));
  }

  async function renderOnLive() {
    const mock = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await goTo("Live search");
    await waitFor(() => expect(mock.calls).toContain("/live/boards"));
    return mock;
  }

  it("never dispatches a live request on page load or destination navigation", async () => {
    const { calls } = await renderOnLive();
    await goTo("Browse");
    await userEvent.click(screen.getByRole("button", { name: "Copenhagen area" }));
    await userEvent.type(screen.getByLabelText("Search text"), "python");
    await goTo("Live search");
    await waitFor(() => expect(calls).toContain("/live/boards"));
    expect(liveCalls(calls)).toEqual([]);
  });

  it("renders one explicit button per allowlisted board and dispatches one POST per click", async () => {
    const { calls, bodies } = await renderOnLive();
    const veo = await screen.findByRole("button", { name: /Look up Lever — Veo now/ });
    expect(screen.getByRole("button", { name: /Look up Lever — Inpay now/ })).toBeInTheDocument();
    await userEvent.click(veo);
    await waitFor(() => expect(liveCalls(calls).length).toBe(1));
    expect(JSON.parse(bodies[0])).toEqual({ source: "lever-veo" });
    expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
    expect(screen.getByText(/looked up 2026-12-04 12:00 UTC/)).toBeInTheDocument();
    expect(screen.getByText(/transient, not saved/)).toBeInTheDocument();
    const liveItem = screen.getByText("Senior Backend Engineer (live)").closest(".live-row") as HTMLElement;
    expect(within(liveItem).getByText(/Copenhagen/)).toBeInTheDocument();
    const listing = screen.getByRole("link", { name: "Open original listing" });
    expect(listing).toHaveAttribute(
      "href",
      "https://jobs.lever.co/veo/11111111-1111-4111-8111-111111111111",
    );
    expect(listing).toHaveAttribute("target", "_blank");
    const apply = screen.getByRole("link", { name: "Apply on the source site" });
    expect(apply).toHaveAttribute(
      "href",
      "https://jobs.lever.co/veo/11111111-1111-4111-8111-111111111111/apply",
    );
  });

  it("clears transient results when moving away from the live destination", async () => {
    const { calls } = await renderOnLive();
    await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
    await goTo("Browse");
    await waitFor(() =>
      expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
    );
    // coming back shows no results and sent no further request
    await goTo("Live search");
    await waitFor(() => expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument());
    expect(liveCalls(calls).length).toBe(1);
    // explicit clear still works in-destination
    await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Clear live results" }));
    await waitFor(() =>
      expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
    );
    // history traversal clears too
    await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
    window.history.pushState(null, "", "/?dest=live&x=1");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() =>
      expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
    );
    expect(liveCalls(calls).length).toBe(3); // navigation itself sent no request
  });

  it("M06A.1: sorts and filters live rows in place (returned/relevance, in-my-area) with zero extra calls", async () => {
    const { calls } = await renderOnLive();
    const rel = (sortKey: number[], geoValue: string, geoRank: number) => ({
      rules_version: "m06a.8-2026-12-06",
      profile_version: 1,
      profile_source: "file",
      order: "relevance",
      scope: "live",
      sort_key: sortKey,
      role_match: "preferred_family",
      suitability: "plausible",
      uncertainty: "low",
      reasons: ["role software (title)"],
      unknowns: [],
      dimensions: [
        { dimension: "occupation", value: "software", rank: 0, evidence: [], unknown: false },
        { dimension: "geography", value: geoValue, rank: geoRank, evidence: [], unknown: false },
      ],
    });
    liveLookupScript = () => ({
      body: {
        ...LIVE_LOOKUP_OK,
        items: [
          {
            title: "Backend Developer (live, Berlin)",
            employer_label: "Veo",
            location_text: "Berlin",
            geography_text: "Berlin, DE",
            work_mode: "onsite",
            employment_type: "Full Time",
            listing_url: "https://jobs.lever.co/veo/11111111-1111-4111-8111-111111111111",
            apply_url: null,
            ordinal: 0,
            relevance: rel([0, 1, 0, 2, 0, 0, 0], "local_outside", 2),
          },
          {
            title: "Junior AI Engineer (live, Copenhagen)",
            employer_label: "Veo",
            location_text: "Copenhagen",
            geography_text: "Copenhagen, DK",
            work_mode: "hybrid",
            employment_type: "Full Time",
            listing_url: "https://jobs.lever.co/veo/22222222-2222-4222-8222-222222222222",
            apply_url: null,
            ordinal: 1,
            relevance: rel([0, 0, 0, 0, 0, 1, -1], "local_area", 0),
          },
          {
            title: "Data Entry Clerk (live)",
            employer_label: "Veo",
            location_text: "Copenhagen",
            geography_text: "Copenhagen, DK",
            work_mode: "hybrid",
            employment_type: null,
            listing_url: "https://jobs.lever.co/veo/33333333-3333-4333-8333-333333333333",
            apply_url: null,
            ordinal: 2,
            relevance: rel([3, 1, 1, 0, 0, 3, -2], "local_area", 0),
          },
        ],
        rows_returned: 3,
      },
    });
    await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText("Backend Developer (live, Berlin)")).toBeInTheDocument();
    const orderSelect = screen.getByLabelText("Live result order");
    expect(orderSelect).toHaveValue("returned");
    const titles = () =>
      screen.getAllByRole("listitem").map((li) => li.querySelector(".job-title")?.textContent);
    expect(titles()).toEqual([
      "Backend Developer (live, Berlin)",
      "Junior AI Engineer (live, Copenhagen)",
      "Data Entry Clerk (live)",
    ]);
    const callsBefore = calls.length;
    await userEvent.selectOptions(orderSelect, "relevance");
    expect(titles()).toEqual([
      "Junior AI Engineer (live, Copenhagen)",
      "Backend Developer (live, Berlin)",
      "Data Entry Clerk (live)",
    ]);
    expect(calls.length).toBe(callsBefore); // zero extra calls of any kind
    await userEvent.click(screen.getByLabelText(/In my area/));
    expect(titles()).toEqual(["Junior AI Engineer (live, Copenhagen)", "Data Entry Clerk (live)"]);
    expect(screen.getByText(/Showing 2 of 3 returned/)).toBeInTheDocument();
    expect(calls.length).toBe(callsBefore);
    expect(calls.filter((c) => c.startsWith("/live/lookup")).length).toBe(1);
  });

  it("shows cooldown, failure and empty states distinctly", async () => {
    const { calls } = await renderOnLive();
    liveLookupScript = (call) =>
      call === 1
        ? { body: LIVE_LOOKUP_OK }
        : call === 2
          ? {
              body: {
                ...LIVE_LOOKUP_OK,
                status: "cooldown",
                items: [],
                rows_returned: 0,
                retry_after_seconds: 27,
                dispatched: false,
              },
            }
          : call === 3
            ? {
                body: {
                  ...LIVE_LOOKUP_OK,
                  status: "error",
                  items: [],
                  rows_returned: 0,
                  error_kind: "throttled",
                  retry_after_seconds: 120,
                  dispatched: true,
                },
              }
            : { body: { ...LIVE_LOOKUP_OK, status: "empty", items: [], rows_returned: 0 } };
    await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Inpay now/ }));
    expect(await screen.findByText(/Cooling down/)).toBeInTheDocument();
    expect(screen.getByText(/No request was sent/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText(/action failed \(throttled/)).toBeInTheDocument();
    expect(screen.getByText(/accounted for \(charged to the request ledger/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(
      await screen.findByText(/no postings on this page/),
    ).toBeInTheDocument();
    expect(liveCalls(calls).length).toBe(4);
  });

  it("clears the previous result set immediately when a superseding lookup starts", async () => {
    await renderOnLive();
    let releaseHold: (() => void) | null = null;
    liveLookupScript = (call) =>
      call === 1
        ? {
            body: {
              ...LIVE_LOOKUP_OK,
              items: [{ ...LIVE_LOOKUP_OK.items[0], title: "First live result" }],
            },
          }
        : {
            body: {
              ...LIVE_LOOKUP_OK,
              source: { key: "lever-inpay-2", name: "Lever — Inpay", url: "https://jobs.lever.co/inpay-2" },
              items: [{ ...LIVE_LOOKUP_OK.items[0], title: "Second live result" }],
            },
            hold: new Promise<void>((resolve) => {
              releaseHold = resolve;
            }),
          };
    await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText("First live result")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Inpay now/ }));
    expect(screen.queryByText("First live result")).not.toBeInTheDocument();
    releaseHold!();
    expect(await screen.findByText("Second live result")).toBeInTheDocument();
    expect(screen.queryByText("First live result")).not.toBeInTheDocument();
  });

  it("expires results at the absolute 15-minute deadline on wake/BFCache restore", async () => {
    await renderOnLive();
    await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
    const t0 = Date.now();
    const nowSpy = vi.spyOn(Date, "now").mockReturnValue(t0 + 16 * 60 * 1000);
    try {
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await waitFor(() =>
        expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
      );
      const pageshow =
        typeof PageTransitionEvent === "function"
          ? new PageTransitionEvent("pageshow", { persisted: true })
          : new Event("pageshow");
      act(() => {
        window.dispatchEvent(pageshow);
      });
      expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument();
    } finally {
      nowSpy.mockRestore();
    }
  });

  it("hides the panel without an error when the live-lookup surface is disabled (404)", async () => {
    const mock = installMockApi({ liveDisabled: true });
    render(<App />);
    await findResultText("Engineer Role 25");
    await goTo("Live search");
    await waitFor(() => expect(mock.calls).toContain("/live/boards"));
    expect(screen.queryByText("Live lookup")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("M04F Careers Denmark live search (Live search destination)", () => {
  function searchCalls(calls: string[]): string[] {
    return calls.filter((c) => c === "/live/search"); // POST only, not the -sources list read
  }

  async function renderOnLive() {
    const mock = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await goTo("Live search");
    await waitFor(() => expect(mock.calls).toContain("/live/search-sources"));
    return mock;
  }

  it("sends the query/area/pages only in the search POST body on Search and renders transient results", async () => {
    const { calls, bodies } = await renderOnLive();
    await userEvent.type(screen.getByLabelText(/Job keywords/), "software engineer");
    await userEvent.selectOptions(screen.getByLabelText("Area"), "denmark");
    await userEvent.selectOptions(screen.getByLabelText("Pages"), "2");
    await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
    await waitFor(() => expect(searchCalls(calls).length).toBe(1));
    const body = JSON.parse(bodies.at(-1) ?? "{}");
    expect(body).toEqual({ source: "careersdenmark", query: "software engineer", area: "denmark", pages: 2 });
    // the query never enters the URL
    expect(window.location.search).not.toContain("software");
    expect(await screen.findByText("Senior Platform Engineer (live search)")).toBeInTheDocument();
    expect(screen.getByText(/via Synthetic ATS/)).toBeInTheDocument();
    const searchItem = screen
      .getByText("Senior Platform Engineer (live search)")
      .closest(".live-row") as HTMLElement;
    expect(within(searchItem).getByText("Copenhagen area")).toBeInTheDocument();
    expect(screen.getByText(/Showing 1 of 1 returned/)).toBeInTheDocument();
    const accounting = screen.getByText("Request accounting and response details").closest("details") as HTMLDetailsElement;
    expect(accounting).not.toBeNull();
    expect(accounting.open).toBe(false); // behind disclosure until opened
    await userEvent.click(screen.getByText("Request accounting and response details"));
    expect(accounting.open).toBe(true);
    expect(screen.getByText(/3 \(charged to the shared request ledger\)/)).toBeInTheDocument();
    expect(screen.getByText(/^3$/)).toBeInTheDocument();
    expect(screen.getByText(/transient, not saved/)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Open original listing" });
    expect(link).toHaveAttribute("href", "https://employer.example/jobs/1");
    // listing-only live evidence gets no false apply action
    expect(screen.queryByRole("link", { name: "Apply on the source site" })).not.toBeInTheDocument();
  });

  it("never dispatches a search on load, navigation or catalog filtering", async () => {
    const { calls } = await renderOnLive();
    expect(screen.getByLabelText(/Job keywords/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText(/Job keywords/), "x");
    await goTo("Browse");
    await userEvent.type(screen.getByLabelText("Search text"), "python");
    await goTo("Live search");
    await waitFor(() => expect(searchCalls(calls)).toEqual([]));
  });

  it("shows the distinct search outcomes and clears results on navigation", async () => {
    const { calls } = await renderOnLive();
    const cases: Array<[Record<string, unknown>, RegExp]> = [
      [{ status: "empty", items: [], raw_rows: 0, rows_returned: 0 }, /zero postings for this search/],
      [{ status: "all_rejected", items: [], raw_rows: 4, rejected_count: 4, rows_returned: 0 }, /every row was rejected/],
      [{ status: "filtered_empty", items: [], raw_rows: 2, filtered_count: 2, rows_returned: 0 }, /none has an evidenced in-area workplace/],
      [{ status: "cooldown", items: [], retry_after_seconds: 30, dispatched: false, accounted_attempts: 0 }, /Cooling down/],
    ];
    for (const [patch, expected] of cases) {
      liveSearchScript = () => ({ body: { ...LIVE_SEARCH_OK, ...patch } });
      await userEvent.type(screen.getByLabelText(/Job keywords/), "x");
      await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
      expect(await screen.findByText(expected)).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Clear live results" }));
      await waitFor(() => expect(screen.queryByText(expected)).not.toBeInTheDocument());
      await userEvent.clear(screen.getByLabelText(/Job keywords/));
    }
    // navigating away clears transient search results without a request
    const n = searchCalls(calls).length;
    await goTo("Browse");
    expect(searchCalls(calls).length).toBe(n);
  });
});

describe("M05C discovery filters", () => {
  it("exposes every filter dimension, sends them as API parameters, and shows removable chips", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await openFilters();
    for (const label of [
      "Source",
      "Work mode",
      "Denmark eligibility",
      "Role family",
      "Seniority signal",
      "Employment signal",
      "Discovery age",
      "Order",
    ]) {
      expect(screen.getByLabelText(label)).toBeInTheDocument();
    }
    // Source options reuse the existing source names only — no inventory
    // numbers as filter results (those stay in Operations).
    const sourceOptions = within(screen.getByLabelText("Source"))
      .getAllByRole("option")
      .map((o) => o.textContent);
    expect(sourceOptions).toEqual(["All sources", "Freehire"]);

    await userEvent.selectOptions(screen.getByLabelText("Role family"), "software");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("role_family=software"));
    expect(window.location.search).toContain("family=software");
    // 23 of 27 fixture jobs are software-family; the unknown-family row is hidden.
    expect(await screen.findByText("1–20 of 23 matching jobs")).toBeInTheDocument();
    expect(screen.queryByText("Mystery Role")).not.toBeInTheDocument();
    // Active removal chip is visible without opening the disclosure.
    const chip = screen.getByRole("button", { name: /Remove filter Role family: Software/ });
    expect(chip).toBeInTheDocument();
    expect(screen.getByText("Filters (1)")).toBeInTheDocument();
    // The observed count agrees with the shown rows.
    expect(screen.getAllByRole("listitem").length).toBe(20);
    await userEvent.click(chip);
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("role_family="));
    expect(window.location.search).not.toContain("family=");
    expect(await screen.findByText("1–20 of 27 matching jobs")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove filter/ })).not.toBeInTheDocument();
  });

  it("supports explicit Unknown choices while the default keeps unknowns visible", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    // Default visit: the unknown-family row is visible (unknowns preserved).
    await userEvent.type(screen.getByLabelText("Search text"), "mystery");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=mystery"));
    expect(await findResultText("Mystery Role")).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("Search text"));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("q=mystery"));
    // An explicit Unknown selection is a visible narrowing.
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Role family"), "unknown");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("role_family=unknown"));
    expect(await screen.findByText("1–1 of 1 matching jobs")).toBeInTheDocument();
    expect(resultText("Mystery Role")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Remove filter Role family: Role unknown/ })).toBeInTheDocument();
    // Clear all resets from the strict selection.
    const { container } = render(<></>);
    void container;
    await userEvent.click(screen.getAllByRole("button", { name: "Clear all" })[0]);
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("role_family="));
    expect(window.location.search).not.toContain("family=");
    expect(await screen.findByText("1–20 of 27 matching jobs")).toBeInTheDocument();
  });

  it("filters by seniority signal, employment signal and discovery age", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Seniority signal"), "senior");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("seniority_signal=senior"));
    expect(await screen.findByText("1–1 of 1 matching jobs")).toBeInTheDocument();
    expect(resultText("Senior Ancient Platform Engineer")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Seniority signal"), "early");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("seniority_signal=early"));
    expect(await findResultText("Junior Vintage Backend Engineer")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Employment signal"), "full_time");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("employment_signal=full_time"));
    // Combined: early + full-time matches nothing (the early row has no claim).
    expect(await screen.findByText("No vacancies match the current filters.")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Seniority signal"), "");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("seniority_signal="));
    expect(await findResultText("Backend Engineer")).toBeInTheDocument(); // the full_time claim row
    expect(screen.getByText("1–1 of 1 matching jobs")).toBeInTheDocument();
    // Discovery age: 7 days hides both old-discovery rows, 30 keeps the 16-day one.
    await userEvent.selectOptions(screen.getByLabelText("Employment signal"), "");
    await userEvent.selectOptions(screen.getByLabelText("Discovery age"), "7");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("discovered_within_days=7"));
    expect(window.location.search).toContain("age=7");
    expect(await screen.findByText("1–20 of 25 matching jobs")).toBeInTheDocument();
    expect(screen.queryByText("Senior Ancient Platform Engineer")).not.toBeInTheDocument();
    expect(screen.queryByText("Junior Vintage Backend Engineer")).not.toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Discovery age"), "30");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("discovered_within_days=30"));
    expect(await screen.findByText("1–20 of 26 matching jobs")).toBeInTheDocument();
    expect(resultText("Senior Ancient Platform Engineer")).toBeInTheDocument(); // 16d: inside 30
    expect(screen.queryByText("Junior Vintage Backend Engineer")).not.toBeInTheDocument(); // 47d: outside
    await userEvent.selectOptions(screen.getByLabelText("Discovery age"), "");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("discovered_within_days="));
    expect(await screen.findByText("1–20 of 27 matching jobs")).toBeInTheDocument();
    expect(resultText("Junior Vintage Backend Engineer")).toBeInTheDocument();
  });

  it("keeps work mode and eligibility coherent: an eligibility choice narrows to remote + evidence", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Denmark eligibility"), "eligible");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("eligibility=eligible"));
    // The explicit eligibility choice also narrows to remote mode, visibly.
    expect(jobsCalls(calls).at(-1)).toContain("work_mode=remote");
    expect(window.location.search).toContain("eligibility=eligible");
    expect(window.location.search).toContain("mode=remote");
    expect(screen.getByRole("button", { name: /Remove filter Eligibility: Denmark-eligible/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Remove filter Mode: Remote/ })).toBeInTheDocument();
    expect(await findResultText("Junior Vintage Backend Engineer")).toBeInTheDocument();
    expect(screen.getByText("1–1 of 1 matching jobs")).toBeInTheDocument();
    // Choosing a non-remote mode clears the eligibility constraint visibly.
    await userEvent.selectOptions(screen.getByLabelText("Work mode"), "onsite");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("work_mode=onsite"));
    expect(jobsCalls(calls).at(-1)).not.toContain("eligibility=");
    expect(window.location.search).not.toContain("eligibility=");
    expect(await screen.findByText(/Cleared the Denmark eligibility filter/)).toBeInTheDocument();
  });

  it("clears incompatible constraints visibly when the geographic scope changes", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Work mode"), "remote");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("work_mode=remote"));
    await userEvent.selectOptions(screen.getByLabelText("Denmark eligibility"), "unknown");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("eligibility=unknown"));
    // Switching to the Copenhagen area scope clears both incompatible filters.
    await userEvent.click(screen.getByRole("button", { name: "Copenhagen area" }));
    await waitFor(() => expect(window.location.search).toContain("view=local"));
    expect(window.location.search).not.toContain("mode=");
    expect(window.location.search).not.toContain("eligibility=");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=local"));
    expect(jobsCalls(calls).at(-1)).not.toContain("work_mode=");
    expect(await screen.findByText(/Cleared for the Copenhagen area scope: work mode “Remote”, the Denmark eligibility filter/)).toBeInTheDocument();
    expect(await screen.findByText("1–13 of 13 matching jobs")).toBeInTheDocument();
    // The Remote scope offers only remote-compatible mode choices.
    await userEvent.click(screen.getByRole("button", { name: "Remote" }));
    await openFilters();
    const modeOptions = within(screen.getByLabelText("Work mode"))
      .getAllByRole("option")
      .map((o) => o.textContent);
    expect(modeOptions).toEqual(["All modes", "Remote"]);
    // The Copenhagen area scope offers no remote mode and no eligibility select.
    await userEvent.click(screen.getByRole("button", { name: "Copenhagen area" }));
    await openFilters();
    const localModeOptions = within(screen.getByLabelText("Work mode"))
      .getAllByRole("option")
      .map((o) => o.textContent);
    expect(localModeOptions).toEqual(["All modes", "Hybrid", "Onsite", "Unknown"]);
    expect(screen.queryByLabelText("Denmark eligibility")).not.toBeInTheDocument();
  });

  it("explains a conflicting direct URL and removes exactly the incompatible constraints", async () => {
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?view=local&mode=remote&family=software");
    render(<App />);
    // Both constraints must hold, so the API answers zero — the UI explains it.
    expect(
      await screen.findByText(/work mode “Remote” cannot apply in the Copenhagen area scope/),
    ).toBeInTheDocument();
    expect(await screen.findByText("No vacancies match the current filters.")).toBeInTheDocument();
    expect(jobsCalls(calls).at(-1)).toContain("view=local");
    expect(jobsCalls(calls).at(-1)).toContain("work_mode=remote");
    // The compatible family filter is kept as a removable chip.
    expect(screen.getByRole("button", { name: /Remove filter Role family: Software/ })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Remove incompatible filters/ }));
    await waitFor(() => expect(window.location.search).toBe("?view=local&family=software"));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("work_mode="));
    expect(jobsCalls(calls).at(-1)).toContain("role_family=software");
    // Local + software: Backend Engineer, Københavns Finest Udvikler (wait: fixture) — just assert non-empty.
    expect(await screen.findByText(/matching jobs/)).toBeInTheDocument();
    expect(screen.queryByText(/cannot apply in the Copenhagen area scope/)).not.toBeInTheDocument();
  });

  it("restores filter state from the URL on refresh and recovers an out-of-range page with filters active", async () => {
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?family=software&age=7&page=2");
    render(<App />);
    await waitFor(() => {
      const last = jobsCalls(calls).at(-1) ?? "";
      expect(last).toContain("role_family=software");
      expect(last).toContain("discovered_within_days=7");
      expect(last).toContain("offset=20");
    });
    // family=software & age=7 -> 22 rows, so page 2 is valid and kept.
    expect(await screen.findByText("21–22 of 22 matching jobs")).toBeInTheDocument();
    // Out of range with a filter: family=unknown has 1 row, so page 5 resets to page one.
    window.history.replaceState(null, "", "/?family=unknown&page=5");
    render(<App />);
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("role_family=unknown"));
    await waitFor(() => expect(window.location.search).not.toContain("page="));
    expect(await screen.findByText("1–1 of 1 matching jobs")).toBeInTheDocument();
  });

  it("keeps Back/Forward with a pending search input and an active filter", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    // Navigate (push) to a filtered state through the UI.
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Role family"), "software");
    await waitFor(() => expect(window.location.search).toBe("?family=software"));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("role_family=software"));
    const input = screen.getByLabelText("Search text");
    // Type one character and navigate back BEFORE the debounce commits it.
    await userEvent.type(input, "z");
    window.history.back();
    await waitFor(() => expect(window.location.search).toBe(""));
    await waitFor(() => expect((input as HTMLInputElement).value).toBe(""));
    // The pending search never committed: the restored query has no q and no
    // filter (the base entry).
    await waitFor(() => {
      const last = jobsCalls(calls).at(-1) ?? "";
      expect(last).not.toContain("q=z");
      expect(last).not.toContain("role_family=");
    });
    // Forward restores the committed filter state.
    window.history.forward();
    await waitFor(() => expect(window.location.search).toBe("?family=software"));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("role_family=software"));
    expect(await screen.findByText("1–20 of 23 matching jobs")).toBeInTheDocument();
  });

  it("does not show stale rows while a filtered query is pending", async () => {
    const { calls, releaseJobs } = installMockApi({ holdJobsAfterFirst: true });
    window.history.replaceState(null, "", "/?family=software");
    render(<App />);
    await findResultText("Engineer Role 25");
    expect(screen.getByText("1–20 of 23 matching jobs")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Search text"), "python");
    expect(await screen.findByText(/Loading vacancies/)).toBeInTheDocument();
    expect(screen.queryAllByRole("listitem").length).toBe(0);
    expect(screen.queryByText(/of 23 matching/)).not.toBeInTheDocument();
    releaseJobs();
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=python"));
    expect(await findResultText("Remote Python Developer")).toBeInTheDocument();
    expect(screen.getByText("1–1 of 1 matching jobs")).toBeInTheDocument();
  });
});

describe("M05C private Browse order preference", () => {
  it("applies the saved preference on a bare URL, keeps it out of the URL, and never stores more than the enum", async () => {
    const { calls } = installMockApi();
    const first = render(<App />);
    await findResultText("Engineer Role 25");
    // Universal default: newest, no order param, nothing stored.
    expect(jobsCalls(calls).every((c) => !c.includes("order="))).toBe(true);
    expect(window.localStorage.getItem("roleradar:browse-order")).toBeNull();
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Order"), "relevance");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
    // Simply changing the active sort leaves the saved preference alone.
    expect(window.localStorage.getItem("roleradar:browse-order")).toBeNull();
    // The deliberate action stores only the validated enum.
    await userEvent.click(
      screen.getByRole("button", { name: /Use current order as my Browse default/ }),
    );
    expect(window.localStorage.getItem("roleradar:browse-order")).toBe("relevance");
    expect(screen.getByRole("button", { name: /Reset saved Browse default/ })).toBeInTheDocument();
    // Reload at the bare URL: the saved preference drives the request.
    first.unmount();
    window.history.replaceState(null, "", "/");
    render(<App />);
    await findResultText("Backend Engineer"); // relevance: strong row leads
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
    expect(window.location.search).not.toContain("order=");
    // Storage holds only approved preference enums — no catalog or live data.
    const keys = Array.from({ length: window.localStorage.length }, (_, i) =>
      window.localStorage.key(i),
    );
    expect(keys).toEqual(["roleradar:browse-order"]);
  });

  it("lets an explicit order=newest URL override the saved relevance preference", async () => {
    const { calls } = installMockApi();
    window.localStorage.setItem("roleradar:browse-order", "relevance");
    window.history.replaceState(null, "", "/?order=newest");
    const first = render(<App />);
    // Explicit URL wins: the request is newest-first (no order param) ...
    await findResultText("Junior Vintage Backend Engineer"); // highest id leads
    const last = jobsCalls(calls).at(-1) ?? "";
    expect(last).not.toContain("order=");
    // ... and the saved preference is untouched.
    expect(window.localStorage.getItem("roleradar:browse-order")).toBe("relevance");
    // Without the explicit param the saved preference applies again.
    first.unmount();
    window.history.replaceState(null, "", "/");
    render(<App />);
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
  });

  it("resets the saved preference, and falls back to newest on invalid or unavailable storage", async () => {
    const { calls } = installMockApi();
    const noOrderCalls = (from: number) =>
      jobsCalls(calls).slice(from).every((c) => !c.includes("order="));
    window.localStorage.setItem("roleradar:browse-order", "relevance");
    let view = render(<App />);
    const reload = async () => {
      view.unmount();
      window.history.replaceState(null, "", "/");
      view = render(<App />);
    };
    await findResultText("Backend Engineer");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
    await openFilters();
    await userEvent.click(screen.getByRole("button", { name: /Reset saved Browse default/ }));
    expect(window.localStorage.getItem("roleradar:browse-order")).toBeNull();
    let mark = calls.length;
    await reload();
    await findResultText("Junior Vintage Backend Engineer"); // newest again
    expect(noOrderCalls(mark)).toBe(true);

    // Invalid stored value -> universal default, no crash.
    window.localStorage.setItem("roleradar:browse-order", "banana");
    mark = calls.length;
    await reload();
    await findResultText("Junior Vintage Backend Engineer");
    expect(noOrderCalls(mark)).toBe(true);

    // Unavailable storage (throws) -> same fallback, and saving does not crash.
    try {
      vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
        throw new Error("denied");
      });
      vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
        throw new Error("denied");
      });
      vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
        throw new Error("denied");
      });
      mark = calls.length;
      await reload();
      await findResultText("Junior Vintage Backend Engineer");
      await openFilters();
      await userEvent.click(
        screen.getByRole("button", { name: /Use current order as my Browse default/ }),
      );
      expect(noOrderCalls(mark)).toBe(true);
    } finally {
      vi.restoreAllMocks();
    }
  });

  it("keeps For You and Live ordering independent of the saved Browse preference", async () => {
    const { calls } = installMockApi();
    window.localStorage.setItem("roleradar:browse-order", "newest");
    render(<App />);
    await findResultText("Engineer Role 25");
    // Saved newest does not leak into For You: it still requests relevance.
    await goTo("For You");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
    expect(jobsCalls(calls).at(-1)).toContain("view=combined");
    // Live search keeps its own transient order control (returned), unaffected.
    await goTo("Live search");
    await waitFor(() => expect(calls).toContain("/live/boards"));
    await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
    expect(screen.getByLabelText("Live result order")).toHaveValue("returned");
    // Browser storage still holds only the two approved preference enums.
    const keys = Array.from({ length: window.localStorage.length }, (_, i) =>
      window.localStorage.key(i),
    );
    expect(keys.every((k) => k === "roleradar:browse-order" || k === "roleradar:appearance")).toBe(true);
    expect(window.localStorage.getItem("roleradar:browse-order")).toBe("newest");
  });
});

describe("M05B follow-ups", () => {
  it("For You copy reflects the actual selected scope and ordering", async () => {
    installMockApi();
    window.history.replaceState(null, "", "/?dest=foryou&view=local");
    render(<App />);
    expect(
      await screen.findByText(/For You shows Copenhagen area in relevance order personalized by your private profile/),
    ).toBeInTheDocument();
  });

  it("For You copy reflects an explicit newest-first override", async () => {
    installMockApi();
    window.history.replaceState(null, "", "/?dest=foryou&order=newest");
    render(<App />);
    expect(
      await screen.findByText(/For You shows Combined newest first \(catalog order\)\./),
    ).toBeInTheDocument();
  });

  it("does not treat a failed catalog summary as evidence that no catalog exists", async () => {
    installMockApi({ summaryFails: true, emptyCatalog: true });
    render(<App />);
    expect(await screen.findByText("No vacancies match the current filters.")).toBeInTheDocument();
    expect(screen.queryByText(/No vacancies collected yet/)).not.toBeInTheDocument();
    // The summary failure is surfaced with a retry, not hidden.
    expect(screen.getByText(/catalog summary could not be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry summary" })).toBeInTheDocument();
  });

  it("states the footer privacy wording correctly", async () => {
    installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    expect(screen.getByText(/Browsing the local catalog never contacts providers/)).toBeInTheDocument();
    expect(screen.getByText(/only an explicit Live search sends the necessary request parameters/)).toBeInTheDocument();
  });
});

describe("M05C review resolutions", () => {
  it("keeps filters, order and page through detail open and browser Back, with focus restoration", async () => {
    stubPhoneLayout(true);
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?family=software&age=7");
    const { container } = render(<App />);
    await screen.findByText("1–20 of 22 matching jobs");
    const rowButton = await screen.findByRole("button", { name: "Engineer Role 25" });
    await userEvent.click(rowButton);
    // The detail request is scoped to the list (presentation=list) and the
    // URL keeps the filters plus the selection.
    await waitFor(() => expect(calls).toContain("/jobs/25?presentation=list"));
    expect(window.location.search).toBe("?family=software&age=7&job=25");
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveFocus();
    expect(container.querySelector(".app")).toHaveAttribute("inert");
    // Browser Back closes the detail and keeps the committed filter query.
    window.history.back();
    await waitFor(() => expect(window.location.search).toBe("?family=software&age=7"));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("role_family=software"));
    expect(jobsCalls(calls).at(-1)).toContain("discovered_within_days=7");
    expect(await screen.findByText("1–20 of 22 matching jobs")).toBeInTheDocument();
    expect(rowButton).toHaveFocus();
    // Forward reopens the detail.
    window.history.forward();
    await waitFor(() => expect(window.location.search).toContain("job=25"));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });

  it("offers eligibility choices per scope: ineligible only in All; remote+ineligible direct URL is explained and removable", async () => {
    const { calls } = installMockApi();
    const view = render(<App />);
    await findResultText("Engineer Role 25");
    // All scope: all three eligibility choices are offered.
    await openFilters();
    let options = within(screen.getByLabelText("Denmark eligibility"))
      .getAllByRole("option")
      .map((o) => o.textContent);
    expect(options).toEqual([
      "Any Denmark eligibility",
      "Denmark-eligible",
      "Not Denmark-eligible",
      "Eligibility unknown",
    ]);
    // Remote scope: confirmed-ineligible can never match there (the scope
    // excludes explicitly ineligible roles), so it is not offered.
    await userEvent.click(screen.getByRole("button", { name: "Remote" }));
    await openFilters();
    options = within(screen.getByLabelText("Denmark eligibility"))
      .getAllByRole("option")
      .map((o) => o.textContent);
    expect(options).toEqual(["Any Denmark eligibility", "Denmark-eligible", "Eligibility unknown"]);
    // A conflicting direct URL gets the explanation and a removable constraint.
    view.unmount();
    window.history.replaceState(null, "", "/?view=remote&eligibility=ineligible");
    render(<App />);
    expect(
      await screen.findByText(/eligibility “Not Denmark-eligible” cannot apply in the Remote scope/),
    ).toBeInTheDocument();
    expect(await screen.findByText("No vacancies match the current filters.")).toBeInTheDocument();
    expect(jobsCalls(calls).at(-1)).toContain("view=remote");
    expect(jobsCalls(calls).at(-1)).toContain("eligibility=ineligible");
    await userEvent.click(screen.getByRole("button", { name: /Remove incompatible filters/ }));
    await waitFor(() => expect(window.location.search).toBe("?view=remote"));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("eligibility="));
    expect(await screen.findByText("1–12 of 12 matching jobs")).toBeInTheDocument();
  });
});

describe("M05C Codex review resolutions", () => {
  it("removing the Mode chip while an eligibility filter is active clears the eligibility narrowing visibly", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Denmark eligibility"), "eligible");
    await waitFor(() => expect(window.location.search).toContain("eligibility=eligible"));
    expect(window.location.search).toContain("mode=remote");
    expect(jobsCalls(calls).at(-1)).toContain("work_mode=remote");
    // Removing the Mode chip must not leave a remote-less eligibility filter.
    await userEvent.click(screen.getByRole("button", { name: /Remove filter Mode: Remote/ }));
    await waitFor(() => expect(window.location.search).not.toContain("mode="));
    expect(window.location.search).not.toContain("eligibility=");
    await waitFor(() => {
      const last = jobsCalls(calls).at(-1) ?? "";
      expect(last).not.toContain("work_mode=");
      expect(last).not.toContain("eligibility=");
    });
    expect(await screen.findByText(/Cleared the Denmark eligibility filter together with the work-mode constraint/)).toBeInTheDocument();
    // "All modes" through the select does the same.
    await userEvent.selectOptions(screen.getByLabelText("Denmark eligibility"), "unknown");
    await waitFor(() => expect(window.location.search).toContain("eligibility=unknown"));
    await userEvent.selectOptions(screen.getByLabelText("Work mode"), "");
    await waitFor(() => expect(window.location.search).not.toContain("eligibility="));
    expect(window.location.search).not.toContain("mode=");
    expect(await screen.findByText(/Cleared the Denmark eligibility filter/)).toBeInTheDocument();
  });

  it("resetting the saved Browse default resets pagination when it changes the effective order", async () => {
    const { calls } = installMockApi();
    window.localStorage.setItem("roleradar:browse-order", "relevance");
    window.history.replaceState(null, "", "/?page=2");
    render(<App />);
    // Saved relevance applies at the bare URL; page 2 is requested.
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("offset=20"));
    await openFilters();
    await userEvent.click(screen.getByRole("button", { name: /Reset saved Browse default/ }));
    expect(window.localStorage.getItem("roleradar:browse-order")).toBeNull();
    // The effective order changed to newest: page reset, offset back to 0.
    await waitFor(() => expect(window.location.search).not.toContain("page="));
    await waitFor(() => {
      const last = jobsCalls(calls).at(-1) ?? "";
      expect(last).not.toContain("order=");
      expect(last).toContain("offset=0");
    });
    expect(await screen.findByText("1–20 of 27 matching jobs")).toBeInTheDocument();
  });
});

describe("M05D follow-up 1: direct-URL eligibility narrowing", () => {
  it("normalizes ?eligibility=unknown visibly to remote mode; mode and eligibility stay separate API params", async () => {
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?eligibility=unknown");
    render(<App />);
    // The URL is normalized (replace, not push) to add the remote work mode.
    await waitFor(() => expect(window.location.search).toContain("mode=remote"));
    expect(window.location.search).toContain("eligibility=unknown");
    await waitFor(() => {
      const last = jobsCalls(calls).at(-1) ?? "";
      // The low-level API distinction is preserved: two separate params.
      expect(last).toContain("work_mode=remote");
      expect(last).toContain("eligibility=unknown");
    });
    expect(await screen.findByText(/Added work mode “Remote”/)).toBeInTheDocument();
    // Only remote rows are presented under the remote-eligibility narrowing.
    expect(await findResultText("Remote Python Developer")).toBeInTheDocument();
    expect(screen.queryByText("Backend Engineer")).not.toBeInTheDocument();
  });

  it("replaces an explicit non-remote mode when a direct URL also sets eligibility (combined scope)", async () => {
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?view=combined&eligibility=eligible&mode=onsite");
    render(<App />);
    await waitFor(() => expect(window.location.search).toContain("mode=remote"));
    expect(window.location.search).not.toContain("mode=onsite");
    await waitFor(() => {
      const last = jobsCalls(calls).at(-1) ?? "";
      expect(last).toContain("work_mode=remote");
      expect(last).toContain("eligibility=eligible");
    });
    expect(await screen.findByText(/Set work mode to “Remote” \(replacing “Onsite”\)/)).toBeInTheDocument();
    expect(await findResultText("Junior Vintage Backend Engineer")).toBeInTheDocument();
    expect(screen.queryByText("Backend Engineer")).not.toBeInTheDocument();
  });
});

describe("M05D follow-up 2: For You newest-first shortcut overrides a saved relevance preference", () => {
  it("sets an explicit order=newest URL override and leads with the newest row", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    // Save relevance as the private Browse default.
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Order"), "relevance");
    await userEvent.click(
      screen.getByRole("button", { name: /Use current order as my Browse default/ }),
    );
    expect(window.localStorage.getItem("roleradar:browse-order")).toBe("relevance");
    await goTo("For You");
    await screen.findByText(/personalized by your private profile/);
    await userEvent.click(
      screen.getByRole("link", { name: /Browse the same scope newest-first/ }),
    );
    // Explicit order=newest in the URL (the override) beats the saved pref.
    await waitFor(() => expect(window.location.search).toContain("order=newest"));
    await waitFor(() => expect(window.location.search).toContain("view=combined"));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("order="));
    const firstRow = (await screen.findAllByRole("listitem"))[0];
    expect(firstRow.textContent).toContain("Junior Vintage Backend Engineer"); // id 27 leads newest-first, not relevance
    expect(window.localStorage.getItem("roleradar:browse-order")).toBe("relevance");
  });
});

describe("M05D follow-up 3: routine discovery notes carry no global population counts", () => {
  it("keeps concise scope explanations plus the active-query count; catalog-wide counts stay in Operations", async () => {
    installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    // Copenhagen area: concise scope explanation, no population counts.
    await userEvent.click(screen.getByRole("button", { name: "Copenhagen area" }));
    expect(
      await screen.findByText(/this scope shows only vacancies with a supported in-area workplace/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/normal-discovery totals/)).not.toBeInTheDocument();
    expect(screen.queryByText(/in-area \(/)).not.toBeInTheDocument();
    expect(screen.queryByText(/without workplace evidence — \d/)).not.toBeInTheDocument();
    expect(screen.getByText("1–13 of 13 matching jobs")).toBeInTheDocument(); // active query count stays
    // Remote: concise exclusion explanation without inventory numbers.
    await userEvent.click(screen.getByRole("button", { name: "Remote" }));
    expect(
      await screen.findByText(/explicitly classified not Denmark-eligible/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/unfiltered inventory/)).not.toBeInTheDocument();
    expect(screen.getByText("1–12 of 12 matching jobs")).toBeInTheDocument();
    // Catalog-wide inventory counts remain in Operations, labelled unfiltered.
    await goTo("Operations");
    expect(await screen.findByText(/Catalog-wide inventory — unfiltered/)).toBeInTheDocument();
    expect(screen.getByText(/27 retained vacancies/)).toBeInTheDocument();
  });
});

describe("M05D live workspace presentation", () => {
  function liveCalls(calls: string[]): string[] {
    return calls.filter((c) => c.startsWith("/live/lookup"));
  }
  function searchCalls(calls: string[]): string[] {
    return calls.filter((c) => c === "/live/search");
  }

  async function renderOnLive() {
    const mock = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await goTo("Live search");
    await waitFor(() => expect(mock.calls).toContain("/live/boards"));
    return mock;
  }

  it("renders one labelled workspace with board actions and keyword search as distinct sections", async () => {
    await renderOnLive();
    expect(screen.getByRole("heading", { name: "Live search" })).toBeInTheDocument();
    expect(screen.getByText(/Explicit, transient provider lookups/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Employer board lookup" })).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: /Keyword search — Careers Denmark \(MCP\)/ }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Nothing fetched yet/)).toBeInTheDocument();
    expect(screen.getByText(/Nothing searched yet/)).toBeInTheDocument();
    // The Copenhagen scope explanation is shown BEFORE submit.
    expect(screen.getByText(/requires a supported in-area workplace/)).toBeInTheDocument();
    expect(screen.getByText(/never implies\s+remote Denmark eligibility/)).toBeInTheDocument();
  });

  it("shows attribution, lookup time, expiry label and returned-vs-shown counts; accounting stays behind disclosure", async () => {
    const { calls } = await renderOnLive();
    const t0 = 1_800_000_000_000;
    const nowSpy = vi.spyOn(Date, "now").mockReturnValue(t0);
    try {
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
      expect(screen.getByRole("heading", { name: /Live results —/ })).toBeInTheDocument();
      expect(screen.getByText(/looked up 2026-12-04 12:00 UTC/)).toBeInTheDocument();
      // Absolute expiry label, armed at action initiation (t0 + 15 min).
      expect(
        screen.getByText(`expires ${formatDateTime(new Date(t0 + 15 * 60 * 1000).toISOString())}`),
      ).toBeInTheDocument();
      expect(screen.getByText(/Showing 1 of 1 returned/)).toBeInTheDocument();
      expect(screen.getByText(/transient, not saved/)).toBeInTheDocument();
      expect(screen.getByText(/one page only — not a complete traversal/)).toBeInTheDocument();
      // Detailed request accounting is behind a CLOSED disclosure.
      const summary = screen.getByText("Request accounting and response details");
      const details = summary.closest("details") as HTMLDetailsElement;
      expect(details.open).toBe(false);
      await userEvent.click(summary);
      expect(details.open).toBe(true);
      expect(screen.getByText(/charged to the shared request ledger/)).toBeInTheDocument();
      // The row reuses the retained catalog's row primitives.
      const row = screen.getByText("Senior Backend Engineer (live)").closest(".live-row") as HTMLElement;
      expect(row.className).toContain("job-row");
      expect(within(row).getByText("Veo")).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "Open original listing" })).toHaveAttribute(
        "href",
        "https://jobs.lever.co/veo/11111111-1111-4111-8111-111111111111",
      );
      expect(screen.getByRole("link", { name: "Apply on the source site" })).toHaveAttribute(
        "href",
        "https://jobs.lever.co/veo/11111111-1111-4111-8111-111111111111/apply",
      );
    } finally {
      nowSpy.mockRestore();
    }
    expect(liveCalls(calls).length).toBe(1);
  });

  it("expands a row inline by its result-set ordinal with zero provider requests; clear removes row and evidence together", async () => {
    const { calls } = await renderOnLive();
    await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
    const titleBtn = await screen.findByRole("button", { name: "Senior Backend Engineer (live)" });
    expect(titleBtn).toHaveAttribute("aria-expanded", "false");
    const callsBefore = calls.length;
    // keyboard expansion works too
    titleBtn.focus();
    await userEvent.keyboard("{Enter}");
    expect(titleBtn).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/Transient live row #0/)).toBeInTheDocument();
    expect(screen.getByText("Why ranked here (transient assessment)")).toBeInTheDocument();
    expect(screen.getAllByText(/Relevance · geography/).length).toBe(1);
    expect(screen.getAllByText(/local_area/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Denmark eligibility/).length).toBeGreaterThan(0);
    // No route change, no catalog detail request, no provider POST on expand.
    expect(calls.length).toBe(callsBefore);
    expect(calls.some((c) => c.startsWith("/jobs/"))).toBe(false);
    expect(liveCalls(calls).length).toBe(1);
    expect(window.location.search).toContain("dest=live");
    expect(window.location.search).not.toContain("job=");
    // Collapse, re-expand, then clear: row and derived evidence disappear together.
    await userEvent.click(titleBtn);
    expect(screen.queryByText(/Transient live row #0/)).not.toBeInTheDocument();
    await userEvent.click(titleBtn);
    expect(screen.getByText(/Transient live row #0/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Clear live results" }));
    await waitFor(() =>
      expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
    );
    expect(screen.queryByText(/Transient live row #0/)).not.toBeInTheDocument();
    expect(await screen.findByText(/Live results cleared — nothing is kept/)).toBeInTheDocument();
    expect(liveCalls(calls).length).toBe(1);
  });

  it("expires at exactly the absolute deadline and never renders a late response past it", async () => {
    await renderOnLive();
    const t0 = Date.now();
    let releaseHold: (() => void) | null = null;
    liveLookupScript = () => ({
      body: { ...LIVE_LOOKUP_OK, items: [{ ...LIVE_LOOKUP_OK.items[0], title: "Late live result" }] },
      hold: new Promise<void>((resolve) => {
        releaseHold = resolve;
      }),
    });
    const nowSpy = vi.spyOn(Date, "now").mockReturnValue(t0);
    try {
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      // The response is held; advance the clock past the armed deadline.
      nowSpy.mockReturnValue(t0 + 15 * 60 * 1000 + 1);
      releaseHold!();
      // The late response is never rendered (deadline armed at initiation).
      await waitFor(() => expect(screen.queryByText("Late live result")).not.toBeInTheDocument());
      expect(await screen.findByText(/expired after the 15-minute lifetime/)).toBeInTheDocument();
      // Exactly at the deadline on wake, visible results are cleared too.
      liveLookupScript = () => ({ body: LIVE_LOOKUP_OK });
      nowSpy.mockReturnValue(t0 + 1000);
      await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
      nowSpy.mockReturnValue(t0 + 1000 + 15 * 60 * 1000); // exactly the deadline
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await waitFor(() =>
        expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
      );
      expect(await screen.findByText(/expired after the 15-minute lifetime/)).toBeInTheDocument();
    } finally {
      nowSpy.mockRestore();
    }
  });

  it("offers broader Denmark on scoped empty results — prepares the form only, never auto-submits", async () => {
    const { calls, bodies } = await renderOnLive();
    liveSearchScript = () => ({
      body: {
        ...LIVE_SEARCH_OK,
        status: "filtered_empty",
        items: [],
        raw_rows: 2,
        filtered_count: 2,
        rows_returned: 0,
      },
    });
    await userEvent.type(screen.getByLabelText(/Job keywords/), "designer");
    await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
    expect(await screen.findByText(/none has an evidenced in-area workplace/)).toBeInTheDocument();
    // The scope copy covers unresolved locations and the aggregate filtered count.
    expect(screen.getAllByText(/unresolved locations/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/does not prove/).length).toBeGreaterThan(0);
    expect(searchCalls(calls).length).toBe(1);
    const prepare = screen.getByRole("button", { name: "Prepare a broader Denmark search" });
    await userEvent.click(prepare);
    // The form is prepared (area = broader Denmark) with NO new request.
    expect((screen.getByLabelText("Area") as HTMLSelectElement).value).toBe("denmark");
    expect(searchCalls(calls).length).toBe(1);
    expect(await screen.findByText(/Broader Denmark selected in the form/)).toBeInTheDocument();
    expect(window.location.search).not.toContain("designer");
    // An explicit submit dispatches exactly one more bounded search.
    liveSearchScript = () => ({ body: LIVE_SEARCH_OK });
    await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
    await waitFor(() => expect(searchCalls(calls).length).toBe(2));
    expect(JSON.parse(bodies.at(-1) ?? "{}")).toEqual({
      source: "careersdenmark",
      query: "designer",
      area: "denmark",
      pages: 1,
    });
    expect(await screen.findByText("Senior Platform Engineer (live search)")).toBeInTheDocument();
  });

  it("keeps partial/capped rows visible and says more may exist", async () => {
    const { calls } = await renderOnLive();
    liveSearchScript = () => ({
      body: {
        ...LIVE_SEARCH_OK,
        status: "partial",
        capped: true,
        later_page_failed: true,
        stop_reason: "page_failed",
        raw_rows: 5,
        rows_returned: 1,
        rejected_count: 2,
        duplicate_count: 1,
        filtered_count: 1,
      },
    });
    await userEvent.type(screen.getByLabelText(/Job keywords/), "engineer");
    await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
    expect(await screen.findByText("Senior Platform Engineer (live search)")).toBeInTheDocument();
    expect(screen.getByText(/Partial results:/)).toBeInTheDocument();
    expect(screen.getByText(/more may exist/)).toBeInTheDocument();
    expect(screen.getByText(/Showing 1 of 1 returned/)).toBeInTheDocument();
    // Scoped partial also offers the broader Denmark preparation.
    expect(
      screen.getByRole("button", { name: "Prepare a broader Denmark search" }),
    ).toBeInTheDocument();
    expect(searchCalls(calls).length).toBe(1);
  });

  it("distinguishes locally filtered rows from returned rows with zero extra requests", async () => {
    const { calls } = await renderOnLive();
    const rel = (ordinal: number) => ({
      rules_version: "m06a.8-2026-12-06",
      profile_version: 1,
      profile_source: "file",
      order: "relevance",
      scope: "live",
      sort_key: [0, 1, 0, 2, 0, 0, -ordinal],
      role_match: "core_family",
      suitability: "plausible",
      uncertainty: "medium",
      reasons: ["role core (title)"],
      unknowns: [],
      dimensions: [
        { dimension: "occupation", value: "software", rank: 0, evidence: [], unknown: false },
        { dimension: "geography", value: "local_outside", rank: 2, evidence: ["Berlin"], unknown: false },
      ],
    });
    liveLookupScript = () => ({
      body: {
        ...LIVE_LOOKUP_OK,
        rows_returned: 2,
        items: [
          {
            title: "Backend Developer (live, Berlin)",
            employer_label: "Veo",
            location_text: "Berlin",
            geography_text: "Berlin, DE",
            work_mode: "onsite",
            employment_type: "Full Time",
            listing_url: "https://jobs.lever.co/veo/11111111-1111-4111-8111-111111111111",
            apply_url: null,
            ordinal: 0,
            relevance: rel(0),
          },
          {
            title: "Platform Engineer (live, Hamburg)",
            employer_label: "Veo",
            location_text: "Hamburg",
            geography_text: "Hamburg, DE",
            work_mode: "onsite",
            employment_type: null,
            listing_url: null,
            apply_url: null,
            ordinal: 1,
            relevance: rel(1),
          },
        ],
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText("Backend Developer (live, Berlin)")).toBeInTheDocument();
    expect(screen.getByText(/Showing 2 of 2 returned/)).toBeInTheDocument();
    // Missing links render as plain text, not anchors.
    expect(screen.getAllByText(/Original listing: none recorded/).length).toBe(1);
    expect(screen.getAllByText(/Apply: no supported application link recorded/).length).toBe(2);
    const callsBefore = calls.length;
    await userEvent.click(screen.getByLabelText(/In my area/));
    // Both rows are outside the area: locally filtered-empty, distinct from a
    // server-side filtered_empty, and no request was sent.
    expect(
      screen.getByText(/Showing 0 of 2 returned \(2 hidden by the local area filter — no new request\)/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/All 2 returned rows are hidden by the local “In my area” filter/),
    ).toBeInTheDocument();
    expect(calls.length).toBe(callsBefore);
    expect(liveCalls(calls).length).toBe(1);
  });

  it("sends zero provider POSTs for typing, area/page changes, sorting, filtering, expanding, clearing and navigation", async () => {
    const { calls, bodies } = await renderOnLive();
    await userEvent.type(screen.getByLabelText(/Job keywords/), "python");
    await userEvent.selectOptions(screen.getByLabelText("Area"), "denmark");
    await userEvent.selectOptions(screen.getByLabelText("Area"), "copenhagen");
    await userEvent.selectOptions(screen.getByLabelText("Pages"), "2");
    await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
    expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
    const titleBtn = screen.getByRole("button", { name: "Senior Backend Engineer (live)" });
    await userEvent.click(titleBtn); // expand
    await userEvent.selectOptions(screen.getByLabelText("Live result order"), "relevance"); // sort
    await userEvent.click(screen.getByLabelText(/In my area/)); // filter
    await userEvent.click(titleBtn); // collapse
    await userEvent.click(screen.getByRole("button", { name: "Clear live results" }));
    await goTo("Browse");
    await goTo("Live search");
    await waitFor(() => expect(calls).toContain("/live/boards"));
    // Exactly one provider POST overall (the explicit lookup); no search POST.
    expect(searchCalls(calls).length).toBe(0);
    expect(liveCalls(calls).length).toBe(1);
    expect(bodies.length).toBe(1);
    expect(JSON.parse(bodies[0])).toEqual({ source: "lever-veo" });
  });

  it("keeps live queries, rows and assessments out of storage, the URL and history", async () => {
    const { calls } = await renderOnLive();
    await userEvent.type(screen.getByLabelText(/Job keywords/), "hemmelig søgeterm");
    await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
    const titleBtn = await screen.findByRole("button", { name: "Senior Platform Engineer (live search)" });
    await userEvent.click(titleBtn);
    expect(screen.getByText(/Transient live row #0/)).toBeInTheDocument();
    expect(window.location.search).not.toContain("hemmelig");
    await goTo("Browse");
    await goTo("Live search");
    await waitFor(() =>
      expect(screen.queryByText("Senior Platform Engineer (live search)")).not.toBeInTheDocument(),
    );
    const lsKeys = Object.keys(window.localStorage);
    expect(lsKeys.every((k) => k === "roleradar:appearance" || k === "roleradar:browse-order")).toBe(true);
    expect(Object.keys(window.sessionStorage)).toEqual([]);
    expect(window.location.search).not.toContain("hemmelig");
    expect(searchCalls(calls).length).toBe(1);
  });
});

describe("M05D Codex review resolutions (PR #23)", () => {
  function searchCalls(calls: string[]): string[] {
    return calls.filter((c) => c === "/live/search");
  }

  async function renderOnLive() {
    const mock = installMockApi();
    render(<App />);
    await findResultText("Engineer Role 25");
    await goTo("Live search");
    await waitFor(() => expect(mock.calls).toContain("/live/boards"));
    return mock;
  }

  it("shows a visible notice for rejection-only partial search outcomes; counters stay behind disclosure", async () => {
    const { calls } = await renderOnLive();
    // partial caused ONLY by rejected rows: no cap, no failed later page
    liveSearchScript = () => ({
      body: {
        ...LIVE_SEARCH_OK,
        status: "partial",
        capped: false,
        later_page_failed: false,
        stop_reason: "exhausted",
        raw_rows: 4,
        rows_returned: 1,
        rejected_count: 3,
        duplicate_count: 0,
        filtered_count: 0,
        items: LIVE_SEARCH_OK.items,
      },
    });
    await userEvent.type(screen.getByLabelText(/Job keywords/), "engineer");
    await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
    // The partial outcome is visible WITHOUT opening the disclosure…
    expect(
      await screen.findByText(/Partial results: some raw rows were rejected or filtered out during validation/),
    ).toBeInTheDocument();
    // …the valid rows are still shown, and "more may exist" is NOT claimed
    // (that wording is reserved for capped/incomplete responses).
    expect(screen.getByText("Senior Platform Engineer (live search)")).toBeInTheDocument();
    expect(screen.queryByText(/more may exist/)).not.toBeInTheDocument();
    // …and the detailed counters remain behind the closed disclosure.
    const details = screen
      .getByText("Request accounting and response details")
      .closest("details") as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(searchCalls(calls).length).toBe(1);
  });

  it("namespaces evidence panel IDs per result set so aria-controls stays unambiguous", async () => {
    await renderOnLive();
    // Both result sets visible at once: board lookup + keyword search.
    await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
    const lookupBtn = await screen.findByRole("button", { name: "Senior Backend Engineer (live)" });
    await userEvent.type(screen.getByLabelText(/Job keywords/), "x");
    await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
    const searchBtn = await screen.findByRole("button", { name: "Senior Platform Engineer (live search)" });
    // Expand ordinal 0 in BOTH result sets.
    await userEvent.click(lookupBtn);
    await userEvent.click(searchBtn);
    const panels = [...document.querySelectorAll('[id^="live-evidence-"]')];
    expect(panels.length).toBe(2);
    const ids = panels.map((el) => el.id);
    expect(new Set(ids).size).toBe(2); // unique across both result sets
    // Each row's aria-controls resolves to the panel inside ITS OWN result set.
    for (const btn of [lookupBtn, searchBtn]) {
      const controls = btn.getAttribute("aria-controls");
      expect(controls).toBeTruthy();
      const panel = document.getElementById(controls ?? "");
      expect(panel).not.toBeNull();
      expect(btn.closest(".live-results")?.contains(panel)).toBe(true);
    }
    expect(lookupBtn.getAttribute("aria-controls")).not.toBe(searchBtn.getAttribute("aria-controls"));
  });
});
