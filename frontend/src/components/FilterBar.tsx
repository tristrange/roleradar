import type { AvailabilityMode, CatalogSummary, Order, View, WorkMode } from "../types";

/** Mirrors the API's bounded q parameter (1-100 chars, 422 outside). */
export const MAX_Q_LENGTH = 100;

const MODES: { id: WorkMode | ""; label: string }[] = [
  { id: "", label: "All modes" },
  { id: "remote", label: "Remote" },
  { id: "hybrid", label: "Hybrid" },
  { id: "onsite", label: "Onsite" },
  { id: "unknown", label: "Unknown" },
];

const ORDERS: { id: Order; label: string }[] = [
  { id: "newest", label: "Newest first" },
  { id: "relevance", label: "Relevance (opt-in)" },
];

export function FilterBar({
  view,
  qInput,
  onQInput,
  source,
  onSource,
  mode,
  onMode,
  availability,
  onAvailability,
  order,
  onOrder,
  summary,
}: {
  view: View;
  qInput: string;
  onQInput: (value: string) => void;
  source: string;
  onSource: (value: string) => void;
  mode: WorkMode | "";
  onMode: (value: WorkMode | "") => void;
  availability: AvailabilityMode;
  onAvailability: (value: AvailabilityMode) => void;
  order: Order;
  onOrder: (value: Order) => void;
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
      <label className="filter-inspect" title="Show retained entries that are not in the normal discovery feed (closed, expired, missing, unlisted, stale, recheck), labelled with reason and evidence time. Independent of the geographic view.">
        <input
          type="checkbox"
          checked={availability === "inspect"}
          onChange={(e) => onAvailability(e.target.checked ? "inspect" : "discoverable")}
        />
        Inspect unavailable
      </label>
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
      <select
        className="filter-select"
        value={order}
        onChange={(e) => onOrder(e.target.value as Order)}
        aria-label="Order"
        title="M06A: 'Relevance' orders the qualifying vacancies by a deterministic read-time relevance ranking (computed before pagination, never saved, no provider requests). Each row shows why it ranks where it does. The default 'Newest first' is unchanged."
      >
        {ORDERS.map((o) => (
          <option key={o.id} value={o.id}>
            {o.label}
          </option>
        ))}
      </select>
    </form>
  );
}
