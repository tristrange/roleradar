/**
 * Pure draft-state helpers for the M07B workspace controller (task 12).
 *
 * The controller keeps a server-confirmed `ApplicationDetail` base plus a
 * `PendingChanges` overlay of edits that are not yet server-confirmed.
 * Displayed state is always `applyPendingToDetail(base, pending)`, so a late
 * read or save response can never overwrite newer local edits: the overlay
 * wins until the server confirms it. These helpers are pure and unit-testable.
 *
 * Semantics mirror the frozen contract (ADR 0010):
 * - Omitted draft fields keep their server value; only changed fields are
 *   ever sent, so an untouched `letter_text` is never resubmitted by
 *   autosave (a stale letter is resolved only by a deliberate keep/regenerate
 *   or an edit).
 * - `revision` is the APPLICATION revision, used for both the outer update
 *   body and the nested draft write.
 * - Blank (null or whitespace-only) document text means missing.
 */

import type {
  ApplicationDetail,
  Draft,
  DraftProgress,
  DraftPut,
  FactOverride,
  UpdateApplicationRequest,
} from "../contracts";

/** Draft fields with local, not-yet-confirmed edits. `undefined` = unchanged. */
export interface PendingDraft {
  overrides?: Record<string, FactOverride>;
  selectedOrder?: string[];
  /**
   * Task 14 — true when `selectedOrder` is a STAGED fit selection that has not
   * been captured as evidence yet. A staged selection is displayed
   * optimistically but is NEVER sent alone: the server rejects a bare
   * `selected_order` write until the facts are captured (422). It travels only
   * inside the explicit capture mutation (selected_order + capture_profile_revision
   * + capture_fact_ids together). Staged selections survive step changes,
   * background refetches and failed saves.
   */
  selectionStaged?: boolean;
  cvText?: string | null;
  letterText?: string | null;
  letterTemplate?: string | null;
  progress?: DraftProgress | null;
  /** Deliberate evidence capture (both fields travel together). */
  capture?: { profileRevision: number; factIds: string[] };
}

/** Top-level editable fields plus the draft overlay. */
export interface PendingChanges {
  /** Monotonic local edit counter; bumped on every local edit. */
  seq: number;
  notes?: string | null;
  reminderDate?: string | null;
  draft?: PendingDraft;
}

export function emptyPending(): PendingChanges {
  return { seq: 0 };
}

export function hasPending(p: PendingChanges): boolean {
  if (p.notes !== undefined || p.reminderDate !== undefined) return true;
  const d = p.draft;
  if (!d) return false;
  return (
    d.overrides !== undefined ||
    d.selectedOrder !== undefined ||
    d.cvText !== undefined ||
    d.letterText !== undefined ||
    d.letterTemplate !== undefined ||
    d.progress !== undefined ||
    d.capture !== undefined
  );
}

/**
 * Task 14 — true when a fit selection is staged locally but not yet captured.
 * A staged selection counts as unsaved work (dirty) but is NOT sendable on its
 * own: the server rejects a bare selected_order write (422) until the facts
 * are captured. It is sent only inside the explicit capture mutation.
 */
export function hasStagedSelection(p: PendingChanges): boolean {
  return p.draft?.selectionStaged === true && p.draft.selectedOrder !== undefined;
}

/**
 * Task 14 — true when there is anything the autosave/flush may actually send.
 * A purely staged selection (no capture, no other edits) is deliberately NOT
 * sendable, so the flush loop must not spin on it or report a false failure.
 */
export function hasSendablePending(p: PendingChanges): boolean {
  if (p.notes !== undefined || p.reminderDate !== undefined) return true;
  const d = p.draft;
  if (!d) return false;
  if (
    d.overrides !== undefined ||
    d.cvText !== undefined ||
    d.letterText !== undefined ||
    d.letterTemplate !== undefined ||
    d.progress !== undefined ||
    d.capture !== undefined
  ) {
    return true;
  }
  // selected_order is sendable only together with a capture (never alone).
  if (d.selectedOrder !== undefined && d.capture !== undefined) return true;
  return false;
}

/** Blank means missing: null or whitespace-only text counts as absent. */
export function isMissingText(value: string | null | undefined): boolean {
  return value == null || value.trim() === "";
}

/** Overlay pending edits onto the server-confirmed detail for display. */
export function applyPendingToDetail(
  detail: ApplicationDetail,
  p: PendingChanges,
): ApplicationDetail {
  if (!hasPending(p)) return detail;
  return {
    ...detail,
    notes: p.notes !== undefined ? p.notes : detail.notes,
    reminder_date: p.reminderDate !== undefined ? p.reminderDate : detail.reminder_date,
    draft: detail.draft ? applyPendingToDraft(detail.draft, p.draft) : detail.draft,
  };
}

export function applyPendingToDraft(draft: Draft, p: PendingDraft | undefined): Draft {
  if (!p) return draft;
  return {
    ...draft,
    overrides: p.overrides !== undefined ? p.overrides : draft.overrides,
    selected_order: p.selectedOrder !== undefined ? p.selectedOrder : draft.selected_order,
    cv_text: p.cvText !== undefined ? p.cvText : draft.cv_text,
    letter_text: p.letterText !== undefined ? p.letterText : draft.letter_text,
    letter_template:
      p.letterTemplate !== undefined ? p.letterTemplate : draft.letter_template,
    progress: p.progress !== undefined ? p.progress : draft.progress,
  };
}

/**
 * The letter is stale when the server says so, or optimistically when a
 * selection change is unsent and the letter text itself is not being
 * deliberately re-saved in the same batch. Mirrors the server's deterministic
 * derivation (selection revision vs the revision at which the letter was
 * last saved).
 */
export function displayedLetterStale(draft: Draft, p: PendingChanges): boolean {
  if (draft.letter_stale) return true;
  const selectionDirty = p.draft?.selectedOrder !== undefined;
  const letterDirty = p.draft?.letterText !== undefined;
  return selectionDirty && !letterDirty && !isMissingText(draft.letter_text);
}

/**
 * Build the update body for one flush. Only changed fields are included
 * (omitted = keep server value). Draft fields are included only while the
 * application is preparing — a submitted snapshot is never regressed.
 * Returns null when nothing is sendable.
 *
 * Task 14 — a STAGED fit selection (selectionStaged, no capture) is never
 * sent: the server rejects a bare selected_order write (422) until the facts
 * are captured. selected_order is included ONLY inside the explicit capture
 * mutation, where selected_order + capture_profile_revision + capture_fact_ids
 * travel together in one write.
 */
export function buildUpdateBody(
  revision: number,
  p: PendingChanges,
  includeDraft: boolean,
): UpdateApplicationRequest | null {
  const body: UpdateApplicationRequest = { revision };
  let any = false;
  if (p.notes !== undefined) {
    body.notes = p.notes;
    any = true;
  }
  if (p.reminderDate !== undefined) {
    body.reminder_date = p.reminderDate;
    any = true;
  }
  if (includeDraft && p.draft) {
    const d: DraftPut = { revision };
    let draftAny = false;
    if (p.draft.overrides !== undefined) {
      d.overrides = p.draft.overrides;
      draftAny = true;
    }
    // selected_order travels ONLY with a deliberate capture (never alone).
    if (p.draft.capture !== undefined) {
      if (p.draft.selectedOrder !== undefined) {
        d.selected_order = p.draft.selectedOrder;
      } else {
        d.selected_order = p.draft.capture.factIds;
      }
      d.capture_profile_revision = p.draft.capture.profileRevision;
      d.capture_fact_ids = p.draft.capture.factIds;
      draftAny = true;
    }
    if (p.draft.cvText !== undefined) {
      d.cv_text = p.draft.cvText;
      draftAny = true;
    }
    if (p.draft.letterText !== undefined) {
      d.letter_text = p.draft.letterText;
      draftAny = true;
    }
    if (p.draft.letterTemplate !== undefined) {
      d.letter_template = p.draft.letterTemplate;
      draftAny = true;
    }
    if (p.draft.progress !== undefined) {
      d.progress = p.draft.progress;
      draftAny = true;
    }
    if (draftAny) {
      body.draft = d;
      any = true;
    }
  }
  return any ? body : null;
}

/**
 * Task 14 — the portion of a pending batch that a flush does NOT send and must
 * therefore keep locally: a staged (uncaptured) fit selection. Everything else
 * in the batch is sendable and is detached for the flight. Returns a pending
 * overlay holding only the staged selection (or empty when there is none), so
 * a flush never silently drops an uncaptured selection.
 */
export function retainUnsendable(p: PendingChanges): PendingChanges {
  if (hasStagedSelection(p) && p.draft) {
    return {
      seq: p.seq,
      draft: { selectedOrder: p.draft.selectedOrder, selectionStaged: true },
    };
  }
  return emptyPending();
}

/**
 * Merge a failed batch back under newer edits: a field the owner changed
 * again while the failed save was in flight keeps the NEWER value; otherwise
 * the failed value is restored so no unsent edit is lost.
 */
export function mergePending(failed: PendingChanges, current: PendingChanges): PendingChanges {
  const merged: PendingChanges = {
    seq: current.seq,
    notes: current.notes,
    reminderDate: current.reminderDate,
    draft: current.draft ? { ...current.draft } : undefined,
  };
  if (failed.notes !== undefined && merged.notes === undefined) merged.notes = failed.notes;
  if (failed.reminderDate !== undefined && merged.reminderDate === undefined) {
    merged.reminderDate = failed.reminderDate;
  }
  if (failed.draft) {
    const d: PendingDraft = merged.draft ?? {};
    if (failed.draft.overrides !== undefined && d.overrides === undefined) {
      d.overrides = failed.draft.overrides;
    }
    if (failed.draft.selectedOrder !== undefined && d.selectedOrder === undefined) {
      d.selectedOrder = failed.draft.selectedOrder;
      d.selectionStaged = failed.draft.selectionStaged;
    }
    if (failed.draft.cvText !== undefined && d.cvText === undefined) d.cvText = failed.draft.cvText;
    if (failed.draft.letterText !== undefined && d.letterText === undefined) {
      d.letterText = failed.draft.letterText;
    }
    if (failed.draft.letterTemplate !== undefined && d.letterTemplate === undefined) {
      d.letterTemplate = failed.draft.letterTemplate;
    }
    if (failed.draft.progress !== undefined && d.progress === undefined) {
      d.progress = failed.draft.progress;
    }
    if (failed.draft.capture !== undefined && d.capture === undefined) {
      d.capture = failed.draft.capture;
    }
    merged.draft = d;
  }
  return merged;
}

const STEPS: readonly DraftProgress[] = ["fit", "cv", "letter", "apply"];

/** Runtime validation for direct step jumps (typed callers still checked). */
export function isDraftProgress(value: unknown): value is DraftProgress {
  return typeof value === "string" && (STEPS as readonly string[]).includes(value);
}

export { STEPS };
