import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { ApplicationNavigation, WorkspaceRoot } from "./applications/contracts";
import { fetchJob } from "./api";
import { useAppearance } from "./appearance";
import { useBrowseOrder } from "./browseOrder";
import { DiscoveryView } from "./components/DiscoveryView";
import { JobDetail } from "./components/JobDetail";
import type { ApplicationEntryBinding } from "./components/JobDetail";
import { LiveView } from "./components/LiveView";
import { OperationsView } from "./components/OperationsView";
import { ReviewView } from "./components/ReviewView";
import { ReviewFeedback } from "./components/ReviewFeedback";
import { useFetch, useQueryState, setHistoryGuard } from "./hooks";
import { useReviewActions } from "./reviewActions";
import { WorkspaceFrame } from "./workspace/WorkspaceFrame";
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
  /**
   * M07B task 07 — the application workspace host binding. Task 14 supplies
   * this (rendering the task-12 controller); while absent the app is
   * UNBOUND: no Applications/Career profile navigation, no Prepare actions,
   * and the workspace destination URLs parse as Browse (no dead controls).
   */
  applicationWorkspace?: ApplicationWorkspaceHost;
}

/**
 * M07B task 07 — what the host shell provides to the application workspace.
 * `render` is the typed host render callback 14 binds to the task-12
 * controller: (root, navigation) => ReactNode.
 */
export interface ApplicationWorkspaceHost {
  /** Render the workspace for the current discriminated root. */
  render: (root: WorkspaceRoot, navigation: ApplicationNavigation) => ReactNode;
  /**
   * Optional dirty-navigation guard (task 12/14): consulted before any
   * navigation that would leave the workspace or replace the current
   * workspace root — including browser Back/Forward traversals, which the
   * router routes through this guard before applying them (a refused
   * traversal is reversed, keeping both the URL and the local work).
   * Returning false refuses the navigation; a confirmed leave discards the
   * pending work deliberately.
   */
  canLeaveWorkspace?: () => boolean;
  /**
   * Task 15 correction — explicit concealment signal (visibility change,
   * pagehide, offline): the shell removes the protected DOM immediately
   * after this returns. The host hands unsaved work to a volatile page-memory
   * recovery stash here so a same-page restore can recover it; ordinary
   * unmount (deliberate navigation) never writes recovery state.
   */
  conceal?: () => void;
  /** Optional entry-button label context from the server entry context. */
  entryRoleContext?: { title: string | null; employer_label: string | null } | null;
  /** Optional entry disabled reason from the server entry state (task 12). */
  entryDisabledReason?: string | null;
}

/** The workspace maps this panel to a pane above 780px and to an explicit
 *  selection's modal at phone widths. Auto-preview never supplies a phone
 *  modal, so resizing cannot expose a detail that was not requested. */
const DETAIL_MODE: DetailMode = "panel";

function parseDest(raw: string | null, applicationsBound: boolean): Destination {
  if (raw === "foryou" || raw === "review" || raw === "live" || raw === "ops") return raw;
  // M07B: the workspace destinations parse only while the host binds the
  // application workspace; unbound they fall back to Browse like any unknown
  // value — no dead controls and no dead direct links.
  if (applicationsBound && (raw === "applications" || raw === "profile")) return raw;
  return "browse";
}

/**
 * M07B task 07 — the discriminated workspace root for the current URL.
 * `dest=applications` carries the root in `application` (resume an existing
 * record) or `prepare` (start from the exact requested handle); with neither
 * it is the board. `dest=profile` is the career profile root. When both
 * parameters are present the existing-record reference wins (documented for
 * the task-12 controller). Non-numeric values are ignored (board root).
 * Returns null outside the workspace destinations.
 */
export function parseWorkspaceRoot(
  params: URLSearchParams,
  dest: Destination,
): WorkspaceRoot | null {
  if (dest === "profile") return { kind: "profile" };
  if (dest !== "applications") return null;
  const applicationParam = params.get("application");
  if (applicationParam !== null && /^\d+$/.test(applicationParam)) {
    return { kind: "application", id: Number(applicationParam) };
  }
  const prepareParam = params.get("prepare");
  if (prepareParam !== null && /^\d+$/.test(prepareParam)) {
    return { kind: "prepare", handle: Number(prepareParam) };
  }
  return { kind: "board" };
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

export default function App({ isPrivate = false, applicationWorkspace }: AppProps = {}) {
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

  // M07B: the workspace binding gates the workspace destinations, the
  // application navigation items and every Prepare entry action.
  const applicationsBound = applicationWorkspace != null;
  const dest = parseDest(params.get("dest"), applicationsBound);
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

  // M07B: inside the bound application workspace the catalog detail is
  // suppressed entirely (no job fetch, no detail pane/modal over the
  // workspace); the workspace root derives from the URL instead.
  const inWorkspace =
    applicationsBound && (dest === "applications" || dest === "profile");
  const workspaceRoot = inWorkspace ? parseWorkspaceRoot(params, dest) : null;
  const activeJobId = inWorkspace ? null : jobId;

  // M05A: the detail opened from a list row uses presentation=list, carrying
  // the originating order and availability so list and detail agree.
  // M07A: a detail opened from the Review destination uses the inspection
  // presentation.
  const detail = useFetch(
    () =>
      activeJobId === null
        ? Promise.resolve(null)
        : dest === "review"
          ? fetchJob(activeJobId, order, "inspect", "inspect")
          : fetchJob(activeJobId, order, availability, "list"),
    [activeJobId, order, availability, dest, reviewNonce],
  );

  // --- M07B application workspace navigation ---------------------------------
  // Refs keep the navigation object stable across renders while reading the
  // latest URL state, binding and guard (the task-12 controller receives it
  // as a prop).
  const paramsRef = useRef(params);
  paramsRef.current = params;
  const inWorkspaceRef = useRef(inWorkspace);
  inWorkspaceRef.current = inWorkspace;
  const hostRef = useRef(applicationWorkspace);
  hostRef.current = applicationWorkspace;
  const updateRef = useRef(wrappedUpdate);
  updateRef.current = wrappedUpdate;

  // The originating URL, captured when entering the workspace, so
  // navigation.goBack() returns to the exact surface (filters, selection,
  // tab) the owner came from. Cleared when the workspace is left; null after
  // a direct workspace link (goBack then falls back to a clean Browse).
  const returnTargetRef = useRef<URLSearchParams | null>(null);
  const prevParamsRef = useRef(params);
  useEffect(() => {
    const prev = prevParamsRef.current;
    prevParamsRef.current = params;
    const prevDest = parseDest(prev.get("dest"), applicationsBound);
    const wasInWorkspace =
      applicationsBound && (prevDest === "applications" || prevDest === "profile");
    if (inWorkspace && !wasInWorkspace) {
      returnTargetRef.current = new URLSearchParams(prev);
    } else if (!inWorkspace) {
      returnTargetRef.current = null;
    }
  }, [params, inWorkspace, applicationsBound]);

  const leaveGuard = useCallback((): boolean => {
    if (!inWorkspaceRef.current) return true;
    const guard = hostRef.current?.canLeaveWorkspace;
    return guard ? guard() : true;
  }, []);

  // Task 15 correction — browser Back/Forward traversals pass through the
  // same dirty guard as in-app navigation BEFORE the router applies them.
  // A traversal that would leave the current workspace root (or the
  // workspace) while unsaved work exists prompts; cancelling reverses the
  // traversal so both the URL and the local work stay put, and confirming
  // discards deliberately and continues to the requested entry. Traversals
  // that keep the same root never prompt (no work is lost), and traversals
  // outside the workspace never consult the guard.
  const applicationsBoundRef = useRef(applicationsBound);
  applicationsBoundRef.current = applicationsBound;
  const workspaceRootRef = useRef(workspaceRoot);
  workspaceRootRef.current = workspaceRoot;
  useEffect(() => {
    setHistoryGuard((href) => {
      const currentRoot = inWorkspaceRef.current ? workspaceRootRef.current : null;
      if (currentRoot === null) return true;
      let target: URL;
      try {
        target = new URL(href, window.location.origin);
      } catch {
        return true;
      }
      const targetParams = new URLSearchParams(target.search);
      const targetDest = parseDest(targetParams.get("dest"), applicationsBoundRef.current);
      const targetInWorkspace =
        applicationsBoundRef.current &&
        (targetDest === "applications" || targetDest === "profile");
      const targetRoot = targetInWorkspace ? parseWorkspaceRoot(targetParams, targetDest) : null;
      if (JSON.stringify(currentRoot) === JSON.stringify(targetRoot)) return true;
      const guard = hostRef.current?.canLeaveWorkspace;
      return guard ? guard() : true;
    });
    return () => setHistoryGuard(null);
  }, []);

  const applicationNavigation: ApplicationNavigation = useMemo<ApplicationNavigation>(
    () => ({
      openApplication: (id) => {
        if (!leaveGuard()) return;
        updateRef.current({
          dest: "applications",
          application: String(id),
          prepare: null,
          step: null,
          job: null,
          page: null,
        });
      },
      createFromHandle: (targetHandle) => {
        // The EXACT requested handle (alias preserved) — task 12 obtains the
        // fresh entry context and basis for it; 07 never creates anything.
        if (!leaveGuard()) return;
        updateRef.current({
          dest: "applications",
          prepare: String(targetHandle),
          application: null,
          step: null,
          job: null,
          page: null,
        });
      },
      goBack: () => {
        if (!leaveGuard()) return;
        const target = returnTargetRef.current;
        if (target !== null) {
          // Diff-restore the recorded origin URL (push, so Forward returns).
          const current = paramsRef.current;
          const updates: Record<string, string | null> = {};
          const keys = new Set([...current.keys(), ...target.keys()]);
          for (const key of keys) {
            const cur = current.get(key);
            const tgt = target.get(key);
            if (cur !== tgt) updates[key] = tgt;
          }
          if (Object.keys(updates).length > 0) updateRef.current(updates);
          return;
        }
        updateRef.current({ dest: null, application: null, prepare: null, step: null });
      },
      openProfile: () => {
        if (!leaveGuard()) return;
        updateRef.current({
          dest: "profile",
          application: null,
          prepare: null,
          step: null,
          job: null,
          page: null,
        });
      },
      openBoard: () => {
        if (!leaveGuard()) return;
        updateRef.current({
          dest: "applications",
          application: null,
          prepare: null,
          step: null,
          job: null,
          page: null,
        });
      },
      goToStep: (step) => {
        // Task 14 — the controller is the SOLE step owner: it validates jumps
        // and persists the step through the server-backed `draft.progress`,
        // restoring it on reopen. A URL `step` parameter would be a second,
        // write-only source of truth that diverges from the displayed step on
        // browser Back/Forward and on reload (the controller reads progress,
        // not the query). Per the integration brief we therefore OMIT the
        // unsupported step parameter rather than ship a divergent one; this
        // notification is intentionally a no-op. `step` is void here.
        void step;
      },
    }),
    [leaveGuard],
  );

  // The entry binding for the catalog detail surfaces (Browse/For You via
  // DiscoveryView, the Saved detail via detailNode below). Prepare opens the
  // prepare root with the exact handle; profile opens the profile root.
  const entryBinding: ApplicationEntryBinding | undefined = applicationsBound
    ? {
        onPrepare: applicationNavigation.createFromHandle,
        onOpenProfile: applicationNavigation.openProfile,
        roleContext: applicationWorkspace?.entryRoleContext ?? null,
        disabledReason: applicationWorkspace?.entryDisabledReason ?? null,
      }
    : undefined;

  const hrefFor = (d: Destination): string => {
    const p = new URLSearchParams(params);
    if (d === "browse") p.delete("dest");
    else p.set("dest", d);
    // M07B: workspace-root parameters never survive a destination switch.
    p.delete("prepare");
    p.delete("application");
    p.delete("step");
    if (d === "live" || d === "ops" || d === "applications" || d === "profile") p.delete("job");
    // Switching destination changes the effective result query (For You
    // defaults to Combined + relevance): never carry a stale page over.
    p.delete("page");
    const qs = p.toString();
    return qs ? `${window.location.pathname}?${qs}` : window.location.pathname;
  };
  const goTo = (d: Destination) => {
    // M07B: leaving the workspace or replacing the current workspace root
    // consults the host's dirty-navigation guard; re-clicking the nav item of
    // the root already shown does not.
    const staysOnRoot =
      inWorkspace &&
      ((d === "applications" && workspaceRoot?.kind === "board") ||
        (d === "profile" && workspaceRoot?.kind === "profile"));
    if (inWorkspace && !staysOnRoot && !leaveGuard()) return;
    const updates: Record<string, string | null> =
      d === "browse" ? { dest: null } : { dest: d };
    updates.prepare = null;
    updates.application = null;
    updates.step = null;
    if (d === "live" || d === "ops" || d === "applications" || d === "profile") updates.job = null;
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
  const footer = (
    <footer className="footer">
      Browsing the local catalog never contacts providers — only an explicit Live search sends the
      necessary request parameters to the selected provider. Provider links open the source's own
      listing.
    </footer>
  );
  const shellProps = {
    dest,
    hrefFor,
    onNavigate: goTo,
    appearance,
    onAppearanceChange: setAppearance,
    // M07B: application navigation items render only while bound.
    showApplicationNav: applicationsBound,
  };
  const detailNode = (presentation: "pane" | "modal") => {
    if (activeJobId === null) return null;
    return (
      <JobDetail
        jobId={activeJobId}
        state={detail}
        onClose={() => wrappedUpdate({ job: null })}
        onInspect={() => wrappedUpdate({ inspect: "1" })}
        fallbackFocus={resultsHeadingRef}
        reviewFx={reviewFx}
        presentation={presentation}
        // M07B: the Prepare action renders in the Saved (Review) detail only —
        // never in Live or Operations contexts.
        applicationEntry={dest === "review" ? entryBinding : undefined}
      />
    );
  };
  const announce = (
    <div className="sr-only" aria-live="polite" role="status">
      {reviewFx.announce}
    </div>
  );

  // M07B: the bound application workspace renders inside the same shell
  // chrome (sidebar / top bar / bottom navigation stay reachable); the
  // catalog detail, footer and review feedback are suppressed here.
  if (inWorkspace && workspaceRoot !== null && applicationWorkspace != null) {
    return (
      <>
        <WorkspaceFrame {...shellProps} detailMode={DETAIL_MODE}>
          {applicationWorkspace.render(workspaceRoot, applicationNavigation)}
        </WorkspaceFrame>
        {announce}
      </>
    );
  }

  if (discoveryOpen) {
    return (
      <>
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
          selectedId={jobId}
          autoPreview
          focusEnabled
          jobId={jobId}
          detailState={detail}
          applicationEntry={entryBinding}
          renderWorkspace={({ content, detailPane, modalDetail, focusNode, feedback, notice }) => (
            <>
              <WorkspaceFrame
                {...shellProps}
                detailMode={DETAIL_MODE}
                detailPane={detailPane}
                modalDetail={modalDetail}
              >
                {content}
                {footer}
              </WorkspaceFrame>
              {focusNode}
              {feedback}
              {notice}
            </>
          )}
        />
        {announce}
      </>
    );
  }

  const viewContent = (
    <>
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
      {footer}
    </>
  );

  return (
    <>
      <WorkspaceFrame
        {...shellProps}
        detailMode={DETAIL_MODE}
        detailPane={detailNode("pane")}
        modalDetail={detailNode("modal")}
      >
        {viewContent}
      </WorkspaceFrame>
      {announce}
      {!inWorkspace && activeJobId === null ? <ReviewFeedback reviewFx={reviewFx} /> : null}
    </>
  );
}
