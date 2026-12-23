import { useId } from "react";
import type { Job, PersonalState } from "../types";
import { Icon } from "../design/Icon";

/**
 * M07A compact review controls for one retained vacancy row / the detail
 * dialog (ADR 0008).
 *
 * Copenhagen redesign (Task 04): one-tap decisions replace the old disclosure.
 * - Unreviewed rows get a one-tap **Save** plus a separate **Dismiss**.
 * - Saved rows get a clear **Remove from saved** (via the existing unreviewed
 *   transition) — never a direct saved→dismissed conversion.
 * - Dismissed rows get **Restore** (via the unreviewed transition).
 * - Conflicts stay explicit: **Restore both decisions** clears all contributing
 *   decisions for the group; no generic bookmark clears a conflict.
 * - Missing action basis means no write: the component renders nothing.
 *
 * The primary action button keeps the `.review-toggle` class as the stable
 * focusable control that DiscoveryView and JobDetail query for focus
 * restoration after a mutation reconciles. All controls are native buttons
 * with ~44px targets and row-context accessible names; no hover reliance.
 * `useId()` keeps any ID attribute unique when two instances of one job are
 * visible (e.g. row + detail dialog).
 */
export function ReviewActions({
  job,
  pending,
  onAct,
  variant = "row",
}: {
  job: Pick<Job, "id" | "title" | "employer_label" | "personal_state" | "action_basis">;
  pending: boolean;
  onAct: (state: "saved" | "dismissed" | "unreviewed") => void;
  variant?: "row" | "detail";
}) {
  const uniqueId = useId();
  const state: PersonalState | null = job.personal_state ?? null;
  const basis = job.action_basis;
  const rowLabel = job.title ?? `vacancy #${job.id}`;
  // Not a review target (e.g. content-free handle managed through Review).
  // Missing basis means no write — render nothing.
  if (!basis) return null;

  const isUnreviewed = state === "unreviewed" || state === null;
  const groupId = `review-group-${job.id}-${uniqueId}`;

  // Primary action per state. Saved/dismissed/conflict all clear through the
  // existing "unreviewed" transition — never a direct state-to-state conversion.
  const primary: { text: string; ariaLabel: string; next: "saved" | "dismissed" | "unreviewed" } =
    isUnreviewed
      ? { text: "Save", ariaLabel: `Save ${rowLabel}`, next: "saved" }
      : state === "saved"
        ? { text: "Remove from saved", ariaLabel: `Remove ${rowLabel} from saved`, next: "unreviewed" }
        : state === "dismissed"
          ? { text: "Restore", ariaLabel: `Restore ${rowLabel}`, next: "unreviewed" }
          : {
              text: "Restore both decisions",
              ariaLabel: `Restore both decisions for ${rowLabel}`,
              next: "unreviewed",
            };

  return (
    <div
      className={`review-actions review-actions-${variant} rr-card-review`}
      role="group"
      aria-label={`Review actions for ${rowLabel}`}
      id={groupId}
    >
      {state === "saved" && (
        <span className="badge badge-ok review-state-label">Saved</span>
      )}
      {state === "conflict" && (
        <span className="badge badge-warn review-state-label">Needs review</span>
      )}
      <button
        type="button"
        className="review-toggle rr-card-action-primary"
        aria-label={primary.ariaLabel}
        title={primary.ariaLabel}
        disabled={pending}
        onClick={() => onAct(primary.next)}
      >
        <Icon name={isUnreviewed || state === "saved" ? "bookmark" : "undo"} size={18} />
        <span className="rr-card-action-label">{primary.text}</span>
      </button>
      {isUnreviewed && (
        <button
          type="button"
          className="review-btn review-btn-danger rr-card-action-secondary"
          aria-label={`Dismiss ${rowLabel}`}
          disabled={pending}
          onClick={() => onAct("dismissed")}
        >
          Dismiss
        </button>
      )}
      {variant === "detail" && (
        <p className="review-hint">
          {isUnreviewed
            ? "Save keeps this vacancy in Browse and For You and collects it in Review. Dismiss hides it from discovery (Review → Dismissed → Restore recovers it)."
            : state === "conflict"
              ? "Restore both decisions clears all contributing decisions for this group. It does not reopen a vacancy."
              : "Restore clears the personal decision. It does not reopen a vacancy. To change one decision into the other, restore first."}
        </p>
      )}
    </div>
  );
}
