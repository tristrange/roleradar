/**
 * M07B application workspace controller (task 12, ADR 0010).
 *
 * Owns the page state for the four workspace roots — board, career profile,
 * prepare (create/resume from a retained handle) and the four-step
 * application workspace (fit, cv, letter, apply) — and binds the frozen
 * component slots from `contracts.ts`. Task 14 injects the real slot
 * components and the `DocumentExport` helper through
 * `createWorkspaceController(documents)`; tests inject typed doubles.
 *
 * State model: a server-confirmed base (per root) plus a `PendingChanges`
 * overlay of not-yet-confirmed edits. Displayed state is always
 * base + overlay, so a late read or save response can never overwrite newer
 * local edits. All mutable state lives in refs with a tick counter driving
 * re-renders; every async continuation captures the current epoch and
 * discards its response when the epoch has moved (root change, re-entry,
 * concealment/unmount), which is what makes out-of-order responses safe.
 *
 * Guarantees owned here:
 * - Entry is a READ on mount (GET /applications/entry/{handle}), never a
 *   POST. Creation happens only from an explicitly activated control, with
 *   the fresh basis from the entry response shown beside the role title;
 *   the sole pending creation request is guarded against double-clicks.
 *   `conflict` answers navigate to the board; `stale_basis`/`stale_target`
 *   discard the token, re-fetch the entry context, keep the current title
 *   visible and require a fresh explicit confirmation.
 * - Autosave is debounced, serialized (one write in flight) and
 *   server-confirmed; explicit actions (step jump to apply, handoff submit,
 *   save & exit) flush first. Nothing saves on background, cancel,
 *   concealment or unmount — the autosave timer is cancelled, not flushed.
 * - A stale letter is never implicitly acknowledged: selection changes send
 *   only `selected_order`; "keep" resends the unchanged `letter_text`
 *   deliberately; "regenerate" is emitted by the letter editor itself.
 * - The first submission re-checks fresh detail and identity (revision
 *   equality, resolved state, fresh basis) and independently recomputes
 *   missing documents against the owner's acknowledgements. Later status
 *   corrections send a null basis.
 * - Dirty navigation: controller-initiated navigation flushes first and
 *   confirms before leaving unsaved changes; shell-chrome navigation and
 *   browser Back/Forward traversals route through the host guard (a refused
 *   traversal is reversed by the router, keeping URL and local work); a
 *   `beforeunload` guard covers browser refresh/close; `onDirtyStateChange`
 *   lets the host wire its own chrome. Private data never enters URLs,
 *   browser storage or logs.
 * - Temporary concealment (task 15 correction): on the explicit conceal
 *   signal (visibility change, pagehide, offline) unsaved work — pending
 *   draft edits, staged fit selections, unsaved profile rows — is handed to
 *   a VOLATILE page-memory recovery stash scoped to the record and revision,
 *   then the protected DOM is removed. On same-page restore the controller
 *   refetches first and reconciles (never a blind overwrite): an unchanged
 *   revision restores the overlay as-is; a moved revision drops fields the
 *   server already carries identically and surfaces a deliberate
 *   retry-or-discard conflict for the rest. Nothing saves on concealment;
 *   the stash clears on deliberate discard and successful save.
 * - The controller never opens external sites and never promotes
 *   `listing_url`; apply links are rendered by the slots from the exact
 *   current `apply_url`, preserving user activation.
 *
 * Wiring note for task 14: step state is controller-internal and persisted
 * through `draft.progress`. After applying a validated jump the controller
 * notifies the host via `navigation.goToStep(step)`; hosts must treat that
 * call as a notification (the controller remains the step owner) — the
 * jump is idempotent, so a host that routes it back is safe.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import type { ComponentType, ReactNode } from "react";
import {
  ApplicationClientError,
  MAX_LIST_LIMIT,
  type ApplicationDetail,
  type ApplicationErrorBody,
  type ApplicationErrorCode,
  type ApplicationFieldChangeEvent,
  type ApplicationListItem,
  type ApplicationStatus,
  type CareerProfile,
  type CareerProfilePut,
  type DocumentExport,
  type Draft,
  type DraftChangeEvent,
  type DraftProgress,
  type EntryContext,
  type StatusTransitionRequest,
  type WorkspaceControllerProps,
  type WorkspaceRoot,
} from "../contracts";
import {
  applyPendingToDetail,
  buildUpdateBody,
  discardStagedSelection,
  displayedLetterStale,
  emptyPending,
  hasPending,
  hasSendablePending,
  hasStagedSelection,
  isDraftProgress,
  isMissingText,
  mergePending,
  reconcileRecoveredPending,
  retainUnsendable,
  type PendingChanges,
} from "./draftState";
import {
  clearRecoveryStash,
  readRecoveryStash,
  writeRecoveryStash,
} from "./recoveryStash";
import type { EditorState } from "../profile/ProfileEditor";
import {
  ActionBar,
  AppHeader,
  ErrorBanner,
  NoticeBanner,
  PREV_STEP,
  PreviewOverlay,
  SaveBanner,
  SaveIndicator,
  STEP_LABELS,
  Stepper,
  type SaveView,
} from "./chrome";
import "./workspace.css";

const BOARD_PAGE = 20;
const AUTOSAVE_DEFAULT_MS = 750;
const FLUSH_MAX_ROUNDS = 8;

/** Static, input-free messages composed client-side. */
const CONFLICT_MESSAGE =
  "This application changed in another tab or session. Your unsaved edits are kept; retry the save to apply them on top of the current state, or discard them.";
const IDENTITY_CHANGED_MESSAGE =
  "The role changed before the application could be created. Review the current role and confirm again.";
const PROFILE_CONFLICT_MESSAGE =
  "The profile changed elsewhere. Review the current profile and retry; your edits are kept.";
const SUBMIT_IDENTITY_MESSAGE =
  "The role is no longer current, so the application cannot be submitted. Review the current state on the board.";
const SUBMIT_REVIEW_CHANGED_MESSAGE =
  "The role changed since you reviewed it — the target, scope, eligibility, availability or application link is different now. Review the updated role below and confirm again.";
const SUBMIT_CONFLICT_MESSAGE =
  "The application changed in another tab. Review the current state before submitting.";
const SUBMIT_ALREADY_MESSAGE = "This application was already submitted elsewhere.";
const ACK_CV_MESSAGE = "Confirm that the CV is missing before submitting without one.";
const ACK_LETTER_MESSAGE = "Confirm that the letter is missing before submitting without one.";
const FLUSH_FAILED_MESSAGE =
  "Your latest changes could not be saved, so the action was not completed. Retry the save first.";
const PROFILE_LOAD_MESSAGE = "The career profile could not be loaded. Retry before refreshing evidence.";
// Task 15 correction — a staged (uncaptured) fit selection must be resolved
// deliberately (capture or discard) before the final handoff; submitting with
// it would freeze a record whose displayed selection was never saved.
const STAGED_SELECTION_MESSAGE =
  "Your fit selection has not been captured as evidence yet. Capture it in the Role fit step, or discard it, before submitting.";
const STAGED_SELECTION_BANNER =
  "Your fit selection has not been captured as evidence yet. Capture it in the Role fit step, or discard it here.";

// --- Per-root state shapes ----------------------------------------------------

type SaveState =
  | { state: "idle" }
  | { state: "saving" }
  | { state: "error"; error: ApplicationErrorBody }
  | { state: "conflict"; error: ApplicationErrorBody };

interface BoardState {
  status: "loading" | "ready" | "error";
  list: import("../contracts").ApplicationList | null;
  filter: ApplicationStatus | null;
  error: ApplicationErrorBody | null;
  loadingMore: boolean;
  deletingId: number | null;
}

interface ProfileRootState {
  status: "loading" | "ready" | "error";
  profile: CareerProfile | null;
  saving: boolean;
  error: ApplicationErrorBody | null;
  /**
   * Task 14 — the fresh server profile fetched after a stale_revision (409)
   * save conflict. While set, `profile` stays at the revision the owner is
   * editing against (so the editor never resets local state), and the fresh
   * version is shown separately for deliberate retry-or-discard review.
   */
  conflictProfile: CareerProfile | null;
  /** Task 14 — whether the profile editor holds unsaved local changes. */
  editorDirty: boolean;
  /**
   * Task 15 correction — recovered editor state handed to the ProfileEditor
   * slot on mount after a same-page concealment restore (volatile page
   * memory only, scoped to the base revision by the loader). Cleared once
   * the editor has taken it and on any root change.
   */
  recoveredEditorState: EditorState | null;
}

interface PrepareState {
  handle: number;
  status: "loading" | "ready" | "error";
  entry: EntryContext | null;
  refreshing: boolean;
  error: ApplicationErrorBody | null;
  notice: string | null;
  creating: boolean;
  createError: ApplicationErrorBody | null;
}

interface AppRootState {
  status: "loading" | "ready" | "error";
  detail: ApplicationDetail | null;
  profile: CareerProfile | null;
  profileError: ApplicationErrorBody | null;
  error: ApplicationErrorBody | null;
  save: SaveState;
  step: DraftProgress;
  preview: { kind: "cv" | "letter" } | null;
  acknowledgements: { cv: boolean; letter: boolean };
  transitioning: boolean;
  transitionError: ApplicationErrorBody | null;
  deleting: boolean;
  deleteError: ApplicationErrorBody | null;
  notice: string | null;
}

function freshBoardState(): BoardState {
  return { status: "loading", list: null, filter: null, error: null, loadingMore: false, deletingId: null };
}
function freshProfileRootState(): ProfileRootState {
  return {
    status: "loading",
    profile: null,
    saving: false,
    error: null,
    conflictProfile: null,
    editorDirty: false,
    recoveredEditorState: null,
  };
}
function freshPrepareState(handle: number): PrepareState {
  return {
    handle,
    status: "loading",
    entry: null,
    refreshing: false,
    error: null,
    notice: null,
    creating: false,
    createError: null,
  };
}
function freshAppState(): AppRootState {
  return {
    status: "loading",
    detail: null,
    profile: null,
    profileError: null,
    error: null,
    save: { state: "idle" },
    step: "fit",
    preview: null,
    acknowledgements: { cv: false, letter: false },
    transitioning: false,
    transitionError: null,
    deleting: false,
    deleteError: null,
    notice: null,
  };
}

// --- Small pure helpers ---------------------------------------------------------

function toErrorBody(error: unknown): ApplicationErrorBody {
  if (error instanceof ApplicationClientError) {
    return { error: error.code, message: error.message };
  }
  return {
    error: "unavailable",
    message: "The request could not be completed. Check the connection and retry.",
  };
}

function errorCodeOf(error: unknown): ApplicationErrorCode {
  return error instanceof ApplicationClientError ? error.code : "unavailable";
}

function sameRoot(a: WorkspaceRoot, b: WorkspaceRoot): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** True when the display-relevant identity changed between two entry reads. */
function entryDisplayChanged(prev: EntryContext, next: EntryContext): boolean {
  return (
    prev.state !== next.state ||
    prev.conflict !== next.conflict ||
    prev.resumable_application_id !== next.resumable_application_id ||
    (prev.role_context?.title ?? null) !== (next.role_context?.title ?? null) ||
    (prev.role_context?.employer_label ?? null) !== (next.role_context?.employer_label ?? null)
  );
}

function allProfileFactIds(profile: CareerProfile): string[] {
  return [
    ...profile.experience.map((f) => f.fact_id),
    ...profile.education.map((f) => f.fact_id),
    ...profile.skills.map((f) => f.fact_id),
  ];
}

function subtitleOf(detail: ApplicationDetail): string {
  return [detail.role_context?.employer_label, detail.role_context?.work_mode]
    .filter((v): v is string => typeof v === "string" && v.length > 0)
    .join(" · ");
}

/**
 * Task 15 correction — reset the scroll port to the top on REAL transitions
 * (root change, step change, tracker transition) so a new heading and its
 * controls are never offscreen (e.g. the mobile tracker opening scrolled
 * into the history). Called only from transition paths, never from edit or
 * save responses, so typing never jumps the page. The shell's scroll port is
 * `.rr-ws-content`; jsdom has no layout but accepts scrollTop writes.
 */
function scrollWorkspaceToTop(): void {
  const port = document.getElementById("rr-ws-content");
  if (port) port.scrollTop = 0;
}

/**
 * Task 14 — true when the ROLE the owner reviewed differs from the fresh
 * server detail at first-submission time. The revision check alone is not
 * enough: a catalog-side change (re-resolved target, changed scope, eligibility
 * or availability, different permissible apply links) can move the identity
 * WITHOUT bumping the application revision. Comparing the reviewed identity and
 * permissible links against the fresh detail stops the submission for re-review
 * instead of silently accepting a changed role. The fresh `basis` token itself
 * is EXPECTED to differ (it is re-issued); what matters is what it points at.
 */
function identityReviewChanged(reviewed: ApplicationDetail, fresh: ApplicationDetail): boolean {
  const a = reviewed.identity;
  const b = fresh.identity;
  if (
    a.state !== b.state ||
    a.target_handle !== b.target_handle ||
    a.current_vacancy_id !== b.current_vacancy_id ||
    a.anchor_occurrence_id !== b.anchor_occurrence_id
  ) {
    return true;
  }
  const ra = reviewed.role_context;
  const rb = fresh.role_context;
  if ((ra === null) !== (rb === null)) return true;
  if (ra && rb) {
    if (
      ra.title !== rb.title ||
      ra.employer_label !== rb.employer_label ||
      ra.work_mode !== rb.work_mode ||
      ra.denmark_eligibility !== rb.denmark_eligibility ||
      ra.availability_state !== rb.availability_state
    ) {
      return true;
    }
    // Permissible application links: the owner picked among these, so a change
    // in the set requires re-review.
    const linksOf = (rc: NonNullable<typeof ra>) =>
      rc.occurrences.map((o) => o.apply_url ?? "").sort();
    if (JSON.stringify(linksOf(ra)) !== JSON.stringify(linksOf(rb))) return true;
  }
  return false;
}

// --- Inner component props --------------------------------------------------------

export interface WorkspaceControllerInnerProps extends WorkspaceControllerProps {
  /** Task 10 document export helper, injected by the integrator (task 14). */
  documents: DocumentExport;
  /** Autosave debounce in milliseconds; 0 saves on the next tick (tests). */
  autosaveDelayMs?: number;
  /**
   * Optional host hook reporting whether unsaved changes exist, so the host
   * can block its own chrome navigation while the workspace is dirty.
   */
  onDirtyStateChange?: (dirty: boolean) => void;
  /**
   * Task 15 correction — host-provided slot the controller fills with its
   * conceal handler. The shell calls it BEFORE removing the protected DOM
   * (visibility change, pagehide, offline) so unsaved work reaches the
   * volatile recovery stash; ordinary unmount never writes the stash.
   */
  concealHandlerRef?: { current: (() => void) | null };
  /**
   * Task 15 correction — host-provided slot the controller fills with its
   * deliberate-discard handler. The host invokes it when the owner CONFIRMS
   * leaving with unsaved work (in-app navigation or a guarded browser
   * traversal), so the confirmed leave clears pending work and the recovery
   * stash synchronously.
   */
  discardHandlerRef?: { current: (() => void) | null };
}

// --- The controller -----------------------------------------------------------------

export function WorkspaceController(props: WorkspaceControllerInnerProps) {
  const {
    client,
    navigation,
    root,
    slots,
    documents,
    autosaveDelayMs,
    onDirtyStateChange,
    concealHandlerRef,
    discardHandlerRef,
  } = props;

  // Latest-props ref: async continuations always read current props.
  const latest = useRef({
    client,
    navigation,
    slots,
    documents,
    autosaveDelayMs,
    onDirtyStateChange,
    concealHandlerRef,
    discardHandlerRef,
  });
  latest.current = {
    client,
    navigation,
    slots,
    documents,
    autosaveDelayMs,
    onDirtyStateChange,
    concealHandlerRef,
    discardHandlerRef,
  };

  const [, setTick] = useState(0);
  const render = useCallback(() => setTick((t) => t + 1), []);

  // Mutable state lives in refs; `render()` re-renders from them.
  const epochRef = useRef(0);
  const writeSeqRef = useRef(0);
  const rootRef = useRef<WorkspaceRoot>(root);
  const prevRootRef = useRef<WorkspaceRoot | null>(null);
  const returnToRef = useRef<WorkspaceRoot | null>(null);
  const lastDetailRef = useRef<ApplicationDetail | null>(null);
  const boardRef = useRef<BoardState>(freshBoardState());
  const profileRootRef = useRef<ProfileRootState>(freshProfileRootState());
  const prepareRef = useRef<PrepareState | null>(null);
  const appRef = useRef<AppRootState>(freshAppState());
  const pendingRef = useRef<PendingChanges>(emptyPending());
  const creatingRef = useRef(false);
  const saveChainRef = useRef<Promise<unknown>>(Promise.resolve());
  const rebasePromiseRef = useRef<Promise<void>>(Promise.resolve());
  const autosaveTimerRef = useRef<number | null>(null);
  const stepPanelRef = useRef<HTMLElement | null>(null);
  const trackerMainRef = useRef<HTMLElement | null>(null);
  const previewDialogRef = useRef<HTMLDivElement | null>(null);
  const previouslyFocusedRef = useRef<HTMLElement | null>(null);
  // Task 15 correction — the save batch currently in flight (detached from
  // pendingRef for the flight). At concealment it is merged back into the
  // recovery stash so an uncertain save (landed or not) loses no edit.
  const inFlightBatchRef = useRef<PendingChanges | null>(null);
  // Task 15 correction — the profile editor's latest local state, reported
  // through onEditorStateSnapshot; handed to the recovery stash on concealment.
  const profileEditorStateRef = useRef<EditorState | null>(null);

  const rootKey = JSON.stringify(root);
  const lastRootKeyRef = useRef<string | null>(null);

  const cancelAutosave = useCallback(() => {
    if (autosaveTimerRef.current !== null) {
      window.clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
    }
  }, []);

  // Synchronous per-root reset keyed on the root identity, so the first
  // render of a new root never shows the previous root's state.
  if (lastRootKeyRef.current !== rootKey) {
    const isInitialMount = lastRootKeyRef.current === null;
    lastRootKeyRef.current = rootKey;
    cancelAutosave();
    pendingRef.current = emptyPending();
    inFlightBatchRef.current = null;
    // Task 15 correction — a REAL root transition is a deliberate navigation:
    // any recovery stash belongs to the root being left and is cleared (the
    // initial mount must NOT clear — it may be a same-page restore that needs
    // the stash). The concealment path never changes the root key; it
    // unmounts instead.
    if (!isInitialMount) {
      clearRecoveryStash();
      profileEditorStateRef.current = null;
    }
    if (root.kind === "board") boardRef.current = freshBoardState();
    else if (root.kind === "profile") profileRootRef.current = freshProfileRootState();
    else if (root.kind === "prepare") prepareRef.current = freshPrepareState(root.handle);
    else appRef.current = freshAppState();
  }

  // --- Async loaders -------------------------------------------------------------

  const loadBoard = useCallback(
    async (
      epoch: number,
      filter: ApplicationStatus | null,
      offset: number,
      append: boolean,
      limit = BOARD_PAGE,
    ) => {
      const writeSeq = writeSeqRef.current;
      const b = boardRef.current;
      if (append) b.loadingMore = true;
      else if (!b.list) b.status = "loading";
      b.error = null;
      render();
      try {
        const list = await latest.current.client.listApplications({ status: filter, limit, offset });
        if (epoch !== epochRef.current || writeSeq !== writeSeqRef.current) return;
        const cur = boardRef.current;
        if (append && cur.list) {
          const seen = new Set(cur.list.items.map((i) => i.id));
          cur.list = {
            ...list,
            items: [...cur.list.items, ...list.items.filter((i) => !seen.has(i.id))],
          };
        } else {
          cur.list = list;
        }
        cur.status = "ready";
        cur.loadingMore = false;
        cur.error = null;
        render();
      } catch (error) {
        if (epoch !== epochRef.current) return;
        const cur = boardRef.current;
        cur.status = cur.list ? "ready" : "error";
        cur.loadingMore = false;
        cur.error = toErrorBody(error);
        render();
      }
    },
    [render],
  );

  const loadProfileRoot = useCallback(
    async (epoch: number) => {
      const p = profileRootRef.current;
      if (!p.profile) p.status = "loading";
      p.error = null;
      render();
      try {
        const profile = await latest.current.client.getProfile();
        if (epoch !== epochRef.current || rootRef.current.kind !== "profile") return;
        const cur = profileRootRef.current;
        // Task 15 correction — same-page concealment recovery for the profile
        // root: hand the stashed editor state back AFTER the fresh read,
        // scoped to the base revision it was built against. An unchanged
        // revision restores the unsaved rows directly; a moved revision keeps
        // them AND surfaces the fresh profile as a deliberate conflict review
        // (never a blind overwrite, never a silent reset).
        const stash = readRecoveryStash();
        if (
          stash !== null &&
          stash.rootKey === JSON.stringify(rootRef.current) &&
          stash.root.kind === "profile" &&
          stash.profileEditorState != null &&
          stash.profileBaseRevision !== null
        ) {
          const recoveredState = stash.profileEditorState as EditorState;
          cur.recoveredEditorState = recoveredState;
          profileEditorStateRef.current = recoveredState;
          if (profile.revision !== stash.profileBaseRevision) {
            cur.conflictProfile = profile;
          }
          clearRecoveryStash();
        }
        cur.profile = profile;
        cur.status = "ready";
        cur.error = null;
        render();
      } catch (error) {
        if (epoch !== epochRef.current) return;
        const cur = profileRootRef.current;
        cur.status = cur.profile ? "ready" : "error";
        cur.error = toErrorBody(error);
        render();
      }
    },
    [render],
  );

  const loadEntry = useCallback(
    async (epoch: number, handle: number, keepVisible = false, staleRetry = false) => {
      const p = prepareRef.current;
      if (!p || p.handle !== handle) return;
      if (keepVisible && p.entry) p.refreshing = true;
      else if (!p.entry) p.status = "loading";
      p.error = null;
      render();
      try {
        const entry = await latest.current.client.getEntryContext(handle);
        // Recheck the current screen before accepting the response.
        if (epoch !== epochRef.current) return;
        const currentRoot = rootRef.current;
        if (currentRoot.kind !== "prepare" || currentRoot.handle !== handle) return;
        const cur = prepareRef.current;
        if (!cur || cur.handle !== handle) return;
        const prev = cur.entry;
        cur.entry = entry;
        cur.status = "ready";
        cur.refreshing = false;
        cur.error = null;
        // A fresh context supersedes any earlier creation error.
        cur.createError = null;
        if (staleRetry || (keepVisible && prev && entryDisplayChanged(prev, entry))) {
          cur.notice = IDENTITY_CHANGED_MESSAGE;
        }
        render();
      } catch (error) {
        if (epoch !== epochRef.current) return;
        const cur = prepareRef.current;
        if (!cur || cur.handle !== handle) return;
        cur.status = cur.entry ? "ready" : "error";
        cur.refreshing = false;
        cur.error = toErrorBody(error);
        render();
      }
    },
    [render],
  );

  const loadApplication = useCallback(
    async (epoch: number, id: number): Promise<void> => {
      const a = appRef.current;
      if (!a.detail) a.status = "loading";
      a.error = null;
      render();
      const writeSeq = writeSeqRef.current;
      const [detailResult, profileResult] = await Promise.allSettled([
        latest.current.client.getApplication(id),
        latest.current.client.getProfile(),
      ]);
      if (epoch !== epochRef.current) return;
      const currentRoot = rootRef.current;
      if (currentRoot.kind !== "application" || currentRoot.id !== id) return;
      if (writeSeq !== writeSeqRef.current) {
        // A write landed while loading; reload so the base is current.
        void loadApplication(epoch, id);
        return;
      }
      const cur = appRef.current;
      if (detailResult.status === "rejected") {
        cur.status = "error";
        cur.error = toErrorBody(detailResult.reason);
        render();
        return;
      }
      cur.detail = detailResult.value;
      lastDetailRef.current = detailResult.value;
      cur.step = detailResult.value.draft?.progress ?? "fit";
      // Task 15 correction — same-page concealment recovery: after the fresh
      // read, restore a stashed pending overlay scoped to THIS root, then
      // reconcile against the fresh revision (never a blind overwrite). The
      // stash is consumed once applied; a mismatched root leaves it for the
      // root it belongs to (any real root transition clears it).
      const stash = readRecoveryStash();
      if (
        stash !== null &&
        stash.rootKey === JSON.stringify(rootRef.current) &&
        stash.root.kind === "application" &&
        stash.baseRevision !== null
      ) {
        const recovered = reconcileRecoveredPending(
          stash.pending,
          stash.baseRevision,
          detailResult.value,
        );
        pendingRef.current = recovered.pending;
        if (recovered.conflict) {
          cur.save = {
            state: "conflict",
            error: { error: "stale_revision", message: CONFLICT_MESSAGE },
          };
        }
        // The displayed step follows the recovered overlay (a pending
        // progress edit wins over the server value).
        const displayed = applyPendingToDetail(detailResult.value, pendingRef.current);
        cur.step = displayed.draft?.progress ?? "fit";
        clearRecoveryStash();
        render();
      }
      if (profileResult.status === "fulfilled") {
        cur.profile = profileResult.value;
        cur.profileError = null;
      } else {
        cur.profileError = toErrorBody(profileResult.reason);
      }
      cur.status = "ready";
      cur.error = null;
      render();
    },
    [render],
  );

  const loadAppProfile = useCallback(
    async (epoch: number) => {
      try {
        const profile = await latest.current.client.getProfile();
        if (epoch !== epochRef.current || rootRef.current.kind !== "application") return;
        const cur = appRef.current;
        cur.profile = profile;
        cur.profileError = null;
        render();
      } catch (error) {
        if (epoch !== epochRef.current) return;
        appRef.current.profileError = toErrorBody(error);
        render();
      }
    },
    [render],
  );

  // --- Save pipeline (application root) ---------------------------------------------

  const rebaseDetail = useCallback(
    async (epoch: number, id: number): Promise<void> => {
      const writeSeq = writeSeqRef.current;
      try {
        const fresh = await latest.current.client.getApplication(id);
        if (epoch !== epochRef.current || writeSeq !== writeSeqRef.current) return;
        if (rootRef.current.kind !== "application" || rootRef.current.id !== id) return;
        const cur = appRef.current;
        cur.detail = fresh;
        lastDetailRef.current = fresh;
        render();
      } catch {
        // Keep the conflict state; a retry re-fetches on demand.
      }
    },
    [render],
  );

  const doFlush = useCallback(
    async (force: boolean): Promise<boolean> => {
      const epoch = epochRef.current;
      const a = appRef.current;
      const detail = a.detail;
      if (!detail) return true;
      if (a.save.state === "conflict" && !force) return false;
      const batch = pendingRef.current;
      // Task 14 — a purely staged (uncaptured) selection is not sendable; the
      // flush must not spin on it or report a false failure.
      if (!hasSendablePending(batch)) return true;
      const body = buildUpdateBody(detail.revision, batch, detail.status === "preparing");
      // Detach synchronously; edits made during the flight accumulate fresh.
      // A staged selection is NOT sendable, so it is retained locally rather
      // than dropped — a flush never silently discards an uncaptured selection.
      pendingRef.current = retainUnsendable(batch);
      if (!body) {
        // Nothing sendable (e.g. only draft fields on a submitted record).
        render();
        return true;
      }
      a.save = { state: "saving" };
      render();
      // Task 15 correction — remember the detached batch while the flight is
      // in the air so a concealment can merge it back into the recovery
      // stash (an uncertain save must lose no edit either way).
      inFlightBatchRef.current = batch;
      try {
        const response = await latest.current.client.updateApplication(detail.id, body);
        inFlightBatchRef.current = null;
        if (epoch !== epochRef.current) return false;
        writeSeqRef.current += 1;
        const cur = appRef.current;
        cur.detail = response;
        lastDetailRef.current = response;
        cur.save = { state: "idle" };
        // A successful save clears any recovery stash: confirmed work is no
        // longer recoverable state.
        clearRecoveryStash();
        render();
        return true;
      } catch (error) {
        inFlightBatchRef.current = null;
        if (epoch !== epochRef.current) return false;
        const cur = appRef.current;
        pendingRef.current = mergePending(batch, pendingRef.current);
        const code = errorCodeOf(error);
        if (code === "stale_revision") {
          cur.save = { state: "conflict", error: { error: code, message: CONFLICT_MESSAGE } };
          render();
          rebasePromiseRef.current = rebaseDetail(epoch, detail.id);
        } else {
          cur.save = { state: "error", error: toErrorBody(error) };
          render();
        }
        return false;
      }
    },
    [render, rebaseDetail],
  );

  const flushLoop = useCallback(
    async (force: boolean): Promise<boolean> => {
      for (let i = 0; i < FLUSH_MAX_ROUNDS; i++) {
        // Task 14 — only sendable edits drive the loop; a staged selection is
        // retained locally and never forces a flush or a false failure.
        if (!hasSendablePending(pendingRef.current)) return true;
        const ok = await doFlush(force);
        if (!ok) return false;
      }
      return !hasSendablePending(pendingRef.current);
    },
    [doFlush],
  );

  const flush = useCallback(
    (force = false): Promise<boolean> => {
      const run = saveChainRef.current.then(
        () => flushLoop(force),
        () => flushLoop(force),
      );
      saveChainRef.current = run.then(
        () => undefined,
        () => undefined,
      );
      return run;
    },
    [flushLoop],
  );

  const flushRef = useRef(flush);
  flushRef.current = flush;

  const scheduleAutosave = useCallback(() => {
    cancelAutosave();
    const delay = latest.current.autosaveDelayMs ?? AUTOSAVE_DEFAULT_MS;
    autosaveTimerRef.current = window.setTimeout(() => {
      autosaveTimerRef.current = null;
      void flushRef.current();
    }, delay);
  }, [cancelAutosave]);

  // --- Local edit entry points --------------------------------------------------------

  const updatePending = useCallback(
    (mutate: (p: PendingChanges) => void, immediate = false, schedule = true) => {
      mutate(pendingRef.current);
      pendingRef.current.seq += 1;
      render();
      if (immediate) void flushRef.current();
      else if (schedule) scheduleAutosave();
    },
    [render, scheduleAutosave],
  );

  const setStep = useCallback(
    (step: DraftProgress, notify = true) => {
      const a = appRef.current;
      if (!a.detail || a.detail.status !== "preparing") return;
      if (!isDraftProgress(step) || a.step === step) return;
      a.step = step;
      updatePending((p) => {
        p.draft = { ...p.draft, progress: step };
      });
      // Move keyboard focus to the step panel so the change is announced,
      // and reset the scroll port so the new step's heading and controls are
      // visible even when the previous step was scrolled down. preventScroll
      // keeps the focus itself from scrolling the tall panel into view.
      stepPanelRef.current?.focus({ preventScroll: true });
      scrollWorkspaceToTop();
      if (step === "apply") void flushRef.current();
      if (notify) latest.current.navigation.goToStep(step);
    },
    [updatePending],
  );

  const goToStep = useCallback(
    (step: DraftProgress) => {
      // Direct step jumps are validated: a known step, only while preparing.
      if (!isDraftProgress(step)) return;
      const a = appRef.current;
      if (!a.detail || a.detail.status !== "preparing") return;
      setStep(step);
    },
    [setStep],
  );

  const onDraftChange = useCallback(
    (event: DraftChangeEvent) => {
      if (rootRef.current.kind !== "application") return;
      const a = appRef.current;
      const detail = a.detail;
      if (!detail || detail.status !== "preparing") return; // frozen snapshot boundary
      switch (event.kind) {
        case "cv_text":
          updatePending((p) => {
            p.draft = { ...p.draft, cvText: event.value };
          });
          break;
        case "letter_text":
          updatePending((p) => {
            p.draft = { ...p.draft, letterText: event.value };
          });
          break;
        case "letter_template":
          updatePending((p) => {
            p.draft = { ...p.draft, letterTemplate: event.value };
          });
          break;
        case "progress":
          if (event.value && isDraftProgress(event.value)) setStep(event.value, false);
          else
            updatePending((p) => {
              p.draft = { ...p.draft, progress: null };
            });
          break;
        case "selected_order": {
          // Task 14 — stage the fit selection LOCALLY when it changes WHICH
          // facts are selected (adds or removes IDs vs the current effective
          // selection). A bare selected_order write that introduces facts not
          // yet captured in the draft snapshot is rejected by the server (422),
          // so a staged selection is displayed optimistically but never
          // autosaved alone; it persists only inside the explicit capture
          // mutation.
          //
          // Codex review fix — a pure REORDER of the same fact IDs already in
          // the draft snapshot is not a new selection: the backend accepts
          // selection-only writes whose IDs belong to the snapshot. Reorders
          // are sendable directly (selectionStaged stays false), so Up/Down
          // reordering in the CV editor persists without forcing a recapture
          // that would replace the evidence with the current profile.
          const snapshotIds = new Set(
            (detail.draft?.snapshot?.facts ?? []).map((f) => f.fact_id),
          );
          const newOrder = Array.isArray(event.value) ? event.value : [];
          const displayedNow = applyPendingToDetail(detail, pendingRef.current);
          const currentIds = new Set(displayedNow.draft?.selected_order ?? []);
          // Same set of IDs as the current effective selection, all within the
          // snapshot → pure reorder, sendable. Any add/remove → staged.
          const isPureReorder =
            snapshotIds.size > 0 &&
            newOrder.length === currentIds.size &&
            newOrder.every((fid) => currentIds.has(fid) && snapshotIds.has(fid));
          updatePending((p) => {
            p.draft = {
              ...p.draft,
              selectedOrder: event.value,
              selectionStaged: !isPureReorder,
            };
          }, false, isPureReorder);
          break;
        }
        case "override": {
          const displayedNow = applyPendingToDetail(detail, pendingRef.current);
          const overrides = {
            ...(displayedNow.draft?.overrides ?? {}),
            [event.fact_id]: event.override,
          };
          updatePending((p) => {
            p.draft = { ...p.draft, overrides };
          });
          break;
        }
        case "capture_evidence": {
          // Task 14 — deliberate capture: selected_order +
          // capture_profile_revision + capture_fact_ids travel in ONE explicit
          // mutation (never a bare selection write). Overrides for facts the
          // owner just deselected are reconciled (dropped) deliberately as part
          // of the same capture. Sent immediately, serialized after any
          // in-flight write.
          const factIds = event.fact_ids;
          const displayedNow = applyPendingToDetail(detail, pendingRef.current);
          const currentOverrides = displayedNow.draft?.overrides ?? {};
          const removedOverrideIds = Object.keys(currentOverrides).filter(
            (fid) => !factIds.includes(fid),
          );
          updatePending((p) => {
            p.draft = {
              ...p.draft,
              selectedOrder: factIds,
              selectionStaged: false,
              capture: { profileRevision: event.profile_revision, factIds },
            };
            if (removedOverrideIds.length > 0) {
              const reconciled = { ...currentOverrides };
              for (const fid of removedOverrideIds) delete reconciled[fid];
              p.draft.overrides = reconciled;
            }
          }, true);
          break;
        }
      }
    },
    [setStep, updatePending],
  );

  const onFieldChange = useCallback(
    (event: ApplicationFieldChangeEvent) => {
      if (rootRef.current.kind !== "application") return;
      if (!appRef.current.detail) return;
      // Notes and reminder dates are editable in every status.
      if (event.kind === "notes") {
        updatePending((p) => {
          p.notes = event.value;
        });
      } else {
        updatePending((p) => {
          p.reminderDate = event.value;
        });
      }
    },
    [updatePending],
  );

  // --- Guarded navigation ----------------------------------------------------------------

  const guardedNavigate = useCallback(async (navigate: () => void) => {
    const root = rootRef.current;
    const a = appRef.current;
    // Task 15 correction — a pending recovery stash matching this root means
    // unsaved work exists even while the controller is still loading (no
    // detail/editor yet). Navigation must be guarded, not a silent discard.
    const stash = readRecoveryStash();
    const hasPendingRecovery =
      stash !== null && stash.rootKey === JSON.stringify(root);
    if (root.kind === "application" && a.detail && hasPending(pendingRef.current)) {
      const ok = await flushRef.current();
      // Task 14 — after flushing the sendable edits, a staged (uncaptured) fit
      // selection may remain. Never drop it silently: prompt before leaving.
      if (hasStagedSelection(pendingRef.current)) {
        const leave = window.confirm(
          "Your fit selection has not been captured as evidence yet. Leave without saving it?",
        );
        if (!leave) return;
      } else if (!ok) {
        const leave = window.confirm(
          "Your latest changes could not be saved. Leave without saving them?",
        );
        if (!leave) return;
      }
      // Explicit user-confirmed leave: clear pending work and report a clean
      // dirty state synchronously so the host guard lets the navigation through.
      pendingRef.current = emptyPending();
      inFlightBatchRef.current = null;
      a.save = { state: "idle" };
      clearRecoveryStash();
      latest.current.onDirtyStateChange?.(false);
    } else if (
      root.kind === "profile" &&
      (profileRootRef.current.editorDirty || profileRootRef.current.conflictProfile != null)
    ) {
      const leave = window.confirm(
        "Your career profile has unsaved changes. Leave without saving them?",
      );
      if (!leave) return;
      profileRootRef.current.editorDirty = false;
      profileRootRef.current.conflictProfile = null;
      profileRootRef.current.recoveredEditorState = null;
      profileEditorStateRef.current = null;
      clearRecoveryStash();
      latest.current.onDirtyStateChange?.(false);
    } else if (hasPendingRecovery) {
      // Still loading with a pending recovery stash: the unsaved work lives
      // only in the stash. Confirm before leaving; a confirmed leave is a
      // deliberate discard.
      const leave = window.confirm(
        "You have unsaved changes in the application workspace. Leave without saving them?",
      );
      if (!leave) return;
      clearRecoveryStash();
      latest.current.onDirtyStateChange?.(false);
    }
    navigate();
  }, []);

  // --- Board callbacks ----------------------------------------------------------------------

  const deleteFromBoard = useCallback(
    async (id: number) => {
      const epoch = epochRef.current;
      const b = boardRef.current;
      if (b.deletingId != null) return;
      const item: ApplicationListItem | undefined = b.list?.items.find((i) => i.id === id);
      if (!item) return;
      b.deletingId = id;
      b.error = null;
      render();
      try {
        await latest.current.client.deleteApplication(id, { revision: item.revision, confirm: true });
        if (epoch !== epochRef.current) return;
        writeSeqRef.current += 1;
        const cur = boardRef.current;
        cur.deletingId = null;
        render();
        const limit = Math.min(
          Math.max(cur.list?.items.length ?? BOARD_PAGE, BOARD_PAGE),
          MAX_LIST_LIMIT,
        );
        void loadBoard(epoch, cur.filter, 0, false, limit);
      } catch (error) {
        if (epoch !== epochRef.current) return;
        const cur = boardRef.current;
        cur.deletingId = null;
        cur.error = toErrorBody(error);
        render();
      }
    },
    [loadBoard, render],
  );

  // --- Profile root callbacks ------------------------------------------------------------------

  const saveProfileRoot = useCallback(
    async (body: CareerProfilePut) => {
      const epoch = epochRef.current;
      const p = profileRootRef.current;
      if (p.saving) return;
      p.saving = true;
      p.error = null;
      render();
      try {
        const updated = await latest.current.client.putProfile(body);
        if (epoch !== epochRef.current || rootRef.current.kind !== "profile") return;
        writeSeqRef.current += 1;
        const cur = profileRootRef.current;
        cur.profile = updated;
        cur.saving = false;
        cur.error = null;
        cur.conflictProfile = null;
        // A successful save clears any recovery stash (confirmed work is no
        // longer recoverable state) and the recovered handoff.
        cur.recoveredEditorState = null;
        clearRecoveryStash();
        render();
      } catch (error) {
        if (epoch !== epochRef.current) return;
        const cur = profileRootRef.current;
        cur.saving = false;
        const code = errorCodeOf(error);
        cur.error =
          code === "stale_revision"
            ? { error: code, message: PROFILE_CONFLICT_MESSAGE }
            : toErrorBody(error);
        render();
        if (code === "stale_revision") {
          // Task 14 — conflict-safe refetch. Do NOT replace `profile`: the
          // editor is still editing against that base, and swapping it would
          // reset (wipe) the owner's unsaved edits. Instead store the fresh
          // server version separately as `conflictProfile`; the editor shows
          // it beside the preserved local edits and requires a deliberate
          // retry-or-discard choice. No blind overwrite.
          try {
            const fresh = await latest.current.client.getProfile();
            if (epoch !== epochRef.current || rootRef.current.kind !== "profile") return;
            profileRootRef.current.conflictProfile = fresh;
            render();
          } catch {
            // The error already explains the situation; retry reloads.
          }
        }
      }
    },
    [render],
  );

  // Task 14 — deliberate profile-conflict resolution from the editor.
  // "discard" re-bases the controller's profile onto the reviewed server
  // version (the editor has already reset its own local state to match);
  // "retry" is driven by the editor re-saving through onSave, so the
  // controller only clears the stale error banner optimistically here.
  const resolveProfileConflict = useCallback(
    (choice: "retry" | "discard") => {
      const p = profileRootRef.current;
      if (choice === "discard") {
        if (!p.conflictProfile) return;
        p.profile = p.conflictProfile;
        p.conflictProfile = null;
        p.error = null;
        p.editorDirty = false;
        render();
      } else {
        p.error = null;
        render();
      }
    },
    [render],
  );

  const setProfileEditorDirty = useCallback((dirty: boolean) => {
    const p = profileRootRef.current;
    if (p.editorDirty === dirty) return;
    p.editorDirty = dirty;
    render();
  }, [render]);

  const clearProfileRoot = useCallback(
    (confirmed: boolean) => {
      if (!confirmed) return;
      const p = profileRootRef.current;
      if (!p.profile || p.saving) return;
      void saveProfileRoot({
        revision: p.profile.revision,
        display_name: null,
        contact_email: null,
        contact_phone: null,
        summary: null,
        education: [],
        experience: [],
        skills: [],
        confirmed_clear: true,
      });
    },
    [saveProfileRoot],
  );

  const returnToDraft = useCallback(() => {
    const rt = returnToRef.current;
    returnToRef.current = null;
    const nav = latest.current.navigation;
    if (rt?.kind === "application") nav.openApplication(rt.id);
    else if (rt?.kind === "prepare") nav.createFromHandle(rt.handle);
    else nav.openBoard();
  }, []);

  // --- Prepare root callbacks ---------------------------------------------------------------------

  const createFromEntry = useCallback(async () => {
    const epoch = epochRef.current;
    const p = prepareRef.current;
    if (!p || p.creating || creatingRef.current) return; // sole pending creation
    const entry = p.entry;
    if (!entry || !entry.basis || entry.conflict) return;
    creatingRef.current = true;
    p.creating = true;
    p.createError = null;
    render();
    try {
      const detail = await latest.current.client.createOrResume({
        target_handle: p.handle,
        basis: entry.basis,
      });
      if (epoch !== epochRef.current) return;
      creatingRef.current = false;
      writeSeqRef.current += 1;
      lastDetailRef.current = detail;
      latest.current.navigation.openApplication(detail.id);
    } catch (error) {
      if (epoch !== epochRef.current) return;
      creatingRef.current = false;
      const cur = prepareRef.current;
      if (!cur) return;
      cur.creating = false;
      const code = errorCodeOf(error);
      if (code === "conflict" || code === "ambiguous_target") {
        // Several records resolve here (or the handle is ambiguous): the owner
        // chooses explicitly on the board. No auto-merge, no guessing.
        latest.current.navigation.openBoard();
        return;
      }
      if (code === "stale_basis" || code === "stale_target") {
        // Discard the stale token, re-fetch the entry context, keep the
        // current title visible and require a fresh explicit confirmation.
        // The re-fetch surfaces a single notice (no duplicate error banner).
        render();
        void loadEntry(epoch, cur.handle, true, true);
        return;
      }
      cur.createError = toErrorBody(error);
      render();
    }
  }, [loadEntry, render]);

  // --- Application root: transitions, delete, preview ------------------------------------------

  const handleTransition = useCallback(
    async (to: ApplicationStatus, confirmSubmit: boolean) => {
      const epoch = epochRef.current;
      const a = appRef.current;
      const detail = a.detail;
      if (!detail || a.transitioning) return;
      if (to === detail.status) return; // idempotent no-op; no duplicate event
      const firstSubmission = detail.status === "preparing" && to === "applied";
      a.transitioning = true;
      a.transitionError = null;
      render();
      // Serialize behind pending saves so the revision is current.
      const flushed = await flushRef.current();
      if (epoch !== epochRef.current) return;
      if (!flushed) {
        const cur = appRef.current;
        cur.transitioning = false;
        cur.transitionError = { error: "validation_error", message: FLUSH_FAILED_MESSAGE };
        render();
        return;
      }
      // Task 15 correction — a staged (uncaptured) fit selection is NOT
      // resolved by the flush (it is deliberately unsendable alone), so the
      // transition must not treat the flush as resolution: submitting now
      // would freeze a record whose displayed selection was never captured
      // (selected_order [] / snapshot null on the server while the tracker
      // shows unsaved changes). Require explicit capture or deliberate
      // discard first. The manual path (no selection) is unaffected.
      if (firstSubmission && hasStagedSelection(pendingRef.current)) {
        const cur = appRef.current;
        cur.transitioning = false;
        cur.transitionError = { error: "validation_error", message: STAGED_SELECTION_MESSAGE };
        render();
        return;
      }
      const current = appRef.current.detail;
      if (!current) {
        appRef.current.transitioning = false;
        render();
        return;
      }
      if (to === current.status) {
        appRef.current.transitioning = false;
        render();
        return;
      }
      try {
        let body: StatusTransitionRequest;
        if (firstSubmission) {
          // Re-check fresh detail and identity before the first submission,
          // even after external navigation. `current` is the post-flush detail
          // the owner actually reviewed; the fresh read is compared against it.
          const reviewed = current;
          const fresh = await latest.current.client.getApplication(current.id);
          if (epoch !== epochRef.current) return;
          writeSeqRef.current += 1;
          appRef.current.detail = fresh;
          lastDetailRef.current = fresh;
          const fail = (message: string, code: ApplicationErrorCode = "validation_error") => {
            const cur = appRef.current;
            cur.transitioning = false;
            cur.transitionError = { error: code, message };
            render();
          };
          if (fresh.status !== "preparing") {
            fail(SUBMIT_ALREADY_MESSAGE, "invalid_transition");
            return;
          }
          if (fresh.revision !== current.revision) {
            fail(SUBMIT_CONFLICT_MESSAGE, "stale_revision");
            return;
          }
          // Task 14 — the revision can be unchanged while the ROLE moved
          // (catalog re-resolution, eligibility/availability or apply-link
          // change). Never substitute the entry basis or silently accept a
          // changed identity: stop for re-review and require explicit
          // confirmation again. The fresh detail is already displayed so the
          // owner reviews the current role.
          if (identityReviewChanged(reviewed, fresh)) {
            fail(SUBMIT_REVIEW_CHANGED_MESSAGE, "stale_target");
            return;
          }
          const basis = fresh.identity.basis;
          if (fresh.identity.state !== "resolved" || !basis) {
            fail(SUBMIT_IDENTITY_MESSAGE, "stale_target");
            return;
          }
          // Confirm missing documents independently against the fresh detail.
          const missingCv = isMissingText(fresh.draft?.cv_text ?? null);
          const missingLetter = isMissingText(fresh.draft?.letter_text ?? null);
          const ack = appRef.current.acknowledgements;
          if (missingCv && !ack.cv) {
            fail(ACK_CV_MESSAGE);
            return;
          }
          if (missingLetter && !ack.letter) {
            fail(ACK_LETTER_MESSAGE);
            return;
          }
          body = {
            revision: fresh.revision,
            to_status: "applied",
            basis,
            confirm_submit: true,
            acknowledge_missing_cv: missingCv && ack.cv,
            acknowledge_missing_letter: missingLetter && ack.letter,
          };
        } else {
          // Corrections among submitted statuses use the revision alone.
          body = {
            revision: current.revision,
            to_status: to,
            basis: null,
            confirm_submit: confirmSubmit,
            acknowledge_missing_cv: false,
            acknowledge_missing_letter: false,
          };
        }
        const updated = await latest.current.client.transitionStatus(current.id, body);
        if (epoch !== epochRef.current) return;
        writeSeqRef.current += 1;
        const cur = appRef.current;
        cur.detail = updated;
        lastDetailRef.current = updated;
        cur.transitioning = false;
        cur.transitionError = null;
        cur.acknowledgements = { cv: false, letter: false };
        if (updated.draft?.progress) cur.step = updated.draft.progress;
        render();
      } catch (error) {
        if (epoch !== epochRef.current) return;
        const cur = appRef.current;
        cur.transitioning = false;
        const code = errorCodeOf(error);
        if (code === "stale_revision") {
          cur.transitionError = { error: code, message: SUBMIT_CONFLICT_MESSAGE };
          render();
          rebasePromiseRef.current = rebaseDetail(epoch, current.id);
        } else {
          cur.transitionError = toErrorBody(error);
          render();
        }
      }
    },
    [render, rebaseDetail],
  );

  const handleDeleteApplication = useCallback(async () => {
    const epoch = epochRef.current;
    const a = appRef.current;
    const detail = a.detail;
    if (!detail || a.deleting) return;
    a.deleting = true;
    a.deleteError = null;
    render();
    const flushed = await flushRef.current();
    if (epoch !== epochRef.current) return;
    if (!flushed) {
      const cur = appRef.current;
      cur.deleting = false;
      cur.deleteError = { error: "validation_error", message: FLUSH_FAILED_MESSAGE };
      render();
      return;
    }
    const current = appRef.current.detail;
    if (!current) {
      appRef.current.deleting = false;
      render();
      return;
    }
    try {
      await latest.current.client.deleteApplication(current.id, {
        revision: current.revision,
        confirm: true,
      });
      if (epoch !== epochRef.current) return;
      writeSeqRef.current += 1;
      latest.current.navigation.openBoard();
    } catch (error) {
      if (epoch !== epochRef.current) return;
      const cur = appRef.current;
      cur.deleting = false;
      cur.deleteError = toErrorBody(error);
      render();
    }
  }, [render]);

  const openPreview = useCallback(
    (kind: "cv" | "letter") => {
      appRef.current.preview = { kind };
      render();
    },
    [render],
  );

  const closePreview = useCallback(() => {
    appRef.current.preview = null;
    render();
  }, [render]);

  const downloadDocument = useCallback((kind: "cv" | "letter") => {
    const a = appRef.current;
    const detail = a.detail;
    if (!detail?.draft) return;
    const draft = applyPendingToDetail(detail, pendingRef.current).draft;
    if (!draft) return;
    // Rendered locally from the plain text fields; no network, no remote
    // resources. Generic filename: no private data in the URL or name.
    const html = latest.current.documents.renderDocumentHtml(draft, kind);
    const blob = new Blob([html], { type: "text/html;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = kind === "cv" ? "roleradar-cv.html" : "roleradar-letter.html";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }, []);

  const refreshEvidence = useCallback(() => {
    const a = appRef.current;
    const detail = a.detail;
    if (!detail || detail.status !== "preparing") return;
    const profile = a.profile;
    if (!profile) {
      a.notice = PROFILE_LOAD_MESSAGE;
      render();
      return;
    }
    // Deliberate evidence refresh: re-capture the current profile facts at
    // the current profile revision. Never automatic.
    updatePending((p) => {
      p.draft = {
        ...p.draft,
        capture: { profileRevision: profile.revision, factIds: allProfileFactIds(profile) },
      };
    }, true);
  }, [render, updatePending]);

  const resolveStaleLetter = useCallback(
    (keep: boolean) => {
      const a = appRef.current;
      const detail = a.detail;
      if (!detail?.draft) return;
      if (keep) {
        // Deliberate keep: resend the UNCHANGED letter text so the server
        // records it as saved at the current selection revision.
        const displayedNow = applyPendingToDetail(detail, pendingRef.current).draft;
        updatePending((p) => {
          p.draft = { ...p.draft, letterText: displayedNow?.letter_text ?? null };
        }, true);
      }
      // keep=false: the owner regenerates; the letter editor emits the new
      // text through onChange only on that deliberate action.
    },
    [updatePending],
  );

  const retryConflictSave = useCallback(async () => {
    await rebasePromiseRef.current;
    await flushRef.current(true);
  }, []);

  const discardLocalChanges = useCallback(async () => {
    await rebasePromiseRef.current;
    pendingRef.current = emptyPending();
    inFlightBatchRef.current = null;
    appRef.current.save = { state: "idle" };
    // Deliberate discard clears any recovery stash as well.
    clearRecoveryStash();
    render();
  }, [render]);

  // Task 15 correction — deliberate discard of a staged (uncaptured) fit
  // selection, the alternative to capturing it before the final handoff.
  // Reverts the display to the server-confirmed selection; overrides that
  // only existed for the discarded selection are dropped with it.
  const discardStagedFitSelection = useCallback(() => {
    const detail = appRef.current.detail;
    if (!detail?.draft) return;
    pendingRef.current = discardStagedSelection(
      pendingRef.current,
      detail.draft.selected_order,
    );
    render();
  }, [render]);

  // --- Root effect: epoch, return intent, loads ----------------------------------------------

  useEffect(() => {
    const epoch = ++epochRef.current;
    rootRef.current = root;
    const prev = prevRootRef.current;
    // Remember where profile setup was interrupted from, so the profile
    // editor can return to the draft (empty-profile path).
    if (root.kind === "profile" && (prev?.kind === "application" || prev?.kind === "prepare")) {
      returnToRef.current = prev;
    } else if (root.kind === "board") {
      returnToRef.current = null;
    } else if (returnToRef.current && sameRoot(returnToRef.current, root)) {
      returnToRef.current = null;
    }
    prevRootRef.current = root;
    // A real root transition starts at the top of the scroll port.
    scrollWorkspaceToTop();

    if (root.kind === "board") void loadBoard(epoch, boardRef.current.filter, 0, false);
    else if (root.kind === "profile") void loadProfileRoot(epoch);
    else if (root.kind === "prepare") void loadEntry(epoch, root.handle);
    else void loadApplication(epoch, root.id);

    return () => {
      // Root change, concealment or unmount: invalidate in-flight work and
      // cancel the autosave timer WITHOUT saving — no accidental save on
      // background, cancel or concealment.
      epochRef.current += 1;
      cancelAutosave();
    };
    // The root identity is the only trigger; loaders read latest props.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rootKey]);

  // Task 15 correction — tracker transition: when the application leaves the
  // preparing status (first submission or a correction), reset the scroll
  // port and move focus to the tracker main so the success status and title
  // are on screen (a phone tracker previously opened scrolled into the
  // history). Keyed on the status only — edits and save responses never move
  // the scroll position.
  const trackerStatus =
    root.kind === "application" ? (appRef.current.detail?.status ?? null) : null;
  useEffect(() => {
    if (root.kind !== "application") return;
    if (trackerStatus !== null && trackerStatus !== "preparing") {
      // preventScroll: focusing the tall tracker main would otherwise scroll
      // it fully into view and push the title/status header offscreen.
      trackerMainRef.current?.focus({ preventScroll: true });
      scrollWorkspaceToTop();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trackerStatus, root.kind]);

  // --- Dirty-navigation guard ------------------------------------------------------------------

  // Task 14 — dirty state covers draft writes AND unsaved profile edits AND
  // staged (uncaptured) fit selections, so the host can guard every navigation
  // that would leave pending work behind.
  //
  // Task 15 correction — a pending recovery stash matching THIS root also
  // counts as dirty: while the remounted controller is still loading (no
  // detail/editor yet, so the stash has not been consumed), the unsaved work
  // lives only in the stash. Navigation during that window must be guarded,
  // not silently discard the snapshot.
  const pendingRecoveryStash = readRecoveryStash();
  const hasPendingRecovery =
    pendingRecoveryStash !== null &&
    pendingRecoveryStash.rootKey === JSON.stringify(root);
  const dirty =
    (root.kind === "application" &&
      (hasPending(pendingRef.current) ||
        appRef.current.save.state === "saving" ||
        hasPendingRecovery)) ||
    (root.kind === "profile" &&
      (profileRootRef.current.editorDirty ||
        profileRootRef.current.conflictProfile != null ||
        profileRootRef.current.saving ||
        hasPendingRecovery));

  useEffect(() => {
    onDirtyStateChange?.(dirty);
    if (!dirty) return;
    const handler = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [dirty, onDirtyStateChange]);

  // Task 15 correction — concealment handoff. The shell calls this BEFORE
  // removing the protected DOM (visibility change, pagehide, offline). Unsaved
  // work goes to the volatile page-memory recovery stash, scoped to the
  // current root and base revision; nothing is saved, written to browser
  // storage, put in the URL or logged. Ordinary unmount never runs this, so
  // deliberate navigation leaves no recoverable state behind.
  //
  // A second concealment can arrive while the remounted controller is still
  // loading (no detail/editor yet): its recovery read has not consumed the
  // stash from the first concealment. Clearing here would destroy that
  // still-pending snapshot and the old server value would silently replace
  // the unsaved work. So when the controller has not loaded yet, a stash
  // matching THIS root is preserved; only a loaded controller with nothing
  // pending, or a stash for a different root, clears.
  useEffect(() => {
    const ref = latest.current.concealHandlerRef;
    if (!ref) return;
    ref.current = () => {
      cancelAutosave();
      const currentRoot = rootRef.current;
      const rootKeyNow = JSON.stringify(currentRoot);
      if (currentRoot.kind === "application") {
        const a = appRef.current;
        const detail = a.detail;
        // Merge any in-flight (uncertain) save batch back under newer edits so
        // the stash loses no edit whether or not the request landed.
        const inFlight = inFlightBatchRef.current;
        const pending =
          inFlight !== null ? mergePending(inFlight, pendingRef.current) : pendingRef.current;
        if (detail && hasPending(pending)) {
          writeRecoveryStash({
            rootKey: rootKeyNow,
            root: currentRoot,
            baseRevision: detail.revision,
            pending,
            profileEditorState: null,
            profileBaseRevision: null,
          });
          return;
        }
        // Still loading (no detail yet): a matching stash from an earlier
        // concealment is still waiting for its recovery read — preserve it.
        if (!detail) {
          const existing = readRecoveryStash();
          if (existing !== null && existing.rootKey === rootKeyNow) return;
        }
      } else if (currentRoot.kind === "profile") {
        const p = profileRootRef.current;
        const editorState = profileEditorStateRef.current;
        if (
          p.profile &&
          editorState != null &&
          (p.editorDirty || p.conflictProfile != null)
        ) {
          writeRecoveryStash({
            rootKey: rootKeyNow,
            root: currentRoot,
            baseRevision: null,
            pending: emptyPending(),
            profileEditorState: editorState,
            profileBaseRevision: p.profile.revision,
          });
          return;
        }
        // Still loading (no profile yet): preserve a matching pending stash.
        if (!p.profile) {
          const existing = readRecoveryStash();
          if (existing !== null && existing.rootKey === rootKeyNow) return;
        }
      }
      // Nothing recoverable on this root: do not leave stale state behind.
      clearRecoveryStash();
    };
    return () => {
      if (ref.current) ref.current = null;
    };
    // Registered once; the handler reads current refs at call time.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Task 15 correction — deliberate-discard handoff. The host invokes this
  // when the owner CONFIRMS leaving with unsaved work (in-app chrome
  // navigation or a guarded browser Back/Forward traversal): pending work and
  // any recovery stash are cleared synchronously, so the confirmed leave is a
  // deliberate discard — never a silent save, never recoverable state left
  // behind.
  useEffect(() => {
    const ref = latest.current.discardHandlerRef;
    if (!ref) return;
    ref.current = () => {
      cancelAutosave();
      pendingRef.current = emptyPending();
      inFlightBatchRef.current = null;
      appRef.current.save = { state: "idle" };
      profileRootRef.current.editorDirty = false;
      profileRootRef.current.conflictProfile = null;
      profileRootRef.current.recoveredEditorState = null;
      profileEditorStateRef.current = null;
      clearRecoveryStash();
      latest.current.onDirtyStateChange?.(false);
      // Re-render so the displayed state reflects the deliberate discard
      // immediately (the confirmed navigation follows right after).
      render();
    };
    return () => {
      if (ref.current) ref.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // --- Preview focus management -------------------------------------------------------------------

  const previewKind = appRef.current.preview?.kind ?? null;
  useEffect(() => {
    if (root.kind !== "application") return;
    if (previewKind) {
      previouslyFocusedRef.current = document.activeElement as HTMLElement | null;
      previewDialogRef.current?.focus();
    } else if (previouslyFocusedRef.current) {
      previouslyFocusedRef.current.focus();
      previouslyFocusedRef.current = null;
    }
  }, [previewKind, root.kind]);

  // --- Rendering -------------------------------------------------------------------------------------

  const saveView = (): SaveView => {
    const s = appRef.current.save;
    if (s.state === "idle") return { state: "idle", dirty: hasPending(pendingRef.current) };
    return s;
  };

  const onSaveRetry = () => {
    // A conflict retry first re-bases on the freshly fetched detail, then
    // force-flushes; a plain error retries the flush directly.
    if (appRef.current.save.state === "conflict") void retryConflictSave();
    else void flushRef.current();
  };

  const onBack = () => void guardedNavigate(() => latest.current.navigation.goBack());

  // --- Board root -----------------------------------------------------------------------------

  if (root.kind === "board") {
    const b = boardRef.current;
    const Board = slots.board;
    return (
      <div className="rr-app">
        {/* Task 14 — the board slot owns the page h1; the header omits a
            competing title so the page keeps a single h1. */}
        <AppHeader onBack={onBack} />
        <main className="rr-app-main">
          {b.status === "loading" && !b.list ? (
            <p role="status" className="rr-app-loading">
              Loading applications…
            </p>
          ) : b.status === "error" && !b.list ? (
            <ErrorBanner
              error={b.error ?? "Applications could not be loaded."}
              actions={
                <button
                  type="button"
                  className="rr-app-secondary"
                  onClick={() => void loadBoard(epochRef.current, b.filter, 0, false)}
                >
                  Retry
                </button>
              }
            />
          ) : b.list ? (
            <Board
              items={b.list.items}
              counts={b.list.counts}
              total={b.list.total}
              loading={b.status === "loading" || b.loadingMore || b.deletingId != null}
              error={b.error}
              statusFilter={b.filter}
              onFilterChange={(status) => {
                boardRef.current.filter = status;
                void loadBoard(epochRef.current, status, 0, false);
              }}
              onOpen={(id) => latest.current.navigation.openApplication(id)}
              onDelete={(id) => void deleteFromBoard(id)}
              onLoadMore={() => {
                const cur = boardRef.current;
                if (cur.list && !cur.loadingMore) {
                  void loadBoard(epochRef.current, cur.filter, cur.list.items.length, true);
                }
              }}
              hasMore={b.list.items.length < b.list.total}
            />
          ) : null}
        </main>
      </div>
    );
  }

  // --- Profile root ----------------------------------------------------------------------------

  if (root.kind === "profile") {
    const p = profileRootRef.current;
    const Profile = slots.profile;
    const rt = returnToRef.current;
    const draftHasSnapshot =
      rt?.kind === "application" &&
      lastDetailRef.current?.id === rt.id &&
      lastDetailRef.current.draft?.snapshot != null;
    return (
      <div className="rr-app">
        {/* Task 14 — the profile slot owns the page h1; the header omits a
            competing title so the page keeps a single h1. */}
        <AppHeader onBack={onBack} />
        <main className="rr-app-main">
          {p.status === "loading" && !p.profile ? (
            <p role="status" className="rr-app-loading">
              Loading career profile…
            </p>
          ) : p.status === "error" && !p.profile ? (
            <ErrorBanner
              error={p.error ?? "The career profile could not be loaded."}
              actions={
                <button
                  type="button"
                  className="rr-app-secondary"
                  onClick={() => void loadProfileRoot(epochRef.current)}
                >
                  Retry
                </button>
              }
            />
          ) : p.profile ? (
            <Profile
              profile={p.profile}
              saving={p.saving}
              error={p.error}
              onSave={(body) => void saveProfileRoot(body)}
              onClear={clearProfileRoot}
              draftHasSnapshot={draftHasSnapshot}
              onReturnToDraft={returnToDraft}
              conflictProfile={p.conflictProfile}
              onResolveConflict={resolveProfileConflict}
              onDirtyChange={setProfileEditorDirty}
              initialEditorState={p.recoveredEditorState}
              onEditorStateSnapshot={(state) => {
                // Task 15 correction — keep the latest local editor state for
                // the concealment handoff, and consume the recovered handoff
                // once the editor has taken it (it initializes from it only
                // on mount).
                profileEditorStateRef.current = state;
                if (profileRootRef.current.recoveredEditorState != null) {
                  profileRootRef.current.recoveredEditorState = null;
                }
              }}
            />
          ) : null}
        </main>
      </div>
    );
  }

  // --- Prepare root -----------------------------------------------------------------------------

  if (root.kind === "prepare") {
    const p = prepareRef.current ?? freshPrepareState(root.handle);
    const entry = p.entry;
    const roleContext = entry?.role_context ?? null;
    const title = roleContext?.title ?? "Prepare application";
    const subtitle = [roleContext?.employer_label, roleContext?.work_mode]
      .filter((v): v is string => typeof v === "string" && v.length > 0)
      .join(" · ");
    return (
      <div className="rr-app">
        <AppHeader onBack={onBack} title={title} subtitle={subtitle} />
        <main className="rr-app-main">
          {p.status === "loading" && !entry ? (
            <p role="status" className="rr-app-loading">
              Checking the current role…
            </p>
          ) : null}
          {p.status === "error" && !entry ? (
            <ErrorBanner
              error={p.error ?? "The role could not be checked."}
              actions={
                <>
                  <button
                    type="button"
                    className="rr-app-secondary"
                    onClick={() => void loadEntry(epochRef.current, root.handle)}
                  >
                    Retry
                  </button>
                  <button
                    type="button"
                    className="rr-app-secondary"
                    onClick={() => latest.current.navigation.openBoard()}
                  >
                    Open applications board
                  </button>
                </>
              }
            />
          ) : null}
          {entry ? (
            <section className="rr-app-prepare" aria-label="Confirm application creation">
              {p.refreshing ? <p role="status">Checking for changes…</p> : null}
              {p.notice ? <NoticeBanner role="alert">{p.notice}</NoticeBanner> : null}
              <dl className="rr-app-rolefacts">
                <div>
                  <dt>Role</dt>
                  <dd>{roleContext?.title ?? "Unknown title"}</dd>
                </div>
                {roleContext?.employer_label ? (
                  <div>
                    <dt>Employer</dt>
                    <dd>{roleContext.employer_label}</dd>
                  </div>
                ) : null}
                {roleContext?.work_mode ? (
                  <div>
                    <dt>Work mode</dt>
                    <dd>{roleContext.work_mode}</dd>
                  </div>
                ) : null}
                {roleContext?.availability_state ? (
                  <div>
                    <dt>Availability</dt>
                    <dd>{roleContext.availability_state}</dd>
                  </div>
                ) : null}
                {roleContext?.denmark_eligibility ? (
                  <div>
                    <dt>Denmark eligibility</dt>
                    <dd>{roleContext.denmark_eligibility}</dd>
                  </div>
                ) : null}
              </dl>
              {entry.conflict || entry.state === "conflict" ? (
                <div className="rr-app-banner rr-app-banner-warn" role="alert">
                  <p>
                    {entry.reason ||
                      "Several applications already resolve to this role. Choose a record explicitly."}
                  </p>
                  <div className="rr-app-banner-actions">
                    <button
                      type="button"
                      className="rr-app-primary"
                      onClick={() => latest.current.navigation.openBoard()}
                    >
                      Choose on the applications board
                    </button>
                  </div>
                </div>
              ) : entry.state !== "resolved" || !entry.basis ? (
                <div className="rr-app-banner rr-app-banner-warn" role="alert">
                  <p>{entry.reason || "This role cannot take an application right now."}</p>
                  <div className="rr-app-banner-actions">
                    <button
                      type="button"
                      className="rr-app-secondary"
                      onClick={() => latest.current.navigation.openBoard()}
                    >
                      Open applications board
                    </button>
                  </div>
                </div>
              ) : (
                <div className="rr-app-banner-actions">
                  <button
                    type="button"
                    className="rr-app-primary"
                    disabled={p.creating}
                    onClick={() => void createFromEntry()}
                  >
                    {p.creating
                      ? "Creating…"
                      : entry.resumable_application_id != null
                        ? "Resume application"
                        : "Prepare application"}
                  </button>
                  <button
                    type="button"
                    className="rr-app-secondary"
                    onClick={() => {
                      returnToRef.current = { kind: "prepare", handle: root.handle };
                      latest.current.navigation.openProfile();
                    }}
                  >
                    Set up career profile
                  </button>
                </div>
              )}
              {p.createError ? <ErrorBanner error={p.createError} /> : null}
            </section>
          ) : null}
        </main>
      </div>
    );
  }

  // --- Application root --------------------------------------------------------------------------

  const a = appRef.current;
  const detail = a.detail;
  const displayed = detail ? applyPendingToDetail(detail, pendingRef.current) : null;
  const displayedDraft: Draft | null = displayed?.draft ?? null;

  if (!displayed) {
    return (
      <div className="rr-app">
        <AppHeader onBack={onBack} title="Application" />
        <main className="rr-app-main">
          {a.status === "error" ? (
            <ErrorBanner
              error={a.error ?? "The application could not be loaded."}
              actions={
                <>
                  <button
                    type="button"
                    className="rr-app-secondary"
                    onClick={() => void loadApplication(epochRef.current, root.id)}
                  >
                    Retry
                  </button>
                  <button
                    type="button"
                    className="rr-app-secondary"
                    onClick={() => latest.current.navigation.openBoard()}
                  >
                    Open applications board
                  </button>
                </>
              }
            />
          ) : (
            <p role="status" className="rr-app-loading">
              Loading application…
            </p>
          )}
        </main>
      </div>
    );
  }

  const title = displayed.role_context?.title ?? `Application ${displayed.id}`;
  const subtitle = subtitleOf(displayed);

  const previewOverlay =
    a.preview && displayedDraft ? (
      <PreviewOverlay
        kind={a.preview.kind}
        draft={displayedDraft}
        documentsPreview={slots.documentsPreview}
        onDownload={downloadDocument}
        onClose={closePreview}
        dialogRef={previewDialogRef}
      />
    ) : null;

  const identityBanner =
    displayed.identity.state !== "resolved" ? (
      <NoticeBanner>
        {displayed.identity.reason || "This record is kept without retained catalog content."}
      </NoticeBanner>
    ) : null;

  // Submitted: tracker view (the frozen snapshot is never editable here).
  if (displayed.status !== "preparing") {
    const Tracker = slots.tracker;
    return (
      <div className="rr-app">
        <AppHeader
          onBack={onBack}
          title={title}
          subtitle={subtitle}
          status={displayed.status}
          saveIndicator={<SaveIndicator save={saveView()} />}
        />
        {identityBanner}
        <SaveBanner
          save={saveView()}
          onRetry={onSaveRetry}
          onDiscard={() => void discardLocalChanges()}
        />
        {a.deleteError ? <ErrorBanner error={a.deleteError} /> : null}
        <main
          className="rr-app-main"
          tabIndex={-1}
          ref={trackerMainRef}
          aria-label="Application tracker"
        >
          <Tracker
            application={displayed}
            onTransition={(to, confirmSubmit) => void handleTransition(to, confirmSubmit)}
            onEditNotes={(notes) => onFieldChange({ kind: "notes", value: notes })}
            onEditReminder={(date) => onFieldChange({ kind: "reminder_date", value: date })}
            onDelete={() => void handleDeleteApplication()}
            onViewDocument={(kind) => openPreview(kind)}
            transitionError={a.transitionError}
          />
        </main>
        {previewOverlay}
      </div>
    );
  }

  // Preparing: the four-step workspace.
  const step = a.step;
  const editorsDisabled = a.save.state === "conflict" || a.transitioning;
  const missingCv = isMissingText(displayedDraft?.cv_text ?? null);
  const missingLetter = isMissingText(displayedDraft?.letter_text ?? null);
  const NotesReminder = slots.notesReminder;

  const stepContent = (): ReactNode => {
    if (step === "fit") {
      if (!a.profile) {
        return (
          <ErrorBanner
            error={a.profileError ?? PROFILE_LOAD_MESSAGE}
            actions={
              <button
                type="button"
                className="rr-app-secondary"
                onClick={() => void loadAppProfile(epochRef.current)}
              >
                Retry
              </button>
            }
          />
        );
      }
      const FitReview = slots.fitReview;
      return (
        <FitReview
          application={displayed}
          roleContext={displayed.role_context}
          profile={a.profile}
          onChange={onDraftChange}
          onRefreshEvidence={refreshEvidence}
          onConfirmApply={() => goToStep("apply")}
          error={
            a.save.state === "error" || a.save.state === "conflict" ? a.save.error : null
          }
        />
      );
    }
    if (!displayedDraft) return null;
    if (step === "cv") {
      const CvEditor = slots.cvEditor;
      return (
        <CvEditor
          draft={displayedDraft}
          disabled={editorsDisabled}
          onChange={onDraftChange}
          onPreview={() => openPreview("cv")}
        />
      );
    }
    if (step === "letter") {
      const LetterEditor = slots.letterEditor;
      return (
        <LetterEditor
          draft={displayedDraft}
          disabled={editorsDisabled}
          onChange={onDraftChange}
          onPreview={() => openPreview("letter")}
          stale={displayedLetterStale(displayedDraft, pendingRef.current)}
          onResolveStale={resolveStaleLetter}
        />
      );
    }
    const Handoff = slots.handoff;
    return (
      <>
        <div className="rr-app-documents" aria-label="Documents">
          <button
            type="button"
            className="rr-app-secondary"
            disabled={missingCv}
            onClick={() => openPreview("cv")}
          >
            {missingCv ? "CV missing" : "Preview CV"}
          </button>
          <button
            type="button"
            className="rr-app-secondary"
            disabled={missingLetter}
            onClick={() => openPreview("letter")}
          >
            {missingLetter ? "Letter missing" : "Preview letter"}
          </button>
        </div>
        <Handoff
          application={displayed}
          missingCv={missingCv}
          missingLetter={missingLetter}
          acknowledgements={a.acknowledgements}
          onAcknowledge={(kind, value) => {
            appRef.current.acknowledgements = {
              ...appRef.current.acknowledgements,
              [kind]: value,
            };
            render();
          }}
          onConfirmSubmit={() => void handleTransition("applied", true)}
          onCancel={() => goToStep("letter")}
          error={a.transitionError}
        />
      </>
    );
  };

  return (
    <div className="rr-app">
      <AppHeader
        onBack={onBack}
        title={title}
        subtitle={subtitle}
        status={displayed.status}
        saveIndicator={<SaveIndicator save={saveView()} />}
      />
      {identityBanner}
      {a.notice ? <NoticeBanner role="alert">{a.notice}</NoticeBanner> : null}
      <SaveBanner
        save={saveView()}
        onRetry={onSaveRetry}
        onDiscard={() => void discardLocalChanges()}
      />
      {/* Task 15 correction — a staged (uncaptured) fit selection is called
          out where the capture/discard decision matters (fit and apply
          steps): the final handoff is blocked until the owner captures the
          selection as evidence or discards it deliberately. */}
      {hasStagedSelection(pendingRef.current) && (step === "fit" || step === "apply") ? (
        <div className="rr-app-banner rr-app-banner-warn" role="alert">
          <p>{STAGED_SELECTION_BANNER}</p>
          <div className="rr-app-banner-actions">
            {step !== "fit" ? (
              <button
                type="button"
                className="rr-app-secondary"
                onClick={() => goToStep("fit")}
              >
                Go to Role fit
              </button>
            ) : null}
            <button
              type="button"
              className="rr-app-secondary"
              onClick={discardStagedFitSelection}
            >
              Discard uncaptured selection
            </button>
          </div>
        </div>
      ) : null}
      <Stepper current={step} disabled={a.transitioning} onJump={goToStep} />
      {/* Task 14 — the CV and letter editors render their OWN internal
          two-column (facts + preview) layout. Beside a fixed notes sidebar
          that became a narrow third column squeezing the document preview, so
          on the document steps the notes stack below the editor instead. */}
      <div
        className={
          step === "cv" || step === "letter"
            ? "rr-app-columns rr-app-columns-stacked"
            : "rr-app-columns"
        }
      >
        <main
          className="rr-app-main rr-app-steppanel"
          aria-label={STEP_LABELS[step]}
          tabIndex={-1}
          ref={stepPanelRef}
        >
          {stepContent()}
        </main>
        <aside className="rr-app-sidebar" aria-label="Private notes">
          <NotesReminder
            notes={displayed.notes}
            reminderDate={displayed.reminder_date}
            disabled={a.save.state === "conflict"}
            onChange={onFieldChange}
          />
        </aside>
      </div>
      <ActionBar
        step={step}
        onBack={() => {
          const prev = PREV_STEP[step];
          if (prev) goToStep(prev);
        }}
        onSaveExit={onBack}
        onNext={() => {
          const order: DraftProgress[] = ["fit", "cv", "letter", "apply"];
          const next = order[order.indexOf(step) + 1];
          if (next) goToStep(next);
        }}
      />
      {previewOverlay}
    </div>
  );
}

/**
 * Bind the task-10 document export helper without importing task 10 on this
 * branch. Task 14 calls this once with the real `renderDocumentHtml` and
 * renders the returned component with `WorkspaceControllerProps` (client,
 * navigation, root, slots).
 */
export function createWorkspaceController(
  documents: DocumentExport,
): ComponentType<WorkspaceControllerProps> {
  const BoundWorkspaceController = (props: WorkspaceControllerProps) => (
    <WorkspaceController {...props} documents={documents} />
  );
  BoundWorkspaceController.displayName = "BoundWorkspaceController";
  return BoundWorkspaceController;
}
