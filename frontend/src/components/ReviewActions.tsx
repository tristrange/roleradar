import { useRef, useState } from "react";
import type { Job, PersonalState } from "../types";

/**
 * M07A compact review controls for one retained vacancy row / the detail
 * dialog. One "Review actions" button next to the title opens a simple
 * disclosure (native button + aria-expanded + aria-controls) with Save and
 * Dismiss for unreviewed vacancies, or Restore for an already-decided one.
 * A short Saved label marks saved rows. Controls are native buttons with
 * ~44px targets and row-context accessible names; no hover reliance.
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
  const [open, setOpen] = useState(false);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const state: PersonalState | null = job.personal_state ?? null;
  const basis = job.action_basis;
  const rowLabel = job.title ?? `vacancy #${job.id}`;
  // Not a review target (e.g. content-free handle managed through Review).
  if (!basis) return null;
  const act = (next: "saved" | "dismissed" | "unreviewed") => {
    // In the detail dialog, collapsing the disclosure unmounts the focused
    // action button; move focus to the surviving toggle first so it stays
    // inside the dialog (and its focus trap) across closure and refetch.
    if (variant === "detail" && open) {
      const active = document.activeElement;
      if (active instanceof HTMLElement && active.closest(".review-panel")) {
        toggleRef.current?.focus();
      }
    }
    onAct(next);
    setOpen(false);
  };

  // The panel is a SIBLING of the .review-actions box (both children of the
  // wrapping row container), so its flex-basis:100% resolves against the row
  // width — never against its own content (no horizontal overflow at 320px).
  return (
    <>
    <div className={`review-actions review-actions-${variant}`}>
      {state === "saved" && !open && variant !== "detail" && (
        <span className="badge badge-ok review-state-label">Saved</span>
      )}
      {state === "conflict" && variant !== "detail" && (
        <span className="badge badge-warn review-state-label">Needs review</span>
      )}
      <button
        type="button"
        ref={toggleRef}
        className="review-toggle"
        aria-expanded={open}
        aria-controls={`review-panel-${job.id}`}
        aria-label={`Review actions for ${rowLabel}`}
        disabled={pending}
        onClick={() => setOpen((o) => !o)}
      >
        Review actions
      </button>
    </div>
    {open && (
        <div className="review-panel" id={`review-panel-${job.id}`} role="group" aria-label={`Review actions for ${rowLabel}`}>
          {state === "unreviewed" || state === null ? (
            <>
              <button type="button" className="review-btn" disabled={pending} onClick={() => act("saved")}>
                Save
              </button>
              <button type="button" className="review-btn review-btn-danger" disabled={pending} onClick={() => act("dismissed")}>
                Dismiss
              </button>
            </>
          ) : (
            <button type="button" className="review-btn" disabled={pending} onClick={() => act("unreviewed")}>
              {state === "conflict" ? "Restore both decisions" : "Restore"}
            </button>
          )}
          <p className="review-hint">
            {state === "unreviewed" || state === null
              ? "Save keeps this vacancy in Browse and For You and collects it in Review. Dismiss hides it from discovery (Review → Dismissed → Restore recovers it)."
              : "Restore clears the personal decision. It does not reopen a vacancy. To change one decision into the other, restore first."}
          </p>
        </div>
      )}
    </>
  );
}
