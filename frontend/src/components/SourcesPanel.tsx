import { formatDateTime } from "../format";
import type { SourceHealth, SourceHealthList } from "../types";
import "../secondary/secondary.css";

function fmtAge(seconds: number | null): string {
  if (seconds == null) return "never observed";
  if (seconds < 90) return `${Math.max(0, Math.round(seconds))}s ago`;
  if (seconds < 5400) return `${Math.round(seconds / 60)}m ago`;
  if (seconds < 129600) return `${(seconds / 3600).toFixed(1)}h ago`;
  return `${(seconds / 86400).toFixed(1)}d ago`;
}

function runLabel(run: SourceHealth["last_run"]): string {
  if (!run) return "never run";
  const outcome = run.outcome ?? run.status;
  return `${outcome} · ${formatDateTime(run.started_at)}`;
}

/**
 * Copenhagen redesign (Task 08): source health as a responsive data table on
 * desktop that becomes stacked disclosure cards on phone widths (≤780px).
 * All fields, labels and data contracts are unchanged.
 */
export function SourcesPanel({
  state,
}: {
  state: { data: SourceHealthList | null; error: string | null; loading: boolean; reload: () => void };
}) {
  const { data, error, loading, reload } = state;
  return (
    <details className="rr-card" style={{ marginTop: 16 }}>
      <summary className="rr-card-title" style={{ cursor: "pointer", listStyle: "none", display: "flex", alignItems: "center", minHeight: 44 }}>
        Source health {data ? `(${data.items.length})` : ""}
      </summary>
      <div style={{ marginTop: 12 }}>
        {loading && (
          <p className="rr-state-notice" role="status">
            Loading sources…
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
          <p className="rr-state-notice">No sources configured.</p>
        )}
        {data && data.items.length > 0 && (
          <>
            {/* Desktop: horizontal table */}
            <div className="rr-table-wrap">
              <table className="rr-table sources-table">
                <thead>
                  <tr>
                    <th>Source</th>
                    <th>State</th>
                    <th>Scopes</th>
                    <th>Cadence</th>
                    <th>Last run</th>
                    <th>Last success</th>
                    <th>Freshness</th>
                    <th>Last scope</th>
                    <th>Occ / Vac</th>
                    <th>Next eligible</th>
                    <th>Removals</th>
                    <th>Failure</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((s) => (
                    <tr key={s.key}>
                      <td data-label="Source">
                        {s.site_url ? (
                          <a href={s.site_url} target="_blank" rel="noreferrer">
                            {s.display_name}
                          </a>
                        ) : (
                          s.display_name
                        )}{" "}
                        <span className="rr-muted">({s.key})</span>
                      </td>
                      <td data-label="State">
                        <span className={s.enabled ? "rr-badge rr-badge-ok" : "rr-badge rr-badge-warn"}>
                          {s.enabled ? "enabled" : "disabled"}
                        </span>
                      </td>
                      <td data-label="Scopes">{s.scopes.join(", ") || "—"}</td>
                      <td data-label="Cadence">
                        {s.min_run_interval_seconds > 0
                          ? `${Math.round(s.min_run_interval_seconds)}s`
                          : "off"}
                        {s.max_requests_in_window > 0 && (
                          <span className="rr-muted">
                            {" "}
                            · ≤{s.max_requests_in_window}/{Math.round(s.request_window_seconds)}s reqs
                          </span>
                        )}
                      </td>
                      <td data-label="Last run">{runLabel(s.last_run)}</td>
                      <td data-label="Last success">
                        {s.last_success ? formatDateTime(s.last_success.started_at) : "—"}
                      </td>
                      <td data-label="Freshness">{fmtAge(s.freshness_seconds)}</td>
                      <td data-label="Last scope">{s.last_scope ?? "—"}</td>
                      <td data-label="Occ / Vac">
                        {s.occurrences} / {s.vacancies}
                      </td>
                      <td data-label="Next eligible">
                        {!s.enabled
                          ? "n/a (disabled)"
                          : s.next_eligible_at
                            ? formatDateTime(s.next_eligible_at)
                            : "now"}
                      </td>
                      <td data-label="Removals">
                        {s.retention.removals > 0 ? s.retention.removals : "—"}
                        {s.retention.remove_expired && <span className="rr-muted"> (expiry purge)</span>}
                      </td>
                      <td data-label="Failure">{s.last_run?.failure_summary ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* Phone: stacked cards */}
            <div className="rr-table-cards">
              {data.items.map((s) => (
                <div className="rr-table-card" key={s.key}>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Source</span>
                    <span className="rr-table-card-value">
                      {s.site_url ? (
                        <a href={s.site_url} target="_blank" rel="noreferrer" style={{ color: "var(--rr-accent)" }}>
                          {s.display_name}
                        </a>
                      ) : (
                        s.display_name
                      )}{" "}
                      <span className="rr-muted">({s.key})</span>
                    </span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">State</span>
                    <span className="rr-table-card-value">
                      <span className={s.enabled ? "rr-badge rr-badge-ok" : "rr-badge rr-badge-warn"}>
                        {s.enabled ? "enabled" : "disabled"}
                      </span>
                    </span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Scopes</span>
                    <span className="rr-table-card-value">{s.scopes.join(", ") || "—"}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Cadence</span>
                    <span className="rr-table-card-value">
                      {s.min_run_interval_seconds > 0
                        ? `${Math.round(s.min_run_interval_seconds)}s`
                        : "off"}
                      {s.max_requests_in_window > 0 && (
                        <span className="rr-muted">
                          {" "}
                          · ≤{s.max_requests_in_window}/{Math.round(s.request_window_seconds)}s reqs
                        </span>
                      )}
                    </span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Last run</span>
                    <span className="rr-table-card-value">{runLabel(s.last_run)}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Last success</span>
                    <span className="rr-table-card-value">
                      {s.last_success ? formatDateTime(s.last_success.started_at) : "—"}
                    </span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Freshness</span>
                    <span className="rr-table-card-value">{fmtAge(s.freshness_seconds)}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Last scope</span>
                    <span className="rr-table-card-value">{s.last_scope ?? "—"}</span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Occ / Vac</span>
                    <span className="rr-table-card-value">
                      {s.occurrences} / {s.vacancies}
                    </span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Next eligible</span>
                    <span className="rr-table-card-value">
                      {!s.enabled
                        ? "n/a (disabled)"
                        : s.next_eligible_at
                          ? formatDateTime(s.next_eligible_at)
                          : "now"}
                    </span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Removals</span>
                    <span className="rr-table-card-value">
                      {s.retention.removals > 0 ? s.retention.removals : "—"}
                      {s.retention.remove_expired && <span className="rr-muted"> (expiry purge)</span>}
                    </span>
                  </div>
                  <div className="rr-table-card-row">
                    <span className="rr-table-card-label">Failure</span>
                    <span className="rr-table-card-value">{s.last_run?.failure_summary ?? "—"}</span>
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
