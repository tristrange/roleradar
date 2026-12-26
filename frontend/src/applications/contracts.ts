/**
 * M07B application workspace — shared TypeScript contracts (task 01, ADR 0010).
 *
 * This module FREEZES the frontend seam that tasks 07-12 implement and
 * consume. It mirrors `roleradar/applications/contracts.py` field-for-field
 * (that module owns the exact JSON spellings) and declares the typed ports:
 * the `ApplicationClient` HTTP interface (task 12 implements), the component
 * slot props (tasks 07-11 consume, task 12 binds), draft change events, and
 * navigation/editor callbacks. No component bodies, no HTTP implementation,
 * no shell wiring live here.
 *
 * Conventions (mirroring the Python contracts):
 * - Instants are UTC ISO-8601 strings; `reminder_date` and fact start/end
 *   dates are date-only (`YYYY-MM-DD`) strings with no time and no notification.
 * - `revision` fields are strict positive-integer optimistic-concurrency tokens.
 * - `basis` fields are opaque server-issued tokens: never interpreted or
 *   constructed client-side; mutation input is never trusted for vacancy
 *   identity, availability or display text. A basis is REQUIRED only for the
 *   FIRST submission (preparing -> applied); corrections among submitted
 *   statuses use the application revision alone, even after source loss.
 * - Booleans and IDs are strict: the server rejects coerced values ("yes",
 *   true-for-int, 0-for-date). Date-only fields are exact YYYY-MM-DD strings.
 * - Errors are redacted: an `ApplicationErrorBody` carries a frozen code and
 *   a static message, never an echo of input, documents, notes or tokens.
 * - Request byte budget: every mutation body must fit MAX_REQUEST_BYTES
 *   (16 KiB UTF-8). The client preflights the encoded size before sending.
 */

import type { ComponentType } from "react";
import type { EditorState } from "./profile/ProfileEditor";

// --- Bounded input limits (owned by roleradar/applications/contracts.py) ----
export const MAX_TEXT = 5000;
export const MAX_LINE = 500;
export const MAX_FACTS = 100;
export const MAX_SKILLS = 200;
export const MAX_SKILL_LEN = 80;
export const MAX_SELECTED = 100;
export const MAX_LIST_LIMIT = 50;
export const MAX_BASIS = 8192;
export const MAX_OVERRIDES = 100;
export const MAX_HISTORY = 200;
/**
 * Request byte budget (UTF-8 encoded body), matching the loopback and private
 * guards (16 KiB). The client MUST preflight `new TextEncoder().encode(body).length`
 * <= this before sending; the server rejects larger bodies with
 * `body_too_large` before parsing. A maximally populated profile can exceed
 * this — the client surfaces a safe "too large to save in one write" failure.
 * Flagged for task 13 if a larger dedicated /career-profile limit is needed.
 */
export const MAX_REQUEST_BYTES = 16 * 1024;

// --- Typed error codes (frozen; HTTP mapping owned by task 06) ---------------
export type ApplicationErrorCode =
  | "not_found"
  | "stale_revision"
  | "stale_target"
  | "stale_basis"
  | "invalid_transition"
  | "conflict"
  | "ambiguous_target"
  | "writer_busy"
  | "unavailable"
  | "validation_error"
  | "body_too_large";

export const ERROR_STATUS: Record<ApplicationErrorCode, number> = {
  not_found: 404,
  stale_revision: 409,
  stale_target: 409,
  stale_basis: 409,
  invalid_transition: 409,
  conflict: 409,
  ambiguous_target: 409,
  writer_busy: 503,
  unavailable: 503,
  validation_error: 422,
  body_too_large: 413,
};

export interface ApplicationErrorBody {
  error: ApplicationErrorCode;
  /** Static per-code message; never contains user input or private text. */
  message: string;
}

/** Error shape thrown by `ApplicationClient` implementations. */
export class ApplicationClientError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: ApplicationErrorCode,
    message: string,
  ) {
    super(message);
    this.name = "ApplicationClientError";
  }
}

// --- Career profile (singleton, revisioned) ----------------------------------

export interface SkillFactInput {
  /** null for a NEW skill (server assigns a stable ID); the current ID to edit. */
  fact_id: string | null;
  name: string;
}

export interface SkillFact {
  fact_id: string;
  name: string;
}

export interface EducationFactInput {
  fact_id: string | null;
  institution: string;
  credential: string | null;
  start_date: string | null; // date-only YYYY-MM-DD
  end_date: string | null; // date-only; null = ongoing
  note: string | null;
}

export interface EducationFact {
  fact_id: string;
  institution: string;
  credential: string | null;
  start_date: string | null;
  end_date: string | null;
  note: string | null;
}

export interface ExperienceFactInput {
  fact_id: string | null;
  role: string;
  organization: string | null;
  start_date: string | null;
  end_date: string | null;
  skills: string[];
  cv_line: string | null;
  evidence: string | null;
}

export interface ExperienceFact {
  fact_id: string;
  role: string;
  organization: string | null;
  start_date: string | null;
  end_date: string | null;
  skills: string[];
  cv_line: string | null;
  evidence: string | null;
}

export interface CareerProfile {
  revision: number;
  display_name: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  summary: string | null;
  education: EducationFact[];
  experience: ExperienceFact[];
  skills: SkillFact[];
  updated_at: string;
  cleared_at: string | null;
}

export interface CareerProfilePut {
  revision: number;
  display_name: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  summary: string | null;
  education: EducationFactInput[];
  experience: ExperienceFactInput[];
  skills: SkillFactInput[];
  /**
   * Explicit confirmed clear: nulls all content in the same revisioned write.
   * Must NOT be combined with any content field (ambiguous clear is rejected).
   * A populated profile cannot be emptied without this flag.
   */
  confirmed_clear: boolean;
}

// --- Evidence snapshot (draft-owned independent copy) -------------------------

export type ProfileFactKind = "experience" | "education" | "skill";

export interface ProfileFactSnapshot {
  fact_id: string;
  kind: ProfileFactKind;
  // Experience / education content (owner-authored only — never catalog fields):
  role: string | null;
  organization: string | null;
  institution: string | null;
  credential: string | null;
  start_date: string | null;
  end_date: string | null;
  skills: string[];
  cv_line: string | null;
  evidence: string | null;
  note: string | null;
  // Skill content (kind="skill"): the skill name, referenced by fact_id.
  skill: string | null;
}

export interface Snapshot {
  profile_revision: number;
  captured_at: string;
  /** Profile identity captured at snapshot time (independent copy) so a
   *  submitted document stays reconstructable after profile edit or clear. */
  display_name: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  summary: string | null;
  facts: ProfileFactSnapshot[];
}

export interface FactOverride {
  included: boolean;
  cv_line: string | null;
  evidence: string | null;
}

// --- Draft --------------------------------------------------------------------

/** The four workspace steps. Profile setup is a SEPARATE workspace root. */
export type DraftProgress = "fit" | "cv" | "letter" | "apply";

export interface Draft {
  revision: number;
  snapshot: Snapshot | null;
  overrides: Record<string, FactOverride>;
  selected_order: string[];
  cv_text: string | null;
  letter_text: string | null;
  letter_template: string | null;
  progress: DraftProgress | null;
  updated_at: string;
  /** True once submitted: the frozen submitted snapshot, read-only. The frozen
   *  cv_text/letter_text ARE the submitted documents (export source of truth). */
  frozen: boolean;
  /** True when the selection changed after the letter was last saved; the owner
   *  must explicitly keep or regenerate. Derived deterministically. */
  letter_stale: boolean;
}

export interface DraftPut {
  revision: number;
  /** Omitted = keep current; explicit null = clear (where nullable). */
  overrides?: Record<string, FactOverride> | null;
  selected_order?: string[] | null;
  cv_text?: string | null;
  letter_text?: string | null;
  letter_template?: string | null;
  progress?: DraftProgress | null;
  /** Deliberate evidence capture: both fields together or both omitted. */
  capture_profile_revision?: number | null;
  capture_fact_ids?: string[] | null;
}

// --- Target identity (read projection; never client-supplied) -----------------

export type TargetIdentityState =
  | "resolved"
  | "unlinked"
  | "stale"
  | "ambiguous"
  | "unavailable"
  | "missing"
  | "conflict";

export interface TargetIdentity {
  state: TargetIdentityState;
  target_handle: number;
  current_vacancy_id: number | null;
  anchor_occurrence_id: number | null;
  reason: string;
  /** Fresh server-issued basis for the next mutation; null when not writable. */
  basis: string | null;
}

// --- Role context (read-only detail projection; never persisted) --------------

export interface OccurrenceAttribution {
  source_key: string;
  source_name: string;
  /** The original public listing link (distinct from apply). */
  listing_url: string | null;
  /** Where applications go (distinct from listing). */
  apply_url: string | null;
  observed_at: string;
}

export interface RoleContext {
  title: string | null;
  employer_label: string | null;
  work_mode: string | null;
  denmark_eligibility: string | null;
  availability_state: string | null;
  availability_reason: string | null;
  occurrences: OccurrenceAttribution[];
}

// --- Entry context (read-only creation projection) -----------------------------

export interface EntryContext {
  handle: number;
  state: TargetIdentityState;
  /** Fresh application-creation basis (NEVER the M07A review token). */
  basis: string | null;
  /** Role context for display binding beside the Prepare action. */
  role_context: RoleContext | null;
  reason: string;
  /** Set when a record already resolves to this exact target (create-or-resume). */
  resumable_application_id: number | null;
  /** True when several records resolve here; the owner must choose explicitly. */
  conflict: boolean;
}

// --- Application aggregate ------------------------------------------------------

export type ApplicationStatus =
  | "preparing"
  | "applied"
  | "interview"
  | "offer"
  | "rejected"
  | "withdrawn";

export const SUBMITTED_STATUSES: readonly ApplicationStatus[] = [
  "applied",
  "interview",
  "offer",
  "rejected",
  "withdrawn",
];

export interface StatusEvent {
  from_status: ApplicationStatus | null;
  to_status: ApplicationStatus;
  recorded_at: string;
}

export interface ApplicationListItem {
  id: number;
  revision: number;
  status: ApplicationStatus;
  status_updated_at: string;
  identity_state: TargetIdentityState;
  /** Minimal current display fields, only for lawful linked records. */
  current_title: string | null;
  current_employer: string | null;
  has_draft: boolean;
  progress: DraftProgress | null;
  notes_present: boolean;
  reminder_date: string | null;
  updated_at: string;
}

export interface ApplicationList {
  items: ApplicationListItem[];
  total: number;
  limit: number;
  offset: number;
  counts: Record<string, number>;
}

export interface ApplicationListQuery {
  status?: ApplicationStatus | null;
  limit?: number;
  offset?: number;
}

export interface ApplicationDetail {
  id: number;
  revision: number;
  status: ApplicationStatus;
  status_updated_at: string;
  identity: TargetIdentity;
  /** Read-only role context projection; null when unlinked/withheld. */
  role_context: RoleContext | null;
  notes: string | null;
  reminder_date: string | null;
  draft: Draft | null;
  history: StatusEvent[];
  created_at: string;
  updated_at: string;
}

// --- Mutation bodies -------------------------------------------------------------

export interface CreateApplicationRequest {
  target_handle: number;
  /** Fresh application-creation basis from GET /applications/entry/{handle}. */
  basis: string;
}

export interface UpdateApplicationRequest {
  revision: number;
  notes?: string | null;
  reminder_date?: string | null; // date-only YYYY-MM-DD
  draft?: DraftPut | null;
}

export interface StatusTransitionRequest {
  revision: number;
  to_status: ApplicationStatus;
  /** Required (non-null) only for the FIRST submission; null for corrections. */
  basis: string | null;
  confirm_submit: boolean;
  /** Explicit missing-document acknowledgments (checked at first submission). */
  acknowledge_missing_cv: boolean;
  acknowledge_missing_letter: boolean;
}

export interface DeleteApplicationRequest {
  revision: number;
  /** Must be the strict JSON boolean true (not "yes", 1, or any truthy value). */
  confirm: boolean;
}

export interface DeleteResult {
  deleted: boolean;
  id: number;
}

// --- ApplicationClient (task 12 implements; tasks 07-11 consume via props) ------

/**
 * The typed HTTP port for the application workspace. Task 12 implements the
 * real fetch client; tests and unbound slices use typed doubles. Every method
 * maps directly onto the frozen routes; no method accepts catalog fields for
 * identity, availability or display text. Every mutation preflights the
 * UTF-8 body size against MAX_REQUEST_BYTES before sending.
 */
export interface ApplicationClient {
  getProfile(): Promise<CareerProfile>;
  putProfile(body: CareerProfilePut): Promise<CareerProfile>;
  /** On-demand, no-store creation-context read for the exact handle. */
  getEntryContext(handle: number): Promise<EntryContext>;
  listApplications(query: ApplicationListQuery): Promise<ApplicationList>;
  createOrResume(body: CreateApplicationRequest): Promise<ApplicationDetail>;
  getApplication(id: number): Promise<ApplicationDetail>;
  updateApplication(id: number, body: UpdateApplicationRequest): Promise<ApplicationDetail>;
  transitionStatus(id: number, body: StatusTransitionRequest): Promise<ApplicationDetail>;
  deleteApplication(id: number, body: DeleteApplicationRequest): Promise<DeleteResult>;
}

// --- Draft change events (editor -> workspace controller) ------------------------

export type DraftChangeEvent =
  | { kind: "cv_text"; value: string | null }
  | { kind: "letter_text"; value: string | null }
  | { kind: "letter_template"; value: string | null }
  | { kind: "progress"; value: DraftProgress | null }
  | { kind: "selected_order"; value: string[] }
  | { kind: "override"; fact_id: string; override: FactOverride }
  | { kind: "capture_evidence"; profile_revision: number; fact_ids: string[] };

export type ApplicationFieldChangeEvent =
  | { kind: "notes"; value: string | null }
  | { kind: "reminder_date"; value: string | null };

// --- Workspace root (discriminated) -------------------------------------------------

/**
 * The discriminated workspace root. Replaces a bare `applicationId: number | null`
 * which could not distinguish the board, career profile, or prepare entry.
 *  - { kind: "board" }        — the applications board / list root
 *  - { kind: "profile" }      — the career profile editor root (profile setup,
 *                                separate from the four draft steps)
 *  - { kind: "prepare"; handle } — start/create from a retained handle
 *  - { kind: "application"; id } — resume an existing application workspace
 */
export type WorkspaceRoot =
  | { kind: "board" }
  | { kind: "profile" }
  | { kind: "prepare"; handle: number }
  | { kind: "application"; id: number };

// --- Navigation callbacks ---------------------------------------------------------

export interface ApplicationNavigation {
  /** Open the workspace for an existing application (draft resumption). */
  openApplication(id: number): void;
  /** Start/create from a retained handle (fetches entry context first). */
  createFromHandle(targetHandle: number): void;
  /** Leave the workspace back to the originating surface (return target). */
  goBack(): void;
  /** Open the career profile editor (profile setup root). */
  openProfile(): void;
  /** Open the applications board root. */
  openBoard(): void;
  /** Jump to a workspace step (validated by the controller). */
  goToStep(step: DraftProgress): void;
}

// --- Component slot props (tasks 07-11 implement; task 12 binds) -------------------

/** Task 07 — entry points in the existing Copenhagen shell. */
export interface ApplicationEntrySlotProps {
  /** Current retained vacancy handle, when eligible. */
  targetHandle: number | null;
  /** Optional role context for the entry button label (from entry context). */
  roleContext?: { title: string | null; employer_label: string | null } | null;
  disabledReason: string | null;
  onPrepare: (targetHandle: number) => void;
  onOpenProfile: () => void;
}

/** Task 08 — applications board. */
export interface ApplicationBoardProps {
  items: ApplicationListItem[];
  counts: Record<string, number>;
  total: number;
  loading: boolean;
  error: ApplicationErrorBody | null;
  statusFilter: ApplicationStatus | null;
  onFilterChange: (status: ApplicationStatus | null) => void;
  onOpen: (id: number) => void;
  onDelete: (id: number) => void;
  onLoadMore: () => void;
  hasMore: boolean;
}

/** Task 08 — submitted application tracker (detail + history). */
export interface ApplicationTrackerProps {
  application: ApplicationDetail;
  onTransition: (to: ApplicationStatus, confirmSubmit: boolean) => void;
  onEditNotes: (notes: string | null) => void;
  onEditReminder: (date: string | null) => void;
  onDelete: () => void;
  onViewDocument: (kind: "cv" | "letter") => void;
  transitionError: ApplicationErrorBody | null;
}

/** Task 09 — career profile and evidence editor. */
export interface ProfileEditorProps {
  profile: CareerProfile;
  saving: boolean;
  error: ApplicationErrorBody | null;
  onSave: (body: CareerProfilePut) => void;
  onClear: (confirmed: boolean) => void;
  /** True when a draft already holds an independent snapshot (disclosed). */
  draftHasSnapshot: boolean;
  onReturnToDraft: () => void;
  /**
   * Task 14 integration (additive, optional): the fresh server profile fetched
   * after a stale_revision (409) save conflict. While set, the editor keeps
   * the owner's local edits untouched, shows this server version SEPARATELY,
   * and requires a deliberate retry-or-discard choice — never a blind
   * overwrite and never a silent reset of local state. Null when no conflict
   * is pending. The base `profile` prop stays at the revision the owner is
   * editing against until the conflict is resolved.
   */
  conflictProfile?: CareerProfile | null;
  /**
   * Task 14 integration (additive, optional): the owner's deliberate conflict
   * resolution. "discard" accepts the server version (the controller re-bases
   * the `profile` prop onto `conflictProfile`); "retry" is handled by the
   * editor re-saving its local edits against the conflict revision through
   * `onSave`. Both require the owner to have reviewed the server version.
   */
  onResolveConflict?: (choice: "retry" | "discard") => void;
  /**
   * Task 14 integration (additive, optional): reports whether the editor holds
   * unsaved local changes, so the host can guard navigation away from the
   * profile root (unsaved profile edits count as dirty workspace state).
   */
  onDirtyChange?: (dirty: boolean) => void;
  /**
   * Task 15 correction (additive, optional): volatile recovery handoff for
   * temporary concealment (visibility change / pagehide while the same page
   * stays alive). The controller keeps the editor's local state in page
   * memory ONLY and passes it back on remount after a fresh server read,
   * scoped to the base revision it was built against (a concurrent server
   * change arrives as `conflictProfile` instead). Never browser storage,
   * never URL content, never logs. Null when no recovery applies.
   */
  initialEditorState?: EditorState | null;
  /**
   * Task 15 correction (additive, optional): reports the current local editor
   * state (on mount and every edit) so the controller can hand it to the
   * volatile recovery stash on the explicit conceal signal.
   */
  onEditorStateSnapshot?: (state: EditorState) => void;
}

/** Task 10 — CV editor. */
export interface CvEditorProps {
  draft: Draft;
  disabled: boolean;
  onChange: (event: DraftChangeEvent) => void;
  onPreview: () => void;
}

/** Task 10 — letter editor. */
export interface LetterEditorProps {
  draft: Draft;
  disabled: boolean;
  onChange: (event: DraftChangeEvent) => void;
  onPreview: () => void;
  /** True when the selection changed after the letter was last saved. */
  stale: boolean;
  /** Explicit keep-or-regenerate resolution of a stale letter. */
  onResolveStale: (keep: boolean) => void;
}

/** Task 10 — shared document preview / local download. Receives the full draft
 *  (including the snapshot's captured profile identity) so the document is
 *  reconstructable independent of the current profile. */
export interface DocumentsPreviewProps {
  draft: Draft;
  kind: "cv" | "letter";
  onDownload: (kind: "cv" | "letter") => void;
  onClose: () => void;
}

/** Task 10 — deterministic document rendering/export (pure functions). */
export interface DocumentExport {
  /** Render a standalone local HTML document for print-to-PDF. Escapes all
   *  text; no remote resources, scripts, internal IDs or telemetry. */
  renderDocumentHtml(draft: Draft, kind: "cv" | "letter"): string;
}

/** Task 11 — role fit and review-before-apply. */
export interface FitReviewProps {
  application: ApplicationDetail;
  /** Current permissible role context (read projection; null when unlinked). */
  roleContext: RoleContext | null;
  profile: CareerProfile;
  onChange: (event: DraftChangeEvent) => void;
  onRefreshEvidence: () => void;
  onConfirmApply: () => void;
  error: ApplicationErrorBody | null;
}

/** Task 11 — deterministic evidence suggestions (pure; never claims a score). */
export interface EvidenceSuggestions {
  /** Suggest selectable fact IDs from the profile for the current target,
   *  based only on explicit evidence. Returns fact IDs, never invented text. */
  suggestFactIds(profile: CareerProfile, roleContext: RoleContext | null): string[];
}

/** Task 11 — shared private notes / reminder fields. */
export interface NotesReminderProps {
  notes: string | null;
  reminderDate: string | null;
  disabled: boolean;
  onChange: (event: ApplicationFieldChangeEvent) => void;
}

/** Task 11 — employer handoff (review-before-apply confirmation). */
export interface HandoffProps {
  application: ApplicationDetail;
  /** Missing-document detection (cv_text/letter_text absent). */
  missingCv: boolean;
  missingLetter: boolean;
  acknowledgements: { cv: boolean; letter: boolean };
  onAcknowledge: (kind: "cv" | "letter", value: boolean) => void;
  onConfirmSubmit: () => void;
  onCancel: () => void;
  error: ApplicationErrorBody | null;
}

/** Task 12 — root workspace controller slot bindings. */
export interface WorkspaceControllerProps {
  client: ApplicationClient;
  navigation: ApplicationNavigation;
  /** The discriminated workspace root (board | profile | prepare | application). */
  root: WorkspaceRoot;
  /** Feature slots injected by the integrator (task 14); typed doubles in tests. */
  slots: {
    board: ComponentType<ApplicationBoardProps>;
    tracker: ComponentType<ApplicationTrackerProps>;
    profile: ComponentType<ProfileEditorProps>;
    cvEditor: ComponentType<CvEditorProps>;
    letterEditor: ComponentType<LetterEditorProps>;
    documentsPreview: ComponentType<DocumentsPreviewProps>;
    fitReview: ComponentType<FitReviewProps>;
    notesReminder: ComponentType<NotesReminderProps>;
    handoff: ComponentType<HandoffProps>;
  };
}
