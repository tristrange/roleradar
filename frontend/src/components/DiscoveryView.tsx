import { useEffect, useMemo, useState } from "react";
import type { RefObject } from "react";
import { fetchJobs, fetchSummary } from "../api";
import { useFetch } from "../hooks";
import type { AvailabilityMode, Order, View, WorkMode } from "../types";
import { FilterBar, MAX_Q_LENGTH } from "./FilterBar";
import { JobList } from "./JobList";
import { Pagination } from "./Pagination";
import { EmptyState, ErrorBox, Loading } from "./Status";
import { ViewTabs } from "./ViewTabs";

export const PAGE_SIZE = 20;

/**
 * M05B Browse / For You discovery screen (shared by both destinations; For You
 * only changes the URL defaults: scope Combined, order relevance). Keeps the
 * existing root + query-state model: scope, committed search, filters, order,
 * page and the selected vacancy all live in the URL, so old links keep working
 * and browser Back/Forward restore the committed URL.
 */
export function DiscoveryView({
  dest,
  view,
  q,
  source,
  mode,
  page,
  availability,
  order,
  update,
  replace,
  navNonce,
  resultsHeadingRef,
}: {
  dest: "browse" | "foryou";
  view: View;
  q: string;
  source: string;
  mode: WorkMode | "";
  page: number;
  availability: AvailabilityMode;
  order: Order;
  update: (updates: Record<string, string | null>) => void;
  replace: (updates: Record<string, string | null>) => void;
  navNonce: number;
  resultsHeadingRef: RefObject<HTMLHeadingElement | null>;
}) {
  // Local search-box state. The URL `q` is the source of truth: browser
  // back/forward mirrors it back into the input, and a debounced timer pushes
  // typing into the URL. The navNonce dep cancels a pending push when history
  // navigation happens, so the debounce never overrides the back button.
  const [qInput, setQInput] = useState(q);
  useEffect(() => {
    setQInput(q);
  }, [q]);
  useEffect(() => {
    // The API bounds q at 1-100 chars (422 outside); never push a longer value.
    const next = qInput.trim().slice(0, MAX_Q_LENGTH);
    if (next === q) return;
    const timer = setTimeout(() => update({ q: next || null, page: null, job: null }), 300);
    return () => clearTimeout(timer);
  }, [qInput, q, update, navNonce]);

  const offset = (page - 1) * PAGE_SIZE;
  const jobsQuery = useMemo(
    () => ({
      view,
      q,
      source,
      workMode: view === "all" || view === "combined" ? mode : "",
      limit: PAGE_SIZE,
      offset,
      availability,
      order,
    }),
    [view, q, source, mode, offset, availability, order],
  );
  const jobs = useFetch(() => fetchJobs(jobsQuery), [jobsQuery]);
  // The summary endpoint supplies the browse source names and the
  // municipality list; it is NOT an operational-diagnostics endpoint.
  const summary = useFetch(fetchSummary, []);

  // Any result-query change resets pagination and closes a selection from the
  // previous result set.
  const resetResult = (updates: Record<string, string | null>) =>
    update({ ...updates, page: null, job: null });
  const defaultView = dest === "foryou" ? "combined" : "all";
  const defaultOrder: Order = dest === "foryou" ? "relevance" : "newest";
  const setView = (v: View) => resetResult({ view: v === defaultView ? null : v, mode: null });
  const setSource = (s: string) => resetResult({ source: s || null });
  const setMode = (m: WorkMode | "") => resetResult({ mode: m || null });
  const setAvailability = (a: AvailabilityMode) =>
    resetResult({ inspect: a === "inspect" ? "1" : null });
  const setOrder = (o: Order) => resetResult({ order: o === defaultOrder ? null : o });
  const clearAll = () => resetResult({ source: null, mode: null, inspect: null, q: null });
  const setPage = (p: number) => {
    update({ page: p <= 1 ? null : String(p) });
    // Move focus to the results heading after an explicit page change —
    // unless a detail dialog has meanwhile taken focus.
    requestAnimationFrame(() => {
      if (document.querySelector('[role="dialog"]')) return;
      resultsHeadingRef.current?.focus();
    });
  };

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

  // M05A: the notes explain the SCOPE only; the count next to the list is the
  // active query's /jobs.total only. Catalog-wide discovery totals are shown
  // only explicitly labelled as unfiltered, never as counts of this list.
  const areaNote =
    view === "local" && summary.data
      ? `Copenhagen area (${summary.data.area_municipalities.slice(0, 6).join(", ")}…): ` +
        `this scope shows only vacancies with a supported in-area workplace ` +
        `(unknown work mode is labelled “Mode unknown”). Catalog-wide, unfiltered normal-discovery ` +
        `totals (not this filtered list): ` +
        `${summary.data.local_discoverable_in_area + summary.data.local_discoverable_in_area_mode_unknown} in-area ` +
        `(${summary.data.local_discoverable_in_area_mode_unknown} with unknown work mode), ` +
        `${summary.data.local_discoverable_outside_area} with a supported workplace outside the area, ` +
        `${summary.data.local_discoverable_unresolved} without workplace evidence — inspect those in the All scope.`
      : null;

  const combinedNote =
    view === "combined"
      ? `Combined = Copenhagen area + Remote (one entry per vacancy). Unresolved workplaces and ` +
        `explicit mismatches stay in the All scope.`
      : null;

  const inspectNote =
    availability === "inspect" && jobs.data
      ? `Inspection mode: ${jobs.data.total} retained entries shown with availability labels ` +
        `(catalog-wide, unfiltered: the normal discovery feed has ${summary.data?.discoverable_vacancies ?? "?"} discoverable).`
      : null;

  const ineligible = summary.data?.by_eligibility.ineligible ?? 0;
  const remoteNote =
    view === "remote" && ineligible > 0
      ? `Catalog-wide (unfiltered inventory): ${ineligible} vacancies classified not Denmark-eligible ` +
        `(explicit source restrictions) are excluded from this scope — inspect them in the All scope.`
      : null;

  // For You copy: disclose standard relevance ordering when the returned
  // assessment reports the neutral profile; with no row assessment (empty or
  // failed query) use generic relevance copy — there is no assessment to
  // report a profile for.
  const forYouNote =
    dest === "foryou" && order === "relevance"
      ? jobs.data && jobs.data.items.length > 0 && jobs.data.items[0].relevance
        ? jobs.data.items[0].relevance.profile_source === "default"
          ? "For You shows Combined in standard relevance ordering — no personal profile is configured, so this is the standard deterministic relevance order."
          : "For You shows Combined in relevance order personalized by your private profile (read-time only, never saved)."
        : "For You shows Combined ordered by relevance."
      : null;

  const hasActiveFilters = Boolean(q || source || mode || availability === "inspect");
  const noCatalog =
    !hasActiveFilters &&
    view === defaultView &&
    availability === "discoverable" &&
    (summary.data?.total_vacancies ?? 0) === 0;

  return (
    <main className="content discovery-view">
      <h2 className="section-title results-heading" tabIndex={-1} ref={resultsHeadingRef}>
        {dest === "foryou" ? "For You" : "Browse"} — results
      </h2>
      {forYouNote && <p className="area-note">{forYouNote}</p>}
      {dest === "foryou" && (
        <p className="area-note">
          For You opens Combined in relevance order.{" "}
          <a
            href="#"
            onClick={(e) => {
              e.preventDefault();
              // Keep the current geographic scope explicitly; the order change
              // alters the result set, so pagination and any selection reset.
              update({
                dest: null,
                order: null,
                view: view === "all" ? null : view,
                page: null,
                job: null,
              });
            }}
          >
            Browse the same scope newest-first
          </a>
          .
        </p>
      )}
      <ViewTabs view={view} onChange={setView} />
      <FilterBar
        view={view}
        qInput={qInput}
        onQInput={setQInput}
        source={source}
        onSource={setSource}
        mode={mode}
        onMode={setMode}
        availability={availability}
        onAvailability={setAvailability}
        order={order}
        onOrder={setOrder}
        summary={summary.data}
        onClearAll={clearAll}
      />
      {areaNote && <p className="area-note">{areaNote}</p>}
      {combinedNote && <p className="area-note">{combinedNote}</p>}
      {remoteNote && <p className="area-note">{remoteNote}</p>}
      {inspectNote && <p className="area-note">{inspectNote}</p>}

      {/* One count for the active query, with a page range; never a stale
          count while a new query loads. */}
      {!jobs.loading && jobs.data && jobs.data.total > 0 && (
        <p className="result-count" role="status">
          {jobs.data.offset + 1}–
          {Math.min(jobs.data.offset + jobs.data.items.length, jobs.data.total)} of{" "}
          {jobs.data.total} matching {availability === "inspect" ? "retained entries" : "jobs"}
        </p>
      )}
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
        <>
          <JobList jobs={jobs.data.items} onSelect={(id) => update({ job: String(id) })} />
          <Pagination
            total={jobs.data.total}
            limit={jobs.data.limit}
            offset={jobs.data.offset}
            onPage={setPage}
          />
        </>
      )}
    </main>
  );
}
