import { useState } from "react";
import type { LetterEditorProps } from "../contracts";
import { MAX_TEXT } from "../contracts";
import { buildLetterScaffold, exceedsTextLimit } from "./drafting";

/**
 * M07B task 10 — cover letter editor (slot component, bound by task 12/14).
 *
 * The letter is owner-written text: the editor emits `letter_text` change
 * events as the owner types and never persists anything itself. A
 * deterministic scaffold (`buildLetterScaffold`) is available on deliberate
 * request only — it is grounded in the draft's selected snapshot material and
 * is presented as an editable starting point, not as an AI-generated claim.
 * The salutation is owner-entered (or the generic greeting) and is never
 * saved separately.
 *
 * Stale handling: when the selection changed after the letter was last saved
 * (`stale`), the existing text — including manual edits — is preserved
 * untouched. Only an explicit owner action resolves the warning:
 *  - "Keep current letter" calls `onResolveStale(true)`; no text event is
 *    emitted (the controller resends the unchanged text).
 *  - "Regenerate from selection" emits the freshly built scaffold as a
 *    `letter_text` event and calls `onResolveStale(false)`.
 * No silent overwrites: replacing existing text is always a labeled,
 * deliberate button action.
 */
export function LetterEditor({
  draft,
  disabled,
  onChange,
  onPreview,
  stale,
  onResolveStale,
}: LetterEditorProps) {
  const readOnly = disabled || draft.frozen;
  const [salutation, setSalutation] = useState("");

  const text = draft.letter_text ?? "";
  const overLimit = exceedsTextLimit(text);
  const wordCount = text.trim() === "" ? 0 : text.trim().split(/\s+/).length;

  const scaffold = buildLetterScaffold(draft, salutation);
  const scaffoldOverLimit = exceedsTextLimit(scaffold);
  const hasSavedText = draft.letter_text !== null && draft.letter_text.trim() !== "";
  const scaffoldDiffers = hasSavedText && draft.letter_text !== scaffold;

  const emitScaffold = () => {
    if (readOnly || scaffoldOverLimit) return;
    onChange({ kind: "letter_text", value: scaffold });
  };

  const keepCurrent = () => {
    if (readOnly) return;
    onResolveStale(true);
  };

  const regenerate = () => {
    if (readOnly || scaffoldOverLimit) return;
    // Deliberate action: emit the regenerated text, then resolve the warning.
    onChange({ kind: "letter_text", value: scaffold });
    onResolveStale(false);
  };

  return (
    <section className="rr-doc-editor" aria-label="Cover letter editor">
      <header className="rr-doc-editor-header">
        <div>
          <h2 className="rr-doc-title">Cover letter</h2>
          <p className="rr-doc-muted">
            Write the letter in your own voice, or start from a deterministic scaffold
            built from your selected facts. The scaffold only recombines your captured
            wording — it is a starting point you edit, not an automated claim.
          </p>
        </div>
        <button type="button" className="rr-doc-button" onClick={onPreview}>
          Preview letter
        </button>
      </header>

      {stale && !readOnly && (
        <div className="rr-doc-stale" role="alert">
          <p>
            Your selected facts or their order changed after this letter was last saved.
            The current text is preserved below. Choose explicitly:
          </p>
          <div className="rr-doc-fact-actions">
            <button type="button" className="rr-doc-button" onClick={keepCurrent}>
              Keep current letter
            </button>
            <button
              type="button"
              className="rr-doc-button rr-doc-button-primary"
              onClick={regenerate}
              disabled={scaffoldOverLimit}
            >
              Regenerate from selection (replaces current text)
            </button>
          </div>
          {scaffoldOverLimit && (
            <p className="rr-doc-alert" role="alert">
              The regenerated scaffold would be {scaffold.length} characters; the limit is{" "}
              {MAX_TEXT}. Shorten the selection first.
            </p>
          )}
        </div>
      )}

      <div className="rr-doc-scaffold">
        <label className="rr-doc-label" htmlFor="rr-doc-salutation">
          Salutation (optional — used only when you build a scaffold)
        </label>
        <input
          id="rr-doc-salutation"
          className="rr-doc-input"
          type="text"
          value={salutation}
          onChange={(event) => setSalutation(event.target.value)}
          placeholder="Dear Hiring Team,"
          disabled={readOnly}
          maxLength={200}
        />
        <div className="rr-doc-fact-actions">
          <button
            type="button"
            className="rr-doc-button"
            onClick={emitScaffold}
            disabled={readOnly || scaffoldOverLimit}
          >
            {scaffoldDiffers
              ? "Replace current letter with scaffold"
              : "Build scaffold from selected facts"}
          </button>
        </div>
        {scaffoldDiffers && (
          <p className="rr-doc-muted">
            Building the scaffold replaces the current letter text — only when you press
            the button. Your current text stays untouched otherwise.
          </p>
        )}
        {scaffoldOverLimit && (
          <p className="rr-doc-alert" role="alert">
            The scaffold would be {scaffold.length} characters; the limit is {MAX_TEXT}.
          </p>
        )}
      </div>

      <div className="rr-doc-saved">
        <label className="rr-doc-label" htmlFor="rr-doc-letter-text">
          Letter text saved with this application
        </label>
        <p className="rr-doc-muted">
          This saved text is what the preview and the download export produce.
        </p>
        <textarea
          id="rr-doc-letter-text"
          className="rr-doc-textarea rr-doc-textarea-lg"
          value={text}
          onChange={(event) => onChange({ kind: "letter_text", value: event.target.value })}
          disabled={readOnly}
          rows={14}
          aria-label="Letter text"
        />
        <p
          className={overLimit ? "rr-doc-alert" : "rr-doc-muted"}
          role={overLimit ? "alert" : undefined}
        >
          {text.length} / {MAX_TEXT} characters · {wordCount}{" "}
          {wordCount === 1 ? "word" : "words"}
          {overLimit ? " — over the limit; shorten before saving" : ""}
        </p>
        {draft.frozen && (
          <p className="rr-doc-notice" role="note">
            This application is submitted. The saved text is the frozen submitted
            document and is read-only.
          </p>
        )}
      </div>
    </section>
  );
}
