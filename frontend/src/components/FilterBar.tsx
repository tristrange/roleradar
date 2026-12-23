import { useEffect, useRef, useState } from "react";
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
import { usePhoneLayout } from "../discovery/usePhoneLayout";

/** Mirrors the API's bounded q parameter (1-100 chars, 422 outside). */
export const MAX_Q_LENGTH = 100;

export const MODE_OPTIONS: { id: WorkMode | ""; label: string }[] = [
  { id: "", label: "All modes" },
  { id: "remote", label: "Remote" },
  { id: "hybrid", label: "Hybrid" },
  { id: "onsite", label: "Onsite" },
  { id: "unknown", label: "Unknown" },
];

export const ORDERS: { id: Order; label: string }[] = [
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
 * Copenhagen phone filter sheet draft: one choice per dimension, held in
 * local state and committed only on Apply (Reset commits the empty draft).
 * Editing the draft never touches the URL, so it causes no fetches and never
 * changes the committed active-filter count.
 */
export interface FilterDraft {
  source: string;
  mode: WorkMode | "";
  eligibility: DenmarkEligibility | "";
  family: RoleFamily | "";
  seniority: SenioritySignal | "";
  employment: EmploymentSignal | "";
  age: DiscoveryAge | "";
  availability: AvailabilityMode;
}

export const EMPTY_FILTER_DRAFT: FilterDraft = {
  source: "",
  mode: "",
  eligibility: "",
  family: "",
  seniority: "",
  employment: "",
  age: "",
  availability: "discoverable",
};

/**
 * M05B/M05C + Copenhagen task 03: one always-visible compact search box plus
 * the filter controls. Desktop keeps the collapsible "Filters" disclosure
 * carrying the active-filter count; the phone (<=780px) gets a "Filters"
 * button that opens an accessible filter sheet with draft state, Cancel,
 * Apply and Reset, a contained focus trap, Escape to cancel and opener focus
 * restoration on close. All filter dimensions (source, work mode, Denmark
 * eligibility, role family, seniority signal, employment signal, discovery
 * age, retained inspection) stay available at both layouts; the order
 * control lives in the always-visible result count row (DiscoveryView).
 * Active removals stay visible outside the controls (see ActiveFilters).
 * "Clear all" removes every active filter at once. Source options reuse the
 * existing source names only — inventory numbers are never shown as filter
 * results (they belong to Operations).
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
  browsePref,
  onSetBrowsePref,
  onResetBrowsePref,
  activeCount,
  summary,
  onClearAll,
  onApplyFilters,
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
  // M05C private Browse order preference (Browse destination only). The order
  // SELECT itself lives in DiscoveryView's always-visible count row; the
  // current order is still needed here for the deliberate preference action.
  order: Order;
  browsePref: Order | null;
  onSetBrowsePref: (o: Order) => void;
  onResetBrowsePref: () => void;
  activeCount: number;
  summary: CatalogSummary | null;
  onClearAll: () => void;
  /**
   * Copenhagen phone sheet: commit a whole draft in ONE URL update (with the
   * scope-coherence rules applied by the owner). Optional — without it the
   * sheet falls back to the individual dimension handlers.
   */
  onApplyFilters?: (draft: FilterDraft) => void;
}) {
  const modeOptions = modeOptionsFor(view);
  const showEligibility = eligibilityOfferedFor(view);
  const eligibilityOptions = eligibilityOptionsFor(view);
  const phone = usePhoneLayout();

  // --- Phone filter sheet (draft state, focus-managed) --------------------
  const [sheetOpen, setSheetOpen] = useState(false);
  const [draft, setDraft] = useState<FilterDraft>(EMPTY_FILTER_DRAFT);
  const openerRef = useRef<HTMLButtonElement>(null);
  const sheetRef = useRef<HTMLDivElement>(null);

  const openSheet = () => {
    // Initialize the draft from the COMMITTED values, clamped to the choices
    // the current scope actually offers (a conflicting direct-URL value that
    // is not offered resets to "any" in the draft; Apply then normalizes the
    // URL visibly through the owner's coherence rules).
    setDraft({
      source,
      mode: modeOptions.some((o) => o.id === mode) ? mode : "",
      eligibility:
        showEligibility && eligibilityOptions.some((o) => o.id === eligibility) ? eligibility : "",
      family,
      seniority,
      employment,
      age,
      availability,
    });
    setSheetOpen(true);
  };

  // Focus moves into the sheet on open and returns to the opener on close
  // (Cancel, Apply, Reset, Escape) — the opener keeps focus context.
  useEffect(() => {
    if (!sheetOpen) return;
    const opener = openerRef.current;
    sheetRef.current?.focus();
    return () => {
      if (opener && document.contains(opener)) opener.focus();
    };
  }, [sheetOpen]);

  const onSheetKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") {
      e.preventDefault();
      setSheetOpen(false); // Escape cancels: the draft is discarded.
      return;
    }
    if (e.key !== "Tab") return;
    // Contain focus within the sheet (same rule as the detail dialog).
    const sheet = sheetRef.current;
    if (!sheet) return;
    const focusable = Array.from(
      sheet.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), select:not([disabled]), input:not([disabled]), summary, [tabindex]:not([tabindex="-1"])',
      ),
    ).filter((el) => {
      const disclosure = el.closest("details");
      return disclosure === null || disclosure.open || el.tagName === "SUMMARY";
    });
    if (focusable.length === 0) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    const active = document.activeElement;
    if (active === sheet || !sheet.contains(active)) {
      e.preventDefault();
      (e.shiftKey ? last : first).focus();
    } else if (e.shiftKey && active === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && active === last) {
      e.preventDefault();
      first.focus();
    }
  };

  // Fallback commit when the owner did not supply a batch handler: apply each
  // changed dimension through its individual handler.
  const commitDraft = (next: FilterDraft) => {
    if (onApplyFilters) {
      onApplyFilters(next);
      return;
    }
    if (next.source !== source) onSource(next.source);
    if (next.mode !== mode) onMode(next.mode);
    if (next.eligibility !== eligibility) onEligibility(next.eligibility);
    if (next.family !== family) onFamily(next.family);
    if (next.seniority !== seniority) onSeniority(next.seniority);
    if (next.employment !== employment) onEmployment(next.employment);
    if (next.age !== age) onAge(next.age);
    if (next.availability !== availability) onAvailability(next.availability);
  };

  const applySheet = () => {
    setSheetOpen(false);
    commitDraft(draft);
  };
  const resetSheet = () => {
    // Reset is the obvious path back to unfiltered results: it commits the
    // empty draft (every filter dimension cleared; the search text stays in
    // its own always-visible box) and closes the sheet.
    setSheetOpen(false);
    commitDraft(EMPTY_FILTER_DRAFT);
  };

  const patchDraft = (patch: Partial<FilterDraft>) =>
    setDraft((prev) => ({ ...prev, ...patch }));

  // One shared set of dimension controls, bound either to the committed
  // values (desktop inline) or to the sheet draft (phone).
  const dimensionSelects = (bind: {
    values: FilterDraft;
    set: (patch: Partial<FilterDraft>) => void;
    immediate: boolean;
  }) => (
    <>
      <select
        className="filter-select cph-select"
        value={bind.values.source}
        onChange={(e) =>
          bind.immediate ? onSource(e.target.value) : bind.set({ source: e.target.value })
        }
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
        className="filter-select cph-select"
        value={bind.values.mode}
        onChange={(e) =>
          bind.immediate
            ? onMode(e.target.value as WorkMode | "")
            : bind.set({ mode: e.target.value as WorkMode | "" })
        }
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
          className="filter-select cph-select"
          value={bind.values.eligibility}
          onChange={(e) =>
            bind.immediate
              ? onEligibility(e.target.value as DenmarkEligibility | "")
              : bind.set({ eligibility: e.target.value as DenmarkEligibility | "" })
          }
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
        className="filter-select cph-select"
        value={bind.values.family}
        onChange={(e) =>
          bind.immediate
            ? onFamily(e.target.value as RoleFamily | "")
            : bind.set({ family: e.target.value as RoleFamily | "" })
        }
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
        className="filter-select cph-select"
        value={bind.values.seniority}
        onChange={(e) =>
          bind.immediate
            ? onSeniority(e.target.value as SenioritySignal | "")
            : bind.set({ seniority: e.target.value as SenioritySignal | "" })
        }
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
        className="filter-select cph-select"
        value={bind.values.employment}
        onChange={(e) =>
          bind.immediate
            ? onEmployment(e.target.value as EmploymentSignal | "")
            : bind.set({ employment: e.target.value as EmploymentSignal | "" })
        }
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
        className="filter-select cph-select"
        value={bind.values.age}
        onChange={(e) =>
          bind.immediate
            ? onAge(e.target.value as DiscoveryAge | "")
            : bind.set({ age: e.target.value as DiscoveryAge | "" })
        }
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
        className="filter-inspect cph-inspect"
        title="Show retained entries that are not in the normal discovery feed (closed, expired, missing, unlisted, stale, recheck), labelled with reason and evidence time. Independent of the geographic scope. Also reachable from Operations."
      >
        <input
          type="checkbox"
          checked={bind.values.availability === "inspect"}
          onChange={(e) =>
            bind.immediate
              ? onAvailability(e.target.checked ? "inspect" : "discoverable")
              : bind.set({ availability: e.target.checked ? "inspect" : "discoverable" })
          }
        />
        Inspect retained
      </label>
    </>
  );

  const browsePrefActions = (
    <span
      className="browse-pref cph-pref"
      title="A separate, deliberate action: store the current order as your private Browse default in this browser (only the 'newest'/'relevance' choice is stored). Precedence: an explicit order in the link, then your saved default, then newest first. For You and Live search do not use it."
    >
      <button type="button" className="tab cph-pref-btn" onClick={() => onSetBrowsePref(order)}>
        Use current order as my Browse default
      </button>
      {browsePref !== null && (
        <button type="button" className="tab cph-pref-btn" onClick={onResetBrowsePref}>
          Reset saved Browse default ({browsePref === "relevance" ? "Relevance" : "Newest first"})
        </button>
      )}
    </span>
  );

  return (
    <form className="filters cph-controls" onSubmit={(e) => e.preventDefault()} aria-label="Search and filters">
      <div className="cph-searchrow">
        <input
          type="search"
          className="filter-search cph-search"
          placeholder="Search title, employer, location, geography…"
          value={qInput}
          maxLength={MAX_Q_LENGTH}
          onChange={(e) => onQInput(e.target.value)}
          aria-label="Search text"
          autoComplete="off"
        />
        {phone && (
          <button
            type="button"
            ref={openerRef}
            className={activeCount > 0 ? "cph-filter-btn cph-filter-btn-active" : "cph-filter-btn"}
            aria-haspopup="dialog"
            aria-expanded={sheetOpen}
            onClick={openSheet}
          >
            Filters{activeCount > 0 ? ` (${activeCount})` : ""}
          </button>
        )}
      </div>
      {phone ? (
        sheetOpen && (
          <div className="cph-sheet-overlay">
            <div
              className="cph-sheet"
              role="dialog"
              aria-modal="true"
              aria-label="Filters"
              ref={sheetRef}
              tabIndex={-1}
              onKeyDown={onSheetKeyDown}
            >
              <h3 className="cph-sheet-title">Filters</h3>
              <div className="cph-sheet-body">
                {dimensionSelects({ values: draft, set: patchDraft, immediate: false })}
                {dest === "browse" && browsePrefActions}
              </div>
              <div className="cph-sheet-actions">
                <button type="button" className="tab cph-sheet-cancel" onClick={() => setSheetOpen(false)}>
                  Cancel
                </button>
                <button type="button" className="tab cph-sheet-reset" onClick={resetSheet}>
                  Reset
                </button>
                <button type="button" className="tab cph-sheet-apply" onClick={applySheet}>
                  Apply
                </button>
              </div>
            </div>
          </div>
        )
      ) : (
        <details className="filters-more cph-more">
          <summary aria-label={`Filters${activeCount ? `, ${activeCount} active` : ""}`}>
            Filters{activeCount > 0 ? ` (${activeCount})` : ""}
          </summary>
          <div className="filters-body cph-more-body">
            {dimensionSelects({
              values: { source, mode, eligibility, family, seniority, employment, age, availability },
              set: () => {},
              immediate: true,
            })}
            {dest === "browse" && browsePrefActions}
            {activeCount > 0 && (
              <button type="button" className="tab cph-clear" onClick={onClearAll}>
                Clear all
              </button>
            )}
          </div>
        </details>
      )}
    </form>
  );
}
