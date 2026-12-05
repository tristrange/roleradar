import { fetchRuns, fetchSources, fetchSummary } from "../api";
import { useFetch } from "../hooks";
import { RunsPanel } from "./RunsPanel";
import { SourcesPanel } from "./SourcesPanel";
import { ErrorBox } from "./Status";
import { SummaryBar } from "./SummaryBar";

/**
 * M05B Operations destination. Operational diagnostics (ingestion runs,
 * source health, retention) are fetched ONLY while this view is mounted —
 * ordinary Browse/For You navigation never requests them. Retained
 * inspection is reachable from here as well as from Browse.
 */
export function OperationsView({
  onInspectRetained,
}: {
  onInspectRetained: () => void;
}) {
  const summary = useFetch(fetchSummary, []);
  const runs = useFetch(() => fetchRuns(10), []);
  const sources = useFetch(fetchSources, []);
  return (
    <main className="content ops-view">
      <h2 className="section-title">Operations</h2>
      <p className="ops-note">
        Diagnostics for the local catalog and its sources. Loaded only on this destination; browsing
        vacancies never fetches these. Discovery itself stays on Browse / For You.
      </p>
      {summary.data && <SummaryBar summary={summary.data} />}
      {summary.error && (
        <ErrorBox message={`catalog summary: ${summary.error}`} onRetry={summary.reload} />
      )}
      <div className="ops-links">
        <button type="button" className="tab" onClick={onInspectRetained}>
          Inspect retained entries
        </button>
        <a className="tab" href="/docs">
          API docs
        </a>
        <a className="tab" href="/health">
          Health
        </a>
      </div>
      {summary.data && (
        <details className="disclosure">
          <summary>Configured area municipalities ({summary.data.area_municipalities.length})</summary>
          <p className="ops-note">
            Editable via the private <code>[area]</code> configuration. The Copenhagen-area and
            Combined scopes use this list through the shared workplace matcher.
          </p>
          <p className="municipality-list">{summary.data.area_municipalities.join(", ")}</p>
        </details>
      )}
      <RunsPanel state={runs} />
      <SourcesPanel state={sources} />
    </main>
  );
}
