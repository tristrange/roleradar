import type {
  AvailabilityMode,
  CatalogSummary,
  DenmarkEligibility,
  DiscoveryAge,
  EmploymentSignal,
  Order,
  RoleFamily,
  SenioritySignal,
  View,
  WorkMode,
} from "../types";

/** Mirrors the API's bounded q parameter (1-100 chars, 422 outside). */
export const MAX_Q_LENGTH = 100;

export const MODE_OPTIONS: { id: WorkMode | ""; label: string }[] = [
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

// M05C: readable labels for the shared evidence categories (the same values
// the backend's classifiers produce), each with an explicit Unknown choice.
export const FAMILY_OPTIONS: { id: RoleFamily | ""; label: string }[] = [
  { id: "", label: "All role families" },
  { id: "software", label: "Software" },
  { id: "ai_ml", label: "AI / ML" },
  { id: "data_engineering", label: "Data engineering" },
  { id: "adjacent", label: "Adjacent" },
  { id: "not_engineering", label: "Not engineering" },
  { id: "unknown", label: "Role unknown" },
];

export const SENIORITY_OPTIONS: { id: SenioritySignal | ""; label: string }[] = [
  { id: "", label: "Any seniority signal" },
  { id: "early", label: "Early-career title signal" },
  { id: "senior", label: "Senior title signal" },
  { id: "unknown", label: "Seniority unknown" },
];

export const EMPLOYMENT_OPTIONS: { id: EmploymentSignal | ""; label: string }[] = [
  { id: "", label: "Any employment type" },
  { id: "full_time", label: "Full-time" },
  { id: "other_known", label: "Other known type" },
  { id: "unknown", label: "Employment unknown" },
];

export const AGE_OPTIONS: { id: DiscoveryAge | ""; label: string }[] = [
  { id: "", label: "Any discovery age" },
  { id: "7", label: "Discovered in the last 7 days" },
  { id: "30", label: "Discovered in the last 30 days" },
];

export const ELIGIBILITY_OPTIONS_ALL: { id: DenmarkEligibility | ""; label: string }[] = [
  { id: "", label: "Any Denmark eligibility" },
  { id: "eligible", label: "Denmark-eligible" },
  { id: "ineligible", label: "Not Denmark-eligible" },
  { id: "unknown", label: "Eligibility unknown" },
];

/** M05C: only choices compatible with the selected geographic scope are
 * offered — the Copenhagen area scope admits onsite/hybrid/unknown modes
 * (no remote, no eligibility narrowing), the Remote scope only remote. */
export function modeOptionsFor(view: View): { id: WorkMode | ""; label: string }[] {
  if (view === "local") return MODE_OPTIONS.filter((m) => m.id !== "remote");
  if (view === "remote") return MODE_OPTIONS.filter((m) => m.id === "" || m.id === "remote");
  return MODE_OPTIONS;
}

/** The Denmark eligibility narrowing is a remote-scope concept (an explicit
 * choice narrows to remote roles with that evidence), so it is not offered
 * in the Copenhagen area scope. Confirmed-ineligible is selectable only in
 * the All scope: the Remote scope excludes explicitly ineligible roles and
 * Combined narrows an eligibility choice to remote mode, so "Not
 * Denmark-eligible" could never match there (the design offers Remote /
 * Combined only confirmed or unknown). */
export function eligibilityOfferedFor(view: View): boolean {
  return view !== "local";
}

export function eligibilityOptionsFor(view: View): { id: DenmarkEligibility | ""; label: string }[] {
  if (view === "all") return ELIGIBILITY_OPTIONS_ALL;
  return ELIGIBILITY_OPTIONS_ALL.filter((el) => el.id !== "ineligible");
}

/**
 * M05B/M05C: one always-visible search box plus a collapsible "Filters"
 * control carrying the active-filter count. All filter dimensions (source,
 * work mode, Denmark eligibility, role family, seniority signal, employment
 * signal, discovery age, retained inspection, order) live behind the
 * disclosure so a populated default list reaches the first result row in
 * the initial viewport on a phone; the active removals stay visible outside
 * it (see ActiveFilters). "Clear all" removes every active filter at once.
 * Source options reuse the existing source names only — inventory numbers
 * are never shown as filter results (they belong to Operations).
 */
export function FilterBar({
  dest,
  view,
  qInput,
  onQInput,
  source,
  onSource,
  mode,
  onMode,
  eligibility,
  onEligibility,
  family,
  onFamily,
  seniority,
  onSeniority,
  employment,
  onEmployment,
  age,
  onAge,
  availability,
  onAvailability,
  order,
  onOrder,
  browsePref,
  onSetBrowsePref,
  onResetBrowsePref,
  activeCount,
  summary,
  onClearAll,
}: {
  dest: "browse" | "foryou";
  view: View;
  qInput: string;
  onQInput: (value: string) => void;
  source: string;
  onSource: (value: string) => void;
  mode: WorkMode | "";
  onMode: (value: WorkMode | "") => void;
  eligibility: DenmarkEligibility | "";
  onEligibility: (value: DenmarkEligibility | "") => void;
  family: RoleFamily | "";
  onFamily: (value: RoleFamily | "") => void;
  seniority: SenioritySignal | "";
  onSeniority: (value: SenioritySignal | "") => void;
  employment: EmploymentSignal | "";
  onEmployment: (value: EmploymentSignal | "") => void;
  age: DiscoveryAge | "";
  onAge: (value: DiscoveryAge | "") => void;
  availability: AvailabilityMode;
  onAvailability: (value: AvailabilityMode) => void;
  order: Order;
  onOrder: (value: Order) => void;
  // M05C private Browse order preference (Browse destination only).
  browsePref: Order | null;
  onSetBrowsePref: (o: Order) => void;
  onResetBrowsePref: () => void;
  activeCount: number;
  summary: CatalogSummary | null;
  onClearAll: () => void;
}) {
  const modeOptions = modeOptionsFor(view);
  const showEligibility = eligibilityOfferedFor(view);
  const eligibilityOptions = eligibilityOptionsFor(view);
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
        autoComplete="off"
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
            title="Filter to vacancies that occur in the selected source (the vacancy keeps all its occurrences)"
          >
            <option value="">All sources</option>
            {(summary?.by_source ?? []).map((s) => (
              <option key={s.key} value={s.key}>
                {s.name}
              </option>
            ))}
          </select>
          <select
            className="filter-select"
            value={mode}
            onChange={(e) => onMode(e.target.value as WorkMode | "")}
            aria-label="Work mode"
            title="Work mode is a separate fact from Denmark eligibility. Only choices compatible with the selected scope are offered."
          >
            {modeOptions.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
              </option>
            ))}
          </select>
          {showEligibility && (
            <select
              className="filter-select"
              value={eligibility}
              onChange={(e) => onEligibility(e.target.value as DenmarkEligibility | "")}
              aria-label="Denmark eligibility"
              title="Denmark eligibility of remote roles, from explicit source restrictions. An explicit choice narrows to remote roles with that evidence. Unknown means unverified — unset keeps unknowns visible. Confirmed ineligible is selectable only in the All scope (Remote/Combined exclude explicitly ineligible roles)."
            >
              {eligibilityOptions.map((el) => (
                <option key={el.id} value={el.id}>
                  {el.label}
                </option>
              ))}
            </select>
          )}
          <select
            className="filter-select"
            value={family}
            onChange={(e) => onFamily(e.target.value as RoleFamily | "")}
            aria-label="Role family"
            title="Title-derived occupational family (the same classifier the relevance ranking uses). Unset keeps unknown roles visible; 'Role unknown' is an explicit narrowing."
          >
            {FAMILY_OPTIONS.map((f) => (
              <option key={f.id} value={f.id}>
                {f.label}
              </option>
            ))}
          </select>
          <select
            className="filter-select"
            value={seniority}
            onChange={(e) => onSeniority(e.target.value as SenioritySignal | "")}
            aria-label="Seniority signal"
            title="Title-derived seniority signal. A missing marker is unknown, never junior evidence. Unset keeps unknowns visible."
          >
            {SENIORITY_OPTIONS.map((s) => (
              <option key={s.id} value={s.id}>
                {s.label}
              </option>
            ))}
          </select>
          <select
            className="filter-select"
            value={employment}
            onChange={(e) => onEmployment(e.target.value as EmploymentSignal | "")}
            aria-label="Employment signal"
            title="Employment type evidence: explicit provider claims take precedence over title wording; absent or conflicting evidence is unknown. Unset keeps unknowns visible."
          >
            {EMPLOYMENT_OPTIONS.map((em) => (
              <option key={em.id} value={em.id}>
                {em.label}
              </option>
            ))}
          </select>
          <select
            className="filter-select"
            value={age}
            onChange={(e) => onAge(e.target.value as DiscoveryAge | "")}
            aria-label="Discovery age"
            title="Filter by first RoleRadar discovery (not the provider publication date): the last 7 or 30 days, inclusive, up to now."
          >
            {AGE_OPTIONS.map((a) => (
              <option key={a.id} value={a.id}>
                {a.label}
              </option>
            ))}
          </select>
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
            title="'Newest first' is the catalog order (newest vacancy first). 'Relevance' orders the matching vacancies by a deterministic read-time relevance ranking (computed before pagination, never saved, no provider requests); For You requests it by default. In Browse, an explicit choice is kept in this link and overrides any saved Browse default."
          >
            {ORDERS.map((o) => (
              <option key={o.id} value={o.id}>
                {o.label}
              </option>
            ))}
          </select>
          {dest === "browse" && (
            <span
              className="browse-pref"
              title="A separate, deliberate action: store the current order as your private Browse default in this browser (only the 'newest'/'relevance' choice is stored). Precedence: an explicit order in the link, then your saved default, then newest first. For You and Live search do not use it."
            >
              <button type="button" className="tab" onClick={() => onSetBrowsePref(order)}>
                Use current order as my Browse default
              </button>
              {browsePref !== null && (
                <button type="button" className="tab" onClick={onResetBrowsePref}>
                  Reset saved Browse default ({browsePref === "relevance" ? "Relevance" : "Newest first"})
                </button>
              )}
            </span>
          )}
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
