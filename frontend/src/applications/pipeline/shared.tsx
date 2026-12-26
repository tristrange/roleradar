/**
 * Shared presentational helpers for the M07B applications pipeline (task 08,
 * ADR 0010). Status labels and pills, deterministic UTC date formatting,
 * newest-activity ordering, the explicit status-transition map, list-item
 * display labels, the accessible confirmation dialog and the synced-draft
 * field hook used by the tracker.
 *
 * Everything here is pure presentation against the frozen contracts in
 * ../contracts. No HTTP, no notifications, no provider data: list rows are
 * labeled only from the read projection's current_title/current_employer,
 * with private-application-ID fallbacks.
 */

import { useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";
import type {
  ApplicationListItem,
  ApplicationStatus,
  StatusEvent,
  TargetIdentityState,
} from "../contracts";
import { SUBMITTED_STATUSES } from "../contracts";

// --- Status labels and pills -------------------------------------------------

/** Display order for status filters and summaries (lifecycle order). */
export const STATUS_ORDER: readonly ApplicationStatus[] = [
  "preparing",
  "applied",
  "interview",
  "offer",
  "rejected",
  "withdrawn",
];

export function statusLabel(status: ApplicationStatus): string {
  switch (status) {
    case "preparing":
      return "Preparing";
    case "applied":
      return "Applied";
    case "interview":
      return "Interview";
    case "offer":
      return "Offer";
    case "rejected":
      return "Rejected";
    case "withdrawn":
      return "Withdrawn";
  }
}

export function StatusPill({
  status,
  className = "",
}: {
  status: ApplicationStatus;
  className?: string;
}) {
  return (
    <span
      className={`rr-pipeline-pill rr-pipeline-pill-${status}${className ? ` ${className}` : ""}`}
    >
      <span className="rr-pipeline-pill-dot" aria-hidden="true" />
      {statusLabel(status)}
    </span>
  );
}

// --- Deterministic UTC date formatting ----------------------------------------

const MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
] as const;

/**
 * Format a date-only YYYY-MM-DD string as "15 Jan 2027". Parsed by hand so a
 * date-only reminder never shifts across timezones.
 */
export function formatDateOnly(value: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return value;
  const month = MONTHS[Number(match[2]) - 1];
  if (!month) return value;
  return `${Number(match[3])} ${month} ${match[1]}`;
}

/** Format a UTC instant as its UTC calendar date, "22 Dec 2026". */
export function formatInstantDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${date.getUTCDate()} ${MONTHS[date.getUTCMonth()]} ${date.getUTCFullYear()}`;
}

// --- Ordering -----------------------------------------------------------------

/**
 * Deterministic newest-activity-first order: updated_at descending (ISO-8601
 * UTC strings compare lexicographically), ties broken by private ID descending
 * so two records touched in the same instant still order deterministically.
 * The server already lists newest-first; this keeps the board deterministic
 * for any parent-supplied order. Returns a new array.
 */
export function sortByLatestActivity(
  items: readonly ApplicationListItem[],
): ApplicationListItem[] {
  return [...items].sort((a, b) => {
    if (a.updated_at !== b.updated_at) return a.updated_at < b.updated_at ? 1 : -1;
    return b.id - a.id;
  });
}

/** History newest first; ties keep their append-only relative order (stable sort). */
export function historyNewestFirst(history: readonly StatusEvent[]): StatusEvent[] {
  return [...history].sort((a, b) =>
    a.recorded_at === b.recorded_at ? 0 : a.recorded_at < b.recorded_at ? 1 : -1,
  );
}

/** "Applied → Interview" for corrections; bare label for the creation event. */
export function statusEventLabel(event: StatusEvent): string {
  if (event.from_status === null || event.from_status === event.to_status) {
    return statusLabel(event.to_status);
  }
  return `${statusLabel(event.from_status)} → ${statusLabel(event.to_status)}`;
}

// --- Status transitions (ADR 0010) ---------------------------------------------

/**
 * Statuses the tracker offers from the current one. preparing → applied is the
 * FIRST submission (explicit owner confirmation); submitted statuses correct
 * among themselves and never regress to preparing. The server remains the
 * authority — invalid transitions answer invalid_transition.
 */
export function transitionOptions(current: ApplicationStatus): ApplicationStatus[] {
  if (current === "preparing") return ["applied"];
  return SUBMITTED_STATUSES.filter((status) => status !== current);
}

/** True only for the first submission, which requires explicit confirmation. */
export function isFirstSubmission(
  from: ApplicationStatus,
  to: ApplicationStatus,
): boolean {
  return from === "preparing" && to === "applied";
}

// --- List-item display labels ---------------------------------------------------

export interface ItemDisplay {
  title: string;
  employer: string | null;
  linked: boolean;
}

/**
 * Row label taken directly from the list projection's current_title /
 * current_employer. Fallback records (unlinked, withheld, missing) are labeled
 * by their private application ID. No other data source is consulted, so an
 * unlinked card can never display previous provider data.
 */
export function itemDisplay(item: ApplicationListItem): ItemDisplay {
  if (item.current_title) {
    return { title: item.current_title, employer: item.current_employer, linked: true };
  }
  return { title: `Application #${item.id}`, employer: null, linked: false };
}

/** Short attention pill for non-resolved identity states; null when resolved. */
export function identityPill(state: TargetIdentityState): string | null {
  switch (state) {
    case "resolved":
      return null;
    case "unlinked":
      return "No linked listing";
    case "stale":
      return "Listing changed";
    case "ambiguous":
      return "Needs attention";
    case "unavailable":
      return "Withheld";
    case "missing":
      return "Listing missing";
    case "conflict":
      return "Choose record explicitly";
  }
}

// --- Role-context token humanizing (read projection strings) ---------------------

export function humanizeToken(value: string | null): string | null {
  if (!value) return null;
  const spaced = value.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function workModeText(value: string | null): string | null {
  switch (value) {
    case null:
      return null;
    case "remote":
      return "Remote";
    case "hybrid":
      return "Hybrid";
    case "onsite":
      return "Onsite";
    default:
      return humanizeToken(value);
  }
}

export function eligibilityText(value: string | null): string | null {
  switch (value) {
    case null:
      return null;
    case "eligible":
      return "Denmark-eligible";
    case "ineligible":
      return "Not Denmark-eligible";
    case "unknown":
      return "Denmark eligibility unverified";
    default:
      return humanizeToken(value);
  }
}

export function availabilityText(value: string | null): string | null {
  switch (value) {
    case null:
      return null;
    case "active":
    case "verified_active":
    case "observed":
      return "Available";
    default:
      return humanizeToken(value);
  }
}

// --- Missingness ------------------------------------------------------------------

/** Blank means missing (ADR 0010): null, empty or whitespace-only text. */
export function hasText(value: string | null | undefined): value is string {
  return typeof value === "string" && value.trim() !== "";
}

// --- Synced draft field ------------------------------------------------------------

/**
 * Local editable draft of a nullable string prop. Adopts a new prop value only
 * while the field is clean (local text still equals the previous prop); an
 * unsent edit is never clobbered, so notes and reminder edits survive a
 * stale-revision rejection and stay recoverable. Uses the React "adjust state
 * during render" pattern.
 */
export function useSyncedDraft(
  propValue: string | null,
): readonly [string, (next: string) => void] {
  const [draft, setDraft] = useState(propValue ?? "");
  const [lastProp, setLastProp] = useState(propValue);
  if (propValue !== lastProp) {
    setLastProp(propValue);
    if (draft === (lastProp ?? "")) setDraft(propValue ?? "");
  }
  return [draft, setDraft] as const;
}

// --- Local icons (the shared Icon set has no trash/calendar/document/lock) --------

interface LocalIconProps {
  size?: number;
  className?: string;
}

function localIconProps({ size = 16, className }: LocalIconProps) {
  return {
    viewBox: "0 0 24 24",
    width: size,
    height: size,
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 2,
    strokeLinecap: "round",
    strokeLinejoin: "round",
    "aria-hidden": true,
    className,
  } as const;
}

export function TrashIcon(props: LocalIconProps) {
  return (
    <svg {...localIconProps(props)}>
      <path d="M4 7 H20" />
      <path d="M9 7 V5 a1 1 0 0 1 1-1 h4 a1 1 0 0 1 1 1 v2" />
      <path d="M6 7 L7 20 a1 1 0 0 0 1 1 h8 a1 1 0 0 0 1-1 L18 7" />
      <path d="M10 11 V17 M14 11 V17" />
    </svg>
  );
}

export function CalendarIcon(props: LocalIconProps) {
  return (
    <svg {...localIconProps(props)}>
      <rect x="3" y="5" width="18" height="16" rx="2" />
      <path d="M3 10 H21 M8 3 V7 M16 3 V7" />
    </svg>
  );
}

export function DocIcon(props: LocalIconProps) {
  return (
    <svg {...localIconProps(props)}>
      <path d="M6 2 H14 L20 8 V20 a1 1 0 0 1-1 1 H6 a1 1 0 0 1-1-1 V3 a1 1 0 0 1 1-1 Z" />
      <path d="M14 2 V8 H20" />
      <path d="M9 13 H16 M9 17 H16" />
    </svg>
  );
}

export function LockIcon(props: LocalIconProps) {
  return (
    <svg {...localIconProps(props)}>
      <rect x="4" y="10" width="16" height="11" rx="2" />
      <path d="M8 10 V7 a4 4 0 0 1 8 0 v3" />
    </svg>
  );
}

// --- Accessible confirmation dialog ------------------------------------------------

export interface ConfirmDialogProps {
  /** Dialog heading (also the accessible name). */
  title: string;
  /** Consequence warning body (also the accessible description). */
  body: ReactNode;
  confirmLabel: string;
  cancelLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
}

/**
 * Accessible destructive-action confirmation. role="alertdialog" with the
 * consequence warning as its description; focus moves to the safe (cancel)
 * action on open, Tab cycles inside the dialog, Escape cancels, and focus
 * returns to the invoking control on close.
 */
export function ConfirmDialog({
  title,
  body,
  confirmLabel,
  cancelLabel,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const titleId = useId();
  const bodyId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  // Parents pass inline callbacks; keep the latest in a ref so the focus
  // management effect runs exactly once per dialog open (mount/unmount).
  const onCancelRef = useRef(onCancel);
  useEffect(() => {
    onCancelRef.current = onCancel;
  });

  useEffect(() => {
    const previouslyFocused = document.activeElement as HTMLElement | null;
    cancelRef.current?.focus();

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        onCancelRef.current();
        return;
      }
      if (event.key === "Tab" && dialogRef.current) {
        const buttons = Array.from(dialogRef.current.querySelectorAll("button"));
        if (buttons.length === 0) return;
        const first = buttons[0];
        const last = buttons[buttons.length - 1];
        const active = document.activeElement;
        if (event.shiftKey && active === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && active === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("keydown", onKeyDown, true);
      previouslyFocused?.focus?.();
    };
  }, []);

  return (
    <div className="rr-pipeline-dialog-overlay" onClick={onCancel}>
      <div
        ref={dialogRef}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={bodyId}
        className="rr-pipeline-dialog"
        onClick={(event) => event.stopPropagation()}
      >
        <h3 id={titleId} className="rr-pipeline-dialog-title">
          {title}
        </h3>
        <div id={bodyId} className="rr-pipeline-dialog-body">
          {body}
        </div>
        <div className="rr-pipeline-dialog-actions">
          <button
            type="button"
            ref={cancelRef}
            className="rr-pipeline-button"
            onClick={onCancel}
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            className="rr-pipeline-button rr-pipeline-button-danger"
            onClick={onConfirm}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
