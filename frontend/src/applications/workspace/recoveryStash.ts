/**
 * Task 15 correction — volatile recovery stash for temporary concealment.
 *
 * When the shell conceals the app (visibility change, pagehide/bfcache,
 * offline), the protected DOM is removed immediately and the workspace
 * controller unmounts. Unsaved work — pending draft edits, a staged
 * (uncaptured) fit selection, unsaved profile rows — must survive that
 * cycle WHEN THE SAME PAGE REMAINS ALIVE, so the controller hands a
 * snapshot to this module-level stash on the explicit conceal signal and
 * restores it on remount after a fresh server read.
 *
 * Hard rules (ADR 0009/0010 private boundary):
 * - Page memory ONLY. Never localStorage/sessionStorage/IndexedDB/cookies,
 *   never URL content, never logs. A real page unload clears it naturally.
 * - Scoped to the correct record and revision: the snapshot carries the
 *   workspace root key and the base revision the pending overlay was built
 *   against; a restore that no longer matches refetches and reconciles
 *   instead of blindly overwriting.
 * - Cleared on deliberate discard and on successful save; written only on
 *   the explicit conceal signal, never on ordinary unmount (deliberate
 *   navigation must not leave recoverable state behind).
 */

import type { WorkspaceRoot } from "../contracts";
import type { PendingChanges } from "./draftState";

export interface WorkspaceRecoverySnapshot {
  /** JSON key of the workspace root this snapshot belongs to. */
  rootKey: string;
  root: WorkspaceRoot;
  /**
   * Application revision the pending overlay was built against (application
   * root only). Compared against the fresh read on restore: equal means
   * nothing landed meanwhile; different means a save (ours or another
   * tab's) landed and the overlay is reconciled field-wise, never blindly
   * re-applied.
   */
  baseRevision: number | null;
  /**
   * Pending overlay INCLUDING any save batch that was in flight at
   * concealment (an uncertain save: the request may or may not have
   * landed). Restoring it loses no edit either way.
   */
  pending: PendingChanges;
  /** Profile editor local state handoff (opaque to the controller). */
  profileEditorState: unknown;
  /** Profile revision the editor state was built against (profile root). */
  profileBaseRevision: number | null;
}

let stash: WorkspaceRecoverySnapshot | null = null;

export function writeRecoveryStash(snapshot: WorkspaceRecoverySnapshot): void {
  stash = snapshot;
}

/** Peek without consuming; the caller clears once the snapshot is applied. */
export function readRecoveryStash(): WorkspaceRecoverySnapshot | null {
  return stash;
}

export function clearRecoveryStash(): void {
  stash = null;
}
