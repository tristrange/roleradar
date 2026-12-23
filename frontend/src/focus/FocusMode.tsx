import { useEffect, useRef, useState } from "react";
import type * as React from "react";
import "./focus.css";

/**
 * FocusMode — the optional full-screen Focus view (Copenhagen redesign,
 * Task 07). A dark-pine modal workspace that presents ONE loaded
 * discoverable page as a single cream reading card: progress for this page,
 * previous/next, a visible exit, and fixed Skip / Save & next controls
 * outside the scrolling content.
 *
 * Exact TypeScript signature:
 *
 * ```ts
 * export interface FocusModeProps {
 *   children: React.ReactNode;        // the one loaded detail body (may be null during reload)
 *   index: number;                   // zero-based position on the loaded page
 *   count: number;                   // roles on the loaded page (v1 scope: one page only)
 *   pending: boolean;                // integrator has a write/navigation in flight
 *   saved: boolean;                  // current role already has a saved decision
 *   canSave: boolean;                // saving is lawful now (basis present, no conflict)
 *   onMove: (delta: -1 | 1) => void; // request previous/next within the loaded page
 *   onExit: () => void;              // leave Focus mode (always available)
 *   onSaveNext: () => void;          // request save-then-advance for the current role
 * }
 * export function FocusMode(props: FocusModeProps): React.JSX.Element;
 * ```
 *
 * This is a CONTROLLED component. It fetches nothing, mutates nothing
 * optimistically, and keeps no snapshot of provider content: every value
 * arrives as a prop and every action is a callback. The integrator owns
 * awaiting write confirmation, reconciling IDs, and mounting (mount at the
 * top level, e.g. through a portal, so the fixed overlay covers the app).
 *
 * Behaviour contract:
 * - Skip only ever requests onMove(1); no dismiss path exists in the
 *   interface, so Skip can never dismiss.
 * - An already-saved entry advances through onMove(1) — the primary control
 *   and the S shortcut never request a rewrite of an existing decision.
 * - When canSave is false (conflict or missing action basis) the save
 *   control is disabled and no save request can fire.
 * - While pending (or while a request awaits the integrator's first prop
 *   update) all movement and save controls are disabled; Exit stays available.
 * - Forward movement stops at the last item: no silent wrap, no page fetch.
 *   The last item shows an honest end state ("only this loaded page") with a
 *   return action that calls onExit.
 * - Shortcuts (Esc exits, arrows move, S requests save/advance) fire only
 *   while this mode is mounted and only from the mode itself or <body>.
 *   Repeats, modifiers, IME composition, editable targets, and interactive
 *   controls nested inside the children content are ignored.
 * - One accessible modal: role="dialog", aria-modal, focus moved in on mount,
 *   Tab contained, background siblings inerted, focus restored on unmount.
 */
export interface FocusModeProps {
  /** The one loaded detail body for the current role. May be null while the
   * integrator reloads; an honest loading placeholder is shown then. */
  children: React.ReactNode;
  /** Zero-based position of the current role on the loaded page. */
  index: number;
  /** Number of roles on the loaded page. v1 scope is one loaded page; this
   * is never the full catalog size. */
  count: number;
  /** True while the integrator has a write or navigation in flight. All
   * movement and save controls are disabled; Exit remains available. */
  pending: boolean;
  /** True when the current role already carries a saved decision. The primary
   * control then advances via onMove(1) without requesting a rewrite. */
  saved: boolean;
  /** True when saving is lawful for the current role (action basis present,
   * no conflict). False disables the save control entirely. */
  canSave: boolean;
  /** Request a move by -1 (previous) or +1 (next) within the loaded page.
   * Never wraps; the component blocks out-of-range requests itself. */
  onMove: (delta: -1 | 1) => void;
  /** Leave Focus mode. Always available, including while pending. */
  onExit: () => void;
  /** Request save-then-advance for the current role. The integrator awaits
   * write confirmation and reconciles before updating props. */
  onSaveNext: () => void;
  /** Monotonic integration signal used to release the request latch after a
   *  rejected request even when no other controlled prop changes. */
  requestReset?: number;
  /** Optional single review feedback surface owned by the integration. */
  feedback?: React.ReactNode;
}

/** Targets that must keep their native key behaviour (typing, selection). */
const EDITABLE_SELECTOR =
  "input, textarea, select, [contenteditable]:not([contenteditable='false'])";
/** Interactive controls nested inside the children content. Shortcuts are
 * ignored on them so the mode never steals a key from the detail body. */
const NESTED_INTERACTIVE_SELECTOR =
  'a[href], button, summary, input, select, textarea, [role="button"], [role="link"], [role="textbox"], [contenteditable]:not([contenteditable="false"]), audio[controls], video[controls]';
/** Focusable elements for the Tab containment cycle (mirrors JobDetail). */
const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), select:not([disabled]), input:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

export function FocusMode({
  children,
  index,
  count,
  pending,
  saved,
  canSave,
  onMove,
  onExit,
  onSaveNext,
  requestReset = 0,
  feedback,
}: FocusModeProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const openerRef = useRef<HTMLElement | null>(null);

  // Duplicate-request latch: set when a move/save is requested, released when
  // any controlled prop changes (the integrator processed or rejected the
  // request). Bridges the gap before the integrator's `pending` prop lands,
  // so a rapid second activation cannot double-fire a save for the same role.
  const latchRef = useRef(false);
  const [latch, setLatchState] = useState(false);
  const setLatch = (value: boolean) => {
    latchRef.current = value;
    setLatchState(value);
  };

  const total = Number.isFinite(count) && count > 0 ? Math.floor(count) : 0;
  const empty = total === 0;
  const position = empty ? 0 : Math.min(Math.max(Math.floor(index) + 1, 1), total);
  const atFirst = empty || position <= 1;
  const atLast = empty || position >= total;
  const busy = pending || latch;
  const meterPercent = empty ? 0 : (position / total) * 100;

  // Release the latch on any controlled-prop change: the integrator has
  // reflected the request (or rejected it) in props.
  useEffect(() => {
    setLatch(false);
  }, [index, count, pending, saved, canSave, requestReset]);

  // Reset the reading position when the current role changes so each role
  // opens from its beginning, not mid-scroll from the previous role.
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = 0;
  }, [index]);

  // One effect owns both the inert background and focus, so the cleanup can
  // restore the background BEFORE returning focus to the opener (an inert
  // element cannot receive focus in a real browser). Every sibling subtree
  // along the path from the mode to <body> is inerted, so the background is
  // inert whether the mode is mounted at the top level or nested inside the
  // app root. Prior inert state is restored on unmount.
  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    const touched: { el: Element; had: boolean }[] = [];
    let node: HTMLElement | null = root;
    while (node && node !== document.body && node.parentElement) {
      const parent: HTMLElement = node.parentElement;
      for (const sibling of Array.from(parent.children)) {
        if (sibling === node) continue;
        touched.push({ el: sibling, had: sibling.hasAttribute("inert") });
        sibling.setAttribute("inert", "");
      }
      node = parent;
    }
    openerRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    root.focus();
    return () => {
      for (const { el, had } of touched) {
        if (had) el.setAttribute("inert", "");
        else el.removeAttribute("inert");
      }
      const opener = openerRef.current;
      if (opener && opener !== document.body && document.contains(opener)) {
        opener.focus();
      }
    };
  }, []);

  const requestMove = (delta: -1 | 1) => {
    if (pending || latchRef.current) return;
    if (delta === -1 ? atFirst : atLast) return;
    setLatch(true);
    onMove(delta);
  };

  const requestSaveNext = () => {
    if (pending || latchRef.current || saved || !canSave || empty) return;
    setLatch(true);
    onSaveNext();
  };

  // The primary control and the S shortcut: an already-saved entry advances
  // without requesting a rewrite; an unsaved entry requests save-then-advance
  // only when saving is lawful.
  const primaryAction = () => {
    if (saved) requestMove(1);
    else requestSaveNext();
  };

  const trapFocus = (e: KeyboardEvent, root: HTMLElement) => {
    const focusable = Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
      (el) => {
        // Contents of a closed <details> are not tabbable; its summary is.
        const disclosure = el.closest("details");
        return disclosure === null || disclosure.open || el.tagName === "SUMMARY";
      },
    );
    if (focusable.length === 0) {
      e.preventDefault();
      root.focus();
      return;
    }
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    const active = document.activeElement;
    if (active === root || !root.contains(active)) {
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

  const handleKey = (e: KeyboardEvent) => {
    const root = rootRef.current;
    if (!root) return;
    const target = e.target instanceof HTMLElement ? e.target : null;
    // Keys belong to this mode only when they originate inside it or from
    // <body> (where focus can rest after pointer interaction with plain
    // content). Anything else (e.g. a background element) is left alone.
    if (target && target !== document.body && !root.contains(target)) return;

    if (e.key === "Tab") {
      trapFocus(e, root);
      return;
    }
    if (e.repeat) return;
    if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
    if (e.isComposing) return;
    if (target && target.closest(EDITABLE_SELECTOR)) return;
    const content = scrollRef.current;
    const nestedInteractive =
      target !== null &&
      content !== null &&
      content.contains(target) &&
      target.closest(NESTED_INTERACTIVE_SELECTOR) !== null;
    if (nestedInteractive) return;

    if (e.key === "Escape") {
      e.preventDefault();
      onExit();
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      requestMove(-1);
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      requestMove(1);
    } else if (e.key === "s" || e.key === "S") {
      e.preventDefault();
      primaryAction();
    }
  };

  // One native listener for the lifetime of the mode; re-registered each
  // render so it always closes over current props.
  useEffect(() => {
    const listener = (e: KeyboardEvent) => handleKey(e);
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  });

  const liveMessage = empty
    ? "No roles on this page."
    : atLast
      ? `Role ${position} of ${total} on this page. End of this page — the full catalog was not reviewed.`
      : `Role ${position} of ${total} on this page.`;

  return (
    <div
      ref={rootRef}
      className="rr-focus"
      role="dialog"
      aria-modal="true"
      aria-label="Focus mode"
      tabIndex={-1}
    >
      <header className="rr-focus-top">
        <span className="rr-focus-brand">RoleRadar</span>
        <button type="button" className="rr-focus-exit" onClick={onExit}>
          <span aria-hidden="true">✕</span> Exit focus
        </button>
      </header>

      <div className="rr-focus-deck">
        <div className="rr-focus-strip">
          <button
            type="button"
            className="rr-focus-nav"
            onClick={() => requestMove(-1)}
            disabled={busy || atFirst}
            aria-label="Previous role"
          >
            <span aria-hidden="true">‹</span>
          </button>
          <span className="rr-focus-position">
            {empty ? "No roles" : `${position} of ${total}`}
            <span className="rr-focus-sr"> on this page</span>
          </span>
          <div className="rr-focus-meter" aria-hidden="true">
            <div className="rr-focus-meter-fill" style={{ width: `${meterPercent}%` }} />
          </div>
          <button
            type="button"
            className="rr-focus-nav"
            onClick={() => requestMove(1)}
            disabled={busy || atLast}
            aria-label="Next role"
          >
            <span aria-hidden="true">›</span>
          </button>
        </div>

        <div className="rr-focus-scroll" ref={scrollRef}>
          {children == null ? <p className="rr-focus-loading">Loading role…</p> : children}
        </div>

        {feedback != null && <div className="rr-focus-feedback">{feedback}</div>}

        {atLast && !empty && (
          <div className="rr-focus-end">
            <p className="rr-focus-end-title">End of this page</p>
            <p className="rr-focus-end-body">
              You've reached the last role on this page ({position} of {total}). Only this loaded
              page is in scope — the full catalog was not reviewed.
            </p>
            <button type="button" className="rr-focus-return" onClick={onExit}>
              Return to results
            </button>
          </div>
        )}
        {empty && (
          <div className="rr-focus-end">
            <p className="rr-focus-end-title">No roles on this page</p>
            <p className="rr-focus-end-body">There is nothing to review on this loaded page.</p>
            <button type="button" className="rr-focus-return" onClick={onExit}>
              Return to results
            </button>
          </div>
        )}

        <div className="rr-focus-decide">
          {!saved && !canSave && !empty && (
            <p className="rr-focus-note">
              Saving is unavailable for this entry. You can still skip or go back.
            </p>
          )}
          <button
            type="button"
            className="rr-focus-skip"
            onClick={() => requestMove(1)}
            disabled={busy || atLast}
          >
            Skip <span aria-hidden="true">→</span>
            <span className="rr-focus-sr"> (no decision is recorded)</span>
          </button>
          {saved && <span className="rr-focus-saved-pill">Saved</span>}
          <button
            type="button"
            className="rr-focus-primary"
            onClick={primaryAction}
            disabled={busy || empty || (saved ? atLast : !canSave)}
          >
            {saved ? (
              <>
                Next <span aria-hidden="true">→</span>
              </>
            ) : atLast && !empty ? (
              "Save"
            ) : (
              "Save & next"
            )}
          </button>
        </div>
      </div>

      <footer className="rr-focus-keys">
        <span>
          <kbd>←</kbd>
          <kbd>→</kbd> Browse roles
        </span>
        {(saved || canSave) && !empty && (
          <span>
            <kbd>S</kbd> {saved ? "Next" : atLast ? "Save" : "Save & next"}
          </span>
        )}
        <span>
          <kbd>Esc</kbd> Exit focus
        </span>
      </footer>

      <p className="rr-focus-sr" aria-live="polite">
        {liveMessage}
      </p>
    </div>
  );
}
