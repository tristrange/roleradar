/**
 * M07B task 14 — production host binding for the application workspace.
 *
 * Wires the real feature slots (tasks 07-11), the task-10 document export and
 * ONE stable `createApplicationClient()` into the task-12 `WorkspaceController`,
 * and exposes an `ApplicationWorkspaceHost` for `App.tsx`. This is the binding
 * that leaves the app UNBOUND without it: no Applications / Career profile
 * navigation, no Prepare actions.
 *
 * Stability guarantees:
 * - The client, the slot set and the document export are module singletons, so
 *   the controller sees identical props across renders and its identity (and
 *   therefore its pending state) survives profile round-trips and step
 *   navigation. Only the discriminated `root` and `navigation` change.
 * - `onDirtyStateChange` is a single stable callback closing over one ref, so
 *   `canLeaveWorkspace` reads current dirty state — covering draft writes,
 *   unsaved profile edits and staged (uncaptured) fit selections — without an
 *   effect-lagged value. The controller also reports synchronously when the
 *   owner explicitly confirms leaving with unsaved work.
 * - Feature styles arrive through the feature indexes (each imports its own
 *   scoped CSS). Test harnesses (testHarness.tsx, documents/harness.tsx) are
 *   NOT imported here and never ship in the production bundle.
 *
 * Task 15 correction — two host↔controller channels close the navigation and
 * concealment gaps:
 * - `conceal()` (shell → controller): on visibility change / pagehide /
 *   offline the shell removes the protected DOM immediately; the controller
 *   first hands unsaved work to a volatile page-memory recovery stash so a
 *   same-page restore can recover it. Ordinary unmount never writes it.
 * - the discard channel (controller → host): when the owner CONFIRMS leaving
 *   with unsaved work (in-app navigation or a browser Back/Forward traversal
 *   routed through `canLeaveWorkspace`), the controller clears pending work
 *   and the recovery stash synchronously, so the confirmed leave is a
 *   deliberate discard — never a silent save and never recoverable state
 *   left behind.
 *
 * Private concealment writes nothing to browser storage; an interrupted
 * session simply re-reads the server record, and recovered work lives only
 * in volatile page memory scoped to the record and revision.
 */

import type { ReactNode } from "react";
import type { ApplicationWorkspaceHost } from "../../App";
import type {
  ApplicationNavigation,
  WorkspaceControllerProps,
  WorkspaceRoot,
} from "../contracts";
import { createApplicationClient } from "../client";
import { DocumentsPreview, CvEditor, LetterEditor, documentExport } from "../documents";
import { FitReview, Handoff, NotesReminder } from "../fit";
import { ApplicationBoard, ApplicationTracker } from "../pipeline";
import { ProfileEditor } from "../profile";
import { WorkspaceController } from "./WorkspaceController";

// One stable client and one stable slot set for the app lifetime.
const client = createApplicationClient();
const slots: WorkspaceControllerProps["slots"] = {
  board: ApplicationBoard,
  tracker: ApplicationTracker,
  profile: ProfileEditor,
  cvEditor: CvEditor,
  letterEditor: LetterEditor,
  documentsPreview: DocumentsPreview,
  fitReview: FitReview,
  notesReminder: NotesReminder,
  handoff: Handoff,
};

export function createApplicationWorkspaceHost(): ApplicationWorkspaceHost {
  // Updated synchronously by the controller so the guard never reads a stale
  // (effect-lagged) dirty value.
  const dirtyRef = { current: false };
  const handleDirtyStateChange = (dirty: boolean): void => {
    dirtyRef.current = dirty;
  };
  // Controller-registered channels (set on mount, cleared on unmount).
  const concealHandlerRef: { current: (() => void) | null } = { current: null };
  const discardHandlerRef: { current: (() => void) | null } = { current: null };

  return {
    render: (root: WorkspaceRoot, navigation: ApplicationNavigation): ReactNode => (
      <WorkspaceController
        client={client}
        navigation={navigation}
        root={root}
        slots={slots}
        documents={documentExport}
        onDirtyStateChange={handleDirtyStateChange}
        concealHandlerRef={concealHandlerRef}
        discardHandlerRef={discardHandlerRef}
      />
    ),
    canLeaveWorkspace: (): boolean => {
      if (!dirtyRef.current) return true;
      // Shell-chrome navigation (sidebar / bottom nav / destination switch)
      // and browser Back/Forward traversals while the workspace holds unsaved
      // work: confirm explicitly. The controller's own Back control flushes
      // first and only reaches this guard when the workspace is clean or the
      // owner confirmed leaving.
      const leave = window.confirm(
        "You have unsaved changes in the application workspace. Leave without saving them?",
      );
      if (leave) {
        // Deliberate discard: clear pending work and any recovery stash
        // synchronously so the confirmed navigation never leaves recoverable
        // state behind.
        discardHandlerRef.current?.();
      }
      return leave;
    },
    conceal: (): void => {
      concealHandlerRef.current?.();
    },
  };
}
