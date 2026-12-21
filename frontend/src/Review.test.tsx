import { StrictMode } from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { ALL_JOBS, SUMMARY, jsonResponse, queryJobs } from "./test/fixtures";
import type { Job, ReviewList, ReviewRow, ReviewTab } from "./types";

/**
 * M07A frontend tests (ADR 0008): the Review destination, review actions on
 * discovery rows and in the detail dialog, optimistic updates, Undo, the
 * live-search note and mode-C isolation. Synthetic fixtures only; the mock
 * API mimics the /review contract (basis-bound writes, one undo receipt).
 */

interface MockDecision {
  id: number;
  vacancyId: number;
  state: "saved" | "dismissed";
  decidedAt: string;
  basis: string;
  reference?: { vacancy_id: number; resolution: string; reason: string };
}

function installMockApi(
  options: {
    failNextWrite?: boolean;
    transportFailNextWrite?: boolean;
    staleOnce?: boolean;
    withReference?: boolean;
    seedSaved?: number[];
    holdNextWrite?: boolean;
  } = {},
) {
  const calls: string[] = [];
  const bodies: string[] = [];
  let nextDecisionId = 100;
  let stalePending = options.staleOnce ?? false;
  let undoReceipt: string | null = null;
  let lastAction: { vacancyId: number; prev: MockDecision | null } | null = null;
  const decisions = new Map<number, MockDecision>();
  for (const id of options.seedSaved ?? []) {
    const d: MockDecision = {
      id: nextDecisionId++,
      vacancyId: id,
      state: "saved",
      decidedAt: "2026-12-07T11:00:00+00:00",
      basis: `basis-${id}`,
    };
    decisions.set(d.id, d);
  }
  let releaseWrite: (() => void) | null = null;
  if (options.withReference) {
    const ref: MockDecision = {
      id: 900,
      vacancyId: 4242,
      state: "saved",
      decidedAt: "2026-12-06T09:00:00+00:00",
      basis: "ref-basis-900",
      reference: { vacancy_id: 4242, resolution: "Reference needs review", reason: "anchor_erased" },
    };
    decisions.set(900, ref);
  }

  const jobWithPersonal = (j: Job): Job => {
    const d = [...decisions.values()].find((x) => x.vacancyId === j.id && !x.reference);
    return { ...j, personal_state: d ? d.state : "unreviewed", action_basis: `basis-${j.id}` };
  };

  const reviewList = (tab: ReviewTab, limit: number, offset: number): ReviewList => {
    const rows: ReviewRow[] = [];
    const now = "2026-12-07T12:00:00+00:00";
    for (const d of [...decisions.values()].sort((a, b) => b.id - a.id)) {
      if (d.reference) {
        if (d.state === tab || tab === "conflicts") {
          if (d.state === tab) {
            rows.push({
              kind: "reference",
              decision_id: d.id,
              state: d.state,
              decided_at: d.decidedAt,
              reference: d.reference,
              basis: d.basis,
            });
          }
        }
        continue;
      }
      const job = ALL_JOBS.find((j) => j.id === d.vacancyId);
      if (!job) continue;
      if (tab === "conflicts") continue; // no conflicts in this mock unless added
      if (d.state !== tab) continue;
      rows.push({
        kind: "vacancy",
        job: jobWithPersonal(job),
        personal: {
          state: d.state,
          decision_ids: [d.id],
          decided_at: d.decidedAt,
          conflict: null,
          basis: d.basis,
        },
      });
    }
    const counts = {
      saved: [...decisions.values()].filter((d) => d.state === "saved").length,
      dismissed: [...decisions.values()].filter((d) => d.state === "dismissed").length,
      conflicts: 0,
    };
    void now;
    const items = rows.slice(offset, offset + limit);
    return { items, tab, limit, offset, total: rows.length, counts, now: "2026-12-07T12:00:00+00:00" };
  };

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = String(input);
    calls.push(url + (init?.body ? ` ${init.body}` : ""));
    if (init?.body) bodies.push(String(init.body));
    if (url.startsWith("/review/undo") && init?.method === "POST") {
      const body = JSON.parse(String(init.body)) as { receipt: string };
      if (body.receipt !== undoReceipt) {
        return jsonResponse({ detail: { error: "unknown_receipt", message: "no undo receipt is held" } }, 409);
      }
      if (lastAction) {
        if (lastAction.prev) decisions.set(lastAction.prev.id, lastAction.prev);
        else decisions.delete([...decisions.values()].find((d) => d.vacancyId === lastAction!.vacancyId && !d.reference)?.id ?? -1);
      }
      undoReceipt = null;
      lastAction = null;
      return jsonResponse({ ok: true, changed: true, target: { kind: "vacancy", id: 0 }, state: "unreviewed", decision_id: null, decided_at: null, undo_receipt: null });
    }
    const vacMatch = url.match(/^\/review\/vacancies\/(\d+)$/);
    if (vacMatch && init?.method === "PUT") {
      if (options.transportFailNextWrite) {
        // A lost response: the fetch itself rejects (no HTTP status at all).
        throw new TypeError("fetch failed");
      }
      if (stalePending) {
        stalePending = false;
        return jsonResponse({ detail: { error: "stale_basis", message: "the identity or decision state changed; read fresh and retry" } }, 409);
      }
      if (options.holdNextWrite && releaseWrite === null) {
        await new Promise<void>((resolve) => {
          releaseWrite = resolve;
        });
      }
      if (options.failNextWrite) {
        return jsonResponse({ detail: { error: "writer_busy", message: "another catalog writer holds the database lock; retry shortly" } }, 503);
      }
      const id = Number(vacMatch[1]);
      const body = JSON.parse(String(init.body)) as { state: string; basis: string };
      if (body.basis !== `basis-${id}`) {
        return jsonResponse({ detail: { error: "invalid_basis", message: "the action basis is invalid for this target" } }, 409);
      }
      const existing = [...decisions.values()].find((d) => d.vacancyId === id && !d.reference);
      if (body.state === "unreviewed") {
        lastAction = { vacancyId: id, prev: existing ?? null };
        if (existing) decisions.delete(existing.id);
        undoReceipt = `rcpt-${id}-restore`;
        return jsonResponse({ ok: true, changed: true, target: { kind: "vacancy", id }, state: "unreviewed", decision_id: null, decided_at: null, undo_receipt: undoReceipt });
      }
      if (existing && existing.state !== body.state) {
        return jsonResponse({ detail: { error: "invalid_transition", message: "restore first" } }, 409);
      }
      if (existing) {
        return jsonResponse({ ok: true, changed: false, target: { kind: "vacancy", id }, state: existing.state, decision_id: existing.id, decided_at: existing.decidedAt, undo_receipt: undoReceipt });
      }
      lastAction = { vacancyId: id, prev: null };
      const d: MockDecision = {
        id: nextDecisionId++,
        vacancyId: id,
        state: body.state as "saved" | "dismissed",
        decidedAt: "2026-12-07T12:00:00+00:00",
        basis: body.basis,
      };
      decisions.set(d.id, d);
      undoReceipt = `rcpt-${d.id}`;
      return jsonResponse({ ok: true, changed: true, target: { kind: "vacancy", id }, state: d.state, decision_id: d.id, decided_at: d.decidedAt, undo_receipt: undoReceipt });
    }
    const decMatch = url.match(/^\/review\/decisions\/(\d+)$/);
    if (decMatch && init?.method === "PUT") {
      if (options.failNextWrite) {
        return jsonResponse({ detail: { error: "writer_busy", message: "another catalog writer holds the database lock; retry shortly" } }, 503);
      }
      const id = Number(decMatch[1]);
      const d = decisions.get(id);
      if (!d) return jsonResponse({ detail: { error: "unknown_target", message: "unknown decision" } }, 404);
      decisions.delete(id);
      undoReceipt = `rcpt-dec-${id}`;
      return jsonResponse({ ok: true, changed: true, target: { kind: "decision", id }, state: "unreviewed", decision_id: null, decided_at: null, undo_receipt: undoReceipt });
    }
    if (url.startsWith("/review")) {
      const [path, qs] = url.split("?");
      void path;
      const p = new URLSearchParams(qs ?? "");
      const tab = (p.get("tab") ?? "saved") as ReviewTab;
      const limit = Number(p.get("limit") ?? "25");
      const offset = Number(p.get("offset") ?? "0");
      return jsonResponse(reviewList(tab, limit, offset));
    }
    if (url.startsWith("/catalog/summary")) return jsonResponse(SUMMARY);
    if (url.startsWith("/ingestion-runs")) return jsonResponse({ items: [], limit: 10, offset: 0, total: 0 });
    if (url.startsWith("/sources")) return jsonResponse({ items: [], now: "2026-12-07T12:00:00+00:00" });
    if (url.startsWith("/jobs/")) {
      const id = Number(url.slice("/jobs/".length).split("?")[0]);
      // 9999 simulates an absorbed-handle alias: the detail serves the
      // canonical vacancy but binds the action basis to the requested handle.
      if (id === 9999) {
        const found = ALL_JOBS[0];
        return jsonResponse({ ...jobWithPersonal(found), resolved_from: 9999, action_basis: "basis-9999" });
      }
      const found = ALL_JOBS.find((j) => j.id === id);
      if (!found) return jsonResponse({ detail: "unknown job id" }, 404);
      return jsonResponse(jobWithPersonal(found));
    }
    if (url.startsWith("/jobs")) {
      const [, qs] = url.split("?");
      const list = queryJobs(new URLSearchParams(qs ?? ""));
      const dismissed = new Set([...decisions.values()].filter((d) => d.state === "dismissed" && !d.reference).map((d) => d.vacancyId));
      const items = list.items.filter((j) => !dismissed.has(j.id)).map(jobWithPersonal);
      return jsonResponse({ ...list, items, total: items.length });
    }
    if (url.startsWith("/live/boards")) {
      return jsonResponse({
        items: [{ key: "lever-veo", display_name: "Lever — Veo", site_url: "https://jobs.lever.co/veo" }],
      });
    }
    if (url.startsWith("/live/search-sources")) return jsonResponse({ items: [] });
    if (url.startsWith("/live/lookup")) {
      return jsonResponse({
        status: "ok",
        source: { key: "lever-veo", name: "Lever — Veo", url: "https://jobs.lever.co/veo" },
        looked_up_at: "2026-12-07T12:00:00+00:00",
        items: [
          {
            title: "Senior Backend Engineer (live)",
            employer_label: "Veo",
            location_text: "Copenhagen",
            geography_text: null,
            work_mode: "hybrid",
            employment_type: "Full-time",
            listing_url: "https://jobs.lever.co/veo/abc",
            apply_url: "https://jobs.lever.co/veo/abc/apply",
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
      });
    }
    if (url.startsWith("/live/")) return jsonResponse({ detail: "Not Found" }, 404);
    return jsonResponse({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, bodies, decisions, fetchMock, releaseWrite: () => releaseWrite?.() };
}

function renderAppAt(url: string) {
  window.history.replaceState(null, "", url);
  return render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

describe("M07A Review destination", () => {
  it("opens Saved by default with the three tabs, counts and rows", async () => {
    installMockApi({ seedSaved: [ALL_JOBS[0].id] });
    renderAppAt("/?dest=review");
    await screen.findByText("Review — your decisions");
    const savedTab = screen.getByRole("button", { name: /Saved/ });
    expect(savedTab).toHaveAttribute("aria-pressed", "true");
    // Counts label the tabs (Review counts, unfiltered).
    expect(within(savedTab).getByText("1")).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByText(/Review counts: 1 saved · 0 dismissed · 0 conflicts/)).toBeTruthy(),
    );
    // The saved vacancy row is listed with its decision date and Restore.
    const firstTitle = ALL_JOBS[0].title ?? `vacancy #${ALL_JOBS[0].id}`;
    expect(screen.getByText(firstTitle)).toBeTruthy();
    expect(
      screen.getByRole("button", { name: new RegExp(`Restore ${firstTitle}`, "i") }),
    ).toBeTruthy();
    // Dismissed tab is empty with a useful empty state.
    await userEvent.click(screen.getByRole("button", { name: /Dismissed/ }));
    expect(await screen.findByText(/No dismissed vacancies/)).toBeTruthy();
    // Conflicts tab likewise.
    await userEvent.click(screen.getByRole("button", { name: /Conflicts/ }));
    expect(await screen.findByText(/No conflicting decisions/)).toBeTruthy();
  });

  it("shows a withheld reference without a Restore action or instructions", async () => {
    const { decisions } = installMockApi();
    decisions.set(901, {
      id: 901,
      vacancyId: 4243,
      state: "saved",
      decidedAt: "2026-12-06T09:00:00+00:00",
      basis: "",
      reference: {
        vacancy_id: 4243,
        resolution: "Withheld in private mode",
        reason: "withheld_private_exclusion",
      },
    });
    renderAppAt("/?dest=review");

    expect(await screen.findByText("Withheld in private mode")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Restore decision 901/ })).toBeNull();
    expect(screen.queryByText(/Restore clears the personal decision/)).toBeNull();
  });

  it("renders a reference-only row with plain description, action date and Restore", async () => {
    installMockApi({ withReference: true });
    renderAppAt("/?dest=review");
    await screen.findByText("Reference needs review");
    expect(screen.getByText(/Reference #4242 · decision #900/)).toBeTruthy();
    expect(screen.getByText(/acted 2026-12-06 09:00 UTC/)).toBeTruthy();
    expect(screen.getByText(/Restore clears the personal decision/)).toBeTruthy();
    const restore = screen.getByRole("button", { name: /Restore decision 900/ });
    await userEvent.click(restore);
    await waitFor(() =>
      expect(screen.queryByText("Reference needs review")).toBeNull(),
    );
  });
});

describe("M07A review actions on discovery rows", () => {
  it("saves from a row: disclosure with aria-expanded, optimistic Saved label, PUT with the basis, Undo bar", async () => {
    const mock = installMockApi();
    renderAppAt("/");
    const firstTitle = (await screen.findAllByRole("button", { name: /Engineer|Developer|Designer/i }))[0];
    const rowEl = firstTitle.closest(".job-row") as HTMLElement;
    const toggle = within(rowEl).getByRole("button", { name: /Review actions for/i });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const saveBtn = within(rowEl).getByRole("button", { name: "Save" });
    await userEvent.click(saveBtn);
    // The PUT carried the row's basis and the desired state.
    await waitFor(() =>
      expect(mock.bodies.some((b) => b.includes('"state":"saved"') && b.includes('"basis":"basis-'))).toBe(true),
    );
    const putCall = mock.calls.find((c) => c.startsWith("/review/vacancies/") && c.includes("PUT") === false && c.includes('"state":"saved"'));
    void putCall;
    // Optimistic + committed: the row shows a Saved label.
    await waitFor(() => expect(within(rowEl).queryByText("Saved")).toBeTruthy());
    // Undo bar is reachable and announced.
    const undo = await screen.findByRole("button", { name: /Undo / });
    await userEvent.click(undo);
    await waitFor(() =>
      expect(mock.bodies.some((b) => b.includes('"receipt":"rcpt-'))).toBe(true),
    );
    await waitFor(() => expect(screen.queryByRole("button", { name: /Undo / })).toBeNull());
  });

  it("dismisses a row optimistically, hides it, and restores it at the prior position on a known failure", async () => {
    const mock = installMockApi({ holdNextWrite: true, failNextWrite: true });
    renderAppAt("/");
    const titles = await screen.findAllByRole("button", { name: /Engineer|Developer|Designer/i });
    const target = titles[1];
    const rowEl = target.closest(".job-row") as HTMLElement;
    const beforeCount = document.querySelectorAll(".job-list .job-row").length;
    await userEvent.click(within(rowEl).getByRole("button", { name: /Review actions for/i }));
    await userEvent.click(within(rowEl).getByRole("button", { name: "Dismiss" }));
    // Optimistically hidden while the write is held.
    await waitFor(() =>
      expect(document.querySelectorAll(".job-list .job-row").length).toBe(beforeCount - 1),
    );
    // Release the held write: the 503 failure restores the row at its prior
    // position and shows a busy/stale error with an explicit path.
    mock.releaseWrite();
    await waitFor(() =>
      expect(document.querySelectorAll(".job-list .job-row").length).toBe(beforeCount),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(/lock|busy/i);
    expect(mock.bodies.some((b) => b.includes('"state":"dismissed"'))).toBe(true);
  });

  it("exposes the same actions in the detail dialog with Undo inside the focus trap", async () => {
    installMockApi();
    renderAppAt("/");
    const title = (await screen.findAllByRole("button", { name: /Engineer|Developer|Designer/i }))[0];
    await userEvent.click(title);
    const dialog = await screen.findByRole("dialog");
    const section = within(dialog).getByText("Review", { selector: "h3" });
    void section;
    const toggle = within(dialog).getByRole("button", { name: /Review actions for/i });
    await userEvent.click(toggle);
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    // Undo is inside the dialog while it is open.
    const undo = await within(dialog).findByRole("button", { name: /Undo / });
    // Tab from the Undo button stays inside the dialog (focus trap).
    undo.focus();
    await userEvent.keyboard("{Tab}");
    expect(dialog.contains(document.activeElement)).toBe(true);
    await userEvent.click(undo);
    await waitFor(() => expect(within(dialog).queryByRole("button", { name: /Undo / })).toBeNull());
  });
});

describe("M07A review-action review fixes (Codex findings)", () => {
  it("sends detail actions to the originally requested alias handle, not the canonical id", async () => {
    const mock = installMockApi();
    renderAppAt("/?job=9999");
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: /Review actions for/i }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mock.calls.some((c) => c.startsWith("/review/vacancies/9999 ") && c.includes('"state":"saved"'))).toBe(true),
    );
    expect(mock.calls.some((c) => c.startsWith("/review/vacancies/1 "))).toBe(false);
  });

  it("treats a transport failure as uncertain: rereads server state before reporting", async () => {
    const mock = installMockApi({ transportFailNextWrite: true });
    renderAppAt("/");
    const title = (await screen.findAllByRole("button", { name: /Engineer|Developer|Designer/i }))[0];
    const rowEl = title.closest(".job-row") as HTMLElement;
    await userEvent.click(within(rowEl).getByRole("button", { name: /Review actions for/i }));
    await userEvent.click(within(rowEl).getByRole("button", { name: "Save" }));
    // The fetch rejected with a TypeError (no HTTP status): the hook reports an
    // uncertain outcome, not a definitive failure.
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/could not be confirmed|refreshed from the server/i);
    // ... and it refetched the list AFTER the failed PUT (server state wins).
    await waitFor(() => {
      const putIdx = mock.calls.findIndex((c) => c.startsWith("/review/vacancies/"));
      expect(putIdx).toBeGreaterThanOrEqual(0);
      expect(mock.calls.slice(putIdx + 1).some((c) => c.startsWith("/jobs?"))).toBe(true);
    });
  });

  it("refreshes projections after a stale-basis 409 so a retry succeeds", async () => {
    const mock = installMockApi({ staleOnce: true });
    renderAppAt("/");
    const title = (await screen.findAllByRole("button", { name: /Engineer|Developer|Designer/i }))[0];
    const rowEl = title.closest(".job-row") as HTMLElement;
    await userEvent.click(within(rowEl).getByRole("button", { name: /Review actions for/i }));
    await userEvent.click(within(rowEl).getByRole("button", { name: "Save" }));
    // The 409 is shown AND the list was refetched afterwards (fresh basis).
    const alerts = await screen.findAllByRole("alert");
    expect(alerts.some((a) => /stale|changed|fresh/i.test(a.textContent ?? ""))).toBe(true);
    await waitFor(() => {
      const putIdx = mock.calls.findIndex((c) => c.startsWith("/review/vacancies/"));
      expect(putIdx).toBeGreaterThanOrEqual(0);
      expect(mock.calls.slice(putIdx + 1).some((c) => c.startsWith("/jobs?"))).toBe(true);
    });
    // Retry after the refresh: re-query the row (the refetch re-rendered the
    // list), the second PUT succeeds and the row shows Saved.
    const title2 = (await screen.findAllByRole("button", { name: /Engineer|Developer|Designer/i }))[0];
    const rowEl2 = title2.closest(".job-row") as HTMLElement;
    await userEvent.click(within(rowEl2).getByRole("button", { name: /Review actions for/i }));
    await userEvent.click(within(rowEl2).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(within(rowEl2).queryByText("Saved")).toBeTruthy());
    expect(mock.calls.filter((c) => c.startsWith("/review/vacancies/")).length).toBe(2);
  });

  it("keeps focus inside the detail dialog when the disclosure collapses after an action", async () => {
    installMockApi();
    renderAppAt("/?job=1");
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: /Review actions for/i }));
    const saveBtn = within(dialog).getByRole("button", { name: "Save" });
    saveBtn.focus();
    await userEvent.click(saveBtn);
    // The action button unmounted with the disclosure; focus stayed on the
    // surviving toggle inside the dialog (focus trap keeps intercepting Tab).
    await waitFor(() => {
      if (!dialog.contains(document.activeElement)) {
        throw new Error("activeElement=" + (document.activeElement?.outerHTML ?? "null").slice(0, 200));
      }
    });
    const toggle = within(dialog).getByRole("button", { name: /Review actions for/i });
    expect(document.activeElement).toBe(toggle);
  });

  it("keeps focus inside the detail dialog after Undo reconciles", async () => {
    installMockApi();
    renderAppAt("/?job=1");
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: /Review actions for/i }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    const undo = await within(dialog).findByRole("button", { name: /Undo / });
    undo.focus();
    await userEvent.click(undo);
    // The Undo button unmounted and the detail refetched; focus is restored to
    // a surviving control inside the dialog, so the focus trap still works.
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    expect(document.activeElement).not.toBe(document.body);
  });

  it("returns focus to the same row's review toggle after a discovery-row Save reconciles", async () => {
    installMockApi();
    renderAppAt("/");
    const title = (await screen.findAllByRole("button", { name: /Engineer|Developer|Designer/i }))[0];
    const rowEl = title.closest(".job-row") as HTMLElement;
    await userEvent.click(within(rowEl).getByRole("button", { name: /Review actions for/i }));
    await userEvent.click(within(rowEl).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(within(rowEl).queryByText("Saved")).toBeTruthy());
    // The action button unmounted with the disclosure and the list refetched:
    // focus is back on the surviving review toggle of the same row.
    await waitFor(() => {
      const ae = document.activeElement;
      expect(ae?.classList.contains("review-toggle")).toBe(true);
      expect(ae?.closest(".job-row")).not.toBeNull();
    });
  });

  it("moves keyboard focus to the results heading after a successful Review-row restore", async () => {
    installMockApi({ withReference: true });
    renderAppAt("/?dest=review");
    const restore = await screen.findByRole("button", { name: /Restore decision 900/ });
    restore.focus();
    await userEvent.click(restore);
    // The row is removed by the committed restore; focus must not fall to <body>.
    await waitFor(() => expect(screen.queryByRole("button", { name: /Restore decision 900/ })).toBeNull());
    await waitFor(() => expect(document.activeElement).not.toBe(document.body));
    expect(document.activeElement?.classList.contains("results-heading")).toBe(true);
  });

  it("releases the Review row's pending state after a rejected restore so it can be retried", async () => {
    installMockApi({ withReference: true, failNextWrite: true });
    renderAppAt("/?dest=review");
    const restore = await screen.findByRole("button", { name: /Restore decision 900/ });
    await userEvent.click(restore);
    const alerts = await screen.findAllByRole("alert");
    expect(alerts.some((a) => /lock|busy/i.test(a.textContent ?? ""))).toBe(true);
    // The pending key was released: the button is enabled again for a retry.
    await waitFor(() => expect(restore).not.toBeDisabled());
  });
});

describe("M07A live search isolation", () => {
  it("shows the transient note near the live result header and renders no review actions in live rows", async () => {
    installMockApi();
    renderAppAt("/?dest=live");
    const boardBtn = await screen.findByRole("button", { name: /Lever — Veo/i });
    await userEvent.click(boardBtn);
    // The one-time explanation appears near the result set header.
    expect(
      await screen.findByText("Live results are temporary. Save and dismiss are available for vacancies in your catalog."),
    ).toBeTruthy();
    // The live row renders with its listing link but NO review actions.
    await screen.findByText("Senior Backend Engineer (live)");
    expect(screen.queryByRole("button", { name: /Review actions/i })).toBeNull();
    expect(screen.getByRole("link", { name: /Open original listing|listing/i })).toBeTruthy();
  });
});
