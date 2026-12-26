import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import type { ApplicationWorkspaceHost } from "./App";
import type { ApplicationNavigation, WorkspaceRoot } from "./applications/contracts";
import { ALL_JOBS, SUMMARY, jsonResponse, queryJobs } from "./test/fixtures";
import type { Job, ReviewActionResult, ReviewList } from "./types";

/**
 * M07B task 07 — application entry surfaces, tested with a lightweight slot
 * double (the host render callback + navigation recorder). All data is
 * synthetic; the network is fully mocked. Task 12 owns getEntryContext,
 * role confirmation, create/resume and opening the result; these tests
 * assert only that 07 navigates with the EXACT requested handle and never
 * renders dead controls while unbound.
 */

// --- Mock API -----------------------------------------------------------------

function installApi(
  options: {
    /** Hold the GET /jobs/{id} response for this id until releaseDetail(). */
    holdDetail?: number;
    /** Serve this id as an alias resolution: canonical job with resolved_from. */
    alias?: { requestId: number; canonicalId: number };
    /** Serve this id as a content-free handle. */
    contentFree?: number;
    /** Serve this id with a conflicting personal state. */
    conflict?: number;
    /** Hold the next PUT /review/vacancies/* until releaseWrite(). */
    holdNextWrite?: boolean;
  } = {},
) {
  const calls: string[] = [];
  let detailHeld: (() => void) | null = null;
  let writeHeld: (() => void) | null = null;

  const serveJob = (id: number): Job | null => {
    if (options.alias && id === options.alias.requestId) {
      const canonical = ALL_JOBS.find((j) => j.id === options.alias?.canonicalId);
      return canonical ? { ...canonical, resolved_from: options.alias.requestId } : null;
    }
    const found = ALL_JOBS.find((j) => j.id === id);
    if (!found) return null;
    if (options.contentFree === id) {
      return { ...found, state: "content_free", title: null, action_basis: null };
    }
    if (options.conflict === id) {
      return { ...found, personal_state: "conflict" };
    }
    return found;
  };

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = String(input);
    calls.push(url);
    if (url.startsWith("/catalog/summary")) return jsonResponse(SUMMARY);
    if (url.startsWith("/live/boards")) return jsonResponse({ items: [] });
    if (url.startsWith("/live/search-sources")) return jsonResponse({ items: [] });
    if (url.startsWith("/ingestion-runs")) return jsonResponse({ items: [], limit: 10, offset: 0, total: 0 });
    if (url.startsWith("/sources")) return jsonResponse({ items: [], now: "2026-12-06T12:00:00Z" });
    if (url.startsWith("/review/vacancies/") && init?.method === "PUT") {
      if (options.holdNextWrite && writeHeld === null) {
        await new Promise<void>((resolve) => {
          writeHeld = resolve;
        });
      }
      const id = Number(url.slice("/review/vacancies/".length));
      const result: ReviewActionResult = {
        ok: true,
        changed: true,
        target: { kind: "vacancy", id },
        state: "saved",
        decision_id: 1,
        decided_at: "2026-12-06T12:00:00Z",
        undo_receipt: null,
      };
      return jsonResponse(result);
    }
    if (url.startsWith("/review")) {
      const tab = new URLSearchParams(url.split("?")[1] ?? "").get("tab") ?? "saved";
      const job27 = ALL_JOBS.find((j) => j.id === 27) ?? ALL_JOBS[0];
      const items =
        tab === "saved"
          ? [
              {
                kind: "vacancy" as const,
                job: job27,
                personal: {
                  state: "saved",
                  decision_ids: [1],
                  decided_at: "2026-12-06T11:00:00Z",
                  conflict: null,
                  basis: "basis-27",
                },
              },
            ]
          : [];
      const list: ReviewList = {
        items,
        tab: tab as ReviewList["tab"],
        limit: 25,
        offset: 0,
        total: items.length,
        counts: { saved: tab === "saved" ? 1 : 0, dismissed: 0, conflicts: 0 },
        now: "2026-12-06T12:00:00Z",
      };
      return jsonResponse(list);
    }
    if (url.startsWith("/jobs/")) {
      const id = Number(url.slice("/jobs/".length).split("?")[0]);
      if (options.holdDetail === id && detailHeld === null) {
        await new Promise<void>((resolve) => {
          detailHeld = resolve;
        });
      }
      const job = serveJob(id);
      return job ? jsonResponse(job) : jsonResponse({ detail: "unknown job id" }, 404);
    }
    if (url.startsWith("/jobs")) {
      const qs = url.split("?")[1] ?? "";
      return jsonResponse(queryJobs(new URLSearchParams(qs)));
    }
    return jsonResponse({ detail: "not mocked" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);

  return {
    calls,
    fetchMock,
    get detailHeld() {
      return detailHeld !== null;
    },
    get writeHeld() {
      return writeHeld !== null;
    },
    releaseDetail: () => {
      const release = detailHeld;
      detailHeld = null;
      release?.();
    },
    releaseWrite: () => {
      const release = writeHeld;
      writeHeld = null;
      release?.();
    },
  };
}

function stubViewport(width: number) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => {
      const matches =
        query === "(max-width: 780px)" ? width <= 780 : query === "(min-width: 1151px)" ? width >= 1151 : false;
      return {
        get matches() {
          return matches;
        },
        media: query,
        onchange: null,
        addEventListener: () => {},
        removeEventListener: () => {},
        addListener: () => {},
        removeListener: () => {},
        dispatchEvent: () => true,
      } as unknown as MediaQueryList;
    }),
  );
}

// --- Lightweight slot double ----------------------------------------------------

interface DoubleHandle {
  roots: WorkspaceRoot[];
  navigation: ApplicationNavigation | null;
}

function makeDouble(
  handle: DoubleHandle,
  extra: Partial<ApplicationWorkspaceHost> = {},
): ApplicationWorkspaceHost {
  return {
    render: (root, navigation) => {
      handle.roots.push(root);
      handle.navigation = navigation;
      return (
        <div data-testid="workspace-double">
          <p>
            root:{root.kind}
            {root.kind === "prepare" ? `:${root.handle}` : ""}
            {root.kind === "application" ? `:${root.id}` : ""}
          </p>
          <button type="button" onClick={() => navigation.goBack()}>
            double-back
          </button>
          <button type="button" onClick={() => navigation.openBoard()}>
            double-board
          </button>
          <button type="button" onClick={() => navigation.openProfile()}>
            double-profile
          </button>
          <button type="button" onClick={() => navigation.openApplication(101)}>
            double-open-101
          </button>
          <button type="button" onClick={() => navigation.goToStep("cv")}>
            double-step-cv
          </button>
        </div>
      );
    },
    ...extra,
  };
}

function lastRoot(handle: DoubleHandle): WorkspaceRoot | undefined {
  return handle.roots[handle.roots.length - 1];
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const FIRST_ROW = "Junior Vintage Backend Engineer"; // id 27, newest first

/** The desktop/tablet detail pane (aside aria-label="Vacancy detail"). The
 *  inner section's accessible name is the job title, so tests query the
 *  named complementary landmark instead. */
function findDetailPane() {
  return screen.findByRole("complementary", { name: "Vacancy detail" });
}

function getDetailPane() {
  return screen.getByRole("complementary", { name: "Vacancy detail" });
}

// --- Unbound: no dead controls ---------------------------------------------------

describe("unbound app (no applicationWorkspace binding)", () => {
  it("renders no application navigation and no Prepare action in the detail", async () => {
    stubViewport(1440);
    installApi();
    render(<App />);
    await screen.findByRole("button", { name: FIRST_ROW });
    expect(screen.queryByRole("link", { name: "Applications" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Career profile" })).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: FIRST_ROW }));
    await findDetailPane();
    expect(screen.queryByRole("button", { name: /Prepare application/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Career profile" })).toBeNull();
  });

  it("parses workspace destination URLs as Browse (no dead direct links)", async () => {
    stubViewport(1440);
    installApi();
    window.history.replaceState(null, "", "/?dest=applications&prepare=27");
    render(<App />);
    // Falls back to Browse content; no workspace renders, no nav item appears.
    await screen.findByRole("button", { name: FIRST_ROW });
    expect(screen.queryByTestId("workspace-double")).toBeNull();
    expect(screen.queryByRole("link", { name: "Applications" })).toBeNull();
    expect(screen.getByText(/Browse — results/)).toBeInTheDocument();
  });
});

// --- Bound: workspace roots and direct navigation ---------------------------------

describe("bound workspace roots (direct navigation)", () => {
  it("renders the board root at ?dest=applications", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?dest=applications");
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByTestId("workspace-double");
    expect(lastRoot(handle)).toEqual({ kind: "board" });
    expect(screen.getByRole("link", { name: "Applications" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("renders the prepare root with the exact handle at ?dest=applications&prepare=5001", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?dest=applications&prepare=5001");
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByTestId("workspace-double");
    expect(lastRoot(handle)).toEqual({ kind: "prepare", handle: 5001 });
  });

  it("renders the application root at ?dest=applications&application=101", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?dest=applications&application=101");
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByTestId("workspace-double");
    expect(lastRoot(handle)).toEqual({ kind: "application", id: 101 });
  });

  it("prefers the existing-record reference when both root params are present", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?dest=applications&application=101&prepare=5001");
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByTestId("workspace-double");
    expect(lastRoot(handle)).toEqual({ kind: "application", id: 101 });
  });

  it("ignores non-numeric root params (board root)", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?dest=applications&prepare=abc");
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByTestId("workspace-double");
    expect(lastRoot(handle)).toEqual({ kind: "board" });
  });

  it("renders the profile root at ?dest=profile", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?dest=profile");
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByTestId("workspace-double");
    expect(lastRoot(handle)).toEqual({ kind: "profile" });
    expect(screen.getByRole("link", { name: "Career profile" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("suppresses the catalog detail inside the workspace", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?dest=applications&job=27");
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByTestId("workspace-double");
    expect(screen.queryByRole("complementary", { name: "Vacancy detail" })).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

// --- Prepare action in the retained detail -----------------------------------------

describe("Prepare action — Browse/For You detail (explicit selection)", () => {
  it("opens the prepare root with the exact selected handle", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByRole("button", { name: FIRST_ROW });

    await userEvent.click(screen.getByRole("button", { name: FIRST_ROW }));
    const pane = await findDetailPane();
    const prepare = within(pane).getByRole("button", {
      name: `Prepare application for ${FIRST_ROW}`,
    });
    await userEvent.click(prepare);

    await screen.findByTestId("workspace-double");
    expect(window.location.search).toContain("dest=applications");
    expect(window.location.search).toContain("prepare=27");
    expect(lastRoot(handle)).toEqual({ kind: "prepare", handle: 27 });
  });

  it("does not render Prepare in the automatic auto-preview pane", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    render(<App applicationWorkspace={makeDouble(handle)} />);
    // Auto-preview pane appears without any explicit selection.
    const pane = await findDetailPane();
    expect(within(pane).queryByRole("button", { name: /Prepare application/ })).toBeNull();

    // An explicit selection DOES render it (active selection vs auto-preview).
    await userEvent.click(screen.getByRole("button", { name: FIRST_ROW }));
    await waitFor(() =>
      expect(
        within(getDetailPane()).getByRole("button", {
          name: /Prepare application/,
        }),
      ).toBeInTheDocument(),
    );
  });

  it("preserves the requested alias handle when the detail resolves canonically", async () => {
    stubViewport(1440);
    installApi({ alias: { requestId: 4242, canonicalId: 27 } });
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?job=4242");
    render(<App applicationWorkspace={makeDouble(handle)} />);

    const pane = await findDetailPane();
    await within(pane).findByText(FIRST_ROW);
    await userEvent.click(
      within(pane).getByRole("button", { name: `Prepare application for ${FIRST_ROW}` }),
    );
    await screen.findByTestId("workspace-double");
    // The EXACT requested handle (4242), never the canonical id (27).
    expect(window.location.search).toContain("prepare=4242");
    expect(window.location.search).not.toContain("prepare=27");
    expect(lastRoot(handle)).toEqual({ kind: "prepare", handle: 4242 });
  });

  it("tracks the current selection when the selection changes", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByRole("button", { name: FIRST_ROW });

    await userEvent.click(screen.getByRole("button", { name: FIRST_ROW }));
    const pane = await findDetailPane();
    expect(
      within(pane).getByRole("button", { name: `Prepare application for ${FIRST_ROW}` }),
    ).toBeInTheDocument();

    // Change the selection to a different row: the entry follows the NEW job.
    await userEvent.click(screen.getByRole("button", { name: "Senior Ancient Platform Engineer" }));
    await waitFor(() =>
      expect(
        within(getDetailPane()).getByRole("button", {
          name: "Prepare application for Senior Ancient Platform Engineer",
        }),
      ).toBeInTheDocument(),
    );
    await userEvent.click(
      within(getDetailPane()).getByRole("button", {
        name: "Prepare application for Senior Ancient Platform Engineer",
      }),
    );
    await screen.findByTestId("workspace-double");
    expect(window.location.search).toContain("prepare=26");
    expect(lastRoot(handle)).toEqual({ kind: "prepare", handle: 26 });
  });

  it("closes the entry when a filter change resets the selection", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByRole("button", { name: FIRST_ROW });
    await userEvent.click(screen.getByRole("button", { name: FIRST_ROW }));
    await findDetailPane();

    // Changing the order resets pagination and selection (job cleared).
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Order" }), "relevance");
    await waitFor(() => expect(window.location.search).not.toContain("job="));
    expect(screen.queryByRole("button", { name: /Prepare application/ })).toBeNull();
  });

  it("renders no entry control while the detail load is pending, and discards a late response after navigation away", async () => {
    stubViewport(1440);
    const api = installApi({ holdDetail: 27 });
    const handle: DoubleHandle = { roots: [], navigation: null };
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByRole("button", { name: FIRST_ROW });

    await userEvent.click(screen.getByRole("button", { name: FIRST_ROW }));
    // Detail load held: loading state renders no Prepare action.
    await waitFor(() => expect(api.detailHeld).toBe(true));
    expect(screen.queryByRole("button", { name: /Prepare application/ })).toBeNull();

    // Navigate away before the load settles (Live clears the selection).
    await userEvent.click(screen.getByRole("link", { name: "Live search" }));
    await waitFor(() => expect(window.location.search).toContain("dest=live"));
    api.releaseDetail();
    await act(async () => {});
    // The late response is discarded: no detail, no Prepare anywhere.
    expect(screen.queryByRole("button", { name: /Prepare application/ })).toBeNull();
    expect(screen.queryByRole("complementary", { name: "Vacancy detail" })).toBeNull();
  });
});

// --- Disabled / unavailable contexts ------------------------------------------------

describe("Prepare action — disabled and unavailable contexts", () => {
  it("disables Prepare for a content-free handle with an honest reason", async () => {
    stubViewport(1440);
    installApi({ contentFree: 27 });
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?job=27");
    render(<App applicationWorkspace={makeDouble(handle)} />);

    const pane = await findDetailPane();
    const prepare = await within(pane).findByRole("button", { name: "Prepare application" });
    expect(prepare).toBeDisabled();
    expect(
      within(pane).getByText("Preparing is unavailable: this handle's source content was removed."),
    ).toBeInTheDocument();
    // Career profile stays reachable (independent of prepare eligibility).
    expect(within(pane).getByRole("button", { name: "Career profile" })).toBeEnabled();
  });

  it("disables Prepare while saved decisions conflict", async () => {
    stubViewport(1440);
    installApi({ conflict: 27 });
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?job=27");
    render(<App applicationWorkspace={makeDouble(handle)} />);

    const pane = await findDetailPane();
    const prepare = await within(pane).findByRole("button", {
      name: `Prepare application for ${FIRST_ROW}`,
    });
    expect(prepare).toBeDisabled();
    expect(
      within(pane).getByText(
        "Preparing is unavailable while saved decisions conflict; review them first.",
      ),
    ).toBeInTheDocument();
  });

  it("honours a host-supplied disabled reason (server entry state, task 12/14)", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?job=27");
    render(
      <App
        applicationWorkspace={makeDouble(handle, {
          entryDisabledReason: "This target is not writable right now.",
        })}
      />,
    );
    const pane = await findDetailPane();
    const prepare = await within(pane).findByRole("button", {
      name: `Prepare application for ${FIRST_ROW}`,
    });
    expect(prepare).toBeDisabled();
    expect(within(pane).getByText("This target is not writable right now.")).toBeInTheDocument();
  });

  it("renders the Prepare action in the Saved (Review) detail", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?dest=review&job=27");
    render(<App applicationWorkspace={makeDouble(handle)} />);

    const pane = await findDetailPane();
    const prepare = await within(pane).findByRole("button", {
      name: `Prepare application for ${FIRST_ROW}`,
    });
    await userEvent.click(prepare);
    await screen.findByTestId("workspace-double");
    expect(window.location.search).toContain("prepare=27");
    expect(lastRoot(handle)).toEqual({ kind: "prepare", handle: 27 });
  });

  it("renders NO Prepare action in Live contexts", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?dest=live&job=27");
    render(<App applicationWorkspace={makeDouble(handle)} />);

    await findDetailPane();
    await waitFor(() => expect(screen.queryByText("Loading vacancy…")).toBeNull());
    expect(screen.queryByRole("button", { name: /Prepare application/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Career profile" })).toBeNull();
  });
});

// --- Return target and browser Back ---------------------------------------------------

describe("return target", () => {
  it("goBack returns to the exact originating surface (filters and selection)", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?view=remote");
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByRole("button", { name: FIRST_ROW });

    await userEvent.click(screen.getByRole("button", { name: FIRST_ROW }));
    const pane = await findDetailPane();
    await userEvent.click(
      within(pane).getByRole("button", { name: `Prepare application for ${FIRST_ROW}` }),
    );
    await screen.findByTestId("workspace-double");
    expect(window.location.search).toContain("prepare=27");

    await userEvent.click(screen.getByRole("button", { name: "double-back" }));
    await waitFor(() => expect(window.location.search).not.toContain("prepare="));
    // Filters and the explicit selection are restored.
    expect(window.location.search).toContain("view=remote");
    expect(window.location.search).toContain("job=27");
    expect(screen.queryByTestId("workspace-double")).toBeNull();
    await findDetailPane();
  });

  it("browser Back leaves the workspace to the originating URL", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByRole("button", { name: FIRST_ROW });
    await userEvent.click(screen.getByRole("button", { name: FIRST_ROW }));
    const pane = await findDetailPane();
    await userEvent.click(
      within(pane).getByRole("button", { name: `Prepare application for ${FIRST_ROW}` }),
    );
    await screen.findByTestId("workspace-double");

    window.history.back();
    await waitFor(() => expect(screen.queryByTestId("workspace-double")).toBeNull());
    expect(window.location.search).toContain("job=27");
    expect(window.location.search).not.toContain("dest=applications");
  });

  it("falls back to a clean Browse when there is no recorded origin (direct link)", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?dest=applications&prepare=27");
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByTestId("workspace-double");

    await userEvent.click(screen.getByRole("button", { name: "double-back" }));
    await waitFor(() => expect(screen.queryByTestId("workspace-double")).toBeNull());
    expect(window.location.search).not.toContain("dest=");
    expect(window.location.search).not.toContain("prepare=");
    await screen.findByRole("button", { name: FIRST_ROW });
  });

  it("mobile: Prepare from the phone modal and goBack returns to the correct result", async () => {
    stubViewport(390);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?view=remote");
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByRole("button", { name: FIRST_ROW });

    // Phone: explicit selection opens the modal detail.
    await userEvent.click(screen.getByRole("button", { name: FIRST_ROW }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(
      within(dialog).getByRole("button", { name: `Prepare application for ${FIRST_ROW}` }),
    );
    await screen.findByTestId("workspace-double");
    expect(lastRoot(handle)).toEqual({ kind: "prepare", handle: 27 });
    expect(screen.queryByRole("dialog")).toBeNull();

    // Return: the filtered list and the explicit selection are restored.
    await userEvent.click(screen.getByRole("button", { name: "double-back" }));
    await waitFor(() => expect(screen.queryByTestId("workspace-double")).toBeNull());
    expect(window.location.search).toContain("view=remote");
    expect(window.location.search).toContain("job=27");
    await screen.findByRole("dialog");
  });
});

// --- Navigation callbacks -------------------------------------------------------------------------

describe("ApplicationNavigation callbacks", () => {
  it("openBoard, openProfile, openApplication and goToStep update the URL root", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    window.history.replaceState(null, "", "/?dest=applications&prepare=27");
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByTestId("workspace-double");

    await userEvent.click(screen.getByRole("button", { name: "double-open-101" }));
    await waitFor(() => expect(lastRoot(handle)).toEqual({ kind: "application", id: 101 }));
    expect(window.location.search).toContain("application=101");
    expect(window.location.search).not.toContain("prepare=");

    await userEvent.click(screen.getByRole("button", { name: "double-board" }));
    await waitFor(() => expect(lastRoot(handle)).toEqual({ kind: "board" }));
    expect(window.location.search).not.toContain("application=");

    await userEvent.click(screen.getByRole("button", { name: "double-profile" }));
    await waitFor(() => expect(lastRoot(handle)).toEqual({ kind: "profile" }));
    expect(window.location.search).toContain("dest=profile");

    await userEvent.click(screen.getByRole("button", { name: "double-step-cv" }));
    // Task 14 — the controller is the sole step owner (persisted via the
    // server-backed draft.progress). The host deliberately OMITS the
    // unsupported URL step parameter rather than ship a write-only value that
    // diverges on browser Back/reload, so goToStep leaves the URL untouched.
    expect(window.location.search).not.toContain("step=");
    // A step jump never replaces the root.
    expect(lastRoot(handle)).toEqual({ kind: "profile" });
  });

  it("the Career profile entry button opens the profile root", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByRole("button", { name: FIRST_ROW });
    await userEvent.click(screen.getByRole("button", { name: FIRST_ROW }));
    const pane = await findDetailPane();
    await userEvent.click(within(pane).getByRole("button", { name: "Career profile" }));
    await screen.findByTestId("workspace-double");
    expect(lastRoot(handle)).toEqual({ kind: "profile" });
    expect(window.location.search).toContain("dest=profile");
  });
});

// --- Dirty-navigation guard -------------------------------------------------------------

describe("canLeaveWorkspace guard", () => {
  it("refuses shell navigation and goBack while the guard refuses, allows when it accepts", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    let allow = false;
    window.history.replaceState(null, "", "/?dest=applications");
    render(
      <App applicationWorkspace={makeDouble(handle, { canLeaveWorkspace: () => allow })} />,
    );
    await screen.findByTestId("workspace-double");

    // Shell navigation away is refused.
    await userEvent.click(screen.getByRole("link", { name: "Browse" }));
    expect(window.location.search).toContain("dest=applications");
    expect(screen.getByTestId("workspace-double")).toBeInTheDocument();

    // goBack is refused too.
    await userEvent.click(screen.getByRole("button", { name: "double-back" }));
    expect(window.location.search).toContain("dest=applications");

    // Root-changing callbacks are refused as well.
    await userEvent.click(screen.getByRole("button", { name: "double-profile" }));
    expect(window.location.search).toContain("dest=applications");

    // The guard accepts: navigation proceeds.
    allow = true;
    await userEvent.click(screen.getByRole("link", { name: "Browse" }));
    await waitFor(() => expect(window.location.search).not.toContain("dest=applications"));
    expect(screen.queryByTestId("workspace-double")).toBeNull();
  });
});

// --- Focus entry --------------------------------------------------------------------------

describe("Focus entry", () => {
  it("renders Prepare in the Focus detail and navigates with the exact handle", async () => {
    stubViewport(1440);
    installApi();
    const handle: DoubleHandle = { roots: [], navigation: null };
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByRole("button", { name: FIRST_ROW });

    await userEvent.click(screen.getByRole("button", { name: "Focus on current results" }));
    const dialog = await screen.findByRole("dialog", { name: "Focus mode" });
    const prepare = await within(dialog).findByRole("button", {
      name: `Prepare application for ${FIRST_ROW}`,
    });
    await userEvent.click(prepare);

    await screen.findByTestId("workspace-double");
    expect(window.location.search).toContain("prepare=27");
    expect(lastRoot(handle)).toEqual({ kind: "prepare", handle: 27 });
    // The Focus session ended with the navigation.
    expect(screen.queryByRole("dialog", { name: "Focus mode" })).toBeNull();
  });

  it("disables Prepare during a write and never fires it when leaving Focus mid-write", async () => {
    stubViewport(1440);
    const api = installApi({ holdNextWrite: true });
    const handle: DoubleHandle = { roots: [], navigation: null };
    render(<App applicationWorkspace={makeDouble(handle)} />);
    await screen.findByRole("button", { name: FIRST_ROW });

    await userEvent.click(screen.getByRole("button", { name: "Focus on current results" }));
    const dialog = await screen.findByRole("dialog", { name: "Focus mode" });

    // Start a save write and hold it.
    await userEvent.click(within(dialog).getByRole("button", { name: /Save & next/ }));
    await waitFor(() => expect(api.writeHeld).toBe(true));

    // While the write is in flight, Prepare is disabled with a reason.
    const prepare = within(dialog).getByRole("button", {
      name: `Prepare application for ${FIRST_ROW}`,
    });
    expect(prepare).toBeDisabled();
    expect(
      within(dialog).getByText("Available once the current change finishes."),
    ).toBeInTheDocument();

    // Leave Focus during the write: no prepare navigation may fire.
    await userEvent.click(within(dialog).getByRole("button", { name: /Exit focus/ }));
    api.releaseWrite();
    await act(async () => {});
    expect(window.location.search).not.toContain("prepare=");
    expect(window.location.search).not.toContain("dest=applications");
    expect(screen.queryByTestId("workspace-double")).toBeNull();
  });
});
