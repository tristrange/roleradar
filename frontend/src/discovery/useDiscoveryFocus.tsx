import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode, RefObject } from "react";
import { JobDetail } from "../components/JobDetail";
import type { ApplicationEntryBinding } from "../components/JobDetail";
import { ReviewFeedback } from "../components/ReviewFeedback";
import { Icon } from "../design/Icon";
import { FocusMode } from "../focus/FocusMode";
import type { FetchState } from "../hooks";
import type { ReviewFx } from "../reviewActions";
import type { Job } from "../types";

export interface DiscoveryFocusOptions {
  enabled: boolean;
  visibleJobs: Job[];
  selectedId: number | null;
  loading: boolean;
  error: string | null;
  reload: () => void;
  reviewFx: ReviewFx;
  reviewNonce: number;
  navNonce: number;
  jobId: number | null;
  detailState?: FetchState<Job | null>;
  resultsHeadingRef: RefObject<HTMLHeadingElement | null>;
  onInspect: () => void;
  /**
   * M07B task 07: application entry binding for the embedded Focus detail.
   * The hook injects a disabled reason while a write or load is in flight
   * ("Focus where safe"): leaving Focus during a write can never fire a
   * prepare. An activated prepare navigates to the workspace, which unmounts
   * this discovery view and ends the session (no resume state survives).
   */
  applicationEntry?: ApplicationEntryBinding;
  /**
   * Called when a Focus session ends. `reason` distinguishes an ordinary
   * user exit (Exit button, Escape, Return to results) from forced exits
   * (navigation, lifecycle, row removal). The integrator uses this to
   * synchronise the desktop selection and scroll the mobile list to the
   * last visible role without opening a detail.
   */
  onSessionEnd?: (lastId: number | null, reason: FocusExitReason) => void;
}

export interface DiscoveryFocusController {
  open: boolean;
  action: ReactNode;
  node: ReactNode;
  notice: ReactNode;
}

/** Why a Focus session ended. Only "ordinary" exits preserve resume state. */
export type FocusExitReason = "ordinary" | "navigation" | "lifecycle" | "removal";

interface PendingAdvance {
  nonce: number;
  fromId: number;
  /** Focus session counter at write-confirmation time. */
  session: number;
  /** Visible-row key at write-confirmation time. */
  rowKey: string;
}

interface ResumeState {
  id: number;
  windowScrollY: number;
  rowKey: string;
}

function sameIds(a: number[], b: number[]): boolean {
  return a.length === b.length && a.every((id, index) => id === b[index]);
}

/**
 * Stable Focus owner for the current DiscoveryView page. Only IDs are kept
 * while a read is in flight; provider content is always taken from the
 * current fresh projection. The owner lives above ResultsSurface so a loading
 * render cannot unmount the dialog or restore focus to a stale row.
 *
 * Correctness invariants (pre-PR correction pass):
 * - Pending writes and post-refresh advancement are scoped to a Focus
 *   session (monotonic counter) AND the visible-row key. A stale async
 *   continuation from a previous session or query can never repopulate
 *   advanceRef or change navigation.
 * - Save controls and handlers are guarded on the DISPLAYED body evidence:
 *   fresh (not loading), actionable (no error), matching (id === currentId).
 *   Error-only content (e.g. a 409 not_in_discovery_feed detail) can never
 *   enable or fire a save.
 * - Ordinary exits preserve the last visible ID and window scroll position
 *   for resume on re-entry, scoped to the same visible-row key. Navigation,
 *   lifecycle and removal exits clear the resume state.
 */
export function useDiscoveryFocus({
  enabled,
  visibleJobs,
  selectedId,
  loading,
  error,
  reload,
  reviewFx,
  reviewNonce,
  navNonce,
  jobId,
  detailState,
  resultsHeadingRef,
  onInspect,
  onSessionEnd,
  applicationEntry,
}: DiscoveryFocusOptions): DiscoveryFocusController {
  const [open, setOpen] = useState(false);
  const [ids, setIds] = useState<number[]>([]);
  const [currentId, setCurrentId] = useState<number | null>(null);
  const [pending, setPending] = useState(false);
  const [requestReset, setRequestReset] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const advanceRef = useRef<PendingAdvance | null>(null);
  const scrollRef = useRef(0);
  const mountedRef = useRef(true);
  const previousNavRef = useRef(navNonce);
  // Monotonic session counter: incremented on every enter and exit. Async
  // continuations capture the session at start and verify it before touching
  // navigation state, so an obsolete completion cannot affect a new session.
  const sessionRef = useRef(0);
  // Resume state saved on ordinary exit; consumed on the next enter when the
  // visible-row key still matches. Cleared on navigation/lifecycle/removal.
  const resumeRef = useRef<ResumeState | null>(null);
  // Refs for values that change frequently, so `exit` keeps a stable identity
  // (it appears in effect dependency arrays).
  const currentIdRef = useRef(currentId);
  currentIdRef.current = currentId;
  const onSessionEndRef = useRef(onSessionEnd);
  onSessionEndRef.current = onSessionEnd;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const fresh = !loading && error === null;
  const rowKey = visibleJobs.map((job) => job.id).join(",");
  const rowKeyRef = useRef(rowKey);
  rowKeyRef.current = rowKey;
  const currentJob = fresh
    ? visibleJobs.find((job) => job.id === currentId) ?? null
    : null;
  const useExplicitDetail = jobId === currentId && detailState !== undefined;
  const bodyJob = useExplicitDetail ? detailState.data : currentJob;
  const bodyLoading =
    loading || (useExplicitDetail ? detailState.loading : bodyJob === null && error === null);
  const bodyError = error ?? (useExplicitDetail ? detailState.error : null);
  const bodyReload = useExplicitDetail ? detailState.reload : reload;

  /**
   * The DISPLAYED, actionable job: non-null only when the body is fresh (not
   * loading), has no error, and the displayed job matches the current Focus
   * position. Save controls and handlers guard on this — never on the raw
   * list row — so error-only or stale content cannot enable a write.
   */
  const displayedJob: Job | null =
    !bodyLoading && bodyError === null && bodyJob !== null && bodyJob.id === currentId
      ? bodyJob
      : null;

  const releaseRequest = useCallback(() => {
    if (mountedRef.current) setRequestReset((value) => value + 1);
  }, []);

  const exit = useCallback(
    (reason: FocusExitReason = "ordinary") => {
      sessionRef.current += 1;
      advanceRef.current = null;
      const cid = currentIdRef.current;
      if (reason === "ordinary" && cid !== null) {
        resumeRef.current = {
          id: cid,
          windowScrollY: scrollRef.current,
          rowKey: rowKeyRef.current,
        };
      } else {
        resumeRef.current = null;
      }
      onSessionEndRef.current?.(cid, reason);
      if (!mountedRef.current) return;
      setOpen(false);
      setPending(false);
      setIds([]);
      setCurrentId(null);
      const top = scrollRef.current;
      requestAnimationFrame(() => {
        try {
          window.scrollTo(0, top);
        } catch {
          // jsdom and a few embedded WebViews do not implement scrolling.
        }
        if (document.activeElement === document.body) resultsHeadingRef.current?.focus();
      });
    },
    [resultsHeadingRef],
  );

  const enter = useCallback(() => {
    if (!enabled || !fresh || visibleJobs.length === 0 || reviewFx.pending || pending) return;
    sessionRef.current += 1;
    const nextIds = visibleJobs.map((job) => job.id);
    const nextRowKey = nextIds.join(",");
    // Precedence: (1) an explicit URL selection (jobId) always wins — the
    // user deliberately chose this role after any previous session;
    // (2) the saved resume position when there is no explicit selection and
    // the result set is unchanged; (3) the auto-preview/selection fallback;
    // (4) the first row.
    const resume = resumeRef.current;
    resumeRef.current = null;
    const chosen =
      jobId !== null && nextIds.includes(jobId)
        ? jobId
        : resume !== null && resume.rowKey === nextRowKey && nextIds.includes(resume.id)
          ? resume.id
          : selectedId !== null && nextIds.includes(selectedId)
            ? selectedId
            : nextIds[0];
    scrollRef.current = window.scrollY;
    setNotice(null);
    setIds(nextIds);
    setCurrentId(chosen);
    setOpen(true);
  }, [enabled, fresh, visibleJobs, selectedId, jobId, reviewFx.pending, pending]);

  const move = useCallback(
    (delta: -1 | 1) => {
      if (!open || !fresh || pending || reviewFx.pending || advanceRef.current) {
        releaseRequest();
        return;
      }
      const nextIds = visibleJobs.map((job) => job.id);
      const index = currentId === null ? -1 : nextIds.indexOf(currentId);
      if (index < 0) {
        releaseRequest();
        return;
      }
      const nextId = nextIds[index + delta];
      if (nextId === undefined) {
        releaseRequest();
        return;
      }
      setIds((previous) => (sameIds(previous, nextIds) ? previous : nextIds));
      setCurrentId(nextId);
    },
    [open, fresh, pending, reviewFx.pending, visibleJobs, currentId, releaseRequest],
  );

  const saveNext = useCallback(async () => {
    const session = sessionRef.current;
    const capturedRowKey = rowKeyRef.current;
    // Guard on the DISPLAYED evidence: fresh, actionable, matching. An
    // error-only body (e.g. 409 not_in_discovery_feed) or a loading/stale
    // body can never fire a write.
    const job = displayedJob;
    if (
      !open ||
      !job ||
      pending ||
      reviewFx.pending ||
      advanceRef.current !== null
    ) {
      releaseRequest();
      return;
    }
    if (job.personal_state === "saved") {
      move(1);
      return;
    }
    if (
      !job.action_basis ||
      job.personal_state === "conflict" ||
      job.personal_state === "dismissed"
    ) {
      releaseRequest();
      return;
    }

    const fromId = job.id;
    const nonce = reviewNonce;
    setPending(true);
    try {
      const result = await reviewFx.act(
        {
          kind: "vacancy",
          id: job.resolved_from ?? job.id,
          state: "saved",
          basis: job.action_basis,
        },
        { label: job.title ?? `vacancy #${job.id}` },
      );
      if (!mountedRef.current) return;
      // Session guard: if Focus was exited or re-entered while the write was
      // in flight, this continuation is obsolete. The server write stands
      // (and Undo remains available through reviewFx), but it must not change
      // navigation in the current session.
      if (sessionRef.current !== session) {
        if (mountedRef.current) setPending(false);
        return;
      }
      if (result === null) {
        advanceRef.current = null;
        setPending(false);
        releaseRequest();
        return;
      }
      // The write is confirmed, but advancement is deliberately deferred until
      // the authoritative list/detail refresh has settled and reconciled IDs.
      advanceRef.current = { nonce, fromId, session, rowKey: capturedRowKey };
    } catch {
      if (!mountedRef.current) return;
      if (sessionRef.current !== session) return;
      advanceRef.current = null;
      setPending(false);
      releaseRequest();
    }
  }, [
    open,
    displayedJob,
    pending,
    reviewFx,
    reviewNonce,
    move,
    releaseRequest,
  ]);

  // Browser Back/Forward and destination/availability changes leave Focus
  // without adding history entries for each role. They also clear any saved
  // resume state: a navigation is a real context change. Shell's PWA
  // concealment also unmounts this owner; pagehide covers direct App
  // embeddings as well.
  useEffect(() => {
    if (previousNavRef.current === navNonce) return;
    previousNavRef.current = navNonce;
    resumeRef.current = null;
    if (open) exit("navigation");
  }, [navNonce, open, exit]);

  useEffect(() => {
    if (open && !enabled) exit("navigation");
  }, [open, enabled, exit]);

  useEffect(() => {
    if (!open) return;
    const invalidate = () => exit("lifecycle");
    window.addEventListener("pagehide", invalidate);
    return () => window.removeEventListener("pagehide", invalidate);
  }, [open, exit]);

  // Reconcile stable IDs after each fresh page. During loading the previous
  // IDs remain only to preserve progress and the mounted shell; no old Job
  // object is rendered. An unexpectedly removed row exits rather than
  // displaying stale content or inventing a destination.
  useEffect(() => {
    if (!open || loading || error !== null) return;
    const nextIds = visibleJobs.map((job) => job.id);
    setIds((previous) => (sameIds(previous, nextIds) ? previous : nextIds));
    if (
      currentId !== null &&
      !nextIds.includes(currentId) &&
      advanceRef.current === null
    ) {
      setNotice("This vacancy is no longer on the current page. Returned to results.");
      exit("removal");
    }
  }, [open, loading, error, rowKey, currentId, exit, visibleJobs]);

  // Advance exactly once, and only after the confirmed write's refetch has
  // settled with the same row in a saved state. The advance is scoped to the
  // session and visible-row key captured at write-confirmation time: a stale
  // completion from an earlier session or query never advances. A
  // missing/conflicting/stale row never advances. requestReset releases
  // FocusMode's duplicate-request latch even when none of its other
  // controlled props changed.
  useEffect(() => {
    const advance = advanceRef.current;
    if (!open || advance === null || loading || reviewFx.pending) return;
    if (advance.session !== sessionRef.current) {
      // A different session owns navigation now; this completion is obsolete.
      advanceRef.current = null;
      return;
    }
    if (advance.rowKey !== rowKey) {
      // The row set changed within the SAME session (e.g. another row was
      // removed on the post-write refresh). Never auto-advance using the
      // stale order, but DO release pending and the duplicate-request latch
      // so Skip/Next stay usable for manual advance. The reconciliation
      // effect above keeps the current role when it is still present and
      // exits honestly when it was removed.
      advanceRef.current = null;
      if (mountedRef.current) {
        setPending(false);
        releaseRequest();
      }
      return;
    }
    if (reviewNonce <= advance.nonce) return;
    const finish = () => {
      advanceRef.current = null;
      if (!mountedRef.current) return;
      setPending(false);
      releaseRequest();
    };
    if (error !== null) {
      finish();
      return;
    }
    const current = visibleJobs.find((job) => job.id === advance.fromId);
    if (!current || current.personal_state !== "saved") {
      finish();
      if (!current) {
        setNotice("The saved vacancy is no longer on this page. Returned to results.");
        exit("removal");
      }
      return;
    }
    const nextIds = visibleJobs.map((job) => job.id);
    const index = nextIds.indexOf(advance.fromId);
    const nextId = index >= 0 ? nextIds[index + 1] : undefined;
    finish();
    setIds((previous) => (sameIds(previous, nextIds) ? previous : nextIds));
    if (nextId !== undefined) setCurrentId(nextId);
  }, [
    open,
    loading,
    error,
    reviewFx.pending,
    reviewNonce,
    rowKey,
    visibleJobs,
    exit,
    releaseRequest,
  ]);

  const index = currentId === null ? 0 : Math.max(0, ids.indexOf(currentId));
  const saved = displayedJob?.personal_state === "saved";
  const canSave = Boolean(
    displayedJob?.action_basis &&
      displayedJob.personal_state !== "saved" &&
      displayedJob.personal_state !== "conflict" &&
      displayedJob.personal_state !== "dismissed",
  );
  const busy = pending || reviewFx.pending || loading || (useExplicitDetail && detailState.loading);

  // M07B: the Focus entry binding is disabled while any write or load is in
  // flight — a prepare can never fire mid-write ("leaving Focus during a
  // write" stays safe). An activated prepare navigates to the workspace,
  // unmounting this view and ending the session (no resume state survives).
  const focusEntryBinding: ApplicationEntryBinding | undefined =
    applicationEntry == null
      ? undefined
      : busy
        ? {
            ...applicationEntry,
            disabledReason:
              applicationEntry.disabledReason ?? "Available once the current change finishes.",
          }
        : applicationEntry;

  const action =
    enabled && fresh && visibleJobs.length > 0 ? (
      <button
        type="button"
        className="rr-focus-entry"
        onClick={enter}
        disabled={open || pending || reviewFx.pending}
        aria-label="Focus on current results"
      >
        <Icon name="focus" size={18} />
        <span>Focus</span>
      </button>
    ) : null;

  const node =
    open && currentId !== null ? (
      <FocusMode
        index={index}
        count={ids.length}
        pending={busy}
        saved={saved}
        canSave={canSave}
        onMove={move}
        onExit={() => exit("ordinary")}
        onSaveNext={() => void saveNext()}
        requestReset={requestReset}
        feedback={
          reviewFx.error || reviewFx.undo ? <ReviewFeedback reviewFx={reviewFx} /> : null
        }
      >
        {/* FocusMode owns every write and feedback surface in this dialog.
            The embedded detail is read-only so its standalone review actions
            cannot bypass save-and-advance reconciliation. Keyed by currentId
            so open disclosures reset when the role changes. */}
        <JobDetail
          key={currentId}
          jobId={currentId}
          state={{
            data: bodyJob,
            error: bodyError,
            loading: bodyLoading,
            reload: bodyReload,
          }}
          onClose={() => exit("ordinary")}
          onInspect={onInspect}
          presentation="focus"
          applicationEntry={focusEntryBinding}
        />
      </FocusMode>
    ) : null;

  return {
    open,
    action,
    node,
    notice: notice ? (
      <p className="rr-focus-notice" role="status">
        {notice}
      </p>
    ) : null,
  };
}
