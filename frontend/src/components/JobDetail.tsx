import { useEffect, useRef } from "react";
import type { RefObject } from "react";
import type { ApplicationEntrySlotProps } from "../applications/contracts";
import type { Job } from "../types";
import type { ReviewFx } from "../reviewActions";
import { ErrorBox, Loading } from "./Status";
import { DetailBody } from "../detail/DetailBody";

/**
 * M07B task 07 — host binding for the application entry actions. The host
 * (App) supplies this only while the application workspace is bound; task 14
 * may refine roleContext/disabledReason with server entry-context data.
 * Unbound (undefined): no entry controls render anywhere.
 */
export interface ApplicationEntryBinding {
  /** Called with the EXACT requested handle (alias preserved) on Prepare. */
  onPrepare: (targetHandle: number) => void;
  /** Open the career profile workspace root. */
  onOpenProfile: () => void;
  /** Optional host-supplied label context (defaults to the displayed job). */
  roleContext?: { title: string | null; employer_label: string | null } | null;
  /** Optional host-supplied disabled reason (e.g. server entry state); takes
   *  precedence over the client-side checks below. */
  disabledReason?: string | null;
}

/**
 * Builds the frozen 01 ApplicationEntrySlotProps for a displayed job.
 *
 * - targetHandle is the EXACT requested handle: a detail served through an
 *   absorbed-handle alias prepares that alias (job.resolved_from), never the
 *   canonical vacancy id — mirroring the M07A review-action rule.
 * - Client-side disabled reasons cover the contexts the projection can know:
 *   content-free handles (missing), conflicting personal decisions, and a
 *   review write in flight. Server-side entry state (unavailable, ambiguous,
 *   stale basis) is owned by task 12 and arrives via binding.disabledReason.
 * - The M07A action_basis is NEVER used here; task 12 obtains the fresh
 *   application-creation basis from GET /applications/entry/{handle}.
 */
export function createApplicationEntrySlotProps(
  job: Job,
  binding: ApplicationEntryBinding,
  options: { reviewPending?: boolean } = {},
): ApplicationEntrySlotProps {
  const targetHandle = job.resolved_from ?? job.id;
  let disabledReason = binding.disabledReason ?? null;
  if (disabledReason === null) {
    if (job.state === "content_free") {
      disabledReason = "Preparing is unavailable: this handle's source content was removed.";
    } else if (job.personal_state === "conflict") {
      disabledReason = "Preparing is unavailable while saved decisions conflict; review them first.";
    } else if (options.reviewPending === true) {
      disabledReason = "Available once the current change finishes.";
    }
  }
  return {
    targetHandle,
    roleContext: binding.roleContext ?? {
      title: job.title,
      employer_label: job.employer_label,
    },
    disabledReason,
    onPrepare: binding.onPrepare,
    onOpenProfile: binding.onOpenProfile,
  };
}

/**
 * M05B scoped detail surface, Copenhagen redesign (task 05).
 *
 * Three presentations share one DetailBody; only the container differs:
 *
 * - "modal" (default): focus-managed modal dialog. Focus moves in on open,
 *   stays contained (Tab cycles), Escape and the Close button close it, and
 *   focus returns to the opener — or to the results heading for a direct
 *   link. The background app is inert while open (App applies `inert`).
 *   Review feedback (error alert, Undo) renders inside the dialog — the
 *   single reachable surface while the modal is open; App suppresses its own
 *   undo/error bar when a detail is open.
 *
 * - "pane": a named nonmodal region (role="region", aria-labelledby the
 *   detail title). No focus trap, no overlay, no autofocus theft, no
 *   background locking. A Back button closes it. Review feedback renders
 *   inline within the region — again a single surface, coordinated with App
 *   (App shows its own undo/error only when no detail is open).
 *
 * - "focus": renders the DetailBody alone, for embedding in the Focus
 *   agent's dialog. No second dialog, no close control, no review feedback
 *   (no duplicate Undo) — the Focus agent's dialog owns the container, the
 *   close control and the single review feedback surface coordinated with
 *   App. Loading and error states still render so the Focus agent can show
 *   them inside its own dialog.
 */
export function JobDetail({
  jobId,
  state,
  onClose,
  onInspect,
  fallbackFocus,
  reviewFx,
  presentation = "modal",
  showClose = true,
  showReviewFeedback = true,
  applicationEntry,
}: {
  jobId: number;
  state: { data: Job | null; error: string | null; loading: boolean; reload: () => void };
  onClose: () => void;
  // M05A: shown when a list-presentation detail answers 409
  // (not in the current discovery feed) — opens the retained inspection.
  onInspect?: () => void;
  // Results heading: focus fallback when the detail was opened from a direct
  // link (no originating row button exists). Modal only.
  fallbackFocus?: RefObject<HTMLElement | null>;
  // M07A: personal review actions + Undo. Modal and pane render the feedback
  // inline; focus delegates the single surface to the Focus agent + App.
  reviewFx?: ReviewFx;
  // Copenhagen redesign: "modal" (default) | "pane" | "focus".
  presentation?: "modal" | "pane" | "focus";
  /** Automatic desktop previews are persistent and need no Back control. */
  showClose?: boolean;
  /** Automatic previews delegate Undo/errors to the app-level slot. */
  showReviewFeedback?: boolean;
  /** M07B task 07: application entry binding. When present, the displayed
   *  job renders the Prepare application / Career profile actions. */
  applicationEntry?: ApplicationEntryBinding;
}) {
  const { data: job, error, loading, reload } = state;
  const dialogRef = useRef<HTMLDivElement>(null);
  const openerRef = useRef<HTMLElement | null>(null);
  // Set when a review action is initiated: the post-mutation refetch may
  // temporarily unmount the detail body and drop focus to <body>, so focus is
  // restored to a surviving dialog control (the review toggle) afterwards.
  const reviewActedRef = useRef(false);
  const notInFeed = error !== null && error.includes("not in the current discovery feed");
  const isModal = presentation === "modal";
  const isPane = presentation === "pane";
  const isFocus = presentation === "focus";

  // Restore focus inside the dialog across a review-action reconciliation.
  // Wait for the refetched job to be present again: during the loading gap the
  // review toggle is unmounted and focus would fall back to the dialog shell.
  // Modal only — pane and focus do not trap focus.
  useEffect(() => {
    if (!isModal || !reviewActedRef.current || !job) return;
    reviewActedRef.current = false;
    const dialog = dialogRef.current;
    if (!dialog || dialog.contains(document.activeElement)) return;
    const target = dialog.querySelector<HTMLElement>(".review-toggle") ?? dialog;
    target.focus();
  }, [job, isModal]);

  // Focus management (modal only): take focus on open; restore it on
  // close/unmount. Pane and focus presentations never steal focus.
  useEffect(() => {
    if (!isModal) return;
    openerRef.current = document.activeElement as HTMLElement | null;
    dialogRef.current?.focus();
    return () => {
      const opener = openerRef.current;
      // Restore focus to the element that opened the dialog; a direct detail
      // link (opened from <body>) falls back to the results heading.
      if (opener && opener !== document.body && document.contains(opener)) opener.focus();
      else fallbackFocus?.current?.focus();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isModal]);

  const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (!isModal) return;
    if (e.key === "Escape") {
      e.preventDefault();
      onClose();
      return;
    }
    if (e.key !== "Tab") return;
    // Contain focus within the dialog. Only CURRENTLY tabbable elements count:
    // contents of a closed <details> disclosure are not tabbable and must not
    // be focused.
    const dialog = dialogRef.current;
    if (!dialog) return;
    const focusable = Array.from(
      dialog.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), select:not([disabled]), input:not([disabled]), summary, [tabindex]:not([tabindex="-1"])',
      ),
    ).filter((el) => {
      // A closed <details> hides its contents but NOT its own summary — the
      // summary stays visible and tabbable and must remain in the cycle.
      const disclosure = el.closest("details");
      return disclosure === null || disclosure.open || el.tagName === "SUMMARY";
    });
    if (focusable.length === 0) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    const active = document.activeElement;
    if (active === dialog || !dialog.contains(active)) {
      // Traversal starting from the dialog container itself.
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

  const handleReviewAct = () => {
    reviewActedRef.current = true;
  };

  // --- Shared inner content: loading, error, or the detail body -------------

  const titleId = "detail-heading";

  // M07B: the entry slot props exist only when the host bound the workspace
  // AND a job is actually displayed (loading/error render no entry controls).
  const entrySlotProps: ApplicationEntrySlotProps | undefined =
    applicationEntry != null && job != null
      ? createApplicationEntrySlotProps(job, applicationEntry, {
          reviewPending: reviewFx?.pending === true,
        })
      : undefined;

  const bodyContent = (
    <>
      {loading && <Loading label="Loading vacancy…" />}
      {error && (
        <>
          <ErrorBox message={error} onRetry={reload} />
          {notInFeed && onInspect && (
            <p>
              <button type="button" onClick={onInspect}>
                Open retained inspection (availability=inspect)
              </button>
            </p>
          )}
        </>
      )}
      {job ? (
        <DetailBody
          job={job}
          jobId={jobId}
          reviewFx={reviewFx}
          onReviewAct={handleReviewAct}
          headingLevel={2}
          showReviewFeedback={showReviewFeedback && !isFocus}
          titleId={titleId}
          presentation={presentation}
          applicationEntry={entrySlotProps}
        />
      ) : (
        // Loading or error: keep the labelled title so aria-labelledby
        // resolves even before the job arrives.
        <h2 id={titleId} className="rr-detail-title rr-detail-title-fallback">
          {`Vacancy #${jobId}`}
        </h2>
      )}
    </>
  );

  const reviewError =
    reviewFx?.error && !isFocus && showReviewFeedback ? (
      <p className="filter-note" role="alert">
        {reviewFx.error}{" "}
        <button type="button" className="tab" onClick={reviewFx.clearError}>
          Dismiss
        </button>
      </p>
    ) : null;

  // --- Focus: bare body for the Focus agent's dialog -------------------------

  if (isFocus) {
    return <div className="rr-detail-focus">{bodyContent}</div>;
  }

  // --- Pane: named nonmodal region -------------------------------------------

  if (isPane) {
    return (
      <section
        className="rr-detail-pane"
        role="region"
        aria-labelledby={titleId}
      >
        {showClose && (
          <div className="rr-detail-topbar">
            <button
              type="button"
              className="detail-close rr-detail-back"
              onClick={onClose}
              aria-label="Close detail"
            >
              ← Back
            </button>
          </div>
        )}
        {reviewError}
        {bodyContent}
      </section>
    );
  }

  // --- Modal (default): focus-managed dialog ---------------------------------

  return (
    <div className="overlay">
      <div
        className="detail rr-detail-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        ref={dialogRef}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        <div className="rr-detail-topbar">
          <button
            type="button"
            className="detail-close"
            onClick={onClose}
            aria-label="Close detail"
          >
            ✕
          </button>
        </div>
        {reviewError}
        {bodyContent}
      </div>
    </div>
  );
}
