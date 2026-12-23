import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { ALL_JOBS, SUMMARY, jsonResponse, queryJobs } from "./test/fixtures";
import type { Job, ReviewActionResult } from "./types";

/**
 * Pre-PR correction pass: Focus correctness regression tests.
 *
 * Bug 1 — An obsolete save-continuation from a previous Focus session must
 * never repopulate advanceRef or change navigation in a new session.
 * Bug 2 — Save controls and handlers (including the S shortcut) must be
 * guarded on fresh, actionable, matching DISPLAYED evidence. Error-only
 * content (a 409/404 detail) can never enable or fire a write.
 * Bug 3 — Ordinary exit preserves the last visible ID across re-entry;
 * navigation/lifecycle/removal exits clear it.
 *
 * All data is synthetic; the network is fully mocked.
 */

interface Decision {
  state: "saved" | "dismissed";
  basis: string;
}

function installApi(
  options: {
    /** Hold the next PUT /review/vacancies/* response until releaseWrite() */
    holdNextWrite?: boolean;
    /** Hold the first GET /jobs after a write until releaseJobs() */
    holdJobsAfterWrite?: boolean;
    /** Return 409 not_in_discovery_feed for GET /jobs/{id} (list presentation) */
    detailNotInFeed?: number;
    /** Return 404 for GET /jobs/{id} */
    detailNotFound?: number;
    /** Remove this job id from the next GET /jobs list read after a write */
    removeOnNextRead?: number;
  } = {},
) {
  const calls: string[] = [];
  const decisions = new Map<number, Decision>();
  let writeCount = 0;
  let writeHeld: (() => void) | null = null;
  let jobsHeld: (() => void) | null = null;
  let lastAction: { id: number; previous: Decision | null } | null = null;
  let removeId: number | null = null;

  const jobWithPersonal = (job: Job): Job => {
    const decision = decisions.get(job.id);
    return {
      ...job,
      personal_state: decision?.state ?? "unreviewed",
      action_basis: job.action_basis ?? `basis-${job.id}`,
    };
  };

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = String(input);
    calls.push(url + (init?.body ? ` ${String(init.body)}` : ""));
    if (url.startsWith("/catalog/summary")) return jsonResponse(SUMMARY);
    if (url.startsWith("/review/undo") && init?.method === "POST") {
      if (lastAction) {
        if (lastAction.previous) decisions.set(lastAction.id, lastAction.previous);
        else decisions.delete(lastAction.id);
      }
      lastAction = null;
      return jsonResponse({
        ok: true,
        changed: true,
        target: { kind: "vacancy", id: 0 },
        state: "unreviewed",
        decision_id: null,
        decided_at: null,
        undo_receipt: null,
      } satisfies ReviewActionResult);
    }
    const vacancyMatch = url.match(/^\/review\/vacancies\/(\d+)$/);
    if (vacancyMatch && init?.method === "PUT") {
      const id = Number(vacancyMatch[1]);
      const body = JSON.parse(String(init.body)) as { state: "saved" | "dismissed" | "unreviewed"; basis: string };
      if (options.holdNextWrite && writeHeld === null) {
        await new Promise<void>((resolve) => {
          writeHeld = resolve;
        });
      }
      const previous = decisions.get(id) ?? null;
      const expectedBasis = previous?.basis ?? `basis-${id}`;
      if (body.basis !== expectedBasis) {
        return jsonResponse({ detail: { error: "invalid_basis", message: "invalid basis" } }, 409);
      }
      writeCount += 1;
      lastAction = { id, previous };
      if (body.state === "unreviewed") decisions.delete(id);
      else decisions.set(id, { state: body.state, basis: body.basis });
      if (options.removeOnNextRead !== undefined) removeId = options.removeOnNextRead;
      const result: ReviewActionResult = {
        ok: true,
        changed: true,
        target: { kind: "vacancy", id },
        state: body.state,
        decision_id: body.state === "unreviewed" ? null : writeCount,
        decided_at: body.state === "unreviewed" ? null : "2026-12-07T12:00:00Z",
        undo_receipt: `receipt-${writeCount}`,
      };
      return jsonResponse(result);
    }
    if (url.startsWith("/review") && (!init?.method || init.method === "GET")) {
      return jsonResponse({
        items: [],
        tab: "saved",
        limit: 25,
        offset: 0,
        total: 0,
        counts: { saved: decisions.size, dismissed: 0, conflicts: 0 },
        now: "2026-12-07T12:00:00Z",
      });
    }
    if (url.startsWith("/jobs/")) {
      const id = Number(url.slice("/jobs/".length).split("?")[0]);
      if (options.detailNotInFeed === id) {
        return jsonResponse(
          {
            detail: {
              error: "not_in_discovery_feed",
              message:
                "This vacancy is not in the current discovery feed at this clock (no qualifying occurrence). Retained evidence may still be inspectable.",
              inspect_path: `/jobs/${id}?availability=inspect`,
            },
          },
          409,
        );
      }
      if (options.detailNotFound === id) {
        return jsonResponse({ detail: { error: "not_found", message: "unknown job id" } }, 404);
      }
      const job = ALL_JOBS.find((item) => item.id === id);
      return job ? jsonResponse(jobWithPersonal(job)) : jsonResponse({ detail: "unknown job" }, 404);
    }
    if (url.startsWith("/jobs")) {
      if (writeCount > 0 && options.holdJobsAfterWrite && jobsHeld === null) {
        await new Promise<void>((resolve) => {
          jobsHeld = resolve;
        });
      }
      const list = queryJobs(new URLSearchParams(url.split("?")[1] ?? ""));
      const items = list.items
        .filter((job) => decisions.get(job.id)?.state !== "dismissed")
        .filter((job) => job.id !== removeId)
        .map(jobWithPersonal);
      if (removeId !== null) removeId = null; // one-shot removal
      return jsonResponse({ ...list, items, total: items.length });
    }
    if (url.startsWith("/live/")) return jsonResponse({ items: [] });
    return jsonResponse({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return {
    calls,
    decisions,
    fetchMock,
    get writeCount() { return writeCount; },
    get writeHeld() { return writeHeld !== null; },
    get jobsHeld() { return jobsHeld !== null; },
    releaseWrite: () => writeHeld?.(),
    releaseJobs: () => jobsHeld?.(),
  };
}

function stubViewport(width: number) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => {
      const matches =
        query === "(max-width: 780px)" ? width <= 780 : query === "(min-width: 1151px)" ? width >= 1151 : false;
      return {
        get matches() { return matches; },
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

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function enterFocus() {
  const button = await screen.findByRole("button", { name: "Focus on current results" });
  await userEvent.click(button);
  return screen.findByRole("dialog", { name: "Focus mode" });
}

/** Fire a keyboard event on the dialog (helper for shortcut tests). */
function fireKey(element: HTMLElement, key: string) {
  act(() => {
    element.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  });
}

describe("Focus correctness: Bug 1 — stale save continuation cannot repopulate advanceRef", () => {
  it("exiting during a held save write and re-entering does not advance from the obsolete continuation", async () => {
    stubViewport(1280);
    const api = installApi({ holdNextWrite: true });
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    // Enter Focus on the first row (id 27, newest first).
    const dialog = await enterFocus();
    expect(dialog.textContent).toContain("1 of 20");

    // Click Save & next — the PUT is held by the mock.
    const primary = within(dialog).getByRole("button", { name: "Save & next" });
    await userEvent.click(primary);
    await waitFor(() => expect(api.writeHeld).toBe(true));

    // Exit Focus BEFORE the write resolves.
    await userEvent.click(within(dialog).getByRole("button", { name: /Exit focus/ }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument(),
    );

    // Release the held write — it succeeds on the server.
    await act(async () => api.releaseWrite());
    await waitFor(() => expect(api.writeCount).toBe(1));
    expect(api.decisions.get(27)?.state).toBe("saved");

    // Re-enter Focus. The obsolete continuation must NOT have populated
    // advanceRef: we start at the first row, not advanced by a stale completion.
    const dialog2 = await enterFocus();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100));
    });
    expect(dialog2.textContent).toContain("1 of 20");
    expect(api.writeCount).toBe(1);
  });

  it("a stale continuation during browser Back does not change navigation on re-entry", async () => {
    stubViewport(1280);
    const api = installApi({ holdNextWrite: true });
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    const dialog = await enterFocus();
    expect(dialog.textContent).toContain("1 of 20");

    const primary = within(dialog).getByRole("button", { name: "Save & next" });
    await userEvent.click(primary);
    await waitFor(() => expect(api.writeHeld).toBe(true));

    // Simulate browser Back (popstate) while the write is held.
    act(() => {
      window.history.pushState(null, "", "/?view=local");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument(),
    );

    // Release the write — it succeeds but must not affect the new context.
    await act(async () => api.releaseWrite());
    await waitFor(() => expect(api.writeCount).toBe(1));

    // Navigate back to the bare URL and re-enter Focus.
    act(() => {
      window.history.pushState(null, "", "/");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });
    const dialog2 = await enterFocus();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100));
    });
    expect(dialog2.textContent).toContain("1 of 20");
    expect(api.writeCount).toBe(1);
  });
});

describe("Focus correctness: Bug 2 — save guarded on fresh, actionable, matching displayed evidence", () => {
  it("disables Save & next and blocks the S shortcut when the detail returns 409 not_in_discovery_feed", async () => {
    stubViewport(1280);
    // Job 25 (Engineer Role 25) is in /jobs but its detail returns 409.
    const api = installApi({ detailNotInFeed: 25 });
    window.history.replaceState(null, "", "/?job=25");
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    // Wait for the detail error to surface in the pane.
    await screen.findByText(/not in the current discovery feed/i);

    // Enter Focus — the current position is job 25 (the explicit selection).
    const dialog = await enterFocus();

    // The detail body inside Focus shows the error, not actionable content.
    await within(dialog).findByText(/not in the current discovery feed/i);

    // Save & next must be disabled: the displayed evidence is error-only.
    const primary = within(dialog).queryByRole("button", { name: /Save/ });
    expect(primary).not.toBeNull();
    expect(primary).toBeDisabled();

    // The S shortcut must not fire a write either.
    fireKey(dialog, "s");
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(api.writeCount).toBe(0);
    expect(
      api.calls.filter((call) => call.startsWith("/review/vacancies/")),
    ).toHaveLength(0);
  });

  it("disables Save & next when the detail returns 404", async () => {
    stubViewport(1280);
    const api = installApi({ detailNotFound: 25 });
    window.history.replaceState(null, "", "/?job=25");
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });
    await screen.findByText(/unknown job id/i);

    const dialog = await enterFocus();
    await within(dialog).findByText(/unknown job id/i);

    const primary = within(dialog).queryByRole("button", { name: /Save/ });
    expect(primary).not.toBeNull();
    expect(primary).toBeDisabled();

    fireKey(dialog, "s");
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(api.writeCount).toBe(0);
  });

  it("save works on a healthy row after navigating away from an error row", async () => {
    stubViewport(1280);
    const api = installApi({ detailNotInFeed: 25 });
    window.history.replaceState(null, "", "/?job=25");
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });
    await screen.findByText(/not in the current discovery feed/i);

    // Job 25 is at position 3 in newest-first order (27, 26, 25, 24, ...).
    const dialog = await enterFocus();
    expect(dialog.textContent).toContain("3 of 20");
    await within(dialog).findByText(/not in the current discovery feed/i);

    // Save is blocked on the error row.
    fireKey(dialog, "s");
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(api.writeCount).toBe(0);

    // Move to the next role (position 4, job 24) — its detail is healthy.
    const next = within(dialog).getByRole("button", { name: "Next role" });
    await userEvent.click(next);
    await waitFor(() => expect(dialog.textContent).toContain("4 of 20"));

    // The next role has fresh, actionable evidence: save fires exactly once.
    const primary = within(dialog).getByRole("button", { name: "Save & next" });
    expect(primary).toBeEnabled();
    await userEvent.click(primary);
    await waitFor(() => expect(api.writeCount).toBe(1));
  });
});

describe("Focus correctness: Defect 1 — row-set change within session releases pending and latch", () => {
  it("save & next with another row removed on refresh keeps navigation usable (no lock)", async () => {
    stubViewport(1280);
    // Job 27 is first in newest-first order. Job 26 is second.
    // After saving 27, the server removes 26 on the next list read.
    const api = installApi({ removeOnNextRead: 26 });
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    const dialog = await enterFocus();
    expect(dialog.textContent).toContain("1 of 20");

    // Save & next on role 1 (job 27). The write succeeds; the refetch removes
    // job 26 (a DIFFERENT row), changing the row set within the same session.
    await userEvent.click(within(dialog).getByRole("button", { name: "Save & next" }));
    await waitFor(() => expect(api.writeCount).toBe(1));

    // Wait for the refetch to settle (the row set has changed).
    await waitFor(() => {
      expect(api.calls.filter((c) => c.startsWith("/jobs?")).length).toBeGreaterThanOrEqual(2);
    });
    // Give effects a chance to run.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100));
    });

    // The write is confirmed: Saved label and Undo are visible.
    expect(dialog.textContent).toContain("Saved");

    // Defect: Skip and Next were locked (pending never released). After the
    // fix they must be enabled so the user can manually advance.
    const skip = within(dialog).queryByRole("button", { name: /^Skip/ });
    const nextNav = within(dialog).queryByRole("button", { name: "Next role" });
    // The current role (27) is still present. It was saved, so the primary
    // control becomes "Next" and Skip should be enabled for manual advance.
    if (skip) expect(skip).toBeEnabled();
    if (nextNav) expect(nextNav).toBeEnabled();

    // Manual advance must work: clicking the primary control moves forward.
    const primary = dialog.querySelector<HTMLButtonElement>(".rr-focus-primary");
    if (primary && !primary.disabled) {
      await userEvent.click(primary);
      await waitFor(() => {
        const text = dialog.textContent ?? "";
        expect(text).not.toContain("1 of 20");
      });
    }

    // Exactly one write — no repeat from a stale path.
    expect(api.writeCount).toBe(1);
  });

  it("current-row disappearance still exits honestly when the saved row itself is removed", async () => {
    stubViewport(1280);
    // Save role 1 (job 27), and the server removes job 27 itself on refresh.
    const api = installApi({ removeOnNextRead: 27 });
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    const dialog = await enterFocus();
    expect(dialog.textContent).toContain("1 of 20");

    await userEvent.click(within(dialog).getByRole("button", { name: "Save & next" }));
    await waitFor(() => expect(api.writeCount).toBe(1));

    // The saved row itself disappeared: Focus must exit with an honest notice.
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument(),
    );
    expect(
      await screen.findByText(/no longer on (the current page|this page)/i),
    ).toBeInTheDocument();
    expect(api.writeCount).toBe(1);
  });
});

describe("Focus correctness: Defect 2 — explicit selection supersedes resume", () => {
  it("desktop exit syncs the pane selection to the last focused role (replace, no history)", async () => {
    stubViewport(1280);
    installApi();
    // Explicitly select job 27 first.
    window.history.replaceState(null, "", "/?job=27");
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });
    const historyLength = window.history.length;

    // Enter Focus (opens on 27), skip to the next role (26), exit.
    const dialog = await enterFocus();
    await userEvent.click(within(dialog).getByRole("button", { name: "Next role" }));
    await userEvent.click(within(dialog).getByRole("button", { name: /Exit focus/ }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument(),
    );

    // Defect: the pane still showed 31 (the old selection). After the fix the
    // URL job param is synced (via replace) to the last focused role (26).
    await waitFor(() => {
      expect(new URLSearchParams(window.location.search).get("job")).toBe("26");
    });
    // No per-step history: replace does not add entries.
    expect(window.history.length).toBe(historyLength);
  });

  it("explicit selection after exit supersedes the saved resume position", async () => {
    stubViewport(1280);
    installApi();
    window.history.replaceState(null, "", "/?job=27");
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    // Enter Focus on 27, skip to 26, exit. Resume saves 26.
    const dialog = await enterFocus();
    await userEvent.click(within(dialog).getByRole("button", { name: "Next role" }));
    expect(dialog.textContent).toContain("2 of 20");
    await userEvent.click(within(dialog).getByRole("button", { name: /Exit focus/ }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument(),
    );

    // Now explicitly select a DIFFERENT role (25) via the list.
    await userEvent.click(screen.getByRole("button", { name: "Engineer Role 25" }));
    await waitFor(() =>
      expect(new URLSearchParams(window.location.search).get("job")).toBe("25"),
    );

    // Re-enter Focus: must open 25 (explicit selection), not resume 26.
    const dialog2 = await enterFocus();
    // Job 25 is at position 3 in newest-first order (27, 26, 25, ...).
    expect(dialog2.textContent).toContain("3 of 20");
    expect(dialog2.textContent).toContain("Engineer Role 25");
  });

  it("reopening without a selection resumes the last focused role", async () => {
    stubViewport(1280);
    installApi();
    window.history.replaceState(null, "", "/?job=27");
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    // Enter Focus on 27, skip to 26, exit.
    const dialog = await enterFocus();
    await userEvent.click(within(dialog).getByRole("button", { name: "Next role" }));
    await userEvent.click(within(dialog).getByRole("button", { name: /Exit focus/ }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument(),
    );

    // Clear the explicit selection (close the detail pane).
    const closeBtn = screen.queryByRole("button", { name: "Close detail" });
    if (closeBtn) {
      await userEvent.click(closeBtn);
      await waitFor(() =>
        expect(new URLSearchParams(window.location.search).get("job")).toBeNull(),
      );
    }

    // Re-enter Focus without a selection: must resume 26 (position 2).
    const dialog2 = await enterFocus();
    expect(dialog2.textContent).toContain("2 of 20");
  });

  it("exiting with a write in flight, then selecting another role and reopening, opens the new selection", async () => {
    stubViewport(1280);
    const api = installApi({ holdNextWrite: true });
    window.history.replaceState(null, "", "/?job=27");
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    // Enter Focus on 27, start Save & next (write held).
    const dialog = await enterFocus();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save & next" }));
    await waitFor(() => expect(api.writeHeld).toBe(true));

    // Exit before the write resolves.
    await userEvent.click(within(dialog).getByRole("button", { name: /Exit focus/ }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument(),
    );

    // Release the write — it succeeds but must not affect navigation.
    await act(async () => api.releaseWrite());
    await waitFor(() => expect(api.writeCount).toBe(1));

    // Select a different role (25) explicitly.
    await userEvent.click(screen.getByRole("button", { name: "Engineer Role 25" }));
    await waitFor(() =>
      expect(new URLSearchParams(window.location.search).get("job")).toBe("25"),
    );

    // Re-enter Focus: must open 25, not be affected by the stale write or resume.
    const dialog2 = await enterFocus();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100));
    });
    expect(dialog2.textContent).toContain("3 of 20");
    expect(dialog2.textContent).toContain("Engineer Role 25");
    expect(api.writeCount).toBe(1);
  });
});

describe("Focus correctness: Bug 3 — position preserved across ordinary exit and re-entry", () => {
  it("re-entering Focus after an ordinary exit resumes at the last visible role", async () => {
    stubViewport(1280);
    installApi();
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    // Enter Focus, skip to the second role, exit.
    const dialog = await enterFocus();
    expect(dialog.textContent).toContain("1 of 20");
    await userEvent.click(within(dialog).getByRole("button", { name: "Next role" }));
    expect(dialog.textContent).toContain("2 of 20");
    await userEvent.click(within(dialog).getByRole("button", { name: /Exit focus/ }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument(),
    );

    // Re-enter: must resume at role 2, not role 1.
    const dialog2 = await enterFocus();
    expect(dialog2.textContent).toContain("2 of 20");
  });

  it("resumes at the advanced position after a confirmed Save & next and ordinary exit", async () => {
    stubViewport(1280);
    const api = installApi();
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    const dialog = await enterFocus();
    expect(dialog.textContent).toContain("1 of 20");

    // Save & next on role 1 — confirms and advances to role 2.
    await userEvent.click(within(dialog).getByRole("button", { name: "Save & next" }));
    await waitFor(() => expect(dialog.textContent).toContain("2 of 20"));
    expect(api.writeCount).toBe(1);

    // Ordinary exit, then re-enter: resume at role 2 (the post-advance position).
    await userEvent.click(within(dialog).getByRole("button", { name: /Exit focus/ }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument(),
    );
    const dialog2 = await enterFocus();
    expect(dialog2.textContent).toContain("2 of 20");
  });

  it("clears the resume position on a real query change", async () => {
    stubViewport(1280);
    installApi();
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    // Enter Focus, move to role 2, exit.
    const dialog = await enterFocus();
    await userEvent.click(within(dialog).getByRole("button", { name: "Next role" }));
    expect(dialog.textContent).toContain("2 of 20");
    await userEvent.click(within(dialog).getByRole("button", { name: /Exit focus/ }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument(),
    );

    // Change the query (search) — a real context change.
    const search = screen.getByLabelText("Search text");
    await userEvent.type(search, "python");
    await waitFor(() =>
      expect(screen.getAllByText("Remote Python Developer").length).toBeGreaterThan(0),
    );

    // Re-enter Focus: the result set changed, so resume must not apply.
    const dialog2 = await enterFocus();
    expect(dialog2.textContent).toContain("1 of 1");
  });

  it("clears the resume position on browser Back navigation", async () => {
    stubViewport(1280);
    installApi();
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    // Enter Focus, move to role 2, exit.
    const dialog = await enterFocus();
    await userEvent.click(within(dialog).getByRole("button", { name: "Next role" }));
    expect(dialog.textContent).toContain("2 of 20");
    await userEvent.click(within(dialog).getByRole("button", { name: /Exit focus/ }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument(),
    );

    // Browser Back — a navigation event that clears resume state.
    act(() => {
      window.history.pushState(null, "", "/?view=local");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    await screen.findByText(/matching jobs/);

    // Navigate forward back to the original URL.
    act(() => {
      window.history.pushState(null, "", "/");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });

    // Re-enter: resume was cleared by the navigation, so start at role 1.
    const dialog2 = await enterFocus();
    expect(dialog2.textContent).toContain("1 of 20");
  });
});
