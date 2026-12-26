import { useEffect, useMemo, useRef, useState } from "react";
import { formatDateTime } from "../../format";
import type { HandoffProps, OccurrenceAttribution } from "../contracts";
import { permittedApplyUrl, safeListingUrl, urlHost } from "./links";
import { availabilityText, humanizeToken, identityStateText, statusText } from "./labels";

/**
 * M07B task 11 — employer handoff (review-before-apply and return
 * confirmation).
 *
 * Consumes `application.role_context` (read projection, never persisted), the
 * explicit missing-document acknowledgements and `onConfirmSubmit`. The
 * contract rules implemented here:
 *
 * - External navigation is SEPARATE from recording status. The application
 *   site opens only from an explicit owner click on a validated https link
 *   (`permittedApplyUrl`); nothing navigates on render, and opening the site
 *   never marks anything applied. Recording happens only through the
 *   accessible confirmation dialog, which calls `onConfirmSubmit` once per
 *   explicit confirmation (repeated clicks are guarded; a surfaced error
 *   re-enables retry).
 * - A real `apply_url` is used only with current valid evidence: the identity
 *   must be `resolved` with a fresh server-issued basis (never interpreted or
 *   constructed here) and a non-null role context. Original listing links and
 *   application links are rendered as distinct, separately labeled facts
 *   across all occurrences; when several distinct application links exist the
 *   owner explicitly chooses one. Missing or unusable links are stated
 *   honestly, and recording remains possible for manual off-platform
 *   applications.
 * - First submission requires explicit acknowledgment of each missing
 *   document (blank cv_text/letter_text means missing). This component never
 *   performs submitted-status corrections: once the application is no longer
 *   `preparing` it renders a read-only notice and no record action.
 * - Changed, closed, stale or unlinked targets are surfaced honestly via the
 *   identity state/reason and availability fields; the record action is
 *   disabled when the basis is not fresh. The workspace controller must
 *   re-validate the target before transitioning (a basis cannot detect
 *   changes that happened before it was issued).
 * - Private notes are never rendered here, and no state is written to browser
 *   storage — an interrupted session simply re-reads the server record.
 */

interface ApplyOption {
  url: string;
  sourceName: string;
}

function OccurrenceLinks({
  occurrence,
  applyOptions,
  selectedUrl,
  onSelectUrl,
  showApplyChoice,
}: {
  occurrence: OccurrenceAttribution;
  applyOptions: ApplyOption[];
  selectedUrl: string | null;
  onSelectUrl: (url: string) => void;
  showApplyChoice: boolean;
}) {
  const listing = safeListingUrl(occurrence.listing_url);
  const apply = permittedApplyUrl(occurrence.apply_url);
  return (
    <li className="rr-fit-occurrence">
      <span className="rr-fit-occurrence-source">{occurrence.source_name}</span>
      <span className="rr-fit-hint">observed {formatDateTime(occurrence.observed_at)}</span>
      <span className="rr-fit-linkrow">
        <span className="rr-fit-linklabel">Original listing:</span>{" "}
        {listing ? (
          <a href={listing} target="_blank" rel="noreferrer noopener">
            {urlHost(listing) ?? "open"}
          </a>
        ) : (
          <span className="rr-fit-hint">no listing link</span>
        )}
      </span>
      <span className="rr-fit-linkrow">
        <span className="rr-fit-linklabel">Application site:</span>{" "}
        {apply ? (
          showApplyChoice ? (
            <label className="rr-fit-radio">
              <input
                type="radio"
                name="rr-handoff-apply-url"
                value={apply}
                checked={selectedUrl === apply}
                onChange={() => onSelectUrl(apply)}
              />
              {urlHost(apply) ?? apply}
            </label>
          ) : (
            <span>{urlHost(apply) ?? apply}</span>
          )
        ) : occurrence.apply_url ? (
          <span className="rr-fit-hint">link present but not usable (unsafe protocol)</span>
        ) : (
          <span className="rr-fit-hint">no application link</span>
        )}
      </span>
      {apply && !applyOptions.some((option) => option.url === apply) && (
        <span className="rr-fit-hint">not offered (target evidence is not current)</span>
      )}
    </li>
  );
}

export function Handoff({
  application,
  missingCv,
  missingLetter,
  acknowledgements,
  onAcknowledge,
  onConfirmSubmit,
  onCancel,
  error,
}: HandoffProps) {
  const identity = application.identity;
  const roleContext = application.role_context;
  const submitted = application.status !== "preparing" || (application.draft?.frozen ?? false);
  const basisFresh = identity.state === "resolved" && identity.basis !== null;

  const applyOptions = useMemo<ApplyOption[]>(() => {
    if (!roleContext || identity.state !== "resolved") return [];
    const seen = new Set<string>();
    const options: ApplyOption[] = [];
    for (const occurrence of roleContext.occurrences) {
      const url = permittedApplyUrl(occurrence.apply_url);
      if (url && !seen.has(url)) {
        seen.add(url);
        options.push({ url, sourceName: occurrence.source_name });
      }
    }
    return options;
  }, [roleContext, identity.state, application.id]);

  const [selectedUrl, setSelectedUrl] = useState<string | null>(null);
  useEffect(() => {
    // Exactly one distinct permitted application link: pre-select it (the
    // owner still clicks explicitly to open). Several: require an explicit
    // choice. None: honest manual path.
    setSelectedUrl(applyOptions.length === 1 ? applyOptions[0].url : null);
  }, [applyOptions]);

  const [dialogOpen, setDialogOpen] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const dialogRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (dialogOpen) dialogRef.current?.focus();
  }, [dialogOpen]);

  // A surfaced error means the save failed: re-enable an explicit retry.
  useEffect(() => {
    if (error) setConfirming(false);
  }, [error]);

  // Once the record leaves `preparing` the handoff is moot: close the dialog.
  useEffect(() => {
    if (application.status !== "preparing") {
      setDialogOpen(false);
      setConfirming(false);
    }
  }, [application.status]);

  const closeDialog = (): void => {
    setDialogOpen(false);
    setConfirming(false);
    triggerRef.current?.focus();
  };

  const missingBlocks =
    (missingCv && !acknowledgements.cv) || (missingLetter && !acknowledgements.letter);
  const canOpenDialog = !submitted && basisFresh;
  const confirmDisabled = missingBlocks || confirming || !canOpenDialog;

  const confirm = (): void => {
    if (confirmDisabled || !canOpenDialog) return;
    setConfirming(true);
    onConfirmSubmit();
  };

  const availabilityWarn =
    roleContext?.availability_state && roleContext.availability_state !== "active"
      ? `Availability: ${availabilityText(roleContext.availability_state)}${
          roleContext.availability_reason
            ? ` — ${humanizeToken(roleContext.availability_reason)}`
            : ""
        }. Verify the listing is still open on the employer site.`
      : null;

  if (submitted) {
    return (
      <section className="rr-fit rr-handoff" aria-label="Review and apply">
        {error && (
          <div className="rr-fit-error" role="alert">
            {error.message}
          </div>
        )}
        <p className="rr-fit-notice" role="status">
          This application has already been submitted (status: {statusText(application.status)}).
          This handoff is read-only — status corrections happen in the application tracker.
        </p>
        {roleContext && (
          <p className="rr-fit-hint">
            {roleContext.title ?? "Title not available"}
            {roleContext.employer_label ? ` · ${roleContext.employer_label}` : ""}
          </p>
        )}
        <div className="rr-fit-actions">
          <button type="button" className="rr-fit-button" onClick={onCancel}>
            Back
          </button>
        </div>
      </section>
    );
  }

  return (
    <section className="rr-fit rr-handoff" aria-label="Review and apply">
      {error && (
        <div className="rr-fit-error" role="alert">
          {error.message}
        </div>
      )}

      <section className="rr-fit-panel" aria-labelledby="rr-handoff-review-heading">
        <h2 id="rr-handoff-review-heading" className="rr-fit-heading">
          Review before you apply
        </h2>
        {roleContext ? (
          <>
            <p className="rr-fit-role-title">{roleContext.title ?? "Title not available"}</p>
            <p className="rr-fit-role-employer">
              {roleContext.employer_label ?? "Employer not shown"}
            </p>
          </>
        ) : (
          <p className="rr-fit-notice" role="status">
            Role evidence is unavailable for this record — {identityStateText(identity.state).toLowerCase()}.
            {identity.reason ? ` ${identity.reason}` : ""}
          </p>
        )}
        {availabilityWarn && <p className="rr-fit-warn">{availabilityWarn}</p>}
        {!basisFresh && (
          <p className="rr-fit-warn" role="status">
            A fresh target confirmation is required before recording
            {identity.reason ? `: ${identity.reason}` : "."} Refresh the role evidence and
            re-confirm.
          </p>
        )}
        <ul className="rr-fit-factlist">
          <li>CV: {missingCv ? "missing" : "attached"}</li>
          <li>Cover letter: {missingLetter ? "missing" : "attached"}</li>
        </ul>
        {missingCv && (
          <label className="rr-fit-check">
            <input
              type="checkbox"
              checked={acknowledgements.cv}
              onChange={(event) => onAcknowledge("cv", event.target.checked)}
            />
            I am applying without a CV.
          </label>
        )}
        {missingLetter && (
          <label className="rr-fit-check">
            <input
              type="checkbox"
              checked={acknowledgements.letter}
              onChange={(event) => onAcknowledge("letter", event.target.checked)}
            />
            I am applying without a cover letter.
          </label>
        )}
      </section>

      <section className="rr-fit-panel" aria-labelledby="rr-handoff-links-heading">
        <h2 id="rr-handoff-links-heading" className="rr-fit-heading">
          Application links
        </h2>
        <p className="rr-fit-hint">
          Original listing links open the job posting; application site links open the
          employer&apos;s application page. They are different pages and are never
          confused.
        </p>
        {!roleContext || roleContext.occurrences.length === 0 ? (
          <p className="rr-fit-hint">No source occurrences are currently visible.</p>
        ) : (
          <ul className="rr-fit-occurrences">
            {roleContext.occurrences.map((occurrence, index) => (
              <OccurrenceLinks
                key={`${occurrence.source_key}-${index}`}
                occurrence={occurrence}
                applyOptions={applyOptions}
                selectedUrl={selectedUrl}
                onSelectUrl={setSelectedUrl}
                showApplyChoice={applyOptions.length > 1}
              />
            ))}
          </ul>
        )}
        {applyOptions.length === 0 && (
          <p className="rr-fit-notice" role="status">
            No usable application link is available. You can apply through an original
            listing or the employer&apos;s site manually, then record the submission here.
          </p>
        )}
      </section>

      <div className="rr-fit-actions">
        {selectedUrl && (
          <a
            className="rr-fit-primary"
            href={selectedUrl}
            target="_blank"
            rel="noreferrer noopener"
          >
            Open application site
          </a>
        )}
        <button
          ref={triggerRef}
          type="button"
          className="rr-fit-button"
          onClick={() => setDialogOpen(true)}
          disabled={!canOpenDialog}
        >
          I have submitted — record application
        </button>
        <button type="button" className="rr-fit-button" onClick={onCancel}>
          Cancel
        </button>
      </div>
      <p className="rr-fit-hint">
        Opening the employer site in a new tab never records anything. Recording happens
        only when you confirm in the dialog. Nothing is uploaded or auto-submitted.
      </p>

      {dialogOpen && (
        <div className="rr-fit-dialog-backdrop">
          <div
            ref={dialogRef}
            className="rr-fit-dialog"
            role="dialog"
            aria-modal="true"
            aria-labelledby="rr-handoff-dialog-title"
            aria-describedby="rr-handoff-dialog-desc"
            tabIndex={-1}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.stopPropagation();
                closeDialog();
              }
            }}
          >
            <h2 id="rr-handoff-dialog-title" className="rr-fit-heading">
              Record this application?
            </h2>
            <p id="rr-handoff-dialog-desc" className="rr-fit-hint">
              This marks the application as <strong>applied</strong> with the current
              documents. Nothing is sent to the employer — the submission happened on their
              site. Later status corrections happen in the application tracker.
            </p>
            {missingBlocks && (
              <p className="rr-fit-warn" role="alert">
                Acknowledge the missing document{missingCv && missingLetter ? "s" : ""} above
                before recording.
              </p>
            )}
            <div className="rr-fit-actions">
              <button
                type="button"
                className="rr-fit-primary"
                onClick={confirm}
                disabled={confirmDisabled}
              >
                {confirming ? "Recording…" : "Yes, record as applied"}
              </button>
              <button type="button" className="rr-fit-button" onClick={closeDialog}>
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
