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
 * A reorder within the existing snapshot is NOT staged (selectionStaged false)
 * and is sendable directly — the backend accepts selection-only writes whose
 * IDs belong to the snapshot.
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
  // selected_order is sendable together with a capture, OR alone when it is
  // a reorder within the existing snapshot (not staged — Codex review fix:
  // the backend accepts selection-only writes whose IDs belong to the snapshot).
  if (d.selectedOrder !== undefined && (!d.selectionStaged || d.capture !== undefined)) return true;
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
 * are captured. selected_order is included inside the explicit capture
 * mutation (selected_order + capture_profile_revision + capture_fact_ids
 * travel together in one write), OR alone when it is a reorder within the
 * existing snapshot (selectionStaged false — the backend accepts
 * selection-only writes whose IDs belong to the snapshot).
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
    // selected_order travels with a deliberate capture, OR alone when it is
    // a reorder within the existing snapshot (not staged — Codex review fix).
    if (p.draft.capture !== undefined) {
      if (p.draft.selectedOrder !== undefined) {
        d.selected_order = p.draft.selectedOrder;
      } else {
        d.selected_order = p.draft.capture.factIds;
      }
      d.capture_profile_revision = p.draft.capture.profileRevision;
      d.capture_fact_ids = p.draft.capture.factIds;
      draftAny = true;
    } else if (p.draft.selectedOrder !== undefined && !p.draft.selectionStaged) {
      // Reorder within the existing snapshot: sendable without capture.
      d.selected_order = p.draft.selectedOrder;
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

/**
 * Task 15 correction — deliberate discard of a staged (uncaptured) fit
 * selection. Removes the staged selected_order/selectionStaged pair so the
 * display falls back to the server-confirmed selection, and drops overrides
 * that reference facts outside the server-confirmed selection (they could
 * only have been staged together with the discarded selection and would be
 * rejected by the server). Overrides for still-selected facts are kept.
 * Returns the same object when there is no staged selection.
 */
export function discardStagedSelection(
  p: PendingChanges,
  serverSelectedOrder: readonly string[],
): PendingChanges {
  if (!hasStagedSelection(p) || !p.draft) return p;
  const draft: PendingDraft = { ...p.draft };
  delete draft.selectedOrder;
  delete draft.selectionStaged;
  if (draft.overrides !== undefined) {
    const kept = Object.fromEntries(
      Object.entries(draft.overrides).filter(([factId]) => serverSelectedOrder.includes(factId)),
    );
    if (Object.keys(kept).length > 0) draft.overrides = kept;
    else delete draft.overrides;
  }
  const next: PendingChanges = { ...p, draft };
  // Drop the draft overlay entirely when nothing defined remains in it.
  const d = next.draft;
  if (
    d &&
    d.overrides === undefined &&
    d.selectedOrder === undefined &&
    d.cvText === undefined &&
    d.letterText === undefined &&
    d.letterTemplate === undefined &&
    d.progress === undefined &&
    d.capture === undefined
  ) {
    delete next.draft;
  }
  return hasPending(next) ? next : { seq: p.seq };
}

/**
 * Task 15 correction — reconcile a recovered pending overlay against a fresh
 * server read after temporary concealment. Never a blind overwrite:
 * - Same revision as the overlay's base: nothing landed meanwhile (including
 *   any in-flight save, which the overlay already contains), so the overlay
 *   is restored as-is.
 * - Different revision: a save landed (ours or another tab's). Fields the
 *   fresh record already carries IDENTICALLY are dropped from the overlay
 *   (our own landed save); everything else is kept and reported as a
 *   conflict so the owner deliberately retries on top of the current state
 *   or discards. Comparisons are conservative: anything uncertain is kept
 *   (a false conflict is safe; a false clean would lose work silently).
 */
export function reconcileRecoveredPending(
  pending: PendingChanges,
  baseRevision: number,
  fresh: ApplicationDetail,
): { pending: PendingChanges; conflict: boolean } {
  if (fresh.revision === baseRevision) {
    return { pending, conflict: false };
  }
  const next: PendingChanges = { seq: pending.seq };
  if (pending.notes !== undefined && fresh.notes !== pending.notes) {
    next.notes = pending.notes;
  }
  if (pending.reminderDate !== undefined && fresh.reminder_date !== pending.reminderDate) {
    next.reminderDate = pending.reminderDate;
  }
  const d = pending.draft;
  if (d) {
    const fd = fresh.draft;
    const nd: PendingDraft = {};
    if (d.overrides !== undefined) {
      // Keep unless the fresh record carries the exact same override map.
      if (JSON.stringify(fd?.overrides ?? {}) !== JSON.stringify(d.overrides)) {
        nd.overrides = d.overrides;
      }
    }
    if (d.selectedOrder !== undefined || d.capture !== undefined) {
      const snapshotFactIds =
        fd?.snapshot?.facts.map((f) => f.fact_id).sort() ?? null;
      const captureLanded =
        d.capture !== undefined &&
        fd?.snapshot != null &&
        fd.snapshot.profile_revision === d.capture.profileRevision &&
        snapshotFactIds !== null &&
        JSON.stringify(snapshotFactIds) === JSON.stringify([...d.capture.factIds].sort()) &&
        JSON.stringify(fd.selected_order) ===
          JSON.stringify(d.selectedOrder ?? d.capture.factIds);
      if (!captureLanded) {
        if (d.selectedOrder !== undefined) {
          nd.selectedOrder = d.selectedOrder;
          nd.selectionStaged = d.selectionStaged;
        }
        if (d.capture !== undefined) nd.capture = d.capture;
      }
    }
    if (d.cvText !== undefined && fd?.cv_text !== d.cvText) nd.cvText = d.cvText;
    if (d.letterText !== undefined && fd?.letter_text !== d.letterText) {
      nd.letterText = d.letterText;
    }
    if (d.letterTemplate !== undefined && fd?.letter_template !== d.letterTemplate) {
      nd.letterTemplate = d.letterTemplate;
    }
    if (d.progress !== undefined && fd?.progress !== d.progress) nd.progress = d.progress;
    if (Object.keys(nd).length > 0) next.draft = nd;
  }
  // A conflict means sendable work would blind-overwrite the fresh state if
  // flushed without review. A purely staged selection is not sendable, so it
  // resumes without a conflict banner.
  return { pending: next, conflict: hasSendablePending(next) };
}
