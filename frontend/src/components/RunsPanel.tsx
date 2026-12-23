import { formatDateTime } from "../format";
import type { IngestionRunList } from "../types";
import "../secondary/secondary.css";

function scopeName(run: IngestionRunList["items"][number]): string {
  const scope = run.scope["scope"];
  return typeof scope === "string" ? scope : "default";
}

/**
 * Copenhagen redesign (Task 08): ingestion runs as a responsive data table on
 * desktop that becomes stacked cards on phone widths (≤780px). All fields,
 * labels and data contracts are unchanged.
 */
export function RunsPanel({
  state,
}: {
  state: { data: IngestionRunList | null; error: string | null; loading: boolean; reload: () => void };
}) {
  const { data, error, loading, reload } = state;
  return (
    <details className="rr-card" style={{ marginTop: 16 }}>
      <summary className="rr-card-title" style={{ cursor: "pointer", listStyle: "none", display: "flex", alignItems: "center", minHeight: 44 }}>
        Recent ingestion runs {data ? `(${data.total})` : ""}
      </summary>
      <div style={{ marginTop: 12 }}>
        {loading && (
          <p className="rr-state-notice" role="status">
            Loading runs…
          </p>
        )}
        {error && (
          <div className="rr-state-error" role="alert">
            <p className="rr-state-body">{error}</p>
            <button type="button" className="rr-btn" onClick={reload}>
              Retry
            </button>
          </div>
        )}
        {data && data.items.length === 0 && (
          <p className="rr-state-notice">No ingestion runs recorded yet.</p>
        )}
        {data && data.items.length > 0 && (
          <>
            {/* Desktop: horizontal table */}
            <div className="rr-table-wrap">
              <table className="rr-table runs-table">
                <thead>
                  <tr>
                    <th>Source</th>
                    <th>Scope</th>
                    <th>Outcome</th>
                    <th>Stop</th>
                    <th>Started</th>
                    <th>Seen</th>
                    <th>Inserted</th>
                    <th>Updated</th>
                    <th>Retries</th>
                    <th>Elapsed</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((run) => (
                    <tr key={run.id}>
                      <td data-label="Source">{run.source_key}</td>
                      <td data-label="Scope">{scopeName(run)}</td>
                      <td data-label="Outcome">{run.outcome ?? run.status}</td>
                      <td data-label="Stop">{run.stop_reason ?? "—"}</td>
                      <td data-label="Started">{formatDateTime(run.started_at)}</td>
                      <td data-label="Seen">{run.rows_seen}</td>
                      <td data-label="Inserted">{run.rows_inserted}</td>
                      <td data-label="Updated">{run.rows_updated}</td>
                      <td data-label="Retries">{run.retry_count}</td>
                      <td data-label="Elapsed">{run.elapsed_ms != null ? `${run.elapsed_ms} ms` : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* Phone: stacked cards */}
            <div className="rr-table-cards">
              {data.items.map((run) => (
                <div className="rr-table-card" key={run.id}>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Source</span>
                    <span className="rr-table-card-value">{run.source_key}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Scope</span>
                    <span className="rr-table-card-value">{scopeName(run)}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Outcome</span>
                    <span className="rr-table-card-value">{run.outcome ?? run.status}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Stop</span>
                    <span className="rr-table-card-value">{run.stop_reason ?? "—"}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Started</span>
                    <span className="rr-table-card-value">{formatDateTime(run.started_at)}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Seen</span>
                    <span className="rr-table-card-value">{run.rows_seen}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Inserted</span>
                    <span className="rr-table-card-value">{run.rows_inserted}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Updated</span>
                    <span className="rr-table-card-value">{run.rows_updated}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Retries</span>
                    <span className="rr-table-card-value">{run.retry_count}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Elapsed</span>
                    <span className="rr-table-card-value">{run.elapsed_ms != null ? `${run.elapsed_ms} ms` : "—"}</span>
                  </div>
                </div>
              ))}
            </div>
          </>
        )}
      </div>
    </details>
  );
}
