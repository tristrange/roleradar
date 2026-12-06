import type { CatalogSummary } from "../types";

const MODE_ORDER = ["remote", "hybrid", "onsite", "unknown"] as const;
const MODE_LABEL: Record<string, string> = {
  remote: "remote",
  hybrid: "hybrid",
  onsite: "onsite",
  unknown: "mode unknown",
};

export function SummaryBar({ summary }: { summary: CatalogSummary }) {
  return (
    <section className="summary" aria-label="Catalog summary">
      <div className="summary-chips">
        <span className="chip chip-strong">{summary.total_vacancies} retained vacancies</span>
        <span className="chip">{summary.total_occurrences} source occurrences</span>
        <span
          className="chip"
          title={
            summary.availability_now
              ? `Availability counts as of ${summary.availability_now}: ` +
                Object.entries(summary.by_availability)
                  .map(([k, v]) => `${k}=${v}`)
                  .join(", ")
              : "Availability counts unavailable"
          }
        >
          {summary.discoverable_vacancies} in the normal discovery feed (unfiltered)
        </span>
        {Object.entries(summary.by_availability)
          .filter(([state]) => state !== "active")
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([state, count]) => (
            <span className="chip" key={state} title={`Availability state ${state} (inspection)`}>
              {state}: {count}
            </span>
          ))}
        {MODE_ORDER.map((mode) => (
          <span className="chip" key={mode}>
            {MODE_LABEL[mode]}: {summary.by_work_mode[mode] ?? 0}
          </span>
        ))}
      </div>
      <div className="summary-sources">
        {summary.by_source.map((s) =>
          s.url ? (
            <a key={s.key} className="chip chip-link" href={s.url} target="_blank" rel="noreferrer">
              {s.name} ({s.occurrences})
            </a>
          ) : (
            <span key={s.key} className="chip">
              {s.name} ({s.occurrences})
            </span>
          ),
        )}
      </div>
      {/* M05A: the chips above are catalog-wide inventory, not counts of the
          currently filtered list — say so visibly, with the availability scope
          and its clock. */}
      <div className="summary-scope">
        Catalog-wide inventory — unfiltered (all retained rows; not the filtered list above). Availability
        counts as of {summary.availability_now ? new Date(summary.availability_now).toISOString() : "unknown"}.
      </div>
    </section>
  );
}
