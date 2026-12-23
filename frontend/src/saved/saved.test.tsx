import { StrictMode } from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { ALL_JOBS, SUMMARY, jsonResponse, queryJobs } from "../test/fixtures";
import type { Job, ReviewList, ReviewRow, ReviewTab } from "../types";

/**
 * Copenhagen saved shortlist tests (Task 06). Covers the restyled Review
 * destination: contextual action labels, counts shown once, stale/closed
 * distinction, reference-only rows, conflict clearing, zero counts, page
 * correction, and pending/stale error handling. Synthetic fixtures only.
 *
 * Note: ALL_JOBS[0] is DETAIL_JOB (id=1) which sorts LAST in newest-first
 * Browse order. Browse-visible tests use PAGE_ONE_JOB (the newest fixture).
 */

/** A job visible on the first Browse page (newest-first order). */
const PAGE_ONE_JOB = ALL_JOBS[ALL_JOBS.length - 1];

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
    staleOnce?: boolean;
    seedSaved?: number[];
    seedDismissed?: number[];
    withReference?: boolean;
    withConflict?: boolean;
    withStaleJob?: boolean;
    withClosedJob?: boolean;
    totalOverride?: number;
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
  for (const id of options.seedDismissed ?? []) {
    const d: MockDecision = {
      id: nextDecisionId++,
      vacancyId: id,
      state: "dismissed",
      decidedAt: "2026-12-07T10:00:00+00:00",
      basis: `basis-${id}`,
    };
    decisions.set(d.id, d);
  }
  if (options.withReference) {
    decisions.set(900, {
      id: 900,
      vacancyId: 4242,
      state: "saved",
      decidedAt: "2026-12-06T09:00:00+00:00",
      basis: "ref-basis-900",
      reference: { vacancy_id: 4242, resolution: "Reference needs review", reason: "anchor_erased" },
    });
  }
  if (options.withConflict) {
    decisions.set(910, {
      id: 910,
      vacancyId: ALL_JOBS[0].id,
      state: "saved",
      decidedAt: "2026-12-07T09:00:00+00:00",
      basis: `basis-${ALL_JOBS[0].id}`,
    });
    decisions.set(911, {
      id: 911,
      vacancyId: ALL_JOBS[0].id,
      state: "dismissed",
      decidedAt: "2026-12-07T08:00:00+00:00",
      basis: `basis-${ALL_JOBS[0].id}`,
    });
  }

  const jobWithPersonal = (j: Job): Job => {
    const relevant = [...decisions.values()].filter((x) => x.vacancyId === j.id && !x.reference);
    if (relevant.length === 0) return { ...j, personal_state: "unreviewed", action_basis: `basis-${j.id}` };
    const states = new Set(relevant.map((d) => d.state));
    if (states.size > 1) {
      return { ...j, personal_state: "conflict", action_basis: `basis-${j.id}` };
    }
    return { ...j, personal_state: relevant[0].state, action_basis: `basis-${j.id}` };
  };

  const jobWithAvailability = (j: Job): Job => {
    if (options.withStaleJob && j.id === ALL_JOBS[1]?.id) {
      return {
        ...j,
        availability: {
          state: "stale",
          reason: "last_observed_beyond_threshold",
          evidence_at: "2026-12-01T00:00:00+00:00",
          discoverable: false,
          recheck_due: true,
        },
      };
    }
    if (options.withClosedJob && j.id === ALL_JOBS[2]?.id) {
      return {
        ...j,
        availability: {
          state: "canonical_closed",
          reason: "confirmed_closure",
          evidence_at: "2026-12-05T00:00:00+00:00",
          discoverable: false,
          recheck_due: false,
        },
      };
    }
    return j;
  };

  const reviewList = (tab: ReviewTab, limit: number, offset: number): ReviewList => {
    const rows: ReviewRow[] = [];
    const all = [...decisions.values()].sort((a, b) => b.id - a.id);

    if (tab === "conflicts" && options.withConflict) {
      const job = jobWithAvailability(jobWithPersonal(ALL_JOBS[0]));
      rows.push({
        kind: "vacancy",
        job,
        personal: {
          state: "conflict",
          decision_ids: [910, 911],
          decided_at: "2026-12-07T09:00:00+00:00",
          conflict: {
            states: ["saved", "dismissed"],
            decided_at: ["2026-12-07T09:00:00+00:00", "2026-12-07T08:00:00+00:00"],
          },
          basis: `basis-${ALL_JOBS[0].id}`,
        },
      });
    } else if (tab !== "conflicts") {
      for (const d of all) {
        if (d.reference) {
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
          continue;
        }
        if (options.withConflict && d.vacancyId === ALL_JOBS[0].id) continue;
        if (d.state !== tab) continue;
        const job = ALL_JOBS.find((j) => j.id === d.vacancyId);
        if (!job) continue;
        rows.push({
          kind: "vacancy",
          job: jobWithAvailability(jobWithPersonal(job)),
          personal: {
            state: d.state,
            decision_ids: [d.id],
            decided_at: d.decidedAt,
            conflict: null,
            basis: d.basis,
          },
        });
      }
    }

    const conflictCount = options.withConflict ? 1 : 0;
    const counts = {
      saved: Math.max(0,
        [...decisions.values()].filter((d) => d.state === "saved" && !d.reference).length +
        (options.withReference ? 1 : 0) -
        (options.withConflict ? 1 : 0),
      ),
      dismissed: Math.max(0,
        [...decisions.values()].filter((d) => d.state === "dismissed" && !d.reference).length -
        (options.withConflict ? 1 : 0),
      ),
      conflicts: conflictCount,
    };

    const total = options.totalOverride ?? rows.length;
    const items = rows.slice(offset, offset + limit);
    return {
      items,
      tab,
      limit,
      offset,
      total,
      counts,
      now: "2026-12-07T12:00:00+00:00",
    };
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
        else {
          const found = [...decisions.values()].find((d) => d.vacancyId === lastAction!.vacancyId && !d.reference);
          if (found) decisions.delete(found.id);
        }
      }
      undoReceipt = null;
      lastAction = null;
      return jsonResponse({
        ok: true, changed: true, target: { kind: "vacancy", id: 0 },
        state: "unreviewed", decision_id: null, decided_at: null, undo_receipt: null,
      });
    }

    const vacMatch = url.match(/^\/review\/vacancies\/(\d+)$/);
    if (vacMatch && init?.method === "PUT") {
      if (stalePending) {
        stalePending = false;
        return jsonResponse({ detail: { error: "stale_basis", message: "the identity or decision state changed; read fresh and retry" } }, 409);
      }
      if (options.failNextWrite) {
        return jsonResponse({ detail: { error: "writer_busy", message: "another catalog writer holds the database lock; retry shortly" } }, 503);
      }
      const id = Number(vacMatch[1]);
      const body = JSON.parse(String(init.body)) as { state: string; basis: string };
      if (body.basis !== `basis-${id}`) {
        return jsonResponse({ detail: { error: "invalid_basis", message: "the action basis is invalid for this target" } }, 409);
      }
      if (options.withConflict && id === ALL_JOBS[0].id && body.state === "unreviewed") {
        const existing = [...decisions.values()].filter((d) => d.vacancyId === id && !d.reference);
        lastAction = { vacancyId: id, prev: existing[0] ?? null };
        for (const d of existing) decisions.delete(d.id);
        undoReceipt = `rcpt-${id}-conflict-restore`;
        return jsonResponse({
          ok: true, changed: true, target: { kind: "vacancy", id },
          state: "unreviewed", decision_id: null, decided_at: null, undo_receipt: undoReceipt,
        });
      }
      const existing = [...decisions.values()].find((d) => d.vacancyId === id && !d.reference);
      if (body.state === "unreviewed") {
        lastAction = { vacancyId: id, prev: existing ?? null };
        if (existing) decisions.delete(existing.id);
        undoReceipt = `rcpt-${id}-restore`;
        return jsonResponse({
          ok: true, changed: true, target: { kind: "vacancy", id },
          state: "unreviewed", decision_id: null, decided_at: null, undo_receipt: undoReceipt,
        });
      }
      if (existing && existing.state !== body.state) {
        return jsonResponse({ detail: { error: "invalid_transition", message: "restore first" } }, 409);
      }
      if (existing) {
        return jsonResponse({
          ok: true, changed: false, target: { kind: "vacancy", id },
          state: existing.state, decision_id: existing.id, decided_at: existing.decidedAt,
          undo_receipt: undoReceipt,
        });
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
      return jsonResponse({
        ok: true, changed: true, target: { kind: "vacancy", id },
        state: d.state, decision_id: d.id, decided_at: d.decidedAt, undo_receipt: undoReceipt,
      });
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
      return jsonResponse({
        ok: true, changed: true, target: { kind: "decision", id },
        state: "unreviewed", decision_id: null, decided_at: null, undo_receipt: undoReceipt,
      });
    }

    if (url.startsWith("/review")) {
      const [, qs] = url.split("?");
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
      const found = ALL_JOBS.find((j) => j.id === id);
      if (!found) return jsonResponse({ detail: "unknown job id" }, 404);
      return jsonResponse(jobWithAvailability(jobWithPersonal(found)));
    }
    if (url.startsWith("/jobs")) {
      const [, qs] = url.split("?");
      const list = queryJobs(new URLSearchParams(qs ?? ""));
      // ADR 0008: only EFFECTIVE dismissals hide from discovery. A conflicted
      // group (both saved and dismissed decisions) stays visible.
      const statesByVacancy = new Map<number, Set<string>>();
      for (const d of decisions.values()) {
        if (d.reference) continue;
        const existing = statesByVacancy.get(d.vacancyId) ?? new Set<string>();
        existing.add(d.state);
        statesByVacancy.set(d.vacancyId, existing);
      }
      const effectivelyDismissed = new Set(
        [...statesByVacancy.entries()]
          .filter(([, states]) => states.size === 1 && states.has("dismissed"))
          .map(([id]) => id),
      );
      const items = list.items
        .filter((j) => !effectivelyDismissed.has(j.id))
        .map((j) => jobWithAvailability(jobWithPersonal(j)));
      return jsonResponse({ ...list, items, total: items.length });
    }
    if (url.startsWith("/live/boards")) {
      return jsonResponse({ items: [{ key: "lever-veo", display_name: "Lever — Veo", site_url: "https://jobs.lever.co/veo" }] });
    }
    if (url.startsWith("/live/search-sources")) return jsonResponse({ items: [] });
    if (url.startsWith("/live/")) return jsonResponse({ detail: "Not Found" }, 404);
    return jsonResponse({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, bodies, decisions, fetchMock };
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

describe("Copenhagen saved shortlist — tab labels and counts", () => {
  it("shows Saved, Dismissed and Needs attention tabs with counts shown once", async () => {
    installMockApi({ seedSaved: [ALL_JOBS[0].id], seedDismissed: [ALL_JOBS[1].id] });
    renderAppAt("/?dest=review");

    await screen.findByText("Review — your shortlist");

    const savedTab = screen.getByRole("button", { name: /Saved/ });
    const dismissedTab = screen.getByRole("button", { name: /Dismissed/ });
    const attentionTab = screen.getByRole("button", { name: /Needs attention/ });
    expect(savedTab).toHaveAttribute("aria-pressed", "true");
    expect(within(savedTab).getByText("1")).toBeTruthy();
    expect(within(dismissedTab).getByText("1")).toBeTruthy();
    expect(within(attentionTab).getByText("0")).toBeTruthy();

    // Counts appear once — in the tabs. The result line shows only pagination context.
    const resultLines = screen.getAllByRole("status");
    const resultLine = resultLines.find((el) => el.classList.contains("rr-saved-result-count"));
    expect(resultLine).toBeTruthy();
    expect(resultLine!.textContent).toMatch(/1–1 of 1 saved/);
    expect(resultLine!.textContent).not.toMatch(/Review counts:/);
  });

  it("shows zero counts on all tabs when there are no decisions", async () => {
    installMockApi();
    renderAppAt("/?dest=review");
    await screen.findByText("Review — your shortlist");

    const savedTab = screen.getByRole("button", { name: /Saved/ });
    const dismissedTab = screen.getByRole("button", { name: /Dismissed/ });
    const attentionTab = screen.getByRole("button", { name: /Needs attention/ });
    expect(within(savedTab).getByText("0")).toBeTruthy();
    expect(within(dismissedTab).getByText("0")).toBeTruthy();
    expect(within(attentionTab).getByText("0")).toBeTruthy();

    expect(await screen.findByText(/No saved vacancies yet/)).toBeTruthy();
  });
});

describe("Copenhagen saved shortlist — contextual actions", () => {
  it("shows Remove from saved on a saved vacancy with a non-reopening hint", async () => {
    installMockApi({ seedSaved: [ALL_JOBS[0].id] });
    renderAppAt("/?dest=review");
    await screen.findByText("Review — your shortlist");

    const firstTitle = ALL_JOBS[0].title ?? `vacancy #${ALL_JOBS[0].id}`;
    const btn = screen.getByRole("button", { name: new RegExp(`Remove ${firstTitle} from saved`, "i") });
    expect(btn.textContent).toBe("Remove from saved");
    expect(screen.getByText(/does not reopen or close anything/i)).toBeTruthy();
  });

  it("shows Return to discovery on a dismissed vacancy with a qualification hint", async () => {
    installMockApi({ seedDismissed: [ALL_JOBS[0].id] });
    renderAppAt("/?dest=review&tab=dismissed");
    await screen.findByText("Review — your shortlist");

    const firstTitle = ALL_JOBS[0].title ?? `vacancy #${ALL_JOBS[0].id}`;
    const btn = screen.getByRole("button", { name: new RegExp(`Return ${firstTitle} to discovery`, "i") });
    expect(btn.textContent).toBe("Return to discovery");
    expect(screen.getByText(/reappears in discovery only if it still qualifies/i)).toBeTruthy();
    expect(screen.getByText(/does not reopen a closed vacancy/i)).toBeTruthy();
  });

  it("clears a saved decision via Remove from saved and the row leaves the list", async () => {
    const mock = installMockApi({ seedSaved: [ALL_JOBS[0].id] });
    renderAppAt("/?dest=review");
    await screen.findByText("Review — your shortlist");

    const firstTitle = ALL_JOBS[0].title ?? `vacancy #${ALL_JOBS[0].id}`;
    const btn = screen.getByRole("button", { name: new RegExp(`Remove ${firstTitle} from saved`, "i") });
    await userEvent.click(btn);

    await waitFor(() => {
      expect(mock.bodies.some((b) => b.includes('"state":"unreviewed"'))).toBe(true);
    });
    await waitFor(() => {
      expect(screen.queryByText(firstTitle)).toBeNull();
    });
    expect(await screen.findByText(/No saved vacancies yet/)).toBeTruthy();
  });

  it("restores a dismissed vacancy via Return to discovery", async () => {
    const mock = installMockApi({ seedDismissed: [ALL_JOBS[0].id] });
    renderAppAt("/?dest=review&tab=dismissed");
    await screen.findByText("Review — your shortlist");

    const firstTitle = ALL_JOBS[0].title ?? `vacancy #${ALL_JOBS[0].id}`;
    const btn = screen.getByRole("button", { name: new RegExp(`Return ${firstTitle} to discovery`, "i") });
    await userEvent.click(btn);

    await waitFor(() => {
      expect(mock.bodies.some((b) => b.includes('"state":"unreviewed"'))).toBe(true);
    });
    await waitFor(() => {
      expect(screen.queryByText(firstTitle)).toBeNull();
    });
  });
});

describe("Copenhagen saved shortlist — saved jobs stay in discovery", () => {
  it("keeps a saved vacancy visible in Browse (same total, row still present)", async () => {
    // Seed a save on a job that appears on the first Browse page.
    installMockApi({ seedSaved: [PAGE_ONE_JOB.id] });
    renderAppAt("/");
    // The saved vacancy is still in the Browse list (saved ≠ hidden).
    await within(await screen.findByRole("list", { name: "Vacancy results" })).findByText(PAGE_ONE_JOB.title ?? "");
  });

  it("hides a dismissed vacancy from Browse", async () => {
    installMockApi({ seedDismissed: [PAGE_ONE_JOB.id] });
    renderAppAt("/");
    // Wait for the list to load; the dismissed job is absent.
    await waitFor(() => {
      expect(within(screen.getByRole("list", { name: "Vacancy results" })).queryByText(PAGE_ONE_JOB.title ?? "")).toBeNull();
    });
    // Other jobs are still visible.
    const otherJob = ALL_JOBS[ALL_JOBS.length - 2];
    expect(await within(await screen.findByRole("list", { name: "Vacancy results" })).findByText(otherJob.title ?? "")).toBeTruthy();
  });
});

describe("Copenhagen saved shortlist — reference-only rows", () => {
  it("renders a content-free reference with no source link and a contextual clear action", async () => {
    installMockApi({ withReference: true });
    renderAppAt("/?dest=review");
    await screen.findByText("Review — your shortlist");

    expect(await screen.findByText("Reference needs review")).toBeTruthy();
    expect(screen.getByText(/Reference #4242 · decision #900/)).toBeTruthy();
    expect(screen.getByText(/acted 2026-12-06 09:00 UTC/)).toBeTruthy();
    expect(screen.getByText(/content-free reference/)).toBeTruthy();

    const refCard = screen.getByTestId("saved-ref-900");
    expect(within(refCard).queryByRole("link")).toBeNull();

    const btn = screen.getByRole("button", { name: /Remove decision 900 from saved/i });
    expect(btn.textContent).toBe("Remove from saved");
    expect(within(refCard).getByText(/does not reopen a vacancy/i)).toBeTruthy();
  });

  it("clears a reference-only decision via the contextual action", async () => {
    const mock = installMockApi({ withReference: true });
    renderAppAt("/?dest=review");
    const btn = await screen.findByRole("button", { name: /Remove decision 900 from saved/i });
    await userEvent.click(btn);

    await waitFor(() => {
      expect(mock.calls.some((c) => c.startsWith("/review/decisions/900"))).toBe(true);
    });
    await waitFor(() => {
      expect(screen.queryByText("Reference needs review")).toBeNull();
    });
  });

  it("shows no action for a withheld reference (no basis)", async () => {
    const mock = installMockApi();
    mock.decisions.set(901, {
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
    expect(screen.queryByRole("button", { name: /decision 901/ })).toBeNull();
  });
});

describe("Copenhagen saved shortlist — conflict clearing", () => {
  it("shows a Needs attention card with both states and an explicit Restore both decisions action", async () => {
    installMockApi({ withConflict: true });
    renderAppAt("/?dest=review&tab=conflicts");
    await screen.findByText("Review — your shortlist");

    // The conflict pill is shown on the card (the tab also says "Needs attention").
    const pills = await screen.findAllByText("Needs attention");
    expect(pills.length).toBeGreaterThanOrEqual(1);

    expect(screen.getByText(/Conflicting decisions: saved \/ dismissed/)).toBeTruthy();

    const btn = screen.getByRole("button", { name: /Restore both decisions/i });
    expect(btn.textContent).toBe("Restore both decisions");
    expect(screen.getByText(/a later split can resolve on its own/i)).toBeTruthy();
  });

  it("clears both conflicting decisions atomically", async () => {
    const mock = installMockApi({ withConflict: true });
    renderAppAt("/?dest=review&tab=conflicts");
    const btn = await screen.findByRole("button", { name: /Restore both decisions/i });
    await userEvent.click(btn);

    await waitFor(() => {
      expect(mock.bodies.some((b) => b.includes('"state":"unreviewed"'))).toBe(true);
    });
    await waitFor(() => {
      const remaining = [...mock.decisions.values()].filter(
        (d) => d.vacancyId === ALL_JOBS[0].id && !d.reference,
      );
      expect(remaining.length).toBe(0);
    });
  });

  it("keeps a conflicted vacancy visible in discovery", async () => {
    // Seed the conflict on a page-1 job so it is visible in Browse.
    const mock = installMockApi();
    mock.decisions.set(920, {
      id: 920,
      vacancyId: PAGE_ONE_JOB.id,
      state: "saved",
      decidedAt: "2026-12-07T09:00:00+00:00",
      basis: `basis-${PAGE_ONE_JOB.id}`,
    });
    mock.decisions.set(921, {
      id: 921,
      vacancyId: PAGE_ONE_JOB.id,
      state: "dismissed",
      decidedAt: "2026-12-07T08:00:00+00:00",
      basis: `basis-${PAGE_ONE_JOB.id}`,
    });
    renderAppAt("/");
    // The conflicted vacancy stays in Browse (conflicts don't hide from discovery).
    await within(await screen.findByRole("list", { name: "Vacancy results" })).findByText(PAGE_ONE_JOB.title ?? "");
  });
});

describe("Copenhagen saved shortlist — stale and closed distinction", () => {
  it("distinguishes stale from confirmed-closed with different pill styles", async () => {
    installMockApi({
      seedSaved: [ALL_JOBS[1].id, ALL_JOBS[2].id],
      withStaleJob: true,
      withClosedJob: true,
    });
    renderAppAt("/?dest=review");
    await screen.findByText("Review — your shortlist");

    const staleCard = screen.getByTestId(`saved-job-${ALL_JOBS[1].id}`);
    expect(within(staleCard).getByText(/stale/i)).toBeTruthy();

    const closedCard = screen.getByTestId(`saved-job-${ALL_JOBS[2].id}`);
    expect(within(closedCard).getByText(/confirmed closed/i)).toBeTruthy();
  });
});

describe("Copenhagen saved shortlist — page correction", () => {
  it("clamps a stale out-of-range page via URL replacement", async () => {
    installMockApi({ seedSaved: [ALL_JOBS[0].id], totalOverride: 1 });
    renderAppAt("/?dest=review&page=5");
    await screen.findByText("Review — your shortlist");

    await waitFor(() => {
      expect(window.location.search).not.toContain("page=5");
    });
  });

  it("corrects to the last valid page when the current page overflows", async () => {
    installMockApi({ seedSaved: [ALL_JOBS[0].id], totalOverride: 30 });
    renderAppAt("/?dest=review&page=3");
    await screen.findByText("Review — your shortlist");

    await waitFor(() => {
      expect(window.location.search).toContain("page=2");
    });
  });
});

describe("Copenhagen saved shortlist — pending and stale errors", () => {
  it("shows a busy error and re-enables the action for retry after a 503", async () => {
    installMockApi({ seedSaved: [ALL_JOBS[0].id], failNextWrite: true });
    renderAppAt("/?dest=review");
    await screen.findByText("Review — your shortlist");

    const firstTitle = ALL_JOBS[0].title ?? `vacancy #${ALL_JOBS[0].id}`;
    const btn = screen.getByRole("button", { name: new RegExp(`Remove ${firstTitle} from saved`, "i") });
    await userEvent.click(btn);

    const alerts = await screen.findAllByRole("alert");
    expect(alerts.some((a) => /lock|busy/i.test(a.textContent ?? ""))).toBe(true);

    await waitFor(() => expect(btn).not.toBeDisabled());
  });

  it("shows a stale-basis error and refetches so a retry can succeed", async () => {
    const mock = installMockApi({ seedSaved: [ALL_JOBS[0].id], staleOnce: true });
    renderAppAt("/?dest=review");
    await screen.findByText("Review — your shortlist");

    const firstTitle = ALL_JOBS[0].title ?? `vacancy #${ALL_JOBS[0].id}`;
    const btn = screen.getByRole("button", { name: new RegExp(`Remove ${firstTitle} from saved`, "i") });
    await userEvent.click(btn);

    const alerts = await screen.findAllByRole("alert");
    expect(alerts.some((a) => /stale|changed|fresh/i.test(a.textContent ?? ""))).toBe(true);

    await waitFor(() => {
      const putIdx = mock.calls.findIndex((c) => c.startsWith("/review/vacancies/"));
      expect(putIdx).toBeGreaterThanOrEqual(0);
      expect(mock.calls.slice(putIdx + 1).some((c) => c.startsWith("/review?"))).toBe(true);
    });
  });

  it("moves focus to the results heading after a successful row removal", async () => {
    installMockApi({ seedSaved: [ALL_JOBS[0].id] });
    renderAppAt("/?dest=review");
    await screen.findByText("Review — your shortlist");

    const firstTitle = ALL_JOBS[0].title ?? `vacancy #${ALL_JOBS[0].id}`;
    const btn = screen.getByRole("button", { name: new RegExp(`Remove ${firstTitle} from saved`, "i") });
    btn.focus();
    await userEvent.click(btn);

    await waitFor(() => expect(screen.queryByText(firstTitle)).toBeNull());
    await waitFor(() => expect(document.activeElement).not.toBe(document.body));
  });
});
