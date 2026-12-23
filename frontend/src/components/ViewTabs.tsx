import type { View } from "../types";

// M05B: the geographic scope choices shared by Browse and For You. All stays
// the fallback for unresolved workplaces and explicit mismatches; Combined is
// the union of Copenhagen area and Remote and the initial For You scope.
const VIEWS: { id: View; label: string; hint: string }[] = [
  {
    id: "all",
    label: "All",
    hint: "the full currently discoverable catalog, incl. unresolved workplaces and explicit mismatches",
  },
  {
    id: "local",
    label: "Copenhagen area",
    hint: "onsite/hybrid/unknown-mode with a supported workplace in the configured area (unknown mode labelled)",
  },
  {
    id: "remote",
    label: "Remote",
    hint: "remote work mode; Denmark eligibility shown as observed (confirmed or unknown)",
  },
  {
    id: "combined",
    label: "Combined",
    hint: "the union of Copenhagen area and Remote — one entry per vacancy",
  },
];

export function ViewTabs({
  view,
  onChange,
}: {
  view: View;
  onChange: (view: View) => void;
}) {
  return (
    <nav className="tabs cph-scopes" aria-label="Geographic scope">
      {VIEWS.map((v) => (
        <button
          key={v.id}
          type="button"
          className={view === v.id ? "tab tab-active cph-scope" : "tab cph-scope"}
          title={v.hint}
          aria-pressed={view === v.id}
          onClick={() => onChange(v.id)}
        >
          {v.label}
        </button>
      ))}
    </nav>
  );
}
