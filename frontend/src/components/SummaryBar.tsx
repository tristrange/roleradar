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
        <span className="chip chip-strong">{summary.total_vacancies} vacancies</span>
        <span className="chip">{summary.total_occurrences} source occurrences</span>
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
    </section>
  );
}
