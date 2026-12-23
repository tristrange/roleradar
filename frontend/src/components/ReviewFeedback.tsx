import type { ReviewFx } from "../reviewActions";

/**
 * The single app-level review feedback slot. Detail presentations render
 * their own inline feedback; Focus passes this slot into its dialog so Undo
 * and errors never have two simultaneously reachable owners.
 */
export function ReviewFeedback({
  reviewFx,
  className = "",
}: {
  reviewFx: ReviewFx;
  className?: string;
}) {
  if (!reviewFx.error && !reviewFx.undo) return null;
  return (
    <div className={`rr-review-feedback ${className}`.trim()}>
      {reviewFx.error && (
        <div className="undo-bar rr-review-feedback-error" role="alert">
          <span>{reviewFx.error}</span>
          <button type="button" className="tab" onClick={reviewFx.clearError}>
            Dismiss
          </button>
        </div>
      )}
      {reviewFx.undo && (
        <div className="undo-bar rr-review-feedback-undo">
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
    </div>
  );
}
