import { useEffect, useRef, useState } from "react";
import { MAX_TEXT } from "../contracts";
import type { NotesReminderProps } from "../contracts";

/**
 * M07B task 11 — shared private notes / reminder-date fields.
 *
 * Presentational editor for the application's private `notes` and
 * date-only `reminder_date`. Both travel through the shared revisioned save
 * contract: every edit emits an `ApplicationFieldChangeEvent` and the
 * workspace controller (task 12) persists it via `UpdateApplicationRequest`
 * with the application revision. Nothing here uses session-only or browser
 * storage, and notes are never included in documents or exports.
 *
 * The fields keep a local in-memory editing copy so typing stays responsive
 * while a save is in flight; an external prop change (save round-trip,
 * refresh, or switching records) re-syncs the local copy. Unsaved local edits
 * are never silently overwritten by an unchanged prop.
 *
 * The reminder date is date-only (YYYY-MM-DD) and carries no notifications.
 */

const DATE_ONLY = /^\d{4}-\d{2}-\d{2}$/;

export function NotesReminder({
  notes,
  reminderDate,
  disabled,
  onChange,
}: NotesReminderProps) {
  const [notesDraft, setNotesDraft] = useState<string>(notes ?? "");
  const [dateDraft, setDateDraft] = useState<string>(reminderDate ?? "");
  const lastEmittedNotes = useRef<string | null>(notes);
  const lastEmittedDate = useRef<string | null>(reminderDate);

  // Re-sync only when the incoming prop actually changed to a value this
  // component did not just emit (external update), so in-flight typing and
  // failed-save retries keep the owner's unsent edits.
  useEffect(() => {
    if (notes !== lastEmittedNotes.current) {
      lastEmittedNotes.current = notes;
      setNotesDraft(notes ?? "");
    }
  }, [notes]);
  useEffect(() => {
    if (reminderDate !== lastEmittedDate.current) {
      lastEmittedDate.current = reminderDate;
      setDateDraft(reminderDate ?? "");
    }
  }, [reminderDate]);

  const emitNotes = (value: string): void => {
    const next = value.length === 0 ? null : value;
    setNotesDraft(value);
    lastEmittedNotes.current = next;
    onChange({ kind: "notes", value: next });
  };

  const emitDate = (value: string): void => {
    // type="date" yields YYYY-MM-DD or ""; guard anyway so a partial or
    // malformed manual entry is never emitted as a date.
    if (value !== "" && !DATE_ONLY.test(value)) return;
    const next = value === "" ? null : value;
    setDateDraft(value);
    lastEmittedDate.current = next;
    onChange({ kind: "reminder_date", value: next });
  };

  return (
    <section className="rr-fit-notes" aria-label="Private notes and reminder">
      <div className="rr-fit-field">
        <label className="rr-fit-label" htmlFor="rr-fit-reminder-date">
          Reminder date <span className="rr-fit-optional">(optional)</span>
        </label>
        <input
          id="rr-fit-reminder-date"
          className="rr-fit-input"
          type="date"
          value={dateDraft}
          disabled={disabled}
          onChange={(event) => emitDate(event.target.value)}
        />
        <p className="rr-fit-hint">Date-only reminder. No notifications are sent.</p>
      </div>
      <div className="rr-fit-field">
        <label className="rr-fit-label" htmlFor="rr-fit-notes">
          Private notes
        </label>
        <textarea
          id="rr-fit-notes"
          className="rr-fit-textarea"
          value={notesDraft}
          disabled={disabled}
          maxLength={MAX_TEXT}
          rows={4}
          onChange={(event) => emitNotes(event.target.value)}
        />
        <p className="rr-fit-hint">
          Saved with this application through the shared save contract. Excluded
          from the CV, letter and every export; never sent to an employer.
        </p>
      </div>
    </section>
  );
}
