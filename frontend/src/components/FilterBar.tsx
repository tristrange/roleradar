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
  { id: "relevance", label: "Relevance" },
];

/**
 * M05B: one always-visible search box plus a collapsible "Filters" control
 * carrying the active-filter count. The secondary controls (source, work
 * mode, retained inspection, order) live behind the disclosure so a
 * populated default list reaches the first result row in the initial
 * viewport on a phone. "Clear all" removes every active filter at once.
 */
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
  onClearAll,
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
  onClearAll: () => void;
}) {
  const activeCount =
    (source ? 1 : 0) + (mode ? 1 : 0) + (availability === "inspect" ? 1 : 0);
  // The work-mode filter narrows within All and Combined (the API applies it
  // on top of the view predicate in every view).
  const showMode = view === "all" || view === "combined";
  return (
    <form className="filters" onSubmit={(e) => e.preventDefault()} aria-label="Search and filters">
      <input
        type="search"
        className="filter-search"
        placeholder="Search title, employer, location, geography…"
        value={qInput}
        maxLength={MAX_Q_LENGTH}
        onChange={(e) => onQInput(e.target.value)}
        aria-label="Search text"
      />
      <details className="filters-more">
        <summary aria-label={`Filters${activeCount ? `, ${activeCount} active` : ""}`}>
          Filters{activeCount > 0 ? ` (${activeCount})` : ""}
        </summary>
        <div className="filters-body">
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
          {showMode && (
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
          <label
            className="filter-inspect"
            title="Show retained entries that are not in the normal discovery feed (closed, expired, missing, unlisted, stale, recheck), labelled with reason and evidence time. Independent of the geographic scope. Also reachable from Operations."
          >
            <input
              type="checkbox"
              checked={availability === "inspect"}
              onChange={(e) => onAvailability(e.target.checked ? "inspect" : "discoverable")}
            />
            Inspect retained
          </label>
          <select
            className="filter-select"
            value={order}
            onChange={(e) => onOrder(e.target.value as Order)}
            aria-label="Order"
            title="'Newest first' is the catalog order (newest vacancy first). 'Relevance' orders the matching vacancies by a deterministic read-time relevance ranking (computed before pagination, never saved, no provider requests); For You requests it by default."
          >
            {ORDERS.map((o) => (
              <option key={o.id} value={o.id}>
                {o.label}
              </option>
            ))}
          </select>
          {activeCount > 0 && (
            <button type="button" className="tab" onClick={onClearAll}>
              Clear all
            </button>
          )}
        </div>
      </details>
    </form>
  );
}
