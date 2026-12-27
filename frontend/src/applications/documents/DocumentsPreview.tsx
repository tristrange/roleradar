import { useEffect, useRef } from "react";
import type { DocumentsPreviewProps } from "../contracts";
import { documentText } from "./drafting";

/**
 * M07B task 10 — shared document preview (slot component, bound by task 12/14).
 *
 * Renders exactly the same plain text that `renderDocumentHtml` exports:
 * `documentText(draft, kind)` — the saved `cv_text` / `letter_text`, never a
 * re-derivation from the snapshot or the live profile. React text rendering
 * escapes all markup, so hostile content cannot execute here.
 *
 * - A missing (null/blank) document is shown as missing; the download action
 *   is disabled rather than regenerating content.
 * - A frozen (submitted) draft is labeled as a read-only submitted copy.
 * - Keyboard: Escape closes; focus moves to the Close button on mount.
 */
export function DocumentsPreview({
  draft,
  kind,
  onDownload,
  onClose,
}: DocumentsPreviewProps) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const text = documentText(draft, kind);
  const title = kind === "cv" ? "CV preview" : "Letter preview";
  const documentLabel = kind === "cv" ? "CV" : "cover letter";

  useEffect(() => {
    closeRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <div className="rr-doc-preview-overlay">
      <div
        className="rr-doc-preview-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <header className="rr-doc-editor-header">
          <div>
            <h2 className="rr-doc-title">{title}</h2>
            {draft.frozen && (
              <p className="rr-doc-submitted" role="note">
                Submitted copy — read-only. This is the exact text sent with the
                application.
              </p>
            )}
          </div>
          <button
            type="button"
            className="rr-doc-button"
            onClick={onClose}
            ref={closeRef}
            aria-label="Close preview"
          >
            Close
          </button>
        </header>

        {text === null ? (
          <div className="rr-doc-missing" role="note">
            <p>No {documentLabel} text is saved for this application.</p>
            <p className="rr-doc-muted">
              Nothing is downloaded for a missing document. Add the {documentLabel} text
              in its editor step first
              {draft.frozen ? "" : ", or acknowledge the missing document at submission"}.
            </p>
          </div>
        ) : (
          <>
            {/* Task 15 correction — say plainly what this sheet is: the exact
                text that downloads and prints, not a re-derivation. */}
            <p className="rr-doc-export-label">
              <strong>Export preview</strong>
              <span>
                This is the exact saved text that the download and print export
                produce — plain text, no styling added here.
              </span>
            </p>
            <div className="rr-doc-preview-paper">
              <div className="rr-doc-preview-text" data-testid="rr-doc-preview-text">
                {text}
              </div>
            </div>
          </>
        )}

        <footer className="rr-doc-preview-actions">
          <button
            type="button"
            className="rr-doc-button rr-doc-button-primary"
            onClick={() => onDownload(kind)}
            disabled={text === null}
          >
            Download HTML
          </button>
          <button type="button" className="rr-doc-button" onClick={onClose}>
            Close
          </button>
        </footer>
      </div>
    </div>
  );
}
