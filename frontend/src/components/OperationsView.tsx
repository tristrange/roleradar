import { fetchRuns, fetchSources, fetchSummary } from "../api";
import { useFetch } from "../hooks";
import { RunsPanel } from "./RunsPanel";
import { SourcesPanel } from "./SourcesPanel";
import { SummaryBar } from "./SummaryBar";
import "../secondary/secondary.css";

/**
 * M05B Operations destination. Operational diagnostics (ingestion runs,
 * source health, retention) are fetched ONLY while this view is mounted —
 * ordinary Browse/For You navigation never requests them. Retained
 * inspection is reachable from here as well as from Browse.
 *
 * Copenhagen redesign (Task 08): warm paper metric cards, Lora display
 * headings, responsive data tables that become stacked cards on phone
 * widths, and clear error states — all scoped to rr- prefixed styles in
 * secondary/secondary.css. All data contracts and fetch timing unchanged.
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
    <main className="content ops-view rr-secondary">
      <h2 className="rr-secondary-header">Operations</h2>
      <p className="rr-secondary-sub">
        Diagnostics for the local catalog and its sources. Loaded only on this destination; browsing
        vacancies never fetches these. Discovery itself stays on Browse / For You.
      </p>

      {summary.data && <SummaryBar summary={summary.data} />}
      {summary.error && (
        <div className="rr-state-error" role="alert">
          <p className="rr-state-title">Could not load the catalog summary</p>
          <p className="rr-state-body">{summary.error}</p>
          <button type="button" className="rr-btn" onClick={summary.reload}>
            Retry
          </button>
        </div>
      )}

      <div className="rr-action-bar">
        <button type="button" className="rr-btn rr-btn-primary" onClick={onInspectRetained}>
          Inspect retained entries
        </button>
        <a className="rr-btn" href="/docs">
          API docs
        </a>
        <a className="rr-btn" href="/health">
          Health
        </a>
      </div>

      {summary.data && (
        <details className="rr-disclosure" style={{ marginBottom: 16 }}>
          <summary>Configured area municipalities ({summary.data.area_municipalities.length})</summary>
          <div className="rr-disclosure-body">
            <p className="rr-hint" style={{ marginBottom: 8 }}>
              Editable via the private <code>[area]</code> configuration. The Copenhagen-area and
              Combined scopes use this list through the shared workplace matcher.
            </p>
            <p className="rr-hint">{summary.data.area_municipalities.join(", ")}</p>
          </div>
        </details>
      )}

      <RunsPanel state={runs} />
      <SourcesPanel state={sources} />
    </main>
  );
}
