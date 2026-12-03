import { formatDateTime } from "../format";
import type { IngestionRunList } from "../types";
import { ErrorBox, Loading } from "./Status";

function scopeName(run: IngestionRunList["items"][number]): string {
  const scope = run.scope["scope"];
  return typeof scope === "string" ? scope : "default";
}

export function RunsPanel({
  state,
}: {
  state: { data: IngestionRunList | null; error: string | null; loading: boolean; reload: () => void };
}) {
  const { data, error, loading, reload } = state;
  return (
    <details className="runs">
      <summary>Recent ingestion runs {data ? `(${data.total})` : ""}</summary>
      {loading && <Loading label="Loading runs…" />}
      {error && <ErrorBox message={error} onRetry={reload} />}
      {data && data.items.length === 0 && (
        <p className="state state-empty">No ingestion runs recorded yet.</p>
      )}
      {data && data.items.length > 0 && (
        <table className="runs-table">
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
      )}
    </details>
  );
}
