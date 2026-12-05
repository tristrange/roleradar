import { StrictMode } from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { jobsPath } from "./api";
import {
  ALL_JOBS,
  RELEVANCE_UNCERTAIN,
  RUNS,
  SOURCES,
  SUMMARY,
  jsonResponse,
  queryJobs,
} from "./test/fixtures";
import type { CatalogSummary } from "./types";

/** Mock fetch serving the synthetic catalog with backend-like filtering. */
function installMockApi(
  options: {
    failJobsOnce?: boolean;
    summary?: CatalogSummary;
    liveDisabled?: boolean;
    // M05A: answer the list-presentation detail with the 409
    // not-in-discovery-feed state until availability=inspect is requested.
    detail409?: boolean;
  } = {},
) {
  const calls: string[] = [];
  let jobsFailed = false;
  const summary = options.summary ?? SUMMARY;
  const bodies: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = String(input);
    calls.push(url);
    if (init?.body) bodies.push(String(init.body));
    if (url.startsWith("/catalog/summary")) return jsonResponse(summary);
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
      const found = ALL_JOBS.find((j) => j.id === id);
      const body = found
        ? url.includes("order=relevance")
          ? { ...found, relevance: found.relevance ?? RELEVANCE_UNCERTAIN }
          : { ...found, relevance: null }
        : null;
      return body ? jsonResponse(body) : jsonResponse({ detail: "unknown job id" }, 404);
    }
    if (url.startsWith("/jobs")) {
      if (options.failJobsOnce && !jobsFailed) {
        jobsFailed = true;
        throw new Error("network down");
      }
      const [path, qs] = url.split("?");
      void path;
      return jsonResponse(queryJobs(new URLSearchParams(qs ?? "")));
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
  return { calls, bodies, fetchMock };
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
  rules_version: "m06a.7-2026-12-05",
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

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  liveLookupCalls = 0;
  liveLookupScript = null;
  liveSearchCalls = 0;
  liveSearchScript = null;
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("App", () => {
  it("renders the catalog summary, job list and pagination from the API", async () => {
    installMockApi();
    render(<App />);
    expect(await screen.findByText("25 vacancies")).toBeInTheDocument();
    expect(screen.getByText(/25 source occurrences/)).toBeInTheDocument();
    // Summary chip and the source filter option both carry the source count.
    expect(screen.getAllByText("Freehire (25)").length).toBeGreaterThan(0);
    // M05A: the summary chips are visibly labelled as catalog-wide unfiltered
    // inventory with their availability scope — never as filtered-list counts.
    expect(screen.getByText(/Catalog-wide inventory — unfiltered/)).toBeInTheDocument();
    // First page shows PAGE_SIZE rows with the newest id first.
    expect(await screen.findByText("Engineer Role 25")).toBeInTheDocument();
    expect(screen.queryByText("Backend Engineer")).not.toBeInTheDocument(); // id 1 is on page 2
    expect(screen.getByText(/Page 1 of 2 · 25 total/)).toBeInTheDocument();
  });

  it("switches to the Local view (view=local) and hides non-area rows", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    await userEvent.click(screen.getByRole("button", { name: "Local" }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=local"));
    expect(await screen.findByText("Backend Engineer")).toBeInTheDocument();
    expect(screen.getByText("Data Engineer")).toBeInTheDocument();
    expect(screen.queryByText("Platform Engineer")).not.toBeInTheDocument(); // Berlin onsite
    expect(screen.queryByText("Remote Python Developer")).not.toBeInTheDocument(); // remote
    // M05A: the list count comes from the active query's /jobs.total only
    // ("12 in view"); the area note explains the scope and labels the
    // catalog-wide totals as unfiltered — never as counts of this list.
    expect(screen.getByText("12 in view")).toBeInTheDocument();
    expect(screen.getByText(/Catalog-wide, unfiltered normal-discovery totals/)).toBeInTheDocument();
    expect(screen.getByText(/3 in-area/)).toBeInTheDocument();
    expect(screen.getByText(/1 with unknown work mode/)).toBeInTheDocument();
    expect(screen.getByText(/outside the area/)).toBeInTheDocument();
    expect(screen.getByText(/without workplace evidence/)).toBeInTheDocument();
    expect(screen.queryByText(/in-area roles shown here/)).not.toBeInTheDocument();
  });

  it("switches to the Remote view and marks eligibility as unverified", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    await userEvent.click(screen.getByRole("button", { name: "Remote" }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=remote"));
    expect(await screen.findByText("Remote Python Developer")).toBeInTheDocument();
    expect(screen.queryByText("Backend Engineer")).not.toBeInTheDocument();
    expect(screen.getAllByText("Denmark eligibility unverified").length).toBeGreaterThan(0);
  });

  it("toggles inspection mode (availability=inspect) independent of the view", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    // The closed row is not in the normal discovery feed.
    expect(screen.queryByText("Closed Platform Role")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: /Inspect unavailable/i }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("availability=inspect"));
    expect(await screen.findByText("Closed Platform Role")).toBeInTheDocument();
    expect(screen.getByText("listing closed")).toBeInTheDocument();
    expect(screen.getByText(/Inspection mode: 26 retained entries/)).toBeInTheDocument();
    // Toggling back returns to the discovery feed.
    await userEvent.click(screen.getByRole("checkbox", { name: /Inspect unavailable/i }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("availability=inspect"));
    await waitFor(() =>
      expect(screen.queryByText("Closed Platform Role")).not.toBeInTheDocument(),
    );
  });

  it("debounces the search box into a q filter", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    const input = screen.getByLabelText("Search text");
    await userEvent.type(input, "python");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=python"));
    expect(await screen.findByText("Remote Python Developer")).toBeInTheDocument();
    expect(screen.queryByText("Engineer Role 25")).not.toBeInTheDocument();
  });

  it("syncs the search input with browser back navigation", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    const input = screen.getByLabelText("Search text") as HTMLInputElement;
    await userEvent.type(input, "python");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=python"));
    expect(window.location.search).toContain("q=python");
    // Browser Back: the URL loses q, and the input must follow the URL.
    window.history.back();
    await waitFor(() => expect(window.location.search).not.toContain("q="));
    await waitFor(() => expect(input.value).toBe(""));
    // The applied filter follows the URL, not the stale input text.
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("q=python"));
  });

  it("paginates with offset and reports totals consistently", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("offset=20"));
    expect(await screen.findByText(/Page 2 of 2 · 25 total/)).toBeInTheDocument();
    expect(screen.getByText("Backend Engineer")).toBeInTheDocument(); // id 1 on page 2
    expect(screen.queryByText("Engineer Role 25")).not.toBeInTheDocument();
  });

  it("opens the job detail with attribution links and timestamps", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    const title = await screen.findByRole("button", { name: "Backend Engineer" });
    await userEvent.click(title);
    // M05A: the detail opened from a list row requests presentation=list.
    await waitFor(() => expect(calls).toContain("/jobs/1?presentation=list"));
    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toContain("Example ApS");
    expect(dialog.textContent).toContain("Hybrid");
    // Raw geography evidence appears at both job and occurrence level.
    expect(within(dialog).getAllByText("Copenhagen, dk, eu").length).toBe(2);
    expect(within(dialog).getByText("Denmark eligibility unverified")).toBeInTheDocument();
    const listing = within(dialog).getByRole("link", { name: "Original listing" });
    expect(listing).toHaveAttribute("href", "https://ats.example.com/jobs/001");
    const apply = within(dialog).getByRole("link", { name: "Apply" });
    expect(apply).toHaveAttribute("href", "https://freehire.example/go/fh-1");
    // Provider attribution links to the source site.
    expect(within(dialog).getByRole("link", { name: "Freehire" })).toHaveAttribute(
      "href",
      "https://freehire.example",
    );
    // Published appears at job and occurrence level; the discovered
    // (last observed) timestamp is the distinct RoleRadar observation time.
    expect(within(dialog).getAllByText(/2026-12-01 10:00 UTC/).length).toBe(2);
    expect(within(dialog).getByText(/2026-12-02 11:00 UTC/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Close detail" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("shows an error state with retry when the API fails", async () => {
    installMockApi({ failJobsOnce: true });
    render(<App />);
    expect(await screen.findByRole("alert")).toHaveTextContent("network down");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("25 vacancies")).toBeInTheDocument();
    expect(await screen.findByText("Engineer Role 25")).toBeInTheDocument();
  });

  it("shows an empty state when no vacancies match the filters", async () => {
    installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    await userEvent.type(screen.getByLabelText("Search text"), "zzz-no-match");
    expect(await screen.findByText("No vacancies match the current filters.")).toBeInTheDocument();
  });

  it("shows the first discovery timestamp (not last observed) under Discovered", async () => {
    installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    await userEvent.click(screen.getByRole("button", { name: /Next/ })); // page 2 has id 1
    const title = await screen.findByRole("button", { name: "Backend Engineer" });
    const row = title.closest("tr") as HTMLElement;
    const discovered = within(row).getByText(/2026-12-01 12:00 UTC/); // first_observed_at
    expect(discovered).toBeInTheDocument();
    // last_observed_at (2026-12-02 11:00) must not be what the Discovered column shows.
    const discoveredCell = row.querySelector('[data-label="Discovered"]') as HTMLElement;
    expect(discoveredCell.textContent).toContain("2026-12-01 12:00 UTC");
    expect(discoveredCell.textContent).not.toContain("2026-12-02 11:00 UTC");
  });

  it("labels out-of-area locations and genuinely unresolved locations distinctly", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    // Berlin onsite row: location evidence exists but is outside the area.
    await userEvent.type(screen.getByLabelText("Search text"), "platform");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=platform"));
    expect(await screen.findByText("Berlin, Germany")).toBeInTheDocument();
    expect(screen.getByText("outside area")).toBeInTheDocument();
    // Null-location row: honestly labeled "unresolved", no outside-area badge.
    await userEvent.clear(screen.getByLabelText("Search text"));
    await userEvent.type(screen.getByLabelText("Search text"), "mystery");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=mystery"));
    expect(await screen.findByText("unresolved")).toBeInTheDocument();
    expect(screen.queryByText("outside area")).not.toBeInTheDocument();
  });

  it("M05A: uses only the active query total for filtered and empty views", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    // Filtered local list: the tab count is the active /jobs.total.
    await userEvent.click(screen.getByRole("button", { name: "Local" }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=local"));
    expect(await screen.findByText("12 in view")).toBeInTheDocument();
    // Zero matches: the count is 0 from the same active query, and no global
    // or previous population count is presented as current.
    await userEvent.type(screen.getByLabelText("Search text"), "zzz-no-match");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=zzz-no-match"));
    expect(await screen.findByText("0 in view")).toBeInTheDocument();
    expect(await screen.findByText("No vacancies match the current filters.")).toBeInTheDocument();
    // The area note still labels its catalog-wide numbers as unfiltered.
    expect(screen.getByText(/not this filtered list/)).toBeInTheDocument();
    // Inspection mode counts retained entries from its own /jobs.total (back
    // in the unfiltered All view: 25 discoverable + 1 retained = 26).
    await userEvent.clear(screen.getByLabelText("Search text"));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("q=zzz"));
    await userEvent.click(screen.getByRole("button", { name: "All" }));
    await userEvent.click(screen.getByRole("checkbox", { name: /Inspect unavailable/i }));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("availability=inspect"));
    expect(await screen.findByText(/26 retained entries/)).toBeInTheDocument();
  });

  it("M05A: requests the scoped detail (presentation=list with order) and shows the server workplace verdict", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    await userEvent.selectOptions(screen.getByLabelText("Order"), "relevance");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
    await userEvent.click(await screen.findByRole("button", { name: "Backend Engineer" }));
    // The detail carries the originating order AND the list presentation.
    await waitFor(() =>
      expect(calls).toContain("/jobs/1?order=relevance&presentation=list"),
    );
    const dialog = await screen.findByRole("dialog");
    // The workplace verdict comes from the backend, not a frontend text guess.
    expect(within(dialog).getByText(/in area \(Copenhagen\)/)).toBeInTheDocument();
    expect(within(dialog).getByText(/via location_text, source freehire/)).toBeInTheDocument();
  });

  it("M05A: a list row that no longer qualifies shows the 409 state with a retained-inspection action", async () => {
    const { calls } = installMockApi({ detail409: true });
    render(<App />);
    await screen.findByText("25 vacancies");
    await userEvent.click(screen.getByRole("button", { name: /Next/ })); // id 1 is on page 2
    await userEvent.click(await screen.findByRole("button", { name: "Backend Engineer" }));
    await waitFor(() => expect(calls).toContain("/jobs/1?presentation=list"));
    const dialog = await screen.findByRole("dialog");
    expect(
      await within(dialog).findByText(/not in the current discovery feed/),
    ).toBeInTheDocument();
    const openInspect = within(dialog).getByRole("button", {
      name: /Open retained inspection/,
    });
    await userEvent.click(openInspect);
    // The originating availability scope is carried through: the UI switches
    // to inspection and refetches the detail in that scope.
    await waitFor(() => expect(window.location.search).toContain("inspect=1"));
    await waitFor(() =>
      expect(calls).toContain("/jobs/1?availability=inspect&presentation=list"),
    );
    const dialogAfter = await screen.findByRole("dialog");
    expect(await within(dialogAfter).findByText(/Example ApS/)).toBeInTheDocument();
  });

  it("enforces the API search length limit in the input and the pushed q", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    const input = screen.getByLabelText("Search text") as HTMLInputElement;
    await userEvent.type(input, "x".repeat(120));
    expect(input.value.length).toBeLessThanOrEqual(100); // maxLength enforced
    await waitFor(() => expect(jobsCalls(calls).length).toBeGreaterThan(1));
    const lastQ = new URLSearchParams(jobsCalls(calls).at(-1)!.split("?")[1]).get("q") ?? "";
    expect(lastQ.length).toBeLessThanOrEqual(100);
    expect(lastQ).toBe("x".repeat(100));
  });

  it("notes in the Remote view how many vacancies explicit restrictions exclude", async () => {
    const summary: CatalogSummary = {
      ...SUMMARY,
      by_eligibility: { eligible: 2, ineligible: 3, unknown: 20 },
    };
    installMockApi({ summary });
    render(<App />);
    await screen.findByText("25 vacancies");
    await userEvent.click(screen.getByRole("button", { name: "Remote" }));
    await waitFor(() => expect(window.location.search).toContain("view=remote"));
    expect(
      await screen.findByText(/Catalog-wide \(unfiltered inventory\): 3 vacancies classified not Denmark-eligible .* All view/),
    ).toBeInTheDocument();
  });

  it("pushes exactly one history entry per update even under StrictMode", async () => {
    installMockApi();
    render(
      <StrictMode>
        <App />
      </StrictMode>,
    );
    await screen.findByText("25 vacancies");
    const before = window.history.length;
    await userEvent.click(screen.getByRole("button", { name: "Local" }));
    await waitFor(() => expect(window.location.search).toContain("view=local"));
    // A side effect inside a state updater would run twice in StrictMode and
    // push two entries; it must push exactly one.
    expect(window.history.length).toBe(before + 1);
  });

  it("renders the recent ingestion runs panel", async () => {
    installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    const summaryEl = screen.getByText(/Recent ingestion runs/);
    await userEvent.click(summaryEl);
    // "denmark" also appears in the (closed) source health panel, so assert
    // presence rather than uniqueness.
    expect((await screen.findAllByText("denmark")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("completed").length).toBeGreaterThan(0);
  });

  describe("M06A relevance ordering", () => {
    it("keeps newest-first by default (no order parameter sent)", async () => {
      const { calls } = installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      expect(await screen.findByText("Engineer Role 25")).toBeInTheDocument();
      expect(jobsCalls(calls).every((c) => !c.includes("order="))).toBe(true);
      // No relevance explanations are rendered in the default order.
      expect(screen.queryByText("strong")).not.toBeInTheDocument();
    });

    it("switches to opt-in relevance ordering (order=relevance) and renders compact explanations", async () => {
      const { calls } = installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await userEvent.selectOptions(screen.getByLabelText("Order"), "relevance");
      await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
      expect(window.location.search).toContain("order=relevance");
      // The strong synthetic row (id 1) now leads the list even though it is
      // not the newest id, and its compact explanation is visible.
      expect(await screen.findByText("Backend Engineer")).toBeInTheDocument();
      // M06A.1: the list line prefers the occupational role-match label plus
      // short evidence over the overall suitability badge (which stays in
      // the tooltip/detail).
      expect(screen.getByText("preferred role family")).toBeInTheDocument();
      expect(screen.getByText(/role software \(title "Backend Engineer"\)/)).toBeInTheDocument();
      expect(screen.getByText(/geography local_area/)).toBeInTheDocument();
      // Rows without a supported match show the unknown role-match label.
      expect(screen.getAllByText("role unknown").length).toBeGreaterThan(0);
      expect(screen.getAllByText(/role unknown \(no supported title signal\)/).length).toBeGreaterThan(0);
      // Switching back restores newest-first and drops the explanations.
      await userEvent.selectOptions(screen.getByLabelText("Order"), "newest");
      await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("order="));
      expect(await screen.findByText("Engineer Role 25")).toBeInTheDocument();
      await waitFor(() => expect(screen.queryByText("preferred role family")).not.toBeInTheDocument());
    });

    it("passes order=relevance to the detail fetch and shows the full explanation", async () => {
      const { calls } = installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await userEvent.selectOptions(screen.getByLabelText("Order"), "relevance");
      await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
      await userEvent.click(await screen.findByRole("button", { name: "Backend Engineer" }));
      await waitFor(() => expect(calls).toContain("/jobs/1?order=relevance&presentation=list"));
      const dialog = await screen.findByRole("dialog");
      expect(within(dialog).getByText("Relevance · occupation")).toBeInTheDocument();
      expect(within(dialog).getByText(/software/)).toBeInTheDocument();
      expect(within(dialog).getByText("Relevance · unknowns")).toBeInTheDocument();
      expect(within(dialog).getByText(/seniority, technical/)).toBeInTheDocument();
      expect(within(dialog).getByText(/read-time, not saved/)).toBeInTheDocument();
    });
  });
});

describe("jobsPath", () => {
  it("builds the query string and omits empty filters", () => {
    expect(
      jobsPath({ view: "all", q: "  ", source: "", workMode: "", limit: 20, offset: 0, availability: "discoverable", order: "newest" }),
    ).toBe("/jobs?limit=20&offset=0");
    expect(
      jobsPath({ view: "local", q: "backend engineer", source: "freehire", workMode: "", limit: 20, offset: 40, availability: "discoverable", order: "newest" }),
    ).toBe("/jobs?view=local&q=backend+engineer&source=freehire&limit=20&offset=40");
    expect(
      jobsPath({ view: "all", q: "x", source: "", workMode: "remote", limit: 20, offset: 0, availability: "discoverable", order: "newest" }),
    ).toBe("/jobs?q=x&work_mode=remote&limit=20&offset=0");
    // Inspection mode is an explicit availability parameter, independent of view.
    expect(
      jobsPath({ view: "all", q: "", source: "", workMode: "", limit: 20, offset: 0, availability: "inspect", order: "newest" }),
    ).toBe("/jobs?availability=inspect&limit=20&offset=0");
    // M06A: relevance ordering is an explicit order parameter, omitted by default.
    expect(
      jobsPath({ view: "all", q: "", source: "", workMode: "", limit: 20, offset: 0, availability: "discoverable", order: "relevance" }),
    ).toBe("/jobs?order=relevance&limit=20&offset=0");
  });
});

describe("SourcesPanel", () => {
  it("renders source health: state, last run, freshness, next eligible, removals", async () => {
    installMockApi();
    render(<App />);
    await screen.findByText("25 vacancies");
    await userEvent.click(await screen.findByText(/Source health/));
    // Enabled source with a recorded run.
    expect((await screen.findAllByText("Freehire")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("enabled").length).toBeGreaterThan(0);
    expect(screen.getByText(/completed · 2026-12-02 22:00 UTC/)).toBeInTheDocument();
    expect(screen.getByText("12.0h ago")).toBeInTheDocument();
    expect(screen.getByText("2026-12-02 23:00 UTC")).toBeInTheDocument(); // next eligible
    // Never-run source: nulls and "now".
    expect(screen.getByText("Himalayas")).toBeInTheDocument();
    expect(screen.getAllByText("never run").length).toBe(2); // himalayas + careersdenmark
    expect(screen.getAllByText("never observed").length).toBe(2);
    // Retention removals are visible.
    expect(screen.getByText("3")).toBeInTheDocument(); // retention removals (himalayas)
    expect(screen.getByText(/expiry purge/)).toBeInTheDocument();
    // Disabled (lookup-only) source shows its state and makes clear it is off.
    expect(screen.getByText("Careers Denmark (MCP)")).toBeInTheDocument();
    expect(screen.getAllByText("disabled").length).toBe(1);
    expect(screen.getByText("n/a (disabled)")).toBeInTheDocument();
  });

  it("shows a day-precision publication stamp as a date, not a midnight instant", async () => {
    installMockApi();
    // Job id 4 ("Data Engineer") is on page 2 of the default view; filter to it.
    window.history.replaceState(null, "", "/?q=Data%20Engineer");
    render(<App />);
    // The day-precision source stamp renders as a date with an explicit
    // precision marker, never as a bare midnight UTC instant.
    expect(await screen.findByText(/2026-11-30 \(day precision\)/)).toBeInTheDocument();
    expect(screen.queryByText("2026-11-30 00:00 UTC")).not.toBeInTheDocument();
  });

  describe("M04E live lookup", () => {
    function liveCalls(calls: string[]): string[] {
      return calls.filter((c) => c.startsWith("/live/lookup"));
    }

    it("never dispatches a live request on page load or filter changes", async () => {
      const { calls } = installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      // board list is read (read-only), but no lookup is dispatched
      await waitFor(() => expect(calls).toContain("/live/boards"));
      await userEvent.click(screen.getByRole("button", { name: "Local" }));
      await userEvent.type(screen.getByLabelText("Search text"), "python");
      await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=python"));
      expect(liveCalls(calls)).toEqual([]);
    });

    it("renders one explicit button per allowlisted board and dispatches one POST per click", async () => {
      const { calls, bodies } = installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      const veo = await screen.findByRole("button", { name: /Look up Lever — Veo now/ });
      const inpay = screen.getByRole("button", { name: /Look up Lever — Inpay now/ });
      expect(veo).toBeInTheDocument();
      expect(inpay).toBeInTheDocument();
      // the saved catalog is labelled as the persisted view
      expect(screen.getByText(/Local catalog — saved in your database/)).toBeInTheDocument();
      await userEvent.click(veo);
      await waitFor(() => expect(liveCalls(calls).length).toBe(1));
      expect(JSON.parse(bodies[0])).toEqual({ source: "lever-veo" });
      // transient results: attribution, lookup time, title, workplace, mode,
      // commitment and the original validated links
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
      expect(screen.getByText(/looked up 2026-12-04 12:00 UTC/)).toBeInTheDocument();
      expect(screen.getByText(/transient, not saved/)).toBeInTheDocument();
      const liveItem = screen.getByText("Senior Backend Engineer (live)").closest(".live-item") as HTMLElement;
      expect(within(liveItem).getByText(/Copenhagen/)).toBeInTheDocument();
      expect(within(liveItem).getByText("Hybrid")).toBeInTheDocument();
      expect(within(liveItem).getByText("Full Time")).toBeInTheDocument();
      const listing = screen.getByRole("link", { name: "Original listing" });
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
      // the saved catalog list is still rendered below, unchanged
      expect(screen.getByText("Engineer Role 25")).toBeInTheDocument();
    });

    it("M06A.1: sorts and filters live rows in place (returned/relevance, in-my-area) with zero extra calls", async () => {
      const { calls } = installMockApi();
      const rel = (sortKey: number[], geoValue: string, geoRank: number) => ({
        rules_version: "m06a.7-2026-12-05",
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
      render(<App />);
      await screen.findByText("25 vacancies");
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Backend Developer (live, Berlin)")).toBeInTheDocument();
      // Returned order by default; the controls are offered because rows are ranked.
      const orderSelect = screen.getByLabelText("Live result order");
      expect(orderSelect).toHaveValue("returned");
      const titles = () =>
        screen.getAllByRole("listitem").map((li) => li.querySelector(".live-title")?.textContent);
      expect(titles()).toEqual([
        "Backend Developer (live, Berlin)",
        "Junior AI Engineer (live, Copenhagen)",
        "Data Entry Clerk (live)",
      ]);
      // Switch to relevance IN PLACE: no new provider or catalog calls.
      const callsBefore = calls.length;
      await userEvent.selectOptions(orderSelect, "relevance");
      expect(titles()).toEqual([
        "Junior AI Engineer (live, Copenhagen)",
        "Backend Developer (live, Berlin)",
        "Data Entry Clerk (live)",
      ]);
      expect(calls.length).toBe(callsBefore); // zero extra calls of any kind
      // "In my area" filters the in-memory rows (Berlin row drops out).
      await userEvent.click(screen.getByLabelText(/In my area/));
      expect(titles()).toEqual(["Junior AI Engineer (live, Copenhagen)", "Data Entry Clerk (live)"]);
      expect(screen.getByText(/2 shown of 3 returned/)).toBeInTheDocument();
      expect(calls.length).toBe(callsBefore);
      expect(calls.filter((c) => c.startsWith("/live/lookup")).length).toBe(1);
      expect(jobsCalls(calls).length).toBeGreaterThan(0); // catalog calls only from initial load
      // Back to returned order restores the original sequence, still in place.
      await userEvent.selectOptions(orderSelect, "returned");
      await userEvent.click(screen.getByLabelText(/In my area/));
      expect(titles()).toEqual([
        "Backend Developer (live, Berlin)",
        "Junior AI Engineer (live, Copenhagen)",
        "Data Entry Clerk (live)",
      ]);
      expect(calls.length).toBe(callsBefore);
      // Each ranked row carries its transient explanation line.
      expect(screen.getAllByText("preferred role family").length).toBe(3);
    });

    it("shows cooldown distinctly and sends no further request for it", async () => {
      const { calls } = installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      liveLookupScript = (call) =>
        call === 1
          ? { body: LIVE_LOOKUP_OK }
          : {
              body: {
                ...LIVE_LOOKUP_OK,
                status: "cooldown",
                items: [],
                rows_returned: 0,
                retry_after_seconds: 27,
                dispatched: false,
              },
            };
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Inpay now/ }));
      expect(await screen.findByText(/Cooling down/)).toBeInTheDocument();
      expect(screen.getByText(/27s more/)).toBeInTheDocument();
      expect(screen.getByText(/No request was sent/)).toBeInTheDocument();
      expect(liveCalls(calls).length).toBe(2); // the cooldown itself was a click; nothing more
    });

    it("shows failure and empty states distinctly", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      liveLookupScript = (call) =>
        call === 1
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
      expect(await screen.findByText(/Lookup failed \(throttled/)).toBeInTheDocument();
      expect(screen.getByText(/retry after about 120s/)).toBeInTheDocument();
      // a dispatched failure is accounted for, not refused
      expect(screen.getByText(/accounted for \(charged to the request ledger/)).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(
        await screen.findByText("The source returned no postings on this page."),
      ).toBeInTheDocument();
    });

    it("shows a refused (zero-dispatch) failure distinctly from a dispatched one", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      liveLookupScript = () => ({
        body: {
          ...LIVE_LOOKUP_OK,
          status: "error",
          items: [],
          rows_returned: 0,
          error_kind: "accounting_unavailable",
          dispatched: false,
        },
      });
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText(/Lookup refused before any request \(accounting_unavailable/)).toBeInTheDocument();
      expect(screen.getByText(/Nothing was sent or charged/)).toBeInTheDocument();
      expect(screen.queryByText(/accounted for \(charged to the request ledger/)).not.toBeInTheDocument();
    });

    it("shows a refused (non-allowlisted) lookup as an error without keeping results", async () => {
      const { calls, bodies } = installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      liveLookupScript = () => ({
        body: { detail: "source 'lever-seb' is not on the reviewed live lookup allowlist" },
        status: 403,
      });
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByRole("alert")).toHaveTextContent("403");
      expect(screen.getByText(/Nothing was kept/)).toBeInTheDocument();
      expect(liveCalls(calls).length).toBe(1);
      expect(JSON.parse(bodies[0])).toEqual({ source: "lever-veo" });
    });

    it("clears transient results on explicit clear and on navigation", async () => {
      const { calls } = installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
      // explicit clear
      await userEvent.click(screen.getByRole("button", { name: "Clear live results" }));
      await waitFor(() =>
        expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
      );
      // a superseding lookup replaces the previous result
      await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
      // in-app navigation (view tab -> pushState) clears the transient view
      await userEvent.click(screen.getByRole("button", { name: "Local" }));
      await waitFor(() =>
        expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
      );
      // history traversal (popstate) clears it as well
      await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
      window.history.pushState(null, "", "/?view=all");
      window.dispatchEvent(new PopStateEvent("popstate"));
      await waitFor(() =>
        expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
      );
      expect(liveCalls(calls).length).toBe(3); // navigation itself sent no request
    });

    it("hides the panel without an error when the live-lookup surface is disabled (404)", async () => {
      const { calls } = installMockApi({ liveDisabled: true });
      render(<App />);
      await screen.findByText("25 vacancies");
      await waitFor(() => expect(calls).toContain("/live/boards"));
      // no panel, no error: a disabled capability is a normal state
      expect(screen.queryByText("Live lookup")).not.toBeInTheDocument();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(liveCalls(calls)).toEqual([]);
    });

    it("clears the previous result set immediately when a superseding lookup starts", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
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
      // start a superseding lookup whose response is still in flight
      await userEvent.click(screen.getByRole("button", { name: /Look up Lever — Inpay now/ }));
      // the previous result set is cleared IMMEDIATELY, while the new
      // lookup is still running (late-response guards still apply)
      expect(screen.queryByText("First live result")).not.toBeInTheDocument();
      expect(screen.getByRole("status")).toHaveTextContent(/Fetching one page from lever-inpay-2/);
      releaseHold!();
      expect(await screen.findByText("Second live result")).toBeInTheDocument();
      expect(screen.queryByText("First live result")).not.toBeInTheDocument();
    });

    it("expires results at the absolute 15-minute deadline on wake, even if timers were suspended", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
      // simulate browser suspension / Mac sleep: wall clock moves past the
      // deadline while no timer fires
      const t0 = Date.now();
      const nowSpy = vi.spyOn(Date, "now").mockReturnValue(t0 + 16 * 60 * 1000);
      try {
        // wake: the page becomes visible again -> expired results are cleared
        act(() => {
          document.dispatchEvent(new Event("visibilitychange"));
        });
        await waitFor(() =>
          expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
        );
        // a back/forward-cache restore must not bring expired results back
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

    it("expires results at the absolute deadline on BFCache restore (pageshow) after sleep", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
      const t0 = Date.now();
      const nowSpy = vi.spyOn(Date, "now").mockReturnValue(t0 + 15 * 60 * 1000 + 1);
      try {
        const pageshow =
          typeof PageTransitionEvent === "function"
            ? new PageTransitionEvent("pageshow", { persisted: true })
            : new Event("pageshow");
        act(() => {
          window.dispatchEvent(pageshow);
        });
        await waitFor(() =>
          expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument(),
        );
        // still gone after any later event or re-render: no reappearance
        act(() => {
          document.dispatchEvent(new Event("visibilitychange"));
          window.dispatchEvent(new Event("pageshow"));
        });
        expect(screen.queryByText("Senior Backend Engineer (live)")).not.toBeInTheDocument();
      } finally {
        nowSpy.mockRestore();
      }
    });

    it("does not clear results before the absolute deadline on restore/wake events", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await userEvent.click(await screen.findByRole("button", { name: /Look up Lever — Veo now/ }));
      expect(await screen.findByText("Senior Backend Engineer (live)")).toBeInTheDocument();
      const t0 = Date.now();
      const nowSpy = vi.spyOn(Date, "now").mockReturnValue(t0 + 14 * 60 * 1000); // 14 min < 15 min
      try {
        act(() => {
          window.dispatchEvent(new Event("pageshow"));
          document.dispatchEvent(new Event("visibilitychange"));
        });
        expect(screen.getByText("Senior Backend Engineer (live)")).toBeInTheDocument();
      } finally {
        nowSpy.mockRestore();
      }
    });
  });

  describe("M04F Careers Denmark live search", () => {
    function searchCalls(calls: string[]): string[] {
      return calls.filter((c) => c === "/live/search"); // POST only, not the -sources list read
    }

    it("renders the search form and never dispatches a search on load or filter changes", async () => {
      const { calls } = installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await waitFor(() => expect(calls).toContain("/live/search-sources"));
      expect(screen.getByLabelText(/Job keywords/)).toBeInTheDocument();
      expect(screen.getByLabelText("Area")).toBeInTheDocument();
      expect(screen.getByLabelText("Pages")).toBeInTheDocument();
      expect(screen.getByText(/sent to Careers Denmark \(MCP\) only when you press Search/)).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Local" }));
      await userEvent.type(screen.getByLabelText("Search text"), "python");
      await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=python"));
      expect(searchCalls(calls)).toEqual([]); // typing in the catalog filter never searches live
      // the query term is not pushed into the URL
      expect(window.location.search).not.toContain("live");
    });

    it("sends the query/area/pages only in the search POST body on Search and renders transient results", async () => {
      const { calls, bodies } = installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await screen.findByLabelText(/Job keywords/);
      await userEvent.type(screen.getByLabelText(/Job keywords/), "software engineer");
      await userEvent.selectOptions(screen.getByLabelText("Area"), "denmark");
      await userEvent.selectOptions(screen.getByLabelText("Pages"), "2");
      await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
      await waitFor(() => expect(searchCalls(calls).length).toBe(1));
      const body = JSON.parse(bodies.at(-1) ?? "{}");
      expect(body).toEqual({ source: "careersdenmark", query: "software engineer", area: "denmark", pages: 2 });
      // the query never enters the URL
      expect(window.location.search).toBe("");
      // transient results: attribution, upstream source credit, accounting
      expect(await screen.findByText("Senior Platform Engineer (live search)")).toBeInTheDocument();
      expect(screen.getByText(/via Synthetic ATS/)).toBeInTheDocument();
      const searchItem = screen
        .getByText("Senior Platform Engineer (live search)")
        .closest(".live-item") as HTMLElement;
      expect(within(searchItem).getByText("Copenhagen area")).toBeInTheDocument();
      expect(screen.getByText(/looked up 2026-12-04 12:00 UTC/)).toBeInTheDocument();
      expect(screen.getByText(/1 shown of 1 returned of 1 raw/)).toBeInTheDocument();
      expect(screen.getByText(/3 accounted attempts, 1 tool call, 3 HTTP requests/)).toBeInTheDocument();
      expect(screen.getByText(/transient, not saved/)).toBeInTheDocument();
      expect(screen.getByText(/posted 2026-12-01 \(upstream\)/)).toBeInTheDocument();
      const link = screen.getByRole("link", { name: "Original listing" });
      expect(link).toHaveAttribute("href", "https://employer.example/jobs/1");
      // the saved catalog is still the persisted view below
      expect(screen.getByText(/Local catalog — saved in your database/)).toBeInTheDocument();
    });

    it("shows the distinct search outcomes", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await screen.findByLabelText(/Job keywords/);
      const cases: Array<[Record<string, unknown>, RegExp]> = [
        [{ status: "empty", items: [], raw_rows: 0, rows_returned: 0 }, /zero postings for this search/],
        [{ status: "all_rejected", items: [], raw_rows: 4, rejected_count: 4, rows_returned: 0 }, /every row was rejected/],
        [{ status: "filtered_empty", items: [], raw_rows: 2, filtered_count: 2, rows_returned: 0 }, /none match the selected area/],
        [{ status: "cooldown", items: [], retry_after_seconds: 30, dispatched: false, accounted_attempts: 0 }, /Cooling down/],
      ];
      for (const [patch, expected] of cases) {
        liveSearchScript = () => ({ body: { ...LIVE_SEARCH_OK, ...patch } });
        await userEvent.type(screen.getByLabelText(/Job keywords/), "x");
        await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
        expect(await screen.findByText(expected)).toBeInTheDocument();
        // clear between cases
        await userEvent.click(screen.getByRole("button", { name: "Clear live results" }));
        await waitFor(() => expect(screen.queryByText(expected)).not.toBeInTheDocument());
        await userEvent.clear(screen.getByLabelText(/Job keywords/));
      }
    });

    it("re-enables Search when navigation clears an in-flight search", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await screen.findByLabelText(/Job keywords/);
      let releaseHold: (() => void) | null = null;
      liveSearchScript = () => ({
        body: LIVE_SEARCH_OK,
        hold: new Promise<void>((resolve) => {
          releaseHold = resolve;
        }),
      });
      await userEvent.type(screen.getByLabelText(/Job keywords/), "x");
      const button = screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ });
      await userEvent.click(button);
      // while the search is pending the button is disabled (busy)
      await waitFor(() => expect(button).toBeDisabled());
      // navigate while the search is still in flight: the clear must reset the
      // busy state too, or the button would stay disabled until reload
      await userEvent.click(screen.getByRole("button", { name: "Local" }));
      await waitFor(() => expect(button).not.toBeDisabled());
      // the late response is discarded (superseded/cleared): nothing renders
      releaseHold!();
      await waitFor(() =>
        expect(screen.queryByText("Senior Platform Engineer (live search)")).not.toBeInTheDocument(),
      );
    });

    it("shows an accounted error distinctly from a refused one and clears results on navigation", async () => {
      const { calls } = installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await screen.findByLabelText(/Job keywords/);
      liveSearchScript = () => ({
        body: { ...LIVE_SEARCH_OK, status: "error", items: [], error_kind: "throttled", retry_after_seconds: 90, dispatched: true },
      });
      await userEvent.type(screen.getByLabelText(/Job keywords/), "x");
      await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
      expect(await screen.findByText(/Search failed \(throttled/)).toBeInTheDocument();
      expect(screen.getByText(/accounted for \(charged to the request ledger/)).toBeInTheDocument();
      // in-app navigation clears the transient search results, no request sent
      const n = searchCalls(calls).length;
      await userEvent.click(screen.getByRole("button", { name: "Local" }));
      await waitFor(() =>
        expect(screen.queryByText(/Search failed \(throttled/)).not.toBeInTheDocument(),
      );
      expect(searchCalls(calls).length).toBe(n);
    });

    it("shows unknown employment type, seniority and remote eligibility instead of omitting them", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await screen.findByLabelText(/Job keywords/);
      liveSearchScript = () => ({
        body: {
          ...LIVE_SEARCH_OK,
          items: [{ ...LIVE_SEARCH_OK.items[0], employment_type: null }],
        },
      });
      await userEvent.type(screen.getByLabelText(/Job keywords/), "x");
      await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
      const item = (
        await screen.findByText("Senior Platform Engineer (live search)")
      ).closest(".live-item") as HTMLElement;
      // missing facts are labelled unknown, never omitted or inferred from the
      // Danish workplace label
      expect(within(item).getByText("employment type unknown")).toBeInTheDocument();
      expect(within(item).getByText("seniority unknown")).toBeInTheDocument();
      expect(within(item).getByText("remote eligibility unknown")).toBeInTheDocument();
      expect(within(item).getByText("Mode unknown")).toBeInTheDocument();
      expect(within(item).getByText("Copenhagen area")).toBeInTheDocument();
    });

    it("describes the busy search as a bounded multi-request action, not one request", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await screen.findByLabelText(/Job keywords/);
      let releaseHold: (() => void) | null = null;
      liveSearchScript = () => ({
        body: LIVE_SEARCH_OK,
        hold: new Promise<void>((resolve) => {
          releaseHold = resolve;
        }),
      });
      await userEvent.type(screen.getByLabelText(/Job keywords/), "x");
      await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
      // one Search action is initialize + notification + search POST(s): several requests
      expect(await screen.findByText(/one bounded multi-request action/)).toBeInTheDocument();
      expect(screen.queryByText(/\(one bounded request\)/)).not.toBeInTheDocument();
      releaseHold!();
      await screen.findByText("Senior Platform Engineer (live search)");
    });

    it("arms the 15-minute transient lifetime at search initiation, not at response receipt", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await screen.findByLabelText(/Job keywords/);
      let releaseHold: (() => void) | null = null;
      liveSearchScript = () => ({
        body: LIVE_SEARCH_OK,
        hold: new Promise<void>((resolve) => {
          releaseHold = resolve;
        }),
      });
      await userEvent.type(screen.getByLabelText(/Job keywords/), "x");
      await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
      // the response is still held: the deadline was already armed at initiation
      const t0 = Date.now();
      const nowSpy = vi.spyOn(Date, "now").mockReturnValue(t0 + 15 * 60 * 1000 + 1);
      try {
        await act(async () => {
          releaseHold!();
        });
        // the late response must NOT render: expiry is measured from the click
        expect(screen.queryByText("Senior Platform Engineer (live search)")).not.toBeInTheDocument();
      } finally {
        nowSpy.mockRestore();
      }
    });

    it("warns when a provider embargo could not be persisted to any durable storage", async () => {
      installMockApi();
      render(<App />);
      await screen.findByText("25 vacancies");
      await screen.findByLabelText(/Job keywords/);
      liveSearchScript = () => ({
        body: {
          ...LIVE_SEARCH_OK,
          status: "error",
          items: [],
          error_kind: "throttled",
          retry_after_seconds: 90,
          dispatched: true,
          embargo_persistence: "unresolved",
        },
      });
      await userEvent.type(screen.getByLabelText(/Job keywords/), "x");
      await userEvent.click(screen.getByRole("button", { name: /Search Careers Denmark \(MCP\) now/ }));
      expect(await screen.findByText(/NOT restart-safe/)).toBeInTheDocument();
      expect(screen.getByText(/intervention/)).toBeInTheDocument();
    });
  });
});
