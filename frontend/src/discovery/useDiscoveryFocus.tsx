import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode, RefObject } from "react";
import { JobDetail } from "../components/JobDetail";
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
}

export interface DiscoveryFocusController {
  open: boolean;
  action: ReactNode;
  node: ReactNode;
  notice: ReactNode;
}

interface PendingAdvance {
  nonce: number;
  fromId: number;
}

function sameIds(a: number[], b: number[]): boolean {
  return a.length === b.length && a.every((id, index) => id === b[index]);
}

/**
 * Stable Focus owner for the current DiscoveryView page. Only IDs are kept
 * while a read is in flight; provider content is always taken from the
 * current fresh projection. The owner lives above ResultsSurface so a loading
 * render cannot unmount the dialog or restore focus to a stale row.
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

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const fresh = !loading && error === null;
  const rowKey = visibleJobs.map((job) => job.id).join(",");
  const currentJob = fresh
    ? visibleJobs.find((job) => job.id === currentId) ?? null
    : null;
  const useExplicitDetail = jobId === currentId && detailState !== undefined;
  const bodyJob = useExplicitDetail ? detailState.data : currentJob;
  const bodyLoading =
    loading || (useExplicitDetail ? detailState.loading : bodyJob === null && error === null);
  const bodyError = error ?? (useExplicitDetail ? detailState.error : null);
  const bodyReload = useExplicitDetail ? detailState.reload : reload;

  const releaseRequest = useCallback(() => {
    if (mountedRef.current) setRequestReset((value) => value + 1);
  }, []);

  const exit = useCallback(() => {
    advanceRef.current = null;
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
  }, [resultsHeadingRef]);

  const enter = useCallback(() => {
    if (!enabled || !fresh || visibleJobs.length === 0 || reviewFx.pending || pending) return;
    const chosen =
      selectedId !== null && visibleJobs.some((job) => job.id === selectedId)
        ? selectedId
        : visibleJobs[0].id;
    scrollRef.current = window.scrollY;
    setNotice(null);
    setIds(visibleJobs.map((job) => job.id));
    setCurrentId(chosen);
    setOpen(true);
  }, [enabled, fresh, visibleJobs, selectedId, reviewFx.pending, pending]);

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
    const job = fresh ? visibleJobs.find((item) => item.id === currentId) ?? null : null;
    if (
      !open ||
      !job ||
      !fresh ||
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
      if (result === null) {
        advanceRef.current = null;
        setPending(false);
        releaseRequest();
        return;
      }
      // The write is confirmed, but advancement is deliberately deferred until
      // the authoritative list/detail refresh has settled and reconciled IDs.
      advanceRef.current = { nonce, fromId };
    } catch {
      if (!mountedRef.current) return;
      advanceRef.current = null;
      setPending(false);
      releaseRequest();
    }
  }, [
    open,
    fresh,
    visibleJobs,
    currentId,
    pending,
    reviewFx,
    reviewNonce,
    move,
    releaseRequest,
  ]);

  // Browser Back/Forward and destination/availability changes leave Focus
  // without adding history entries for each role. Shell's PWA concealment
  // also unmounts this owner; pagehide covers direct App embeddings as well.
  useEffect(() => {
    if (previousNavRef.current === navNonce) return;
    previousNavRef.current = navNonce;
    if (open) exit();
  }, [navNonce, open, exit]);

  useEffect(() => {
    if (open && !enabled) exit();
  }, [open, enabled, exit]);

  useEffect(() => {
    if (!open) return;
    const invalidate = () => exit();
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
      exit();
    }
  }, [open, loading, error, rowKey, currentId, exit, visibleJobs]);

  // Advance exactly once, and only after the confirmed write's refetch has
  // settled with the same row in a saved state. A missing/conflicting/stale
  // row never advances. requestReset releases FocusMode's duplicate-request
  // latch even when none of its other controlled props changed.
  useEffect(() => {
    const advance = advanceRef.current;
    if (!open || advance === null || loading || reviewFx.pending) return;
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
        exit();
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
  const saved = currentJob?.personal_state === "saved";
  const canSave = Boolean(
    currentJob?.action_basis &&
      currentJob.personal_state !== "saved" &&
      currentJob.personal_state !== "conflict" &&
      currentJob.personal_state !== "dismissed",
  );
  const busy = pending || reviewFx.pending || loading || (useExplicitDetail && detailState.loading);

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
        onExit={exit}
        onSaveNext={() => void saveNext()}
        requestReset={requestReset}
        feedback={
          reviewFx.error || reviewFx.undo ? <ReviewFeedback reviewFx={reviewFx} /> : null
        }
      >
        {/* FocusMode owns every write and feedback surface in this dialog.
            The embedded detail is read-only so its standalone review actions
            cannot bypass save-and-advance reconciliation. */}
        <JobDetail
          jobId={currentId}
          state={{
            data: bodyJob,
            error: bodyError,
            loading: bodyLoading,
            reload: bodyReload,
          }}
          onClose={exit}
          onInspect={onInspect}
          presentation="focus"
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
