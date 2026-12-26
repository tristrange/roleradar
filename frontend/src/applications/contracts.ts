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
 *   dates are date-only (`YYYY-MM-DD`) with no time and no notification.
 * - `revision` fields are optimistic-concurrency tokens.
 * - `basis` fields are opaque server-issued tokens: never interpreted or
 *   constructed client-side; mutation input is never trusted for vacancy
 *   identity, availability or display text.
 * - Errors are redacted: an `ApplicationErrorBody` carries a frozen code and
 *   a static message, never an echo of input, documents, notes or tokens.
 */

import type { ComponentType } from "react";

// --- Bounded input limits (owned by roleradar/applications/contracts.py) ----
export const MAX_TEXT = 5000;
export const MAX_LINE = 500;
export const MAX_FACTS = 100;
export const MAX_SKILLS = 200;
export const MAX_SKILL_LEN = 80;
export const MAX_SELECTED = 100;
export const MAX_LIST_LIMIT = 50;
export const MAX_BASIS = 8192;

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
  | "validation_error";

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

export interface EducationFactInput {
  /** null for a NEW entry (server assigns a stable ID); the current ID to edit. */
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
  skills: string[];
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
  skills: string[];
  /** Explicit confirmed clear: nulls all content in the same revisioned write. */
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
  // Skill content:
  skill: string | null;
}

export interface Snapshot {
  profile_revision: number;
  captured_at: string;
  facts: ProfileFactSnapshot[];
}

export interface FactOverride {
  included: boolean;
  cv_line: string | null;
  evidence: string | null;
}

// --- Draft --------------------------------------------------------------------

export type DraftProgress = "profile" | "fit" | "documents" | "review";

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
  /** True once submitted: the frozen submitted snapshot, read-only. */
  frozen: boolean;
}

export interface DraftPut {
  revision: number;
  overrides?: Record<string, FactOverride> | null;
  selected_order?: string[] | null;
  cv_text?: string | null;
  letter_text?: string | null;
  letter_template?: string | null;
  progress?: DraftProgress | null;
  /** Deliberate evidence capture: validated against the current profile. */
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
  basis: string;
}

export interface UpdateApplicationRequest {
  revision: number;
  notes?: string | null;
  reminder_date?: string | null;
  draft?: DraftPut | null;
}

export interface StatusTransitionRequest {
  revision: number;
  to_status: ApplicationStatus;
  basis: string;
  confirm_submit: boolean;
}

export interface DeleteApplicationRequest {
  revision: number;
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
 * identity, availability or display text.
 */
export interface ApplicationClient {
  getProfile(): Promise<CareerProfile>;
  putProfile(body: CareerProfilePut): Promise<CareerProfile>;
  listApplications(query: ApplicationListQuery): Promise<ApplicationList>;
  createOrResume(body: CreateApplicationRequest): Promise<ApplicationDetail>;
  getApplication(id: number): Promise<ApplicationDetail>;
  updateApplication(id: number, body: UpdateApplicationRequest): Promise<ApplicationDetail>;
  transitionStatus(id: number, body: StatusTransitionRequest): Promise<ApplicationDetail>;
  deleteApplication(id: number, body: DeleteApplicationRequest): Promise<DeleteResult>;
}

// --- Draft change events (editor -> workspace controller) ------------------------

/** A single editable draft field change, emitted by document/fit editors. */
export type DraftChangeEvent =
  | { kind: "cv_text"; value: string | null }
  | { kind: "letter_text"; value: string | null }
  | { kind: "letter_template"; value: string | null }
  | { kind: "progress"; value: DraftProgress | null }
  | { kind: "selected_order"; value: string[] }
  | { kind: "override"; fact_id: string; override: FactOverride }
  | { kind: "capture_evidence"; profile_revision: number; fact_ids: string[] };

/** Notes / reminder changes (editable in every status). */
export type ApplicationFieldChangeEvent =
  | { kind: "notes"; value: string | null }
  | { kind: "reminder_date"; value: string | null };

// --- Navigation callbacks ---------------------------------------------------------

/** Navigation slots the workspace controller (task 12) provides to features. */
export interface ApplicationNavigation {
  /** Open the workspace for an existing application. */
  openApplication(id: number): void;
  /** Start/create from a retained vacancy handle with its fresh basis. */
  createFromHandle(targetHandle: number, basis: string): void;
  /** Leave the workspace back to the originating surface. */
  goBack(): void;
  /** Jump to a workspace step (validated by the controller). */
  goToStep(step: DraftProgress): void;
}

// --- Component slot props (tasks 07-11 implement; task 12 binds) -------------------

/** Task 07 — entry points in the existing Copenhagen shell. */
export interface ApplicationEntrySlotProps {
  /** Current retained vacancy handle + fresh creation basis, when eligible. */
  targetHandle: number | null;
  creationBasis: string | null;
  /** Optional role context for the entry button label (read projection). */
  roleContext?: { title: string | null; employer_label: string | null } | null;
  disabledReason: string | null;
  onPrepare: (targetHandle: number, basis: string) => void;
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
  /** Set when a changed selection marks the letter stale (keep or regenerate). */
  stale: boolean;
  onResolveStale: (keep: boolean) => void;
}

/** Task 10 — shared document preview / local download. */
export interface DocumentsPreviewProps {
  draft: Draft;
  kind: "cv" | "letter";
  onDownload: (kind: "cv" | "letter") => void;
  onClose: () => void;
}

/** Task 11 — role fit and review-before-apply. */
export interface FitReviewProps {
  application: ApplicationDetail;
  /** Current permissible role context (read projection; null when unlinked). */
  roleContext: {
    title: string | null;
    employer_label: string | null;
    apply_url: string | null;
    source_keys: string[];
  } | null;
  profile: CareerProfile;
  onChange: (event: DraftChangeEvent) => void;
  onRefreshEvidence: () => void;
  onConfirmApply: () => void;
  error: ApplicationErrorBody | null;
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
  /** Missing-document acknowledgments required before handoff. */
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
  /** The application being worked, or null for the board/profile roots. */
  applicationId: number | null;
}
