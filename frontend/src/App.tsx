import { useRef, useState } from "react";
import { fetchJob } from "./api";
import { useAppearance } from "./appearance";
import { useBrowseOrder } from "./browseOrder";
import { DiscoveryView } from "./components/DiscoveryView";
import { JobDetail } from "./components/JobDetail";
import { LiveView } from "./components/LiveView";
import { OperationsView } from "./components/OperationsView";
import { ReviewView } from "./components/ReviewView";
import { useFetch, useQueryState } from "./hooks";
import { useReviewActions } from "./reviewActions";
import { WorkspaceShell } from "./workspace/WorkspaceShell";
import type { DetailMode } from "./workspace/WorkspaceShell";
import type {
  AvailabilityMode,
  Destination,
  DiscoveryAge,
  Order,
  ReviewTab,
  View,
  WorkMode,
} from "./types";

export interface AppProps {
  isPrivate?: boolean;
}

/**
 * Task 02 integration point for the detail presentation mode.
 * "modal" (current): the existing focus-trapped JobDetail overlay; the
 * background app is inert while it is open.
 * "panel" (integration): the detail renders as a nonmodal sibling of the
 * list via WorkspaceShell's detailPane slot; the list is never inert.
 * The integrator flips this constant and supplies the panel variant.
 */
const DETAIL_MODE: DetailMode = "modal";

function parseDest(raw: string | null): Destination {
  return raw === "foryou" || raw === "review" || raw === "live" || raw === "ops" ? raw : "browse";
}

function parseView(raw: string | null, dest: Destination): View {
  if (raw === "local" || raw === "remote" || raw === "all" || raw === "combined") return raw;
  // M05B: For You is initially scoped to Combined; Browse keeps the bare-URL
  // All view. An explicit view value always overrides the destination default.
  return dest === "foryou" ? "combined" : "all";
}

// M07A: the bounded Review tab parameter (Saved is the default when absent).
function parseTab(raw: string | null): ReviewTab {
  return raw === "dismissed" || raw === "conflicts" ? raw : "saved";
}

// `as const` so the literal unions are the single source of truth for the
// URL parser (the types.ts unions stay the contract via the prop types).
const FAMILY_VALUES = [
  "software",
  "ai_ml",
  "data_engineering",
  "adjacent",
  "not_engineering",
  "unknown",
] as const;
const SENIORITY_VALUES = ["early", "senior", "unknown"] as const;
const EMPLOYMENT_VALUES = ["full_time", "other_known", "unknown"] as const;
const ELIGIBILITY_VALUES = ["eligible", "ineligible", "unknown"] as const;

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

export default function App({ isPrivate = false }: AppProps = {}) {
  const [params, update, replace, navNonce] = useQueryState();
  const [appearance, setAppearance] = useAppearance();
  const [browsePref, setBrowsePref, resetBrowsePref] = useBrowseOrder();
  const resultsHeadingRef = useRef<HTMLHeadingElement | null>(null);
  // M07A: one refetch nonce for list/detail/Review counts after a committed
  // review change or undo; review actions themselves never touch the URL or
  // browser history.
  const [reviewNonce, setReviewNonce] = useState(0);
  const reviewFx = useReviewActions(() => setReviewNonce((n) => n + 1));

  const [privateQuery, setPrivateQuery] = useState("");
  const changeQuery = (apply: typeof update, changes: Record<string, string | null>) => {
    if (!isPrivate || !("q" in changes)) {
      apply(changes);
      return;
    }
    const { q, ...structured } = changes;
    setPrivateQuery(q ?? "");
    if (Object.entries(structured).some(([key, value]) => (params.get(key) ?? "") !== (value ?? ""))) {
      apply(structured);
    }
  };
  const wrappedUpdate: typeof update = (changes) => changeQuery(update, changes);
  const wrappedReplace: typeof replace = (changes) => changeQuery(replace, changes);

  const dest = parseDest(params.get("dest"));
  const view = parseView(params.get("view"), dest);
  const q = isPrivate ? privateQuery : params.get("q") ?? "";
  const source = params.get("source") ?? "";
  const modeParam = params.get("mode") ?? "";
  const mode: WorkMode | "" = ["remote", "hybrid", "onsite", "unknown"].includes(modeParam)
    ? (modeParam as WorkMode)
    : "";
  const eligibility = parseEnum(params.get("eligibility"), ELIGIBILITY_VALUES);
  const family = parseEnum(params.get("family"), FAMILY_VALUES);
  const seniority = parseEnum(params.get("seniority"), SENIORITY_VALUES);
  const employment = parseEnum(params.get("employment"), EMPLOYMENT_VALUES);
  const ageParam = params.get("age") ?? "";
  const age: DiscoveryAge | "" = ageParam === "7" || ageParam === "30" ? ageParam : "";
  const page = Math.max(1, Number.parseInt(params.get("page") ?? "1", 10) || 1);
  const availability: AvailabilityMode = params.get("inspect") === "1" ? "inspect" : "discoverable";
  const order = parseOrder(params.get("order"), dest, browsePref);
  const reviewTab = parseTab(params.get("tab"));
  const jobParam = params.get("job");
  const jobId = jobParam !== null && /^\d+$/.test(jobParam) ? Number(jobParam) : null;

  // M05A: the detail opened from a list row uses presentation=list, carrying
  // the originating order and availability so list and detail agree.
  // M07A: a detail opened from the Review destination uses the inspection
  // presentation.
  const detail = useFetch(
    () =>
      jobId === null
        ? Promise.resolve(null)
        : dest === "review"
          ? fetchJob(jobId, order, "inspect", "inspect")
          : fetchJob(jobId, order, availability, "list"),
    [jobId, order, availability, dest, reviewNonce],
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
    wrappedUpdate(updates);
  };

  // M05C: changing the saved Browse preference can change the EFFECTIVE order
  // (when the URL has no explicit `order`), so pagination and selection reset
  // exactly like the Order control does. The preference controls only render
  // in Browse, and For You / Live never read the preference.
  const handleSetBrowsePref = (o: Order) => {
    setBrowsePref(o);
    if (dest === "browse" && !params.has("order") && o !== order) wrappedUpdate({ page: null, job: null });
  };
  const handleResetBrowsePref = () => {
    const orderCameFromPref =
      dest === "browse" && !params.has("order") && browsePref !== null && order === browsePref;
    resetBrowsePref();
    if (orderCameFromPref) wrappedUpdate({ page: null, job: null });
  };

  const discoveryOpen = dest === "browse" || dest === "foryou";

  // Task 02: inert applies ONLY to the modal detail variant. When the
  // integration switches DETAIL_MODE to "panel", the list stays interactive
  // beside the nonmodal detail pane.
  const modalDetailOpen = DETAIL_MODE === "modal" && jobId !== null;

  const viewContent = (
    <>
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
          onSetBrowsePref={handleSetBrowsePref}
          onResetBrowsePref={handleResetBrowsePref}
          update={wrappedUpdate}
          replace={wrappedReplace}
          navNonce={navNonce}
          resultsHeadingRef={resultsHeadingRef}
          reviewFx={reviewFx}
          reviewNonce={reviewNonce}
        />
      )}
      {dest === "review" && (
        <ReviewView
          tab={reviewTab}
          page={page}
          update={wrappedUpdate}
          replace={wrappedReplace}
          reviewFx={reviewFx}
          reviewNonce={reviewNonce}
          resultsHeadingRef={resultsHeadingRef}
        />
      )}
      {dest === "live" && <LiveView params={params} />}
      {dest === "ops" && (
        <OperationsView onInspectRetained={() => wrappedUpdate({ dest: null, inspect: "1", page: null, job: null })} />
      )}
      <footer className="footer">
        Browsing the local catalog never contacts providers — only an explicit Live search sends the
        necessary request parameters to the selected provider. Provider links open the source's own
        listing.
      </footer>
    </>
  );

  return (
    <>
      {/* While the modal detail dialog is open the background app is inert,
          so focus and screen readers stay inside the modal. In panel mode
          the list is never inert — the detail is a sibling, not an overlay.
          The `app` class is retained for shared-test compatibility; the
          rr-ws-app-root class neutralizes the legacy global .app box styles. */}
      <div className="app rr-ws-app-root" {...(modalDetailOpen ? { inert: true } : {})}>
        <WorkspaceShell
          dest={dest}
          hrefFor={hrefFor}
          onNavigate={goTo}
          appearance={appearance}
          onAppearanceChange={setAppearance}
          detailMode={DETAIL_MODE}
          detailPane={
            DETAIL_MODE === "panel" && jobId !== null ? (
              <JobDetail
                jobId={jobId}
                state={detail}
                onClose={() => wrappedUpdate({ job: null })}
                onInspect={() => wrappedUpdate({ inspect: "1" })}
                fallbackFocus={resultsHeadingRef}
                reviewFx={reviewFx}
              />
            ) : undefined
          }
        >
          {viewContent}
        </WorkspaceShell>
      </div>

      {/* M07A: committed review changes are announced without moving focus,
          and Undo stays reachable (in the page, or inside the open detail
          dialog) while the receipt lives in this page session. */}
      <div className="sr-only" aria-live="polite" role="status">
        {reviewFx.announce}
      </div>
      {reviewFx.error && jobId === null && (
        <div className="undo-bar" role="alert">
          <span>{reviewFx.error}</span>
          <button type="button" className="tab" onClick={reviewFx.clearError}>
            Dismiss
          </button>
        </div>
      )}
      {reviewFx.undo && jobId === null && (
        <div className="undo-bar">
          <span>{reviewFx.undo.label}.</span>
          <button
            type="button"
            className="tab undo-btn"
            onClick={() => void reviewFx.undoNow()}
            disabled={reviewFx.pending}
            aria-label={`Undo ${reviewFx.undo.label}`}
          >
            Undo
          </button>
        </div>
      )}

      {/* Modal detail variant (DETAIL_MODE === "modal"): the existing
          focus-trapped overlay. In panel mode the detail renders inside
          WorkspaceShell's detailPane slot instead. */}
      {DETAIL_MODE === "modal" && jobId !== null && (
        <JobDetail
          jobId={jobId}
          state={detail}
          onClose={() => wrappedUpdate({ job: null })}
          onInspect={() => wrappedUpdate({ inspect: "1" })}
          fallbackFocus={resultsHeadingRef}
          reviewFx={reviewFx}
        />
      )}
    </>
  );
}
