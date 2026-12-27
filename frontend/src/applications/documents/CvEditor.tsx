import { useMemo, useState } from "react";
import type {
  CvEditorProps,
  FactOverride,
  ProfileFactSnapshot,
} from "../contracts";
import { MAX_TEXT } from "../contracts";
import {
  buildCvText,
  effectiveLine,
  exceedsTextLimit,
  formatFactDates,
  resolvedFacts,
} from "./drafting";
import type { ResolvedFact } from "./drafting";

/**
 * M07B task 10 — CV tailoring editor (slot component, bound by task 12/14).
 *
 * The editor works ONLY from the draft's evidence snapshot: every row is a
 * captured owner-authored fact with its stable fact_id. The owner can
 * include/exclude facts, compare the original snapshot wording with the
 * proposed wording, edit the proposed line, inspect the full supporting
 * record, and reorder the selection. Every mutation is emitted as an explicit
 * `DraftChangeEvent`; this component never persists anything itself and never
 * reads the live profile, catalog titles, employers or URLs.
 *
 * `cv_text` is materialized only on a deliberate action: "Accept proposal"
 * emits the deterministic `buildCvText` output, or the owner types directly
 * into the saved-text area. When saved text already differs from the
 * proposal, the accept action is relabeled as an explicit replace so manual
 * edits are never silently overwritten.
 */

function factKindLabel(kind: ProfileFactSnapshot["kind"]): string {
  return kind === "experience" ? "Experience" : kind === "education" ? "Education" : "Skill";
}

function factTitle(fact: ProfileFactSnapshot): string {
  if (fact.kind === "experience") {
    return [fact.role, fact.organization].filter(Boolean).join(", ") || "Untitled experience";
  }
  if (fact.kind === "education") {
    return (
      [fact.credential, fact.institution].filter(Boolean).join(", ") || "Untitled education"
    );
  }
  return fact.skill ?? "Untitled skill";
}

/** The full owner-authored supporting record for one captured fact. */
function SupportingRecord({ fact }: { fact: ProfileFactSnapshot }) {
  const rows: Array<[string, string]> = [];
  const push = (label: string, value: string | null) => {
    if (value !== null && value.trim() !== "") rows.push([label, value]);
  };
  push("Role", fact.role);
  push("Organization", fact.organization);
  push("Institution", fact.institution);
  push("Credential", fact.credential);
  push("Start date", fact.start_date);
  if (fact.end_date !== null) push("End date", fact.end_date);
  else if (fact.start_date !== null) rows.push(["End date", "present (ongoing)"]);
  push("Skills", fact.skills.length > 0 ? fact.skills.join(", ") : null);
  push("CV line (captured)", fact.cv_line);
  push("Evidence", fact.evidence);
  push("Note", fact.note);
  push("Skill", fact.skill);
  return (
    <dl className="rr-doc-record">
      {rows.map(([label, value]) => (
        <div key={label} className="rr-doc-record-row">
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
      {rows.length === 0 && <p className="rr-doc-muted">No recorded content for this fact.</p>}
    </dl>
  );
}

export function CvEditor({ draft, disabled, onChange, onPreview }: CvEditorProps) {
  const readOnly = disabled || draft.frozen;
  const facts = useMemo(() => resolvedFacts(draft), [draft]);
  const rows = useMemo(
    () =>
      facts.map((resolved, index) => ({
        resolved,
        showDivider: index > 0 && facts[index - 1].selected && !resolved.selected,
      })),
    [facts],
  );
  const proposal = useMemo(() => buildCvText(draft), [draft]);
  const proposalOverLimit = exceedsTextLimit(proposal);

  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editValue, setEditValue] = useState("");

  const savedText = draft.cv_text ?? "";
  const savedOverLimit = exceedsTextLimit(savedText);
  const savedDiffers =
    draft.cv_text !== null && draft.cv_text.trim() !== "" && draft.cv_text !== proposal;

  const emitOverride = (factId: string, override: FactOverride) =>
    onChange({ kind: "override", fact_id: factId, override });

  const toggleIncluded = (resolved: ResolvedFact) => {
    if (readOnly) return;
    const nextIncluded = !resolved.included;
    if (nextIncluded && !resolved.selected) {
      onChange({
        kind: "selected_order",
        value: [...draft.selected_order, resolved.fact.fact_id],
      });
    }
    emitOverride(resolved.fact.fact_id, {
      included: nextIncluded,
      cv_line: resolved.override?.cv_line ?? null,
      evidence: resolved.override?.evidence ?? null,
    });
  };

  const move = (factId: string, direction: -1 | 1) => {
    if (readOnly) return;
    const order = draft.selected_order;
    const index = order.indexOf(factId);
    const swapWith = index + direction;
    if (index < 0 || swapWith < 0 || swapWith >= order.length) return;
    const next = [...order];
    const held = next[index];
    next[index] = next[swapWith];
    next[swapWith] = held;
    onChange({ kind: "selected_order", value: next });
  };

  const startEdit = (resolved: ResolvedFact) => {
    setEditingId(resolved.fact.fact_id);
    setEditValue(effectiveLine(resolved.fact, resolved.override) ?? "");
    setExpandedId(null);
  };

  const saveEdit = (resolved: ResolvedFact) => {
    if (readOnly) return;
    emitOverride(resolved.fact.fact_id, {
      included: resolved.override?.included ?? resolved.included,
      // Exact textarea content: "" is a deliberate blank, null reverts.
      cv_line: editValue,
      evidence: resolved.override?.evidence ?? null,
    });
    setEditingId(null);
  };

  const resetLine = (resolved: ResolvedFact) => {
    if (readOnly) return;
    emitOverride(resolved.fact.fact_id, {
      included: resolved.override?.included ?? resolved.included,
      cv_line: null,
      evidence: resolved.override?.evidence ?? null,
    });
    setEditingId(null);
    setEditValue("");
  };

  const acceptProposal = () => {
    if (readOnly || proposal === "" || proposalOverLimit) return;
    onChange({ kind: "cv_text", value: proposal });
  };

  return (
    <section className="rr-doc-editor" aria-label="CV tailoring">
      <header className="rr-doc-editor-header">
        <div>
          <h2 className="rr-doc-title">Tailor your CV</h2>
          <p className="rr-doc-muted">
            Compare the captured wording with your proposed text. Tick a fact to include
            it, edit the wording, or reorder the selection. Nothing is saved until you
            accept the proposal or write the text yourself.
          </p>
        </div>
        <button type="button" className="rr-doc-button" onClick={onPreview}>
          Preview CV
        </button>
      </header>

      {draft.snapshot === null && (
        <p className="rr-doc-notice" role="note">
          No profile evidence has been captured for this draft yet. You can still write
          the CV text directly below, or capture facts from your career profile in the
          role-fit step first.
        </p>
      )}

      {draft.snapshot !== null && facts.length === 0 && (
        <p className="rr-doc-notice" role="note">
          The captured snapshot contains no facts. Write the CV text directly below.
        </p>
      )}

      <div className="rr-doc-columns">
        <div className="rr-doc-fact-column">
          <ul className="rr-doc-fact-list">
            {rows.map(({ resolved, showDivider }) => {
              const { fact } = resolved;
              const title = factTitle(fact);
              const dates = formatFactDates(fact.start_date, fact.end_date);
              const originalLine = fact.cv_line;
              const proposedLine = effectiveLine(fact, resolved.override);
              const overrideActive =
                resolved.override !== null &&
                resolved.override.cv_line !== null &&
                resolved.override.cv_line !== undefined;
              const showComparison =
                overrideActive &&
                originalLine !== null &&
                originalLine.trim() !== "" &&
                proposedLine !== null &&
                proposedLine.trim() !== originalLine.trim();
              const orderIndex = draft.selected_order.indexOf(fact.fact_id);
              return (
                <li key={fact.fact_id} className="rr-doc-fact-item">
                  {showDivider && (
                    <p className="rr-doc-divider" role="separator">
                      Captured facts not selected for this CV
                    </p>
                  )}
                  <div className="rr-doc-fact-card">
                    <div className="rr-doc-fact-head">
                      <label className="rr-doc-check">
                        <input
                          type="checkbox"
                          checked={resolved.included}
                          disabled={readOnly}
                          onChange={() => toggleIncluded(resolved)}
                          aria-label={`Include ${title} in the CV`}
                        />
                        <span className="rr-doc-fact-title">{title}</span>
                      </label>
                      <span className="rr-doc-kind">{factKindLabel(fact.kind)}</span>
                    </div>
                    {dates !== "" && <p className="rr-doc-dates">{dates}</p>}

                    {showComparison ? (
                      <>
                        <p className="rr-doc-original">
                          <span className="rr-doc-label">Original: </span>
                          <s>{originalLine}</s>
                        </p>
                        <p className="rr-doc-proposed">
                          <span className="rr-doc-label">Proposed: </span>
                          {proposedLine}
                        </p>
                      </>
                    ) : (
                      proposedLine !== null &&
                      proposedLine.trim() !== "" && (
                        <p className="rr-doc-line">{proposedLine}</p>
                      )
                    )}

                    <div className="rr-doc-fact-actions">
                      <button
                        type="button"
                        className="rr-doc-button rr-doc-button-quiet"
                        onClick={() =>
                          setExpandedId(expandedId === fact.fact_id ? null : fact.fact_id)
                        }
                        aria-expanded={expandedId === fact.fact_id}
                      >
                        {expandedId === fact.fact_id ? "Hide record" : "Evidence"}
                      </button>
                      <button
                        type="button"
                        className="rr-doc-button rr-doc-button-quiet"
                        onClick={() =>
                          editingId === fact.fact_id ? setEditingId(null) : startEdit(resolved)
                        }
                        disabled={readOnly}
                        aria-expanded={editingId === fact.fact_id}
                      >
                        {editingId === fact.fact_id ? "Cancel edit" : "Edit"}
                      </button>
                      {resolved.selected && (
                        <span className="rr-doc-order">
                          <button
                            type="button"
                            className="rr-doc-button rr-doc-button-quiet"
                            onClick={() => move(fact.fact_id, -1)}
                            disabled={readOnly || orderIndex <= 0}
                            aria-label={`Move ${title} up`}
                          >
                            Up
                          </button>
                          <button
                            type="button"
                            className="rr-doc-button rr-doc-button-quiet"
                            onClick={() => move(fact.fact_id, 1)}
                            disabled={
                              readOnly || orderIndex >= draft.selected_order.length - 1
                            }
                            aria-label={`Move ${title} down`}
                          >
                            Down
                          </button>
                        </span>
                      )}
                    </div>

                    {expandedId === fact.fact_id && (
                      <div className="rr-doc-record-panel">
                        <p className="rr-doc-muted">
                          Full supporting record captured from profile revision{" "}
                          {draft.snapshot?.profile_revision ?? "?"} — owner-authored content
                          only.
                        </p>
                        <SupportingRecord fact={fact} />
                      </div>
                    )}

                    {editingId === fact.fact_id && (
                      <div className="rr-doc-edit-panel">
                        <label className="rr-doc-label" htmlFor={`rr-doc-edit-${fact.fact_id}`}>
                          Proposed wording for this fact
                        </label>
                        <textarea
                          id={`rr-doc-edit-${fact.fact_id}`}
                          className="rr-doc-textarea"
                          value={editValue}
                          onChange={(event) => setEditValue(event.target.value)}
                          disabled={readOnly}
                          rows={3}
                        />
                        <div className="rr-doc-fact-actions">
                          <button
                            type="button"
                            className="rr-doc-button"
                            onClick={() => saveEdit(resolved)}
                            disabled={readOnly}
                          >
                            Save wording
                          </button>
                          <button
                            type="button"
                            className="rr-doc-button rr-doc-button-quiet"
                            onClick={() => resetLine(resolved)}
                            disabled={readOnly}
                          >
                            Use captured wording
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </div>

        <div className="rr-doc-proposal-column">
          <h3 className="rr-doc-subtitle">Proposed CV text</h3>
          <p className="rr-doc-muted">
            Deterministic proposal from the selected facts above — exact captured or
            owner-edited wording only. Nothing is invented.
          </p>
          <p className="rr-doc-muted">
            A proposal only: nothing exports from this panel. What exports is the
            saved CV text below, and only after you accept the proposal or write
            the text yourself.
          </p>
          <pre className="rr-doc-proposal-preview">
            {proposal === "" ? "Nothing selected yet." : proposal}
          </pre>
          {proposalOverLimit && (
            <p className="rr-doc-alert" role="alert">
              This proposal is {proposal.length} characters; the per-document limit is{" "}
              {MAX_TEXT}. Remove or shorten entries before accepting.
            </p>
          )}
          <button
            type="button"
            className="rr-doc-button rr-doc-button-primary"
            onClick={acceptProposal}
            disabled={readOnly || proposal === "" || proposalOverLimit}
          >
            {savedDiffers ? "Replace saved CV text with proposal" : "Accept proposal as CV text"}
          </button>
          {savedDiffers && (
            <p className="rr-doc-muted">
              Your saved CV text differs from this proposal. Replacing overwrites your
              manual edits to the saved text — this only happens when you press the
              button.
            </p>
          )}
        </div>
      </div>

      <div className="rr-doc-saved">
        <h3 className="rr-doc-subtitle">CV text saved with this application</h3>
        <p className="rr-doc-muted">
          This saved text is what the preview and the download export produce.
        </p>
        <label className="rr-doc-label" htmlFor="rr-doc-cv-text">
          {draft.snapshot === null
            ? "Write your CV text here (manual path)"
            : "Edit the saved text directly, or accept the proposal above"}
        </label>
        <textarea
          id="rr-doc-cv-text"
          className="rr-doc-textarea rr-doc-textarea-lg"
          value={savedText}
          onChange={(event) => onChange({ kind: "cv_text", value: event.target.value })}
          disabled={readOnly}
          rows={10}
          aria-label="CV text"
        />
        <p className={savedOverLimit ? "rr-doc-alert" : "rr-doc-muted"} role={savedOverLimit ? "alert" : undefined}>
          {savedText.length} / {MAX_TEXT} characters
          {savedOverLimit ? " — over the limit; shorten before saving" : ""}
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
