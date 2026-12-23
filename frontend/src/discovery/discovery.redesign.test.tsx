import { useRef, useState } from "react";
import type { ReactNode } from "react";
import { fireEvent, render, screen, waitFor, within, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { DiscoveryView } from "../components/DiscoveryView";
import { useQueryState } from "../hooks";
import { useReviewActions } from "../reviewActions";
import {
  ALL_JOBS,
  LISTING_ONLY_JOB,
  SUMMARY,
  jsonResponse,
  queryJobs,
} from "../test/fixtures";
import type {
  AvailabilityMode,
  CatalogSummary,
  DenmarkEligibility,
  DiscoveryAge,
  EmploymentSignal,
  Job,
  Order,
  RoleFamily,
  SenioritySignal,
  View,
  WorkMode,
} from "../types";

/**
 * Copenhagen task 03 tests (owned directory, unique name): URL precedence,
 * empty states, search privacy, the phone filter sheet (draft isolation,
 * Cancel/Apply/Reset, focus trap, opener focus restoration), the
 * renderResults/focusAction integration seams, pending review writes and
 * focus return. Synthetic fixtures only; the network is fully mocked.
 */

function installMockApi(
  options: {
    emptyCatalog?: boolean;
    summary?: CatalogSummary;
    summaryFails?: boolean;
    holdReview?: boolean;
    failReviewOnce?: boolean;
  } = {},
) {
  const calls: string[] = [];
  let reviewHeld: (() => void) | null = null;
  let reviewFailed = false;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = String(input);
    calls.push(url);
    if (url.startsWith("/catalog/summary")) {
      if (options.summaryFails) return jsonResponse({ detail: "summary boom" }, 500);
      return jsonResponse(options.summary ?? SUMMARY);
    }
    if (url.startsWith("/jobs/")) {
      const id = Number(url.slice("/jobs/".length).split("?")[0]);
      const found =
        ALL_JOBS.find((j) => j.id === id) ?? (id === LISTING_ONLY_JOB.id ? LISTING_ONLY_JOB : undefined);
      return found ? jsonResponse(found) : jsonResponse({ detail: "unknown job id" }, 404);
    }
    if (url.startsWith("/jobs")) {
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
      const qs = url.split("?")[1] ?? "";
      return jsonResponse(queryJobs(new URLSearchParams(qs)));
    }
    if (url.startsWith("/review/vacancies/")) {
      if (options.failReviewOnce && !reviewFailed) {
        reviewFailed = true;
        return jsonResponse({ detail: { error: "stale", message: "stale basis" } }, 409);
      }
      if (options.holdReview) {
        await new Promise<void>((resolve) => {
          reviewHeld = resolve;
        });
      }
      const id = Number(url.slice("/review/vacancies/".length).split("?")[0]);
      const body = init?.body ? JSON.parse(String(init.body)) : {};
      return jsonResponse({
        ok: true,
        changed: true,
        target: { kind: "vacancy", id },
        state: body.state ?? "saved",
        decision_id: 1,
        decided_at: "2026-12-06T12:00:00Z",
        undo_receipt: "receipt-1",
      });
    }
    if (url.startsWith("/review/undo")) {
      return jsonResponse({
        ok: true,
        changed: true,
        target: { kind: "vacancy", id: 0 },
        state: "unreviewed",
        decision_id: null,
        decided_at: null,
        undo_receipt: null,
      });
    }
    return jsonResponse({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock, releaseReview: () => reviewHeld?.() };
}

function jobsCalls(calls: string[]): string[] {
  return calls.filter((c) => c.startsWith("/jobs?") || c === "/jobs");
}

/** Stub matchMedia so the phone layout (<=780px) is active. Other queries
 * (e.g. prefers-color-scheme) report no match. */
function stubPhoneLayout(phone: boolean) {
  const listeners = new Set<(e: MediaQueryListEvent) => void>();
  const make = (query: string, matches: boolean): MediaQueryList =>
    ({
      matches,
      media: query,
      onchange: null,
      addEventListener: (_: string, cb: (e: MediaQueryListEvent) => void) => listeners.add(cb),
      removeEventListener: (_: string, cb: (e: MediaQueryListEvent) => void) => listeners.delete(cb),
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => true,
    }) as unknown as MediaQueryList;
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => make(query, query === "(max-width: 780px)" ? phone : false)),
  );
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-appearance");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Copenhagen discovery: URL precedence", () => {
  it("honours explicit URL filters and order over defaults, and reflects them as chips", async () => {
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?family=software&age=7&order=relevance");
    render(<App />);
    await waitFor(() => {
      const last = jobsCalls(calls).at(-1) ?? "";
      expect(last).toContain("role_family=software");
      expect(last).toContain("discovered_within_days=7");
      expect(last).toContain("order=relevance");
    });
    expect(await screen.findByText("1–20 of 22 matching jobs")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Remove filter Role family: Software/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Remove filter Discovered in the last 7 days/ })).toBeInTheDocument();
    // The always-visible order control reflects the explicit URL order.
    expect(screen.getByLabelText("Order")).toHaveValue("relevance");
  });

  it("applies order precedence: explicit URL, then saved Browse preference, then newest", async () => {
    const { calls } = installMockApi();
    window.localStorage.setItem("roleradar:browse-order", "relevance");
    // Explicit URL order=newest wins over the saved relevance preference.
    window.history.replaceState(null, "", "/?order=newest");
    const first = render(<App />);
    await within(await screen.findByRole("list", { name: "Vacancy results" })).findByText("Junior Vintage Backend Engineer"); // newest leads
    expect(jobsCalls(calls).at(-1)).not.toContain("order=");
    expect(screen.getByLabelText("Order")).toHaveValue("newest");
    first.unmount();
    // Bare URL: the saved preference drives the request.
    window.history.replaceState(null, "", "/");
    const second = render(<App />);
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("order=relevance"));
    expect(screen.getByLabelText("Order")).toHaveValue("relevance");
    second.unmount();
    // No preference anywhere: the universal newest default.
    window.localStorage.clear();
    window.history.replaceState(null, "", "/");
    render(<App />);
    await within(await screen.findByRole("list", { name: "Vacancy results" })).findByText("Junior Vintage Backend Engineer");
    expect(jobsCalls(calls).at(-1)).not.toContain("order=");
    expect(screen.getByLabelText("Order")).toHaveValue("newest");
  });

  it("keeps an explicit scope in the URL over the destination default", async () => {
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?view=local");
    render(<App />);
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("view=local"));
    expect(await screen.findByText("1–13 of 13 matching jobs")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copenhagen area" })).toHaveAttribute("aria-pressed", "true");
  });
});

describe("Copenhagen discovery: empty states", () => {
  it("shows the no-matches state with an obvious path back to unfiltered results", async () => {
    const { calls } = installMockApi();
    window.history.replaceState(null, "", "/?q=zzz-no-match&family=software");
    render(<App />);
    expect(await screen.findByText("No vacancies match the current filters.")).toBeInTheDocument();
    const clear = screen.getByRole("button", { name: /Clear search and filters/ });
    await userEvent.click(clear);
    await waitFor(() => expect(window.location.search).toBe(""));
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("q="));
    expect(await screen.findByText("1–20 of 27 matching jobs")).toBeInTheDocument();
  });

  it("shows the no-catalog state only when the summary really reports an empty catalog", async () => {
    const summary: CatalogSummary = {
      ...SUMMARY,
      total_vacancies: 0,
      total_occurrences: 0,
      discoverable_vacancies: 0,
    };
    installMockApi({ summary, emptyCatalog: true });
    render(<App />);
    expect(
      await screen.findByText(/No vacancies collected yet\. Run `roleradar ingest/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/No vacancies match the current filters/)).not.toBeInTheDocument();
  });

  it("does not read a failed summary as an empty catalog", async () => {
    installMockApi({ summaryFails: true, emptyCatalog: true });
    render(<App />);
    expect(await screen.findByText("No vacancies match the current filters.")).toBeInTheDocument();
    expect(screen.queryByText(/No vacancies collected yet/)).not.toBeInTheDocument();
    expect(screen.getByText(/catalog summary could not be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry summary" })).toBeInTheDocument();
  });
});

describe("Copenhagen discovery: search privacy", () => {
  it("keeps the free-text query out of the URL and browser storage in private mode", async () => {
    const { calls } = installMockApi();
    render(<App isPrivate />);
    await screen.findByText("Engineer Role 25");
    const input = screen.getByLabelText("Search text");
    await userEvent.type(input, "python");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=python"));
    // The committed query never enters the URL or storage in private mode.
    expect(window.location.search).not.toContain("q=");
    expect(window.localStorage.getItem("roleradar:q")).toBeNull();
    const keys = Array.from({ length: window.localStorage.length }, (_, i) => window.localStorage.key(i));
    expect(keys.every((k) => k === null || !k.includes("q"))).toBe(true);
    expect(await within(await screen.findByRole("list", { name: "Vacancy results" })).findByText("Remote Python Developer")).toBeInTheDocument();
    expect((input as HTMLInputElement).value).toBe("python");
    await userEvent.clear(input);
    await waitFor(() => expect(jobsCalls(calls).at(-1)).not.toContain("q=python"));
    expect(window.location.search).not.toContain("q=");
  });

  it("keeps the committed query in the URL in local (non-private) mode", async () => {
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("Engineer Role 25");
    await userEvent.type(screen.getByLabelText("Search text"), "python");
    await waitFor(() => expect(jobsCalls(calls).at(-1)).toContain("q=python"));
    expect(window.location.search).toContain("q=python");
  });
});

describe("Copenhagen discovery: phone filter sheet", () => {
  it("opens an accessible sheet whose draft edits cause no fetches; Cancel discards and restores opener focus", async () => {
    stubPhoneLayout(true);
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("Engineer Role 25");
    // Phone layout: no inline disclosure, one Filters opener button.
    expect(screen.queryByLabelText("Role family")).not.toBeInTheDocument();
    const opener = screen.getByRole("button", { name: /^Filters/ });
    const before = jobsCalls(calls).length;
    await userEvent.click(opener);
    const dialog = await screen.findByRole("dialog", { name: "Filters" });
    expect(dialog).toHaveFocus();
    // Draft edits stay local: no URL change, no fetch, no count change.
    await userEvent.selectOptions(within(dialog).getByLabelText("Role family"), "software");
    await userEvent.selectOptions(within(dialog).getByLabelText("Discovery age"), "7");
    expect(window.location.search).toBe("");
    expect(jobsCalls(calls).length).toBe(before);
    expect(screen.queryByText(/Remove filter/)).not.toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(window.location.search).toBe("");
    expect(jobsCalls(calls).length).toBe(before);
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it("Apply commits the whole draft in one fetch with scope coherence; Reset returns to unfiltered", async () => {
    stubPhoneLayout(true);
    const { calls } = installMockApi();
    render(<App />);
    await screen.findByText("Engineer Role 25");
    const opener = screen.getByRole("button", { name: /^Filters/ });
    await userEvent.click(opener);
    const dialog = await screen.findByRole("dialog", { name: "Filters" });
    await userEvent.selectOptions(within(dialog).getByLabelText("Role family"), "software");
    await userEvent.selectOptions(within(dialog).getByLabelText("Denmark eligibility"), "eligible");
    const before = jobsCalls(calls).length;
    await userEvent.click(within(dialog).getByRole("button", { name: "Apply" }));
    // One batch commit: a single new /jobs request carrying every dimension.
    await screen.findByText("1–1 of 1 matching jobs");
    expect(jobsCalls(calls).length).toBe(before + 1);
    const last = jobsCalls(calls).at(-1) ?? "";
    expect(last).toContain("role_family=software");
    expect(last).toContain("eligibility=eligible");
    // Coherence: the explicit eligibility choice narrowed to remote mode.
    expect(last).toContain("work_mode=remote");
    expect(window.location.search).toContain("family=software");
    expect(window.location.search).toContain("eligibility=eligible");
    expect(window.location.search).toContain("mode=remote");
    expect(await screen.findByText(/Added work mode “Remote”/)).toBeInTheDocument();
    // The opener carries the committed count (3 chips), not the draft.
    expect(screen.getByRole("button", { name: /^Filters \(3\)/ })).toBeInTheDocument();
    await waitFor(() => expect(opener).toHaveFocus());
    // Reopen: the draft initializes from the committed values.
    await userEvent.click(opener);
    const reopened = await screen.findByRole("dialog", { name: "Filters" });
    expect(within(reopened).getByLabelText("Role family")).toHaveValue("software");
    expect(within(reopened).getByLabelText("Work mode")).toHaveValue("remote");
    // Reset commits the empty draft: back to unfiltered results in one fetch.
    const beforeReset = jobsCalls(calls).length;
    await userEvent.click(within(reopened).getByRole("button", { name: "Reset" }));
    await screen.findByText("1–20 of 27 matching jobs");
    expect(jobsCalls(calls).length).toBe(beforeReset + 1);
    expect(window.location.search).toBe("");
    expect(screen.queryByRole("button", { name: /Remove filter/ })).not.toBeInTheDocument();
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it("Escape cancels the sheet and restores opener focus", async () => {
    stubPhoneLayout(true);
    installMockApi();
    render(<App />);
    await screen.findByText("Engineer Role 25");
    const opener = screen.getByRole("button", { name: /^Filters/ });
    await userEvent.click(opener);
    const dialog = await screen.findByRole("dialog", { name: "Filters" });
    await userEvent.selectOptions(within(dialog).getByLabelText("Role family"), "software");
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(window.location.search).toBe("");
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it("contains Tab focus within the sheet", async () => {
    stubPhoneLayout(true);
    installMockApi();
    render(<App />);
    await screen.findByText("Engineer Role 25");
    await userEvent.click(screen.getByRole("button", { name: /^Filters/ }));
    const dialog = await screen.findByRole("dialog", { name: "Filters" });
    const focusableOf = () =>
      Array.from(
        dialog.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), select:not([disabled]), input:not([disabled]), summary, [tabindex]:not([tabindex="-1"])',
        ),
      ).filter((el) => {
        const disclosure = el.closest("details");
        return disclosure === null || disclosure.open || el.tagName === "SUMMARY";
      });
    const focusable = focusableOf();
    expect(focusable.length).toBeGreaterThan(2);
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    act(() => last.focus());
    fireEvent.keyDown(dialog, { key: "Tab" });
    expect(first).toHaveFocus();
    act(() => first.focus());
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(last).toHaveFocus();
  });

  it("keeps the desktop inline disclosure when matchMedia is unavailable", async () => {
    // jsdom has no matchMedia: the desktop controls must render (existing
    // behavior preserved for non-browser renders).
    installMockApi();
    render(<App />);
    await screen.findByText("Engineer Role 25");
    expect(screen.queryByRole("button", { name: /^Filters/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByText(/^Filters/));
    expect(screen.getByLabelText("Role family")).toBeInTheDocument();
  });
});

describe("Copenhagen discovery: pagination and result totals", () => {
  it("hides needless pagination on one page while the accessible total stays", async () => {
    installMockApi();
    window.history.replaceState(null, "", "/?view=local");
    render(<App />);
    expect(await screen.findByText("1–13 of 13 matching jobs")).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Pagination" })).not.toBeInTheDocument();
  });

  it("shows pagination on multiple pages and moves focus to the results heading", async () => {
    installMockApi();
    render(<App />);
    await screen.findByText("Engineer Role 25");
    expect(screen.getByRole("navigation", { name: "Pagination" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    expect(await screen.findByText("21–27 of 27 matching jobs")).toBeInTheDocument();
    const heading = screen.getByRole("heading", { name: /Browse — results/ });
    await waitFor(() => expect(heading).toHaveFocus());
  });
});

describe("Copenhagen discovery: pending review write and focus return", () => {
  it("shows the optimistic saved state while the write is pending, then announces and returns focus", async () => {
    const { calls, releaseReview } = installMockApi({ holdReview: true });
    render(<App />);
    const row = (await screen.findByRole("button", { name: "Engineer Role 25" })).closest(".job-row") as HTMLElement;
    await userEvent.click(within(row).getByRole("button", { name: "Save Engineer Role 25" }));
    // Optimistic overlay: the row reads Saved while the PUT is in flight.
    expect(await within(row).findByText("Saved")).toBeInTheDocument();
    // Re-query: the Saved badge insertion remounts the toggle button node.
    expect(
      within(row).getByRole("button", { name: "Remove Engineer Role 25 from saved" }),
    ).toBeDisabled();
    const before = jobsCalls(calls).length;
    await waitFor(() => expect(calls.some((call) => call.startsWith("/review/vacancies/"))).toBe(true));
    await act(async () => {
      releaseReview();
    });
    // Commit: one refetch, the undo receipt is announced, focus returns to
    // the same row's review toggle.
    expect(await screen.findByRole("button", { name: /Undo Saved Engineer Role 25/ })).toBeInTheDocument();
    await waitFor(() => expect(jobsCalls(calls).length).toBe(before + 1));
    await waitFor(() => {
      const currentRow = document.getElementById("job-row-25")?.closest(".job-row");
      const toggleAfter = currentRow?.querySelector<HTMLButtonElement>(".review-toggle");
      expect(toggleAfter).not.toBeNull();
      expect(toggleAfter).toHaveFocus();
    });
  });

  it("hides a dismissed row optimistically while the write is pending", async () => {
    const { calls, releaseReview } = installMockApi({ holdReview: true });
    render(<App />);
    const row = (await screen.findByRole("button", { name: "Engineer Role 24" })).closest(".job-row") as HTMLElement;
    await userEvent.click(within(row).getByRole("button", { name: "Dismiss Engineer Role 24" }));
    // Optimistic dismissal hides the row while the write is pending.
    await waitFor(() => expect(screen.queryByText("Engineer Role 24")).not.toBeInTheDocument());
    const before = jobsCalls(calls).length;
    expect(jobsCalls(calls).length).toBe(before);
    await waitFor(() => expect(calls.some((call) => call.startsWith("/review/vacancies/"))).toBe(true));
    // Commit: the authoritative refetch reconcile the list (the stateless
    // mock serves the row again) and the undo receipt is announced.
    await act(async () => {
      releaseReview();
    });
    expect(await screen.findByText("Engineer Role 24")).toBeInTheDocument();
    expect(
      await screen.findByRole("button", { name: /Undo Dismissed Engineer Role 24/ }),
    ).toBeInTheDocument();
    await waitFor(() => expect(jobsCalls(calls).length).toBe(before + 1));
  });

  it("restores a dismissed row on a known failure and surfaces the error", async () => {
    installMockApi({ failReviewOnce: true });
    render(<App />);
    const row = (await screen.findByRole("button", { name: "Engineer Role 23" })).closest(".job-row") as HTMLElement;
    await userEvent.click(within(row).getByRole("button", { name: "Dismiss Engineer Role 23" }));
    // Known failure (409): the optimistic overlay is rolled back and the
    // row is back at its prior position, with the error surfaced.
    expect(await screen.findByText("Engineer Role 23")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent("stale basis");
  });
});

/** Minimal harness rendering DiscoveryView directly (like App does) so the
 * integration seams can be exercised without the app shell. */
function DiscoveryHarness({
  renderResults,
  focusAction,
}: {
  renderResults?: (jobs: Job[], list: ReactNode) => ReactNode;
  focusAction?: ReactNode;
}) {
  const [params, update, replace, navNonce] = useQueryState();
  const resultsHeadingRef = useRef<HTMLHeadingElement | null>(null);
  const [reviewNonce, setReviewNonce] = useState(0);
  const reviewFx = useReviewActions(() => setReviewNonce((n) => n + 1));
  const viewParam = params.get("view") ?? "";
  const view: View = ["local", "remote", "all", "combined"].includes(viewParam)
    ? (viewParam as View)
    : "all";
  const modeParam = params.get("mode") ?? "";
  const mode: WorkMode | "" = ["remote", "hybrid", "onsite", "unknown"].includes(modeParam)
    ? (modeParam as WorkMode)
    : "";
  const eligibilityParam = params.get("eligibility") ?? "";
  const eligibility: DenmarkEligibility | "" = ["eligible", "ineligible", "unknown"].includes(
    eligibilityParam,
  )
    ? (eligibilityParam as DenmarkEligibility)
    : "";
  const familyParam = params.get("family") ?? "";
  const family: RoleFamily | "" = [
    "software",
    "ai_ml",
    "data_engineering",
    "adjacent",
    "not_engineering",
    "unknown",
  ].includes(familyParam)
    ? (familyParam as RoleFamily)
    : "";
  const seniorityParam = params.get("seniority") ?? "";
  const seniority: SenioritySignal | "" = ["early", "senior", "unknown"].includes(seniorityParam)
    ? (seniorityParam as SenioritySignal)
    : "";
  const employmentParam = params.get("employment") ?? "";
  const employment: EmploymentSignal | "" = ["full_time", "other_known", "unknown"].includes(
    employmentParam,
  )
    ? (employmentParam as EmploymentSignal)
    : "";
  const ageParam = params.get("age") ?? "";
  const age: DiscoveryAge | "" = ageParam === "7" || ageParam === "30" ? ageParam : "";
  const page = Math.max(1, Number.parseInt(params.get("page") ?? "1", 10) || 1);
  const availability: AvailabilityMode = params.get("inspect") === "1" ? "inspect" : "discoverable";
  const order: Order = params.get("order") === "relevance" ? "relevance" : "newest";
  return (
    <DiscoveryView
      dest="browse"
      view={view}
      q={params.get("q") ?? ""}
      source={params.get("source") ?? ""}
      mode={mode}
      eligibility={eligibility}
      family={family}
      seniority={seniority}
      employment={employment}
      age={age}
      page={page}
      availability={availability}
      order={order}
      browsePref={null}
      onSetBrowsePref={() => {}}
      onResetBrowsePref={() => {}}
      update={update}
      replace={replace}
      navNonce={navNonce}
      resultsHeadingRef={resultsHeadingRef}
      reviewFx={reviewFx}
      reviewNonce={reviewNonce}
      renderResults={renderResults}
      focusAction={focusAction}
    />
  );
}

describe("Copenhagen discovery: integration seams", () => {
  it("renderResults receives only the fresh visible rows and the same callback-bound list", async () => {
    installMockApi();
    // Record the committed query at call time so the assertion is race-free.
    const seen: { q: string; jobs: Job[] }[] = [];
    const renderResults = (jobs: Job[], list: ReactNode): ReactNode => {
      seen.push({ q: new URLSearchParams(window.location.search).get("q") ?? "", jobs });
      return <div data-testid="cph-results-wrap">{list}</div>;
    };
    render(<DiscoveryHarness renderResults={renderResults} />);
    await screen.findByText("Engineer Role 25");
    const wrap = screen.getByTestId("cph-results-wrap");
    expect(within(wrap).getByText("Engineer Role 25")).toBeInTheDocument();
    // The seam saw the current page's visible rows (20 of 27).
    expect(seen.at(-1)?.jobs.length).toBe(20);
    expect(seen.at(-1)?.jobs.some((j) => j.id === 25)).toBe(true);
    // The list stays callback-bound through the seam: selecting a row works.
    await userEvent.click(within(wrap).getByRole("button", { name: "Engineer Role 25" }));
    await waitFor(() => expect(window.location.search).toContain("job=25"));
    // A new query never hands the seam the previous query's rows: every call
    // made under the committed q=python carries only that query's rows.
    await userEvent.type(screen.getByLabelText("Search text"), "python");
    await screen.findByText("Remote Python Developer");
    await waitFor(() => expect(window.location.search).toContain("q=python"));
    const pythonCalls = seen.filter((s) => s.q === "python");
    expect(pythonCalls.length).toBeGreaterThan(0);
    for (const call of pythonCalls) {
      expect(call.jobs.every((j) => j.title === "Remote Python Developer")).toBe(true);
    }
    expect(pythonCalls.at(-1)?.jobs.length).toBe(1);
  });

  it("renders the optional focusAction in the heading row beside the results heading", async () => {
    installMockApi();
    const { container } = render(
      <DiscoveryHarness focusAction={<button type="button">Focus</button>} />,
    );
    await screen.findByText("Engineer Role 25");
    const head = container.querySelector(".cph-head");
    expect(head).not.toBeNull();
    const heading = screen.getByRole("heading", { name: /Browse — results/ });
    const focusBtn = screen.getByRole("button", { name: "Focus" });
    expect(head?.contains(heading)).toBe(true);
    expect(head?.contains(focusBtn)).toBe(true);
  });

  it("falls back to the plain list when renderResults is absent", async () => {
    installMockApi();
    render(<DiscoveryHarness />);
    await screen.findByText("Engineer Role 25");
    expect(screen.queryByTestId("cph-results-wrap")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Engineer Role 25" })).toBeInTheDocument();
  });
});
