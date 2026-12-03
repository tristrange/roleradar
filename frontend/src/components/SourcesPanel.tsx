import { formatDateTime } from "../format";
import type { SourceHealth, SourceHealthList } from "../types";
import { ErrorBox, Loading } from "./Status";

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

export function SourcesPanel({
  state,
}: {
  state: { data: SourceHealthList | null; error: string | null; loading: boolean; reload: () => void };
}) {
  const { data, error, loading, reload } = state;
  return (
    <details className="sources">
      <summary>Source health {data ? `(${data.items.length})` : ""}</summary>
      {loading && <Loading label="Loading sources…" />}
      {error && <ErrorBox message={error} onRetry={reload} />}
      {data && data.items.length === 0 && <p className="state state-empty">No sources configured.</p>}
      {data && data.items.length > 0 && (
        <table className="sources-table">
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
                  <span className="muted">({s.key})</span>
                </td>
                <td data-label="State">
                  <span className={s.enabled ? "badge badge-ok" : "badge badge-warn"}>
                    {s.enabled ? "enabled" : "disabled"}
                  </span>
                </td>
                <td data-label="Scopes">{s.scopes.join(", ") || "—"}</td>
                <td data-label="Cadence">
                  {s.min_run_interval_seconds > 0
                    ? `${Math.round(s.min_run_interval_seconds)}s`
                    : "off"}
                  {s.max_requests_in_window > 0 && (
                    <span className="muted">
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
                  {s.retention.remove_expired && <span className="muted"> (expiry purge)</span>}
                </td>
                <td data-label="Failure">{s.last_run?.failure_summary ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </details>
  );
}
