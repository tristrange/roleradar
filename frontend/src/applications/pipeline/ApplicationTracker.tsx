/**
 * Task 08 — submitted application tracker (M07B, ADR 0010).
 *
 * Typed presentational component implementing ApplicationTrackerProps exactly
 * (../contracts). The parent (task 12 controller, wired by task 14) owns all
 * data and mutations; this component does no HTTP and no notifications.
 *
 * Behavior contract for integrators:
 * - Header and role details consume the detail projection's role_context.
 *   When role_context is null (unlinked, withheld, missing) the record is
 *   labeled by its private application ID and no previous provider data is
 *   shown — yet status corrections, history, notes and reminders keep working.
 * - Status transitions are explicit: preparing → applied is the FIRST
 *   submission and always asks through an alertdialog with the freeze
 *   consequence before onTransition("applied", true) fires. Submitted
 *   statuses correct among themselves via onTransition(to, false) and never
 *   offer a regression to preparing. The server remains the authority
 *   (invalid_transition / stale_revision surface through transitionError).
 * - Documents are read-only once the draft is frozen: onViewDocument(kind)
 *   is the only access path. Blank text means missing and is shown honestly.
 * - Notes commit on blur and the reminder on change; unsent edits are never
 *   clobbered by prop updates, so they survive a stale-revision rejection
 *   and stay recoverable. Reminders are date-only — no notifications.
 * - Delete always asks through an accessible alertdialog with a consequence
 *   warning before onDelete fires.
 * - History renders newest first with UTC dates; corrections show
 *   "from → to".
 *
 * Heading level: the tracker renders an h2 (detail within the board flow) with
 * h3 panels. Task 14 may restyle but should keep a single page h1 above it.
 */

import { useId, useState } from "react";
import type {
  ApplicationStatus,
  ApplicationTrackerProps,
  RoleContext,
  TargetIdentity,
} from "../contracts";
import { MAX_TEXT } from "../contracts";
import { formatDateTime, safeUrl } from "../../format";
import { Icon, Monogram } from "../../design";
import {
  ConfirmDialog,
  DocIcon,
  LockIcon,
  StatusPill,
  TrashIcon,
  availabilityText,
  eligibilityText,
  formatInstantDate,
  hasText,
  historyNewestFirst,
  isFirstSubmission,
  statusEventLabel,
  statusLabel,
  transitionOptions,
  useSyncedDraft,
  workModeText,
} from "./shared";

export function ApplicationTracker({
  application,
  onTransition,
  onEditNotes,
  onEditReminder,
  onDelete,
  onViewDocument,
  transitionError,
}: ApplicationTrackerProps) {
  const baseId = useId();
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);
  const [pendingSubmit, setPendingSubmit] = useState(false);
  const [notesDraft, setNotesDraft] = useSyncedDraft(application.notes);
  const [reminderDraft, setReminderDraft] = useSyncedDraft(application.reminder_date);

  const roleContext = application.role_context;
  const identity = application.identity;
  const frozen = application.draft?.frozen ?? false;
  const status = application.status;
  const options = transitionOptions(status);
  const history = historyNewestFirst(application.history);

  const title = roleContext?.title ?? `Application #${application.id}`;
  const subtitleParts =
    roleContext !== null
      ? [roleContext.employer_label, workModeText(roleContext.work_mode)].filter(
          (part): part is string => part !== null,
        )
      : [];
  const subtitle =
    subtitleParts.length > 0
      ? subtitleParts.join(" · ")
      : roleContext !== null
        ? "Role details below"
        : "Private record — no linked role details";

  const titleId = `${baseId}-title`;

  return (
    <article className="rr-pipeline-tracker" aria-labelledby={titleId}>
      <header className="rr-pipeline-tracker-header">
        <Monogram
          employerLabel={roleContext?.employer_label ?? null}
          vacancyId={application.id}
          className="rr-pipeline-monogram rr-pipeline-monogram-large"
        />
        <div className="rr-pipeline-tracker-heading-group">
          <h2 id={titleId} className="rr-pipeline-tracker-title">
            {title}
          </h2>
          <p className="rr-pipeline-tracker-subtitle">{subtitle}</p>
        </div>
        <StatusPill status={status} className="rr-pipeline-tracker-status" />
      </header>

      {identity.state === "stale" && (
        <p role="note" className="rr-pipeline-banner">
          The linked listing changed since this record was read; role details
          may be out of date. Notes and status corrections still work.
        </p>
      )}
      {identity.state === "conflict" && (
        <p role="note" className="rr-pipeline-banner">
          Several applications resolve to this role. Each stays a separate
          record — this is application #{application.id}.
        </p>
      )}
      {identity.state === "ambiguous" && (
        <p role="note" className="rr-pipeline-banner">
          This target is ambiguous; records are chosen explicitly from the
          board.
        </p>
      )}

      <div className="rr-pipeline-tracker-grid">
        <section className="rr-pipeline-panel" aria-labelledby={`${baseId}-progress`}>
          <h3 id={`${baseId}-progress`} className="rr-pipeline-panel-title">
            Application progress
          </h3>
          <div className="rr-pipeline-progress-top">
            <StatusPill status={status} />
            <label className="rr-pipeline-visually-hidden" htmlFor={`${baseId}-status`}>
              Update status
            </label>
            <select
              id={`${baseId}-status`}
              className="rr-pipeline-status-select"
              value=""
              disabled={options.length === 0}
              onChange={(event) => {
                const to = event.target.value as ApplicationStatus | "";
                if (to === "") return;
                if (isFirstSubmission(status, to)) setPendingSubmit(true);
                else onTransition(to, false);
              }}
            >
              <option value="">Update status…</option>
              {options.map((option) => (
                <option key={option} value={option}>
                  {statusLabel(option)}
                </option>
              ))}
            </select>
          </div>

          {transitionError !== null && (
            <div role="alert" className="rr-pipeline-banner rr-pipeline-banner-error">
              <p>{transitionError.message}</p>
              {transitionError.error === "stale_revision" && (
                <p className="rr-pipeline-field-note">
                  Your unsent notes edit is preserved below; refresh the record
                  and retry.
                </p>
              )}
            </div>
          )}

          <h4 className="rr-pipeline-history-heading">History</h4>
          {history.length === 0 ? (
            <p className="rr-pipeline-field-note">No status events recorded yet.</p>
          ) : (
            <ol className="rr-pipeline-history" aria-label="Status history">
              {history.map((event, index) => (
                <li
                  key={`${event.recorded_at}-${index}`}
                  className="rr-pipeline-history-item"
                >
                  <Icon name="check" size={15} className="rr-pipeline-history-icon" />
                  <span className="rr-pipeline-history-label">
                    {statusEventLabel(event)}
                  </span>
                  <time
                    className="rr-pipeline-history-date"
                    dateTime={event.recorded_at}
                    title={formatDateTime(event.recorded_at)}
                  >
                    {formatInstantDate(event.recorded_at)}
                  </time>
                </li>
              ))}
            </ol>
          )}

          {frozen && (
            <p className="rr-pipeline-lock-note">
              <LockIcon size={14} /> Submitted {formatInstantDate(application.status_updated_at)} —
              documents are read-only. Status corrections remain available.
            </p>
          )}
        </section>

        <section className="rr-pipeline-panel" aria-labelledby={`${baseId}-documents`}>
          <h3 id={`${baseId}-documents`} className="rr-pipeline-panel-title">
            Documents
          </h3>
          {frozen && (
            <p className="rr-pipeline-lock-note">
              <LockIcon size={14} /> Submitted documents are read-only.
            </p>
          )}
          <div className="rr-pipeline-doc-list">
            <DocumentRow
              label="CV"
              present={hasText(application.draft?.cv_text)}
              frozen={frozen}
              onView={() => onViewDocument("cv")}
            />
            <DocumentRow
              label="Cover letter"
              present={hasText(application.draft?.letter_text)}
              frozen={frozen}
              onView={() => onViewDocument("letter")}
            />
          </div>
          <p className="rr-pipeline-field-note">
            Downloads render locally as HTML. Open the file and print to save a
            PDF.
          </p>
        </section>

        <section className="rr-pipeline-panel" aria-labelledby={`${baseId}-notes`}>
          <h3 id={`${baseId}-notes`} className="rr-pipeline-panel-title">
            Private notes
          </h3>
          <div className="rr-pipeline-field">
            <label className="rr-pipeline-label" htmlFor={`${baseId}-reminder`}>
              Reminder date
            </label>
            <input
              id={`${baseId}-reminder`}
              type="date"
              className="rr-pipeline-input"
              value={reminderDraft}
              onChange={(event) => {
                const raw = event.target.value;
                setReminderDraft(raw);
                onEditReminder(raw === "" ? null : raw);
              }}
            />
          </div>
          <div className="rr-pipeline-field">
            <label className="rr-pipeline-label" htmlFor={`${baseId}-notes-input`}>
              Notes · excluded from exports
            </label>
            <textarea
              id={`${baseId}-notes-input`}
              className="rr-pipeline-textarea"
              rows={5}
              maxLength={MAX_TEXT}
              value={notesDraft}
              onChange={(event) => setNotesDraft(event.target.value)}
              onBlur={() => {
                const next = notesDraft.trim() === "" ? null : notesDraft;
                if (next !== application.notes) onEditNotes(next);
              }}
            />
          </div>
          <p className="rr-pipeline-field-note">
            Notes are private and excluded from exports. Reminders are
            date-only — no notifications.
          </p>
        </section>

        <section className="rr-pipeline-panel" aria-labelledby={`${baseId}-role`}>
          <h3 id={`${baseId}-role`} className="rr-pipeline-panel-title">
            Role details
          </h3>
          {roleContext !== null ? (
            <RoleDetails context={roleContext} />
          ) : (
            <NoRoleContext identity={identity} id={application.id} />
          )}
        </section>
      </div>

      <footer className="rr-pipeline-tracker-footer">
        <button
          type="button"
          className="rr-pipeline-button rr-pipeline-button-danger-quiet"
          onClick={() => setConfirmDeleteOpen(true)}
        >
          <TrashIcon size={15} /> Delete application
        </button>
      </footer>

      {confirmDeleteOpen && (
        <ConfirmDialog
          title={`Delete application #${application.id}?`}
          body={
            <p>
              This permanently removes the application record, including its
              documents, notes, reminder and status history. This cannot be
              undone. Other applications and the vacancy catalog are not
              affected.
            </p>
          }
          confirmLabel="Delete permanently"
          cancelLabel="Keep application"
          onCancel={() => setConfirmDeleteOpen(false)}
          onConfirm={() => {
            setConfirmDeleteOpen(false);
            onDelete();
          }}
        />
      )}

      {pendingSubmit && (
        <ConfirmDialog
          title="Mark as applied?"
          body={
            <>
              <p>
                This records the first submission of application #{application.id}.
                The current CV and letter freeze as the submitted documents and
                become read-only — a submitted record never returns to an
                editable draft.
              </p>
              <p>
                Notes, the reminder date and later status corrections remain
                editable.
              </p>
            </>
          }
          confirmLabel="Mark as applied"
          cancelLabel="Keep preparing"
          onCancel={() => setPendingSubmit(false)}
          onConfirm={() => {
            setPendingSubmit(false);
            onTransition("applied", true);
          }}
        />
      )}
    </article>
  );
}

function DocumentRow({
  label,
  present,
  frozen,
  onView,
}: {
  label: string;
  present: boolean;
  frozen: boolean;
  onView: () => void;
}) {
  return (
    <div className="rr-pipeline-doc-row">
      <DocIcon size={18} className="rr-pipeline-doc-icon" />
      <span className="rr-pipeline-doc-name">{label}</span>
      {present ? (
        <button
          type="button"
          className="rr-pipeline-doc-view"
          aria-label={`${frozen ? "View" : "Preview"} ${label}`}
          onClick={onView}
        >
          {frozen ? "View" : "Preview"}
        </button>
      ) : (
        <span className="rr-pipeline-doc-missing">
          {frozen ? "Not included in the submission" : "Not added yet"}
        </span>
      )}
    </div>
  );
}

function RoleDetails({ context }: { context: RoleContext }) {
  const facts: Array<[string, string | null]> = [
    ["Work mode", workModeText(context.work_mode)],
    ["Denmark eligibility", eligibilityText(context.denmark_eligibility)],
    ["Availability", availabilityText(context.availability_state)],
  ];
  return (
    <div className="rr-pipeline-role">
      <dl className="rr-pipeline-role-facts">
        {facts
          .filter(([, value]) => value !== null)
          .map(([term, value]) => (
            <div key={term} className="rr-pipeline-role-fact">
              <dt>{term}</dt>
              <dd>{value}</dd>
            </div>
          ))}
      </dl>
      {context.availability_reason && (
        <p className="rr-pipeline-field-note">{context.availability_reason}</p>
      )}
      {context.occurrences.length > 0 && (
        <ul className="rr-pipeline-occurrences">
          {context.occurrences.map((occurrence, index) => {
            const listing = safeUrl(occurrence.listing_url);
            const apply = safeUrl(occurrence.apply_url);
            return (
              <li
                key={`${occurrence.source_key}-${index}`}
                className="rr-pipeline-occurrence"
              >
                <span className="rr-pipeline-occurrence-source">
                  {occurrence.source_name}
                </span>
                <span className="rr-pipeline-occurrence-observed">
                  observed {formatInstantDate(occurrence.observed_at)}
                </span>
                <span className="rr-pipeline-occurrence-links">
                  {listing !== null && (
                    <a href={listing} target="_blank" rel="noreferrer noopener">
                      View listing <Icon name="external" size={13} />
                    </a>
                  )}
                  {apply !== null && (
                    <a href={apply} target="_blank" rel="noreferrer noopener">
                      Apply page <Icon name="external" size={13} />
                    </a>
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

function NoRoleContext({ identity, id }: { identity: TargetIdentity; id: number }) {
  let explanation: string;
  switch (identity.state) {
    case "unlinked":
      explanation =
        "This application is no longer linked to a listing. The private record — documents, notes and history — is kept and shown by its local ID.";
      break;
    case "unavailable":
      explanation =
        "Role details are withheld by the private read boundary for this record.";
      break;
    case "missing":
      explanation = "The linked listing is missing, so no role details can be shown.";
      break;
    default:
      explanation = "Role details are unavailable for this record right now.";
  }
  return (
    <div className="rr-pipeline-unlinked">
      <p>{explanation}</p>
      <p className="rr-pipeline-unlinked-id">
        Local record: <strong>Application #{id}</strong>
      </p>
      {identity.reason && <p className="rr-pipeline-field-note">{identity.reason}</p>}
    </div>
  );
}
