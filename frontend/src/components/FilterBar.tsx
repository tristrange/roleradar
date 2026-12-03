import type { CatalogSummary, View, WorkMode } from "../types";

/** Mirrors the API's bounded q parameter (1-100 chars, 422 outside). */
export const MAX_Q_LENGTH = 100;

const MODES: { id: WorkMode | ""; label: string }[] = [
  { id: "", label: "All modes" },
  { id: "remote", label: "Remote" },
  { id: "hybrid", label: "Hybrid" },
  { id: "onsite", label: "Onsite" },
  { id: "unknown", label: "Unknown" },
];

export function FilterBar({
  view,
  qInput,
  onQInput,
  source,
  onSource,
  mode,
  onMode,
  summary,
}: {
  view: View;
  qInput: string;
  onQInput: (value: string) => void;
  source: string;
  onSource: (value: string) => void;
  mode: WorkMode | "";
  onMode: (value: WorkMode | "") => void;
  summary: CatalogSummary | null;
}) {
  return (
    <form
      className="filters"
      onSubmit={(e) => e.preventDefault()}
      aria-label="Filters"
    >
      <input
        type="search"
        className="filter-search"
        placeholder="Search title, employer, location, geography…"
        value={qInput}
        maxLength={MAX_Q_LENGTH}
        onChange={(e) => onQInput(e.target.value)}
        aria-label="Search text"
      />
      <select
        className="filter-select"
        value={source}
        onChange={(e) => onSource(e.target.value)}
        aria-label="Source"
      >
        <option value="">All sources</option>
        {(summary?.by_source ?? []).map((s) => (
          <option key={s.key} value={s.key}>
            {s.name} ({s.occurrences})
          </option>
        ))}
      </select>
      {view === "all" && (
        <select
          className="filter-select"
          value={mode}
          onChange={(e) => onMode(e.target.value as WorkMode | "")}
          aria-label="Work mode"
        >
          {MODES.map((m) => (
            <option key={m.id} value={m.id}>
              {m.label}
            </option>
          ))}
        </select>
      )}
    </form>
  );
}
