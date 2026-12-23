export interface ActiveFilter {
  /** URL parameter key removed when the chip is clicked. */
  key: string;
  /** Human-readable chip label, e.g. "Role family: Software". */
  label: string;
}

/**
 * M05C: the active filters stay visible outside the collapsed Filters
 * disclosure — each one is an individually removable chip, with a single
 * "Clear all" reset beside them. The search text itself is visible in the
 * search box, so it gets no chip.
 */
export function ActiveFilters({
  filters,
  onRemove,
  onClearAll,
}: {
  filters: ActiveFilter[];
  onRemove: (key: string) => void;
  onClearAll: () => void;
}) {
  if (filters.length === 0) return null;
  return (
    <div className="active-filters cph-active" aria-label="Active filters">
      <span className="active-filters-label cph-active-label">Active filters:</span>
      {filters.map((f) => (
        <button
          key={f.key}
          type="button"
          className="chip chip-remove cph-chip"
          onClick={() => onRemove(f.key)}
          aria-label={`Remove filter ${f.label}`}
          title={`Remove ${f.label}`}
        >
          {f.label} ✕
        </button>
      ))}
      <button type="button" className="tab cph-clear" onClick={onClearAll}>
        Clear all
      </button>
    </div>
  );
}
