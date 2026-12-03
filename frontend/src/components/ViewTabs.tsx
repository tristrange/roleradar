import type { View } from "../types";

const VIEWS: { id: View; label: string; hint: string }[] = [
  {
    id: "local",
    label: "Local",
    hint: "onsite/hybrid with workplace in the configured Copenhagen area",
  },
  { id: "remote", label: "Remote", hint: "remote work mode; Denmark eligibility shown as observed" },
  { id: "all", label: "All", hint: "the entire collected catalog, incl. unresolved geography" },
];

export function ViewTabs({
  view,
  onChange,
  total,
}: {
  view: View;
  onChange: (view: View) => void;
  total: number | null;
}) {
  return (
    <nav className="tabs" aria-label="Browsing views">
      {VIEWS.map((v) => (
        <button
          key={v.id}
          type="button"
          className={view === v.id ? "tab tab-active" : "tab"}
          title={v.hint}
          aria-pressed={view === v.id}
          onClick={() => onChange(v.id)}
        >
          {v.label}
        </button>
      ))}
      {total !== null && <span className="tabs-total">{total} in view</span>}
    </nav>
  );
}
