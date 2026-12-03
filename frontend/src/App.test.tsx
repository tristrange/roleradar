import { StrictMode } from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { jobsPath } from "./api";
import { ALL_JOBS, RUNS, SUMMARY, jsonResponse, queryJobs } from "./test/fixtures";
import type { CatalogSummary } from "./types";

/** Mock fetch serving the synthetic catalog with backend-like filtering. */
function installMockApi(options: { failJobsOnce?: boolean; summary?: CatalogSummary } = {}) {
  const calls: string[] = [];
  let jobsFailed = false;
  const summary = options.summary ?? SUMMARY;
  const fetchMock = vi.fn(async (input: RequestInfo | URL): Promise<Response> => {
    const url = String(input);
    calls.push(url);
    if (url.startsWith("/catalog/summary")) return jsonResponse(summary);
    if (url.startsWith("/ingestion-runs")) return jsonResponse(RUNS);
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
    return jsonResponse({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock };
}

function jobsCalls(calls: string[]): string[] {
  return calls.filter((c) => c.startsWith("/jobs?") || c === "/jobs");
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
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
    expect(await screen.findByText("denmark")).toBeInTheDocument();
    expect(screen.getByText("completed")).toBeInTheDocument();
  });
});

describe("jobsPath", () => {
  it("builds the query string and omits empty filters", () => {
    expect(
      jobsPath({ view: "all", q: "  ", source: "", workMode: "", limit: 20, offset: 0 }),
    ).toBe("/jobs?limit=20&offset=0");
    expect(
      jobsPath({ view: "local", q: "backend engineer", source: "freehire", workMode: "", limit: 20, offset: 40 }),
    ).toBe("/jobs?view=local&q=backend+engineer&source=freehire&limit=20&offset=40");
    expect(
      jobsPath({ view: "all", q: "x", source: "", workMode: "remote", limit: 20, offset: 0 }),
    ).toBe("/jobs?q=x&work_mode=remote&limit=20&offset=0");
  });
});
