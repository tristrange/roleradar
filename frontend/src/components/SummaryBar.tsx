import type { CatalogSummary } from "../types";
import "../secondary/secondary.css";

const MODE_ORDER = ["remote", "hybrid", "onsite", "unknown"] as const;
const MODE_LABEL: Record<string, string> = {
  remote: "remote",
  hybrid: "hybrid",
  onsite: "onsite",
  unknown: "mode unknown",
};

/**
 * Copenhagen redesign (Task 08): catalog inventory as warm paper metric
 * cards. The scope disclosure (catalog-wide, unfiltered, availability clock)
 * stays explicit below the cards. All counts and labels are unchanged from
 * the M05A/M03B contract — each metric's full text stays in a single element
 * so existing text queries keep matching.
 */
export function SummaryBar({ summary }: { summary: CatalogSummary }) {
  return (
    <section aria-label="Catalog summary" style={{ marginBottom: 16 }}>
      <div className="rr-metrics">
        <div className="rr-metric rr-metric-strong">
          <span className="rr-metric-value">{summary.total_vacancies} retained vacancies</span>
        </div>
        <div className="rr-metric">
          <span className="rr-metric-value">{summary.total_occurrences} source occurrences</span>
        </div>
        <div
          className="rr-metric"
          title={
            summary.availability_now
              ? `Availability counts as of ${summary.availability_now}: ` +
                Object.entries(summary.by_availability)
                  .map(([k, v]) => `${k}=${v}`)
                  .join(", ")
              : "Availability counts unavailable"
          }
        >
          <span className="rr-metric-value">
            {summary.discoverable_vacancies} in the normal discovery feed (unfiltered)
          </span>
        </div>
        {MODE_ORDER.map((mode) => (
          <div className="rr-metric" key={mode}>
            <span className="rr-metric-value">
              {MODE_LABEL[mode]}: {summary.by_work_mode[mode] ?? 0}
            </span>
          </div>
        ))}
      </div>

      {/* Non-active availability states as compact badges */}
      {Object.entries(summary.by_availability).filter(([state]) => state !== "active").length > 0 && (
        <div className="rr-result-tags" style={{ marginBottom: 10 }}>
          {Object.entries(summary.by_availability)
            .filter(([state]) => state !== "active")
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([state, count]) => (
              <span className="rr-badge rr-badge-neutral" key={state} title={`Availability state ${state} (inspection)`}>
                {state}: {count}
              </span>
            ))}
        </div>
      )}

      {/* Source inventory */}
      <div className="rr-result-tags" style={{ marginBottom: 10 }}>
        {summary.by_source.map((s) =>
          s.url ? (
            <a key={s.key} className="rr-badge rr-badge-tint" href={s.url} target="_blank" rel="noreferrer" style={{ textDecoration: "none" }}>
              {s.name} ({s.occurrences})
            </a>
          ) : (
            <span key={s.key} className="rr-badge rr-badge-neutral">
              {s.name} ({s.occurrences})
            </span>
          ),
        )}
      </div>

      {/* M05A: the chips above are catalog-wide inventory, not counts of the
          currently filtered list — say so visibly, with the availability scope
          and its clock. */}
      <p className="rr-hint">
        Catalog-wide inventory — unfiltered (all retained rows; not the filtered list above). Availability
        counts as of {summary.availability_now ? new Date(summary.availability_now).toISOString() : "unknown"}.
      </p>
    </section>
  );
}
