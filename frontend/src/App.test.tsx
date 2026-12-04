import { StrictMode } from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { jobsPath } from "./api";
import { ALL_JOBS, RUNS, SOURCES, SUMMARY, jsonResponse, queryJobs } from "./test/fixtures";
import type { CatalogSummary } from "./types";

/** Mock fetch serving the synthetic catalog with backend-like filtering. */
function installMockApi(
  options: { failJobsOnce?: boolean; summary?: CatalogSummary; liveDisabled?: boolean } = {},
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
      const id = Number(url.slice("/jobs/".length));
      const found = ALL_JOBS.find((j) => j.id === id);
      return found ? jsonResponse(found) : jsonResponse({ detail: "unknown job id" }, 404);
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
    if (url.startsWith("/live/lookup")) return liveLookupResponse();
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
    },
  ],
  rows_returned: 1,
  rejected_count: 0,
  bounded: false,
  error_kind: null,
  retry_after_seconds: null,
  dispatched: true,
};

function jobsCalls(calls: string[]): string[] {
  return calls.filter((c) => c.startsWith("/jobs?") || c === "/jobs");
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  liveLookupCalls = 0;
  liveLookupScript = null;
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
    // The honest area note is shown, distinguishing outside-area rows from
    // rows with no location evidence at all.
    expect(screen.getByText(/outside the area list or have no location evidence/)).toBeInTheDocument();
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
    await waitFor(() => expect(calls).toContain("/jobs/1"));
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
      await screen.findByText(/3 vacancies classified not Denmark-eligible .* All view/),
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
});

describe("jobsPath", () => {
  it("builds the query string and omits empty filters", () => {
    expect(
      jobsPath({ view: "all", q: "  ", source: "", workMode: "", limit: 20, offset: 0, availability: "discoverable" }),
    ).toBe("/jobs?limit=20&offset=0");
    expect(
      jobsPath({ view: "local", q: "backend engineer", source: "freehire", workMode: "", limit: 20, offset: 40, availability: "discoverable" }),
    ).toBe("/jobs?view=local&q=backend+engineer&source=freehire&limit=20&offset=40");
    expect(
      jobsPath({ view: "all", q: "x", source: "", workMode: "remote", limit: 20, offset: 0, availability: "discoverable" }),
    ).toBe("/jobs?q=x&work_mode=remote&limit=20&offset=0");
    // Inspection mode is an explicit availability parameter, independent of view.
    expect(
      jobsPath({ view: "all", q: "", source: "", workMode: "", limit: 20, offset: 0, availability: "inspect" }),
    ).toBe("/jobs?availability=inspect&limit=20&offset=0");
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
      expect(screen.getByText(/dispatched and accounted for/)).toBeInTheDocument();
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
      expect(await screen.findByText(/Lookup refused before dispatch \(accounting_unavailable/)).toBeInTheDocument();
      expect(screen.getByText(/No request was sent and nothing was charged/)).toBeInTheDocument();
      expect(screen.queryByText(/dispatched and accounted for/)).not.toBeInTheDocument();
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
});
