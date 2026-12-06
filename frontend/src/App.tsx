import { useRef } from "react";
import { fetchJob } from "./api";
import { useAppearance } from "./appearance";
import { useBrowseOrder } from "./browseOrder";
import { DiscoveryView } from "./components/DiscoveryView";
import { JobDetail } from "./components/JobDetail";
import { LiveView } from "./components/LiveView";
import { OperationsView } from "./components/OperationsView";
import { useFetch, useQueryState } from "./hooks";
import type {
  AvailabilityMode,
  DenmarkEligibility,
  Destination,
  DiscoveryAge,
  EmploymentSignal,
  Order,
  RoleFamily,
  SenioritySignal,
  View,
  WorkMode,
} from "./types";

const DESTINATIONS: { id: Destination; label: string; hint: string }[] = [
  { id: "browse", label: "Browse", hint: "the full discoverable catalog, newest first (bare URL)" },
  {
    id: "foryou",
    label: "For You",
    hint: "Combined scope in deterministic relevance order (your private profile, read-time only)",
  },
  { id: "live", label: "Live search", hint: "explicit, transient provider lookups — nothing is saved" },
  {
    id: "ops",
    label: "Operations",
    hint: "catalog inventory, ingestion runs, source health and retention diagnostics",
  },
];

function parseDest(raw: string | null): Destination {
  return raw === "foryou" || raw === "live" || raw === "ops" ? raw : "browse";
}

function parseView(raw: string | null, dest: Destination): View {
  if (raw === "local" || raw === "remote" || raw === "all" || raw === "combined") return raw;
  // M05B: For You is initially scoped to Combined; Browse keeps the bare-URL
  // All view. An explicit view value always overrides the destination default.
  return dest === "foryou" ? "combined" : "all";
}

const FAMILY_VALUES: readonly RoleFamily[] = [
  "software",
  "ai_ml",
  "data_engineering",
  "adjacent",
  "not_engineering",
  "unknown",
];
const SENIORITY_VALUES: readonly SenioritySignal[] = ["early", "senior", "unknown"];
const EMPLOYMENT_VALUES: readonly EmploymentSignal[] = ["full_time", "other_known", "unknown"];
const ELIGIBILITY_VALUES: readonly DenmarkEligibility[] = ["eligible", "ineligible", "unknown"];

function parseEnum<T extends string>(raw: string | null, valid: readonly T[]): T | "" {
  return raw !== null && (valid as readonly string[]).includes(raw) ? (raw as T) : "";
}

/**
 * M05C Browse ordering precedence: an explicit `order` URL parameter wins,
 * then the saved private Browse preference, then the universal `newest`
 * default. For You explicitly requests relevance and never reads the saved
 * Browse preference; Live search keeps its own transient order.
 */
function parseOrder(raw: string | null, dest: Destination, browsePref: Order | null): Order {
  if (raw === "relevance" || raw === "newest") return raw;
  if (dest === "foryou") return "relevance";
  return browsePref ?? "newest";
}

export default function App() {
  const [params, update, replace, navNonce] = useQueryState();
  const [appearance, setAppearance] = useAppearance();
  const [browsePref, setBrowsePref, resetBrowsePref] = useBrowseOrder();
  const resultsHeadingRef = useRef<HTMLHeadingElement | null>(null);

  const dest = parseDest(params.get("dest"));
  const view = parseView(params.get("view"), dest);
  const q = params.get("q") ?? "";
  const source = params.get("source") ?? "";
  const modeParam = params.get("mode") ?? "";
  const mode: WorkMode | "" = ["remote", "hybrid", "onsite", "unknown"].includes(modeParam)
    ? (modeParam as WorkMode)
    : "";
  const eligibility = parseEnum<DenmarkEligibility>(params.get("eligibility"), ELIGIBILITY_VALUES);
  const family = parseEnum<RoleFamily>(params.get("family"), FAMILY_VALUES);
  const seniority = parseEnum<SenioritySignal>(params.get("seniority"), SENIORITY_VALUES);
  const employment = parseEnum<EmploymentSignal>(params.get("employment"), EMPLOYMENT_VALUES);
  const ageParam = params.get("age") ?? "";
  const age: DiscoveryAge | "" = ageParam === "7" || ageParam === "30" ? ageParam : "";
  const page = Math.max(1, Number.parseInt(params.get("page") ?? "1", 10) || 1);
  const availability: AvailabilityMode = params.get("inspect") === "1" ? "inspect" : "discoverable";
  const order = parseOrder(params.get("order"), dest, browsePref);
  const jobParam = params.get("job");
  const jobId = jobParam !== null && /^\d+$/.test(jobParam) ? Number(jobParam) : null;

  // M05A: the detail opened from a list row uses presentation=list, carrying
  // the originating order and availability so list and detail agree.
  const detail = useFetch(
    () => (jobId === null ? Promise.resolve(null) : fetchJob(jobId, order, availability, "list")),
    [jobId, order, availability],
  );

  const hrefFor = (d: Destination): string => {
    const p = new URLSearchParams(params);
    if (d === "browse") p.delete("dest");
    else p.set("dest", d);
    if (d === "live" || d === "ops") p.delete("job");
    // Switching destination changes the effective result query (For You
    // defaults to Combined + relevance): never carry a stale page over.
    p.delete("page");
    const qs = p.toString();
    return qs ? `${window.location.pathname}?${qs}` : window.location.pathname;
  };
  const goTo = (d: Destination) => {
    const updates: Record<string, string | null> =
      d === "browse" ? { dest: null } : { dest: d };
    if (d === "live" || d === "ops") updates.job = null;
    updates.page = null;
    update(updates);
  };

  const discoveryOpen = dest === "browse" || dest === "foryou";

  return (
    <>
      {/* While the detail dialog is open the background app is inert, so
          focus and screen readers stay inside the modal. */}
      <div className="app" {...(jobId !== null ? { inert: true } : {})}>
      <header className="header">
        <div className="brand">
          <h1>RoleRadar</h1>
          <p className="tagline">Private job search · local catalog only</p>
        </div>
        <nav className="nav" aria-label="Destinations">
          {DESTINATIONS.map((d) => (
            <a
              key={d.id}
              href={hrefFor(d.id)}
              className={dest === d.id ? "nav-link nav-active" : "nav-link"}
              aria-current={dest === d.id ? "page" : undefined}
              title={d.hint}
              onClick={(e) => {
                e.preventDefault();
                goTo(d.id);
              }}
            >
              {d.label}
            </a>
          ))}
        </nav>
        <label className="appearance-label">
          <span className="appearance-text">Appearance</span>
          <select
            aria-label="Appearance"
            value={appearance}
            onChange={(e) => setAppearance(e.target.value as "system" | "light" | "dark")}
          >
            <option value="system">System</option>
            <option value="light">Light</option>
            <option value="dark">Dark</option>
          </select>
        </label>
      </header>

      {discoveryOpen && (
        <DiscoveryView
          dest={dest}
          view={view}
          q={q}
          source={source}
          mode={mode}
          eligibility={eligibility}
          family={family}
          seniority={seniority}
          employment={employment}
          age={age}
          page={page}
          availability={availability}
          order={order}
          browsePref={browsePref}
          onSetBrowsePref={setBrowsePref}
          onResetBrowsePref={resetBrowsePref}
          update={update}
          replace={replace}
          navNonce={navNonce}
          resultsHeadingRef={resultsHeadingRef}
        />
      )}
      {dest === "live" && <LiveView params={params} />}
      {dest === "ops" && (
        <OperationsView onInspectRetained={() => update({ dest: null, inspect: "1", page: null, job: null })} />
      )}

      <footer className="footer">
        Browsing the local catalog never contacts providers — only an explicit Live search sends the
        necessary request parameters to the selected provider. Provider links open the source's own
        listing.
      </footer>

      </div>

      {jobId !== null && (
        <JobDetail
          jobId={jobId}
          state={detail}
          onClose={() => update({ job: null })}
          onInspect={() => update({ inspect: "1" })}
          fallbackFocus={resultsHeadingRef}
        />
      )}
    </>
  );
}
