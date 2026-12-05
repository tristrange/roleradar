import { useEffect, useMemo, useState } from "react";
import { fetchJob, fetchJobs, fetchRuns, fetchSources, fetchSummary } from "./api";
import { FilterBar, MAX_Q_LENGTH } from "./components/FilterBar";
import { JobDetail } from "./components/JobDetail";
import { JobTable } from "./components/JobTable";
import { LiveLookupPanel } from "./components/LiveLookupPanel";
import { Pagination } from "./components/Pagination";
import { RunsPanel } from "./components/RunsPanel";
import { SourcesPanel } from "./components/SourcesPanel";
import { EmptyState, ErrorBox, Loading } from "./components/Status";
import { SummaryBar } from "./components/SummaryBar";
import { ViewTabs } from "./components/ViewTabs";
import { useFetch, useQueryState } from "./hooks";
import type { AvailabilityMode, Order, View, WorkMode } from "./types";

const PAGE_SIZE = 20;

function parseView(raw: string | null): View {
  return raw === "local" || raw === "remote" ? raw : "all";
}

export default function App() {
  const [params, update, navNonce] = useQueryState();
  const view = parseView(params.get("view"));
  const q = params.get("q") ?? "";
  const source = params.get("source") ?? "";
  const modeParam = params.get("mode") ?? "";
  const mode: WorkMode | "" = ["remote", "hybrid", "onsite", "unknown"].includes(modeParam)
    ? (modeParam as WorkMode)
    : "";
  const page = Math.max(1, Number.parseInt(params.get("page") ?? "1", 10) || 1);
  const availability: AvailabilityMode = params.get("inspect") === "1" ? "inspect" : "discoverable";
  // M06A: opt-in relevance ordering; the default keeps newest-ID-first.
  const order: Order = params.get("order") === "relevance" ? "relevance" : "newest";
  const jobParam = params.get("job");
  const jobId = jobParam !== null && /^\d+$/.test(jobParam) ? Number(jobParam) : null;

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
    const timer = setTimeout(() => update({ q: next || null, page: null }), 300);
    return () => clearTimeout(timer);
  }, [qInput, q, update, navNonce]);

  const offset = (page - 1) * PAGE_SIZE;
  const jobsQuery = useMemo(
    () => ({
      view,
      q,
      source,
      workMode: view === "all" ? mode : "",
      limit: PAGE_SIZE,
      offset,
      availability,
      order,
    }),
    [view, q, source, mode, offset, availability, order],
  );
  const jobs = useFetch(() => fetchJobs(jobsQuery), [jobsQuery]);
  const summary = useFetch(fetchSummary, []);
  const runs = useFetch(() => fetchRuns(10), []);
  const sources = useFetch(fetchSources, []);
  const detail = useFetch(
    // M05A: the detail opened from a list row uses presentation=list, carrying
    // the originating order and availability so list and detail agree.
    () =>
      jobId === null ? Promise.resolve(null) : fetchJob(jobId, order, availability, "list"),
    [jobId, order, availability],
  );

  const setView = (v: View) => update({ view: v === "all" ? null : v, mode: null, page: null });
  const setSource = (s: string) => update({ source: s || null, page: null });
  const setMode = (m: WorkMode | "") => update({ mode: m || null, page: null });
  const setPage = (p: number) => update({ page: p <= 1 ? null : String(p) });
  // Inspection mode is explicit and independent of the geographic view.
  const setAvailability = (a: AvailabilityMode) =>
    update({ inspect: a === "inspect" ? "1" : null, page: null });
  // M06A: relevance ordering is opt-in and resets pagination like other filters.
  const setOrder = (o: Order) => update({ order: o === "relevance" ? "relevance" : null, page: null });

  // M05A: the note explains the SCOPE only; the count next to the list is the
  // active query's /jobs.total ("N in view"). Catalog-wide discovery totals
  // are shown only explicitly labelled as unfiltered, never as counts of this
  // filtered list.
  const areaNote =
    view === "local" && summary.data
      ? `Copenhagen area (${summary.data.area_municipalities.slice(0, 6).join(", ")}…): ` +
        `the Local view shows only vacancies with a supported in-area workplace ` +
        `(unknown work mode is labelled “Mode unknown”). Catalog-wide, unfiltered normal-discovery ` +
        `totals (not this filtered list): ` +
        `${summary.data.local_discoverable_in_area + summary.data.local_discoverable_in_area_mode_unknown} in-area ` +
        `(${summary.data.local_discoverable_in_area_mode_unknown} with unknown work mode), ` +
        `${summary.data.local_discoverable_outside_area} with a supported workplace outside the area, ` +
        `${summary.data.local_discoverable_unresolved} without workplace evidence — inspect those in the All view.`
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
        `(explicit source restrictions) are excluded from this view — inspect them in the All view.`
      : null;

  return (
    <div className="app">
      <header className="header">
        <div>
          <h1>RoleRadar</h1>
          <p className="tagline">Early inspection dashboard · local loopback only</p>
        </div>
        <nav className="header-links">
          <a href="/docs">API docs</a>
          <a href="/health">health</a>
        </nav>
      </header>

      {summary.data && <SummaryBar summary={summary.data} />}
      {summary.error && (
        <ErrorBox message={`catalog summary: ${summary.error}`} onRetry={summary.reload} />
      )}

      <ViewTabs view={view} onChange={setView} total={jobs.data?.total ?? null} />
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
      />
      {areaNote && <p className="area-note">{areaNote}</p>}
      {remoteNote && <p className="area-note">{remoteNote}</p>}
      {inspectNote && <p className="area-note">{inspectNote}</p>}

      <LiveLookupPanel params={params} />

      <main className="content">
        {jobs.data && (
          <h2 className="section-title">Local catalog — saved in your database</h2>
        )}
        {jobs.loading && <Loading label="Loading vacancies…" />}
        {jobs.error && <ErrorBox message={jobs.error} onRetry={jobs.reload} />}
        {jobs.data && !jobs.loading && jobs.data.items.length === 0 && (
          <EmptyState
            message={
              !q && !source && !mode && view === "all" && availability === "discoverable" &&
              (summary.data?.total_vacancies ?? 0) === 0
                ? "No vacancies collected yet. Run `roleradar ingest --source <key>` to collect some."
                : "No vacancies match the current filters."
            }
          />
        )}
        {jobs.data && jobs.data.items.length > 0 && (
          <>
            <JobTable
              jobs={jobs.data.items}
              onSelect={(id) => update({ job: String(id) })}
            />
            <Pagination
              total={jobs.data.total}
              limit={jobs.data.limit}
              offset={jobs.data.offset}
              onPage={setPage}
            />
          </>
        )}
      </main>

      <RunsPanel state={runs} />
      <SourcesPanel state={sources} />

      <footer className="footer">
        RoleRadar reads the local catalog only; no data leaves this machine. Provider links open the
        source's own listing.
      </footer>

      {jobId !== null && (
        <JobDetail
          jobId={jobId}
          state={detail}
          onClose={() => update({ job: null })}
          onInspect={() => update({ inspect: "1" })}
        />
      )}
    </div>
  );
}
