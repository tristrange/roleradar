import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode, RefObject } from "react";
import { fetchJobs, fetchSummary } from "../api";
import "../discovery/discovery.css";
import { useFetch, type FetchState } from "../hooks";
import type { ReviewFx } from "../reviewActions";
import { JobDetail } from "./JobDetail";
import type { ApplicationEntryBinding } from "./JobDetail";
import { ReviewFeedback } from "./ReviewFeedback";
import { usePhoneLayout } from "../discovery/usePhoneLayout";
import { useDiscoveryFocus } from "../discovery/useDiscoveryFocus";
import type {
  AvailabilityMode,
  DenmarkEligibility,
  DiscoveryAge,
  EmploymentSignal,
  Job,
  Order,
  PersonalState,
  RoleFamily,
  SenioritySignal,
  View,
  WorkMode,
} from "../types";
import { ActiveFilters, type ActiveFilter } from "./ActiveFilters";
import {
  AGE_OPTIONS,
  ELIGIBILITY_OPTIONS_ALL,
  EMPLOYMENT_OPTIONS,
  FAMILY_OPTIONS,
  FilterBar,
  MAX_Q_LENGTH,
  MODE_OPTIONS,
  ORDERS,
  SENIORITY_OPTIONS,
  type FilterDraft,
} from "./FilterBar";
import { JobList } from "./JobList";
import { Pagination } from "./Pagination";
import { EmptyState, ErrorBox, Loading } from "./Status";
import { ViewTabs } from "./ViewTabs";

export const PAGE_SIZE = 20;

export interface DiscoveryWorkspaceContext {
  content: ReactNode;
  visibleJobs: Job[];
  selectedId: number | null;
  isPhone: boolean;
  detailPane?: ReactNode;
  modalDetail?: ReactNode;
  focusNode?: ReactNode;
  feedback?: ReactNode;
  notice?: ReactNode;
}

const VIEW_LABEL: Record<View, string> = {
  all: "All",
  local: "Copenhagen area",
  remote: "Remote",
  combined: "Combined",
};

/** One label lookup over the shared filter option lists (single source of
 * the human-readable labels, used for the active-filter chips). */
function labelOf(options: { id: string; label: string }[], id: string): string {
  return options.find((o) => o.id === id)?.label ?? id;
}

/**
 * M05C scope coherence, in ONE place so navigation, conflicting direct
 * URLs and the removal action can never drift apart. Returns the URL
 * updates that clear the constraints incompatible with the given scope
 * (and their human-readable labels for the visible note): the Copenhagen
 * area scope admits no remote mode and no eligibility narrowing; the
 * Remote scope admits only remote mode and never "Not Denmark-eligible"
 * (it excludes explicitly ineligible roles); Combined cannot combine
 * remote mode with "Not Denmark-eligible" (that matches nothing).
 */
function incompatibleConstraints(
  view: View,
  mode: WorkMode | "",
  eligibility: DenmarkEligibility | "",
): { updates: Record<string, string | null>; labels: string[] } {
  const updates: Record<string, string | null> = {};
  const labels: string[] = [];
  if (view === "local") {
    if (mode === "remote") {
      updates.mode = null;
      labels.push('work mode “Remote”');
    }
    if (eligibility) {
      updates.eligibility = null;
      labels.push("the Denmark eligibility filter");
    }
  } else if (view === "remote") {
    if (mode && mode !== "remote") {
      updates.mode = null;
      labels.push(`work mode “${labelOf(MODE_OPTIONS, mode)}”`);
    }
    if (eligibility === "ineligible") {
      updates.eligibility = null;
      labels.push('eligibility “Not Denmark-eligible”');
    }
  } else if (view === "combined" && mode === "remote" && eligibility === "ineligible") {
    updates.eligibility = null;
    labels.push('eligibility “Not Denmark-eligible” with work mode “Remote”');
  }
  return { updates, labels };
}

/**
 * Copenhagen task 03: the committed result surface. renderResults is invoked
 * inside this CHILD component, never directly in DiscoveryView's render:
 * useFetch resets stale data through a render-phase state adjustment, and
 * React discards that first pass BEFORE rendering children — so the
 * integration seam is only ever called with the fresh visible rows of the
 * current query, never with a cached previous query's rows.
 */
function ResultsSurface({
  visibleJobs,
  jobList,
  renderResults,
  total,
  limit,
  offset,
  onPage,
}: {
  visibleJobs: Job[];
  jobList: ReactNode;
  renderResults?: (jobs: Job[], list: ReactNode) => ReactNode;
  total: number;
  limit: number;
  offset: number;
  onPage: (page: number) => void;
}) {
  return (
    <>
      {renderResults ? renderResults(visibleJobs, jobList) : jobList}
      <Pagination total={total} limit={limit} offset={offset} onPage={onPage} />
    </>
  );
}

/**
 * M05B/M05C Browse / For You discovery screen (shared by both destinations;
 * For You only changes the URL defaults: scope Combined, order relevance).
 * Keeps the existing root + query-state model: scope, committed search, all
 * filters, order, page and the selected vacancy live in the URL, so old
 * links keep working and browser Back/Forward restore the committed URL.
 *
 * M05C: the filter model is one choice per dimension (source, work mode,
 * Denmark eligibility, role family, seniority signal, employment signal,
 * discovery age, retained inspection) plus the committed search. Active
 * filters are visible as removable chips with a Clear all reset. Choices
 * stay coherent with the geographic scope: navigating to a scope that makes
 * a constraint impossible clears it visibly and keeps the compatible
 * filters; a conflicting direct URL gets an explanation with the exact
 * constraint removable. An explicit Denmark eligibility choice narrows to
 * remote mode plus that evidence.
 */
export function DiscoveryView({
  dest,
  view,
  q,
  source,
  mode,
  eligibility,
  family,
  seniority,
  employment,
  age,
  page,
  availability,
  order,
  browsePref,
  onSetBrowsePref,
  onResetBrowsePref,
  update,
  replace,
  navNonce,
  resultsHeadingRef,
  reviewFx,
  reviewNonce,
  selectedId,
  autoPreview = false,
  focusEnabled = false,
  jobId = null,
  detailState,
  renderWorkspace,
  renderResults,
  focusAction,
  applicationEntry,
}: {
  dest: "browse" | "foryou";
  view: View;
  q: string;
  source: string;
  mode: WorkMode | "";
  eligibility: DenmarkEligibility | "";
  family: RoleFamily | "";
  seniority: SenioritySignal | "";
  employment: EmploymentSignal | "";
  age: DiscoveryAge | "";
  page: number;
  availability: AvailabilityMode;
  order: Order;
  // M05C: the saved private Browse order preference (null = universal
  // newest default). Explicit URL order still wins over it.
  browsePref: Order | null;
  onSetBrowsePref: (o: Order) => void;
  onResetBrowsePref: () => void;
  update: (updates: Record<string, string | null>) => void;
  replace: (updates: Record<string, string | null>) => void;
  navNonce: number;
  resultsHeadingRef: RefObject<HTMLHeadingElement | null>;
  // M07A: personal review actions shared with the detail dialog and Review.
  reviewFx: ReviewFx;
  reviewNonce: number;
  /** Explicit URL selection; autoPreview may supply a desktop-only fallback. */
  selectedId?: number | null;
  autoPreview?: boolean;
  focusEnabled?: boolean;
  jobId?: number | null;
  detailState?: FetchState<Job | null>;
  /** Stable integration slot, called for loading and settled renders alike. */
  renderWorkspace?: (context: DiscoveryWorkspaceContext) => ReactNode;
  /**
   * Copenhagen integration seam (task 03): render the result list differently
   * (e.g. a split-workspace detail sibling) while DiscoveryView keeps owning
   * fetchJobs, the optimistic overlay and pagination. Receives the exact
   * visible rows of the CURRENT query (after overlay and dismissal) plus the
   * same callback-bound JobList element; falls back to the plain list when
   * absent. Never sees a cached previous query's rows.
   */
  renderResults?: (jobs: Job[], list: ReactNode) => ReactNode;
  /**
   * Copenhagen integration seam (task 03): an optional action rendered in the
   * heading row beside the results heading (e.g. the Focus button). Deliberately
   * not wired by this branch.
   */
  focusAction?: ReactNode;
  /**
   * M07B task 07: application entry binding for the EXPLICITLY selected
   * detail (pane/modal) and Focus. Never passed to the automatic desktop
   * auto-preview pane — a transient preview is not a deliberate selection and
   * must not offer a creation action. Absent while unbound.
   */
  applicationEntry?: ApplicationEntryBinding;
}) {
  const phone = usePhoneLayout();
  // Local search-box state. The URL `q` is the source of truth: browser
  // back/forward mirrors it back into the input, and a debounced timer pushes
  // typing into the URL. The navNonce dep cancels a pending push when history
  // navigation happens, so the debounce never overrides the back button.
  const [qInput, setQInput] = useState(q);
  useEffect(() => {
    // The URL is the source of truth: mirror it into the input on commit AND
    // on history navigation, so a pending (uncommitted) search is dropped
    // when Back/Forward restores the committed URL.
    setQInput(q);
  }, [q, navNonce]);
  useEffect(() => {
    // The API bounds q at 1-100 chars (422 outside); never push a longer value.
    const next = qInput.trim().slice(0, MAX_Q_LENGTH);
    if (next === q) return;
    const timer = setTimeout(() => update({ q: next || null, page: null, job: null }), 300);
    return () => clearTimeout(timer);
  }, [qInput, q, update, navNonce]);

  // M05C: a visible note when a navigation cleared incompatible constraints
  // (dismissable; a new navigation replaces it).
  const [clearedNote, setClearedNote] = useState<string | null>(null);

  const offset = (page - 1) * PAGE_SIZE;
  const jobsQuery = useMemo(
    () => ({
      view,
      q,
      source,
      workMode: mode,
      eligibility,
      family,
      seniority,
      employment,
      age,
      limit: PAGE_SIZE,
      offset,
      availability,
      order,
    }),
    [view, q, source, mode, eligibility, family, seniority, employment, age, offset, availability, order],
  );
  const jobs = useFetch(() => fetchJobs(jobsQuery), [jobsQuery, reviewNonce]);
  // M07A: optimistic pending overlay per row (personal state override while a
  // mutation is in flight; a dismissal hides the row optimistically and a
  // known failure restores it at its prior position).
  const [overlay, setOverlay] = useState<Record<number, PersonalState>>({});
  // M07A: for a non-removing action (Save/Restore) on the focused row, focus is
  // recovered to the same row's review toggle after the post-commit refetch
  // reconciles the list after the mutation.
  const focusRowIdRef = useRef<number | null>(null);
  // The summary endpoint supplies the browse source names and the
  // municipality list; it is NOT an operational-diagnostics endpoint.
  const summary = useFetch(fetchSummary, []);

  // Any result-query change resets pagination and closes a selection from the
  // previous result set.
  const resetResult = (updates: Record<string, string | null>) =>
    update({ ...updates, page: null, job: null });
  const defaultView = dest === "foryou" ? "combined" : "all";

  // M05C: scope/filter coherence. Constraints incompatible with the selected
  // geographic scope are cleared visibly when navigating; a conflicting
  // direct URL is explained below with the exact constraint removable.
  const setView = (v: View) => {
    const { updates: clearUpdates, labels: cleared } = incompatibleConstraints(v, mode, eligibility);
    if (cleared.length > 0) {
      setClearedNote(
        `Cleared for the ${VIEW_LABEL[v]} scope: ${cleared.join(", ")} (incompatible constraints). Compatible filters were kept.`,
      );
    }
    resetResult({ view: v === defaultView ? null : v, ...clearUpdates });
  };
  const setSource = (s: string) => resetResult({ source: s || null });
  const setMode = (m: WorkMode | "") => {
    const updates: Record<string, string | null> = { mode: m || null };
    if (m !== "remote" && eligibility) {
      // An explicit Denmark eligibility choice narrows to remote roles, so
      // any non-remote mode (incl. "All modes") makes it impossible: clear
      // it visibly.
      updates.eligibility = null;
      setClearedNote(
        `Cleared the Denmark eligibility filter: an explicit eligibility choice narrows to remote roles, so it cannot combine with ${m ? `work mode “${labelOf(MODE_OPTIONS, m)}”` : "“All modes”"}`,
      );
    }
    resetResult(updates);
  };
  const setEligibility = (e: DenmarkEligibility | "") => {
    const updates: Record<string, string | null> = { eligibility: e || null };
    if (e && (view === "all" || view === "combined")) {
      // An explicit Denmark eligibility choice narrows to remote mode plus
      // that evidence (visible as the work-mode chip).
      updates.mode = "remote";
    }
    resetResult(updates);
  };
  const setFamily = (f: RoleFamily | "") => resetResult({ family: f || null });
  const setSeniority = (s: SenioritySignal | "") => resetResult({ seniority: s || null });
  const setEmployment = (e: EmploymentSignal | "") => resetResult({ employment: e || null });
  const setAge = (a: DiscoveryAge | "") => resetResult({ age: a || null });
  const setAvailability = (a: AvailabilityMode) =>
    resetResult({ inspect: a === "inspect" ? "1" : null });
  const setOrder = (o: Order) => {
    if (dest === "foryou") {
      resetResult({ order: o === "relevance" ? null : o });
      return;
    }
    // Browse: keep an explicit choice in the URL so it overrides any saved
    // Browse preference (an explicit order=newest included); when the choice
    // equals the saved/universal fallback, dropping the param is equivalent.
    // Changing the active sort never writes the saved preference — that is
    // the separate "Use current order as my Browse default" action.
    const fallback = browsePref ?? "newest";
    resetResult({ order: o === fallback ? null : o });
  };
  const clearAll = () =>
    resetResult({
      source: null,
      mode: null,
      eligibility: null,
      family: null,
      seniority: null,
      employment: null,
      age: null,
      inspect: null,
      q: null,
    });
  const removeFilter = (key: string) => {
    // Codex review: removing the work-mode constraint that an eligibility
    // selection depends on must clear the eligibility narrowing visibly too
    // (an explicit eligibility choice narrows to remote roles).
    if (key === "mode" && eligibility) {
      setClearedNote(
        "Cleared the Denmark eligibility filter together with the work-mode constraint: an explicit eligibility choice narrows to remote roles.",
      );
      resetResult({ mode: null, eligibility: null });
      return;
    }
    setClearedNote(null);
    resetResult({ [key]: null });
  };
  // M05C: a conflicting direct URL (e.g. view=local&mode=remote) — the API
  // answers zero because both constraints must hold; explain it and offer
  // removal of exactly the incompatible constraints.
  const { updates: conflictUpdates, labels: urlConflicts } = incompatibleConstraints(
    view,
    mode,
    eligibility,
  );
  const removeIncompatible = () => {
    setClearedNote(null);
    resetResult(conflictUpdates);
  };
  // M05D follow-up (M05C review finding 1): a direct URL carrying an explicit
  // Denmark eligibility filter without the remote work mode would otherwise
  // present non-remote vacancies under a remote-eligibility narrowing — the
  // low-level API deliberately keeps `work_mode` and `eligibility` as separate
  // filters. The approved filter contract narrows an explicit eligibility
  // choice to remote roles with that evidence (exactly what choosing the
  // filter in the UI does via setEligibility), so normalize the URL visibly
  // with the same precedence instead of showing a misleading mix.
  const eligibilityNeedsRemote =
    eligibility !== "" && mode !== "remote" && (view === "all" || view === "combined");
  useEffect(() => {
    if (!eligibilityNeedsRemote) return;
    setClearedNote(
      mode
        ? `Set work mode to “Remote” (replacing “${labelOf(MODE_OPTIONS, mode)}”): an explicit Denmark eligibility filter narrows to remote roles with that evidence.`
        : 'Added work mode “Remote”: an explicit Denmark eligibility filter narrows to remote roles with that evidence.',
    );
    // URL replacement (not a push): the normalization is idempotent, so a
    // history entry would only make Back bounce onto the un-normalized URL.
    // The result query changes, so pagination and selection reset as usual.
    replace({ mode: "remote", page: null, job: null });
  }, [eligibilityNeedsRemote, mode, replace]);
  // M07A: perform a review action on a row with a small optimistic pending
  // update. The server refetch after commit is authoritative; focus moves to
  // the next surviving row (or the results heading) when the focused row
  // disappears.
  const handleReviewAction = (job: Job, state: "saved" | "dismissed" | "unreviewed") => {
    const basis = job.action_basis;
    if (!basis) return;
    const rowEl = document.getElementById(`job-row-${job.id}`)?.closest(".job-row") ?? null;
    const focusedRow = rowEl !== null && rowEl.contains(document.activeElement);
    if (focusedRow && state !== "dismissed") focusRowIdRef.current = job.id;
    const label = job.title ?? `vacancy #${job.id}`;
    setOverlay((prev) => ({ ...prev, [job.id]: state }));
    void reviewFx
      .act({ kind: "vacancy", id: job.id, state, basis }, { label })
      .then((result) => {
        if (result === null) {
          // Known failure: restore the row at its prior position.
          setOverlay((prev) => {
            const next = { ...prev };
            delete next[job.id];
            return next;
          });
          if (focusedRow && state !== "dismissed") {
            // No refetch on a definite rejection: refocus the row's toggle now.
            requestAnimationFrame(() => {
              const toggle = document
                .getElementById(`job-row-${job.id}`)
                ?.closest(".job-row")
                ?.querySelector<HTMLButtonElement>(".review-toggle");
              if (toggle && document.contains(toggle)) toggle.focus();
              else resultsHeadingRef.current?.focus();
            });
          }
        } else {
          setOverlay((prev) => {
            const next = { ...prev };
            delete next[job.id];
            return next;
          });
          if (focusedRow && state === "dismissed") {
            // The focused row disappeared optimistically: move focus to the
            // next surviving row's title or the results heading.
            requestAnimationFrame(() => {
              const rows = Array.from(document.querySelectorAll<HTMLButtonElement>(".job-list .job-title"));
              const next = rows.find((b) => b.id !== `job-row-${job.id}`);
              if (next && document.contains(next)) next.focus();
              else resultsHeadingRef.current?.focus();
            });
          }
        }
      });
  };

  const setPage = (p: number) => {
    update({ page: p <= 1 ? null : String(p) });
    // Move focus to the results heading after an explicit page change —
    // unless a detail dialog has meanwhile taken focus.
    requestAnimationFrame(() => {
      if (document.querySelector('[role="dialog"]')) return;
      resultsHeadingRef.current?.focus();
    });
  };

  // M07A: after the post-commit refetch reconciles the list, return focus to
  // the acted-on row's review toggle (Save/Restore keep the row); fall back to
  // the results heading if the row is no longer present.
  useEffect(() => {
    const id = focusRowIdRef.current;
    if (id === null || !jobs.data) return;
    focusRowIdRef.current = null;
    if (document.activeElement !== document.body) return;
    const toggle = document
      .getElementById(`job-row-${id}`)
      ?.closest(".job-row")
      ?.querySelector<HTMLButtonElement>(".review-toggle");
    if (toggle && document.contains(toggle)) toggle.focus();
    else resultsHeadingRef.current?.focus();
  }, [jobs.data, resultsHeadingRef]);

  // Recover a stale out-of-range page via URL replacement: reload at the last
  // valid page; an empty result set resets to page one.
  useEffect(() => {
    if (jobs.loading || !jobs.data || page <= 1) return;
    const total = jobs.data.total;
    if (total === 0) {
      replace({ page: null });
      return;
    }
    const lastPage = Math.max(1, Math.ceil(total / PAGE_SIZE));
    if (page > lastPage) replace({ page: lastPage === 1 ? null : String(lastPage) });
  }, [jobs.loading, jobs.data, page, replace]);

  // M05A + M05D follow-up (M05C review finding 3): the notes explain the SCOPE
  // only, concisely; the count next to the list is the active query's
  // /jobs.total only. Global population/inventory counts live in Operations
  // (labelled unfiltered there), never in these routine discovery notes.
  const areaNote =
    view === "local" && summary.data
      ? `Copenhagen area (${summary.data.area_municipalities.slice(0, 6).join(", ")}…): ` +
        `this scope shows only vacancies with a supported in-area workplace ` +
        `(unknown work mode is labelled “Mode unknown”). Workplaces outside the area or without ` +
        `workplace evidence stay in the All scope; catalog-wide counts are in Operations.`
      : null;

  const combinedNote =
    view === "combined"
      ? `Combined = Copenhagen area + Remote (one entry per vacancy). Unresolved workplaces and ` +
        `explicit mismatches stay in the All scope.`
      : null;

  const inspectNote =
    availability === "inspect"
      ? `Inspection mode: retained entries are shown with their availability labels, not just the ` +
        `normal discovery feed. The count below is this inspection query's total.`
      : null;

  const remoteNote =
    view === "remote"
      ? `Remote scope: remote work mode with confirmed or unknown Denmark eligibility. Roles ` +
        `explicitly classified not Denmark-eligible (source restrictions) are excluded from this ` +
        `scope and remain inspectable in the All scope.`
      : null;

  // For You copy reflects the ACTUAL selected geographic scope and ordering
  // (an explicit view/order in the URL overrides the Combined + relevance
  // defaults), plus the profile disclosure when relevance is in effect.
  const scopeLabel = VIEW_LABEL[view];
  const orderLabel = order === "relevance" ? "in relevance order" : "newest first (catalog order)";
  const forYouNote =
    dest !== "foryou"
      ? null
      : order !== "relevance"
        ? `For You shows ${scopeLabel} ${orderLabel}.`
        : jobs.data && jobs.data.items.length > 0 && jobs.data.items[0].relevance
          ? jobs.data.items[0].relevance.profile_source === "default"
            ? `For You shows ${scopeLabel} in standard relevance ordering — no personal profile is configured, so this is the standard deterministic relevance order.`
            : `For You shows ${scopeLabel} in relevance order personalized by your private profile (read-time only, never saved).`
          : `For You shows ${scopeLabel} ordered by relevance.`;

  const hasActiveFilters = Boolean(
    q || source || mode || eligibility || family || seniority || employment || age || availability === "inspect",
  );
  // M05C follow-up: an unloaded or FAILED catalog summary is not evidence that
  // no catalog exists — the no-catalog empty state requires a successfully
  // loaded summary that really reports zero vacancies (and an empty list).
  const noCatalog =
    !hasActiveFilters &&
    view === defaultView &&
    availability === "discoverable" &&
    summary.data !== null &&
    !summary.error &&
    summary.data.total_vacancies === 0 &&
    !jobs.loading &&
    !jobs.error &&
    jobs.data !== null &&
    jobs.data.total === 0;

  // M05C: the active filters as individually removable chips (source names
  // reuse the existing names; inventory numbers stay in Operations).
  const sourceName = (key: string) =>
    summary.data?.by_source.find((s) => s.key === key)?.name ?? key;
  const activeFilters: ActiveFilter[] = [
    ...(source ? [{ key: "source", label: `Source: ${sourceName(source)}` }] : []),
    ...(mode ? [{ key: "mode", label: `Mode: ${labelOf(MODE_OPTIONS, mode)}` }] : []),
    ...(eligibility
      ? [{ key: "eligibility", label: `Eligibility: ${labelOf(ELIGIBILITY_OPTIONS_ALL, eligibility)}` }]
      : []),
    ...(family ? [{ key: "family", label: `Role family: ${labelOf(FAMILY_OPTIONS, family)}` }] : []),
    ...(seniority
      ? [{ key: "seniority", label: `Seniority: ${labelOf(SENIORITY_OPTIONS, seniority)}` }]
      : []),
    ...(employment
      ? [{ key: "employment", label: `Employment: ${labelOf(EMPLOYMENT_OPTIONS, employment)}` }]
      : []),
    ...(age ? [{ key: "age", label: labelOf(AGE_OPTIONS, age) }] : []),
    ...(availability === "inspect" ? [{ key: "inspect", label: "Inspect retained" }] : []),
  ];
  const activeCount = activeFilters.length;

  // Copenhagen task 03: the exact visible array passed to JobList after the
  // optimistic overlay and dismissal filtering, extracted into ONE local
  // variable so renderResults always sees the fresh rows of the CURRENT
  // query (useFetch drops the previous query's data while a new one loads) —
  // never a cached previous result set.
  const visibleJobs: Job[] = jobs.data
    ? jobs.data.items
        .map((item) => (overlay[item.id] ? { ...item, personal_state: overlay[item.id] } : item))
        .filter((item) => overlay[item.id] !== "dismissed")
    : [];
  const freshResults = !jobs.loading && jobs.error === null && jobs.data !== null;
  const activeSelectedId =
    selectedId ??
    (autoPreview && !phone && freshResults ? visibleJobs[0]?.id ?? null : null);
  const closeDetail = () => update({ job: null });
  const inspectDetail = () => update({ inspect: "1" });
  const focus = useDiscoveryFocus({
    enabled: focusEnabled && availability === "discoverable",
    visibleJobs,
    selectedId: activeSelectedId,
    loading: jobs.loading,
    error: jobs.error,
    reload: jobs.reload,
    reviewFx,
    reviewNonce,
    navNonce,
    jobId,
    detailState,
    resultsHeadingRef,
    onInspect: inspectDetail,
    applicationEntry,
    onSessionEnd: (lastId, reason) => {
      if (reason !== "ordinary" || lastId === null) return;
      if (phone) {
        // Mobile: return to the list with the last visible role in view,
        // without opening a detail. The hook already restored the window
        // scroll position; ensure the specific card is visible. The URL is
        // deliberately left untouched (list-only exit).
        requestAnimationFrame(() => {
          document
            .getElementById(`job-row-${lastId}`)
            ?.scrollIntoView({ block: "nearest" });
        });
      } else {
        // Desktop: sync the URL selection so the detail pane shows the same
        // role the Focus session ended on. URL replacement (not push) keeps
        // per-step navigation out of history.
        replace({ job: String(lastId) });
      }
    },
  });

  const explicitDetail = (presentation: "pane" | "modal") => {
    if (jobId === null || !detailState) return null;
    return (
      <JobDetail
        jobId={jobId}
        state={detailState}
        onClose={closeDetail}
        onInspect={inspectDetail}
        fallbackFocus={resultsHeadingRef}
        reviewFx={reviewFx}
        presentation={presentation}
        applicationEntry={applicationEntry}
      />
    );
  };
  const autoJob =
    autoPreview && !phone && jobId === null && freshResults
      ? visibleJobs.find((job) => job.id === activeSelectedId) ?? null
      : null;
  const detailPane =
    phone || focus.open
      ? undefined
      : jobId !== null
        ? explicitDetail("pane")
        : autoJob
          ? (
              <JobDetail
                jobId={autoJob.id}
                state={{ data: autoJob, error: null, loading: false, reload: jobs.reload }}
                onClose={closeDetail}
                onInspect={inspectDetail}
                fallbackFocus={resultsHeadingRef}
                reviewFx={reviewFx}
                presentation="pane"
                showClose={false}
                showReviewFeedback={false}
              />
            )
          : undefined;
  const modalDetail =
    phone && jobId !== null && !focus.open ? explicitDetail("modal") : undefined;
  const feedback =
    !focus.open && (jobId === null || (!detailPane && !modalDetail)) ? (
      <ReviewFeedback reviewFx={reviewFx} />
    ) : null;
  const headingAction = focus.action ?? focusAction;

  // The same callback-bound list that renderResults receives.
  const jobList = (
    <JobList
      jobs={visibleJobs}
      onSelect={(id) => update({ job: String(id) })}
      onReviewAction={handleReviewAction}
      pendingReview={reviewFx.pending}
      selectedId={activeSelectedId}
    />
  );

  // Copenhagen phone filter sheet: commit a whole draft in ONE URL update,
  // applying the same coherence rules as the inline controls (an explicit
  // Denmark eligibility choice narrows to remote mode; constraints
  // incompatible with the geographic scope are cleared visibly). Editing the
  // draft itself never touches the URL, so it causes no extra fetches and no
  // false filter counts.
  const applyFilterDraft = (draft: FilterDraft) => {
    let nextMode = draft.mode;
    let nextEligibility = draft.eligibility;
    const notes: string[] = [];
    if (nextEligibility && (view === "all" || view === "combined") && nextMode !== "remote") {
      notes.push(
        nextMode
          ? `Set work mode to “Remote” (replacing “${labelOf(MODE_OPTIONS, nextMode)}”): an explicit Denmark eligibility choice narrows to remote roles with that evidence.`
          : "Added work mode “Remote”: an explicit Denmark eligibility choice narrows to remote roles with that evidence.",
      );
      nextMode = "remote";
    }
    const inc = incompatibleConstraints(view, nextMode, nextEligibility);
    if (inc.labels.length > 0) {
      notes.push(
        `Cleared for the ${VIEW_LABEL[view]} scope: ${inc.labels.join(", ")} (incompatible constraints). Compatible filters were kept.`,
      );
      if ("mode" in inc.updates) nextMode = "";
      if ("eligibility" in inc.updates) nextEligibility = "";
    }
    if (notes.length > 0) setClearedNote(notes.join(" "));
    resetResult({
      source: draft.source || null,
      mode: nextMode || null,
      eligibility: nextEligibility || null,
      family: draft.family || null,
      seniority: draft.seniority || null,
      employment: draft.employment || null,
      age: draft.age || null,
      inspect: draft.availability === "inspect" ? "1" : null,
    });
  };

  const content = (
    <main className="content discovery-view cph-discovery">
      <div className="cph-head">
        <h2
          className="section-title results-heading cph-title"
          tabIndex={-1}
          ref={resultsHeadingRef}
        >
          {dest === "foryou" ? "For You" : "Browse"} — results
        </h2>
        {headingAction != null && <div className="cph-head-action">{headingAction}</div>}
      </div>
      <ViewTabs view={view} onChange={setView} />
      <FilterBar
        dest={dest}
        view={view}
        qInput={qInput}
        onQInput={setQInput}
        source={source}
        onSource={setSource}
        mode={mode}
        onMode={setMode}
        eligibility={eligibility}
        onEligibility={setEligibility}
        family={family}
        onFamily={setFamily}
        seniority={seniority}
        onSeniority={setSeniority}
        employment={employment}
        onEmployment={setEmployment}
        age={age}
        onAge={setAge}
        availability={availability}
        onAvailability={setAvailability}
        order={order}
        browsePref={browsePref}
        onSetBrowsePref={onSetBrowsePref}
        onResetBrowsePref={onResetBrowsePref}
        activeCount={activeCount}
        summary={summary.data}
        onClearAll={clearAll}
        onApplyFilters={applyFilterDraft}
      />
      <ActiveFilters filters={activeFilters} onRemove={removeFilter} onClearAll={clearAll} />
      {urlConflicts.length > 0 && (
        <p className="filter-note" role="status">
          {urlConflicts.join(" and ")} cannot apply in the {scopeLabel} scope, so this combination
          matches nothing.{" "}
          <button type="button" className="tab" onClick={removeIncompatible}>
            Remove incompatible filters
          </button>
        </p>
      )}
      {clearedNote && (
        <p className="filter-note" role="status">
          {clearedNote}{" "}
          <button type="button" className="tab" onClick={() => setClearedNote(null)}>
            Dismiss
          </button>
        </p>
      )}
      {summary.error && (
        <p className="filter-note">
          The catalog summary could not be loaded ({summary.error}); global counts may be incomplete.{" "}
          <button type="button" className="tab" onClick={summary.reload}>
            Retry summary
          </button>
        </p>
      )}
      {inspectNote && (
        <p className="area-note cph-inspect-note" role="status">
          {inspectNote}
        </p>
      )}

      {/* One count for the active query, with a page range; never a stale
          count while a new query loads. Copenhagen: the count shares an
          always-visible row with the order (sort) control and the contextual
          help disclosure (pre-PR correction: no extra vertical row). */}
      <div className="cph-countrow">
        {!jobs.loading && jobs.data && jobs.data.total > 0 && (
          <p className="result-count" role="status">
            {jobs.data.offset + 1}–
            {Math.min(jobs.data.offset + jobs.data.items.length, jobs.data.total)} of{" "}
            {jobs.data.total} matching {availability === "inspect" ? "retained entries" : "jobs"}
          </p>
        )}
        {(areaNote || combinedNote || remoteNote || forYouNote || dest === "foryou") && (
          <details className="cph-scope-help">
            <summary className="cph-scope-help-summary">About this view</summary>
            {forYouNote && <p className="area-note">{forYouNote}</p>}
            {areaNote && <p className="area-note">{areaNote}</p>}
            {combinedNote && <p className="area-note">{combinedNote}</p>}
            {remoteNote && <p className="area-note">{remoteNote}</p>}
            {dest === "foryou" && (
              <p className="area-note">
                <a
                  href="#"
                  onClick={(e) => {
                    e.preventDefault();
                    // Keep the current geographic scope explicitly; the order
                    // change alters the result set, so pagination and any
                    // selection reset. Set the EXPLICIT newest-first override —
                    // dropping `order` would fall back to the saved private
                    // Browse preference, which may be relevance.
                    update({
                      dest: null,
                      order: "newest",
                      view: view === "all" ? null : view,
                      page: null,
                      job: null,
                    });
                  }}
                >
                  Browse the same scope newest-first
                </a>
              </p>
            )}
          </details>
        )}
        <div className="cph-sort">
          <span className="cph-sort-label">Order</span>
          <select
            className="filter-select cph-sort-select"
            value={order}
            onChange={(e) => setOrder(e.target.value as Order)}
            aria-label="Order"
            title="'Newest first' is the catalog order (newest vacancy first). 'Relevance' orders the matching vacancies by a deterministic read-time relevance ranking (computed before pagination, never saved, no provider requests); For You requests it by default. In Browse, an explicit choice is kept in this link and overrides any saved Browse default."
          >
            {ORDERS.map((o) => (
              <option key={o.id} value={o.id}>
                {o.label}
              </option>
            ))}
          </select>
        </div>
      </div>
      {jobs.loading && <Loading label="Loading vacancies…" />}
      {jobs.error && <ErrorBox message={jobs.error} onRetry={jobs.reload} />}
      {!jobs.loading && !jobs.error && jobs.data && jobs.data.items.length === 0 && (
        <EmptyState
          message={
            noCatalog
              ? "No vacancies collected yet. Run `roleradar ingest --source <key>` to collect some."
              : "No vacancies match the current filters."
          }
        />
      )}
      {!jobs.loading && !jobs.error && jobs.data && jobs.data.items.length === 0 && hasActiveFilters && !noCatalog && (
        <p>
          <button type="button" className="tab" onClick={clearAll}>
            Clear search and filters
          </button>
        </p>
      )}
      {!jobs.loading && !jobs.error && jobs.data && jobs.data.items.length > 0 && (
        <ResultsSurface
          visibleJobs={visibleJobs}
          jobList={jobList}
          renderResults={renderResults}
          total={jobs.data.total}
          limit={jobs.data.limit}
          offset={jobs.data.offset}
          onPage={setPage}
        />
      )}
    </main>
  );
  const workspace: DiscoveryWorkspaceContext = {
    content,
    visibleJobs,
    selectedId: activeSelectedId,
    isPhone: phone,
    detailPane,
    modalDetail,
    focusNode: focus.node,
    feedback,
    notice: focus.notice,
  };
  return renderWorkspace ? (
    renderWorkspace(workspace)
  ) : (
    <>
      {content}
      {focus.node}
      {feedback}
      {focus.notice}
    </>
  );
}
