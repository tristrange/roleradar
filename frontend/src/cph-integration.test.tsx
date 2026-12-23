import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { ALL_JOBS, SUMMARY, jsonResponse, queryJobs } from "./test/fixtures";
import type { Job, ReviewActionResult, ReviewList } from "./types";

interface Decision {
  state: "saved" | "dismissed";
  basis: string;
}

function installApi(
  options: {
    failNextWrite?: number;
    holdNextWrite?: boolean;
    holdJobsAfterWrite?: boolean;
    removeOnWrite?: number;
  } = {},
) {
  const calls: string[] = [];
  const decisions = new Map<number, Decision>();
  let writeCount = 0;
  let failuresRemaining = options.failNextWrite ? 1 : 0;
  let failureStatus = options.failNextWrite ?? 409;
  let writeHeld: (() => void) | null = null;
  let jobsHeld: (() => void) | null = null;
  let removedJobId: number | null = null;
  let lastAction: { id: number; previous: Decision | null } | null = null;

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
      if (failuresRemaining > 0) {
        failuresRemaining -= 1;
        return jsonResponse({ detail: { error: "stale_basis", message: "stale basis; refresh and retry" } }, failureStatus);
      }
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
      if (body.state !== "unreviewed" && previous && previous.state !== body.state) {
        return jsonResponse({ detail: { error: "invalid_transition", message: "restore first" } }, 409);
      }
      writeCount += 1;
      lastAction = { id, previous };
      if (body.state === "unreviewed") decisions.delete(id);
      else decisions.set(id, { state: body.state, basis: body.basis });
      if (options.removeOnWrite === id) {
        decisions.delete(id);
        removedJobId = id;
      }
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
      const empty: ReviewList = {
        items: [],
        tab: "saved",
        limit: 25,
        offset: 0,
        total: 0,
        counts: { saved: decisions.size, dismissed: 0, conflicts: 0 },
        now: "2026-12-07T12:00:00Z",
      };
      return jsonResponse(empty);
    }
    if (url.startsWith("/jobs/")) {
      const id = Number(url.slice("/jobs/".length).split("?")[0]);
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
        .filter((job) => removedJobId !== job.id)
        .map(jobWithPersonal);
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

function stubViewport(initialWidth: number) {
  let width = initialWidth;
  const listeners = new Set<{ query: string; callback: (event: MediaQueryListEvent) => void }>();
  const matches = (query: string) => {
    if (query === "(max-width: 780px)") return width <= 780;
    if (query === "(min-width: 1151px)") return width >= 1151;
    return false;
  };
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => {
      const mql = {
        get matches() { return matches(query); },
        media: query,
        onchange: null,
        addEventListener: (_: string, callback: (event: MediaQueryListEvent) => void) => {
          listeners.add({ query, callback });
        },
        removeEventListener: (_: string, callback: (event: MediaQueryListEvent) => void) => {
          for (const listener of listeners) {
            if (listener.query === query && listener.callback === callback) listeners.delete(listener);
          }
        },
        addListener: () => {},
        removeListener: () => {},
        dispatchEvent: () => true,
      };
      return mql as unknown as MediaQueryList;
    }),
  );
  return {
    setWidth(next: number) {
      width = next;
      for (const listener of [...listeners]) {
        listener.callback({ matches: matches(listener.query), media: listener.query } as MediaQueryListEvent);
      }
    },
  };
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Copenhagen integration workspace", () => {
  it("auto-previews the first fresh desktop row without URL or detail fetch, then uses explicit detail", async () => {
    stubViewport(1280);
    const api = installApi();
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });
    const preview = await screen.findByRole("region", { name: "Junior Vintage Backend Engineer" });
    expect(preview).toBeInTheDocument();
    expect(window.location.search).toBe("");
    expect(api.calls.filter((call) => call.startsWith("/jobs/"))).toHaveLength(0);
    expect(document.querySelector(".app")).not.toHaveAttribute("inert");

    await userEvent.click(screen.getByRole("button", { name: "Engineer Role 25" }));
    await waitFor(() => expect(window.location.search).toContain("job=25"));
    expect(await screen.findByRole("region", { name: "Engineer Role 25" })).toBeInTheDocument();
    expect(api.calls.some((call) => call.startsWith("/jobs/25?"))).toBe(true);
  });

  it("keeps automatic-preview Undo in one app-level feedback slot", async () => {
    stubViewport(1280);
    const api = installApi();
    render(<App />);
    const preview = await screen.findByRole("region", { name: "Junior Vintage Backend Engineer" });
    const row = (await screen.findByRole("button", { name: "Engineer Role 25" })).closest(".job-row") as HTMLElement;
    await userEvent.click(within(row).getByRole("button", { name: "Save Engineer Role 25" }));
    const undo = await screen.findByRole("button", { name: /Undo Saved Engineer Role 25/ });
    expect(undo.closest(".rr-review-feedback")).not.toBeNull();
    expect(within(preview).queryByRole("button", { name: /Undo / })).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /Undo / })).toHaveLength(1);
    expect(api.writeCount).toBe(1);
  });

  it("keeps phone list-only until explicit selection and preserves that selection across resize", async () => {
    const viewport = stubViewport(390);
    const api = installApi();
    render(<App />);
    const first = await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });
    expect(screen.queryByRole("region")).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.calls.filter((call) => call.startsWith("/jobs/"))).toHaveLength(0);

    await userEvent.click(first);
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(window.location.search).toContain("job=27");
    act(() => viewport.setWidth(1280));
    expect(await screen.findByRole("region", { name: "Junior Vintage Backend Engineer" })).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    act(() => viewport.setWidth(390));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(window.location.search).toContain("job=27");
  });

  it("enters and exits Focus in memory without history or write spam", async () => {
    stubViewport(1280);
    const api = installApi();
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });
    const historyLength = window.history.length;
    await userEvent.click(screen.getByRole("button", { name: "Focus on current results" }));
    const dialog = await screen.findByRole("dialog", { name: "Focus mode" });
    expect(dialog.textContent).toContain("1 of 20");
    expect(within(dialog).queryByRole("button", { name: "Save Junior Vintage Backend Engineer" })).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Dismiss Junior Vintage Backend Engineer" })).not.toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Next role" }));
    expect(dialog.textContent).toContain("2 of 20");
    expect(api.writeCount).toBe(0);
    // In-session navigation never touches the URL or history.
    expect(new URLSearchParams(window.location.search).get("job")).toBeNull();
    expect(window.history.length).toBe(historyLength);
    await userEvent.click(within(dialog).getByRole("button", { name: /Exit focus/ }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument());
    // Desktop exit syncs the pane selection via URL replacement (no new
    // history entry): the job param reflects the last focused role.
    await waitFor(() =>
      expect(new URLSearchParams(window.location.search).get("job")).not.toBeNull(),
    );
    expect(window.history.length).toBe(historyLength);
  });

  it("advances once only after a confirmed save and settled authoritative results", async () => {
    stubViewport(1280);
    const api = installApi();
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });
    await userEvent.click(screen.getByRole("button", { name: "Focus on current results" }));
    const dialog = await screen.findByRole("dialog", { name: "Focus mode" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Save & next" }));
    await waitFor(() => expect(dialog.textContent).toContain("2 of 20"));
    expect(api.writeCount).toBe(1);
    const write = api.calls.find((call) => call.startsWith("/review/vacancies/27 "));
    expect(write).toContain('"state":"saved"');
    expect(write).toContain('"basis":"basis-27"');
    expect(api.decisions.get(27)?.state).toBe("saved");
  });

  it("releases the Focus latch after rejection and retries without an advance on the failed write", async () => {
    stubViewport(1280);
    const api = installApi({ failNextWrite: 409 });
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });
    await userEvent.click(screen.getByRole("button", { name: "Focus on current results" }));
    const dialog = await screen.findByRole("dialog", { name: "Focus mode" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Save & next" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/stale basis/i);
    expect(dialog.textContent).toContain("1 of 20");
    const retry = within(dialog).getByRole("button", { name: "Save & next" });
    await waitFor(() => expect(retry).toBeEnabled());
    await userEvent.click(retry);
    await waitFor(() => expect(dialog.textContent).toContain("2 of 20"));
    expect(api.writeCount).toBe(1);
    expect(api.calls.filter((call) => call.startsWith("/review/vacancies/27 "))).toHaveLength(2);
  });

  it("keeps the same Focus shell mounted while the post-save results read is pending", async () => {
    stubViewport(1280);
    const api = installApi({ holdJobsAfterWrite: true });
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });
    await userEvent.click(screen.getByRole("button", { name: "Focus on current results" }));
    const dialog = await screen.findByRole("dialog", { name: "Focus mode" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Save & next" }));
    await waitFor(() => expect(api.jobsHeld).toBe(true));
    expect(screen.getByRole("dialog", { name: "Focus mode" })).toBe(dialog);
    await waitFor(() => expect(dialog.textContent).toContain("Loading vacancy"));
    expect(dialog.querySelector(".rr-detail-title")?.textContent).not.toBe("Junior Vintage Backend Engineer");
    expect(dialog.querySelector(".rr-detail-body")?.textContent ?? "").not.toContain("Junior Vintage Backend Engineer");
    expect(dialog.textContent).toContain("1 of 20");
    await act(async () => api.releaseJobs());
    await waitFor(() => expect(dialog.textContent).toContain("2 of 20"));
    expect(screen.getByRole("dialog", { name: "Focus mode" })).toBe(dialog);
    expect(api.writeCount).toBe(1);
  });

  it("returns to results without advancing when a confirmed save removes the current row", async () => {
    stubViewport(1280);
    const api = installApi({ removeOnWrite: 27 });
    render(<App />);
    await screen.findByRole("button", { name: "Junior Vintage Backend Engineer" });
    const url = window.location.href;
    await userEvent.click(screen.getByRole("button", { name: "Focus on current results" }));
    const dialog = await screen.findByRole("dialog", { name: "Focus mode" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Save & next" }));

    expect(await screen.findByText(/no longer on (the current page|this page)/i)).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "Focus mode" })).not.toBeInTheDocument();
    expect(api.writeCount).toBe(1);
    expect(api.calls.filter((call) => call.startsWith("/review/vacancies/27 "))).toHaveLength(1);
    expect(window.location.href).toBe(url);
  });
});
