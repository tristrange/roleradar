/**
 * Shared test harness for the M07B workspace controller (task 12).
 *
 * Provides typed fake slots (no imports from unfinished branches), a fake
 * navigation port, a fake DocumentExport, and an in-memory FakeBackend that
 * implements the ApplicationClient port with realistic revision semantics
 * (stale_revision on mismatch, deterministic letter_stale derivation,
 * append-only history). All data is synthetic (task-01 fixtures).
 */

import { render } from "@testing-library/react";
import { useEffect } from "react";
import type { ReactElement } from "react";
import { vi, type Mock } from "vitest";
import {
  ApplicationClientError,
  ERROR_STATUS,
  type ApplicationBoardProps,
  type ApplicationClient,
  type ApplicationDetail,
  type ApplicationErrorCode,
  type ApplicationList,
  type ApplicationListQuery,
  type ApplicationTrackerProps,
  type CareerProfile,
  type CareerProfilePut,
  type CreateApplicationRequest,
  type DeleteApplicationRequest,
  type DeleteResult,
  type DocumentsPreviewProps,
  type Draft,
  type DraftProgress,
  type EntryContext,
  type FitReviewProps,
  type HandoffProps,
  type CvEditorProps,
  type LetterEditorProps,
  type NotesReminderProps,
  type ProfileEditorProps,
  type StatusTransitionRequest,
  type UpdateApplicationRequest,
  type WorkspaceControllerProps,
  type WorkspaceRoot,
} from "../contracts";
import {
  APPLICATION_LIST,
  APPLICATION_NORMAL,
  ENTRY_CONTEXT,
  PROFILE_NORMAL,
} from "../fixtures";
import { WorkspaceController } from "./WorkspaceController";

export function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

// --- Fake navigation + documents -------------------------------------------------

export interface FakeNavigation {
  openApplication: Mock<(id: number) => void>;
  createFromHandle: Mock<(targetHandle: number) => void>;
  goBack: Mock<() => void>;
  openProfile: Mock<() => void>;
  openBoard: Mock<() => void>;
  goToStep: Mock<(step: DraftProgress) => void>;
}

export function createNavigation(): FakeNavigation {
  return {
    openApplication: vi.fn<(id: number) => void>(),
    createFromHandle: vi.fn<(targetHandle: number) => void>(),
    goBack: vi.fn<() => void>(),
    openProfile: vi.fn<() => void>(),
    openBoard: vi.fn<() => void>(),
    goToStep: vi.fn<(step: DraftProgress) => void>(),
  };
}

export interface FakeDocuments {
  renderDocumentHtml: Mock<(draft: Draft, kind: "cv" | "letter") => string>;
}

export function createDocuments(): FakeDocuments {
  return {
    renderDocumentHtml: vi.fn((draft: Draft, kind: "cv" | "letter") =>
      `<!doctype html><title>${kind}</title><body>${(kind === "cv" ? draft.cv_text : draft.letter_text) ?? ""}</body>`,
    ),
  };
}

// --- Typed fake slots ---------------------------------------------------------------

export interface SeenSlots {
  board?: ApplicationBoardProps;
  tracker?: ApplicationTrackerProps;
  profile?: ProfileEditorProps;
  cvEditor?: CvEditorProps;
  letterEditor?: LetterEditorProps;
  documentsPreview?: DocumentsPreviewProps;
  fitReview?: FitReviewProps;
  notesReminder?: NotesReminderProps;
  handoff?: HandoffProps;
}

export function createFakeSlots(): {
  slots: WorkspaceControllerProps["slots"];
  seen: SeenSlots;
} {
  const seen: SeenSlots = {};
  const slots: WorkspaceControllerProps["slots"] = {
    board: (props) => {
      seen.board = props;
      return (
        <div data-testid="slot-board">
          <span data-testid="board-total">{props.total}</span>
          <span data-testid="board-hasmore">{String(props.hasMore)}</span>
          {props.error ? <span role="alert">{props.error.message}</span> : null}
          {props.items.map((i) => (
            <button key={i.id} onClick={() => props.onOpen(i.id)}>
              open-{i.id}
            </button>
          ))}
          <button onClick={() => props.onFilterChange("applied")}>filter-applied</button>
          <button onClick={() => props.onFilterChange(null)}>filter-all</button>
          <button onClick={() => props.items[0] && props.onDelete(props.items[0].id)}>
            delete-first
          </button>
          <button onClick={props.onLoadMore}>load-more</button>
        </div>
      );
    },
    tracker: (props) => {
      seen.tracker = props;
      return (
        <div data-testid="slot-tracker">
          <span data-testid="tracker-status">{props.application.status}</span>
          {props.transitionError ? <span role="alert">{props.transitionError.message}</span> : null}
          <button onClick={() => props.onTransition("interview", false)}>to-interview</button>
          <button onClick={() => props.onEditNotes("tracker note")}>edit-notes</button>
          <button onClick={() => props.onEditReminder("2027-03-01")}>edit-reminder</button>
          <button onClick={props.onDelete}>delete-app</button>
          <button onClick={() => props.onViewDocument("cv")}>view-cv</button>
        </div>
      );
    },
    profile: (props) => {
      seen.profile = props;
      // Task 15 — exercise the recovery snapshot channel like the real editor:
      // report a local state on mount and when the test edits locally.
      useEffect(() => {
        props.onEditorStateSnapshot?.({
          displayName: props.profile.display_name ?? "",
          contactEmail: props.profile.contact_email ?? "",
          contactPhone: props.profile.contact_phone ?? "",
          summary: props.profile.summary ?? "",
          education: [],
          experience: [],
          skills: [],
        });
        // eslint-disable-next-line react-hooks/exhaustive-deps
      }, []);
      return (
        <div data-testid="slot-profile">
          <span data-testid="profile-name">{props.profile.display_name ?? "empty"}</span>
          <span data-testid="profile-saving">{String(props.saving)}</span>
          <span data-testid="profile-has-snapshot">{String(props.draftHasSnapshot)}</span>
          <span data-testid="profile-initial-state">
            {props.initialEditorState != null ? "recovered" : "none"}
          </span>
          {props.error ? <span role="alert">{props.error.message}</span> : null}
          <button
            onClick={() => {
              // Task 15 — simulate a local unsaved edit: report the state and
              // the dirty flag like the real editor does.
              props.onEditorStateSnapshot?.({
                displayName: "Unsaved Local Name",
                contactEmail: "",
                contactPhone: "",
                summary: "",
                education: [],
                experience: [],
                skills: [],
              });
              props.onDirtyChange?.(true);
            }}
          >
            edit-profile-locally
          </button>
          <button
            onClick={() =>
              props.onSave({
                revision: props.profile.revision,
                display_name: props.profile.display_name,
                contact_email: props.profile.contact_email,
                contact_phone: props.profile.contact_phone,
                summary: "Updated summary",
                education: props.profile.education,
                experience: props.profile.experience,
                skills: props.profile.skills,
                confirmed_clear: false,
              })
            }
          >
            save-profile
          </button>
          <button onClick={() => props.onClear(true)}>clear-profile</button>
          <button onClick={props.onReturnToDraft}>return-to-draft</button>
        </div>
      );
    },
    cvEditor: (props) => {
      seen.cvEditor = props;
      return (
        <div data-testid="slot-cv">
          <span data-testid="cv-text">{props.draft.cv_text ?? ""}</span>
          <span data-testid="cv-disabled">{String(props.disabled)}</span>
          <button
            disabled={props.disabled}
            onClick={() => props.onChange({ kind: "cv_text", value: "Edited CV text" })}
          >
            edit-cv
          </button>
          <button onClick={props.onPreview}>preview-cv</button>
        </div>
      );
    },
    letterEditor: (props) => {
      seen.letterEditor = props;
      return (
        <div data-testid="slot-letter">
          <span data-testid="letter-text">{props.draft.letter_text ?? ""}</span>
          <span data-testid="letter-stale">{String(props.stale)}</span>
          <button
            disabled={props.disabled}
            onClick={() => props.onChange({ kind: "letter_text", value: "Edited letter" })}
          >
            edit-letter
          </button>
          <button disabled={props.disabled} onClick={() => props.onResolveStale(true)}>
            keep-letter
          </button>
          <button disabled={props.disabled} onClick={() => props.onResolveStale(false)}>
            regen-letter
          </button>
          <button onClick={props.onPreview}>preview-letter</button>
        </div>
      );
    },
    documentsPreview: (props) => {
      seen.documentsPreview = props;
      return (
        <div data-testid="slot-preview">
          <span data-testid="preview-kind">{props.kind}</span>
          <button onClick={() => props.onDownload(props.kind)}>download</button>
          <button onClick={props.onClose}>close-preview</button>
        </div>
      );
    },
    fitReview: (props) => {
      seen.fitReview = props;
      const factCount =
        props.profile.experience.length +
        props.profile.education.length +
        props.profile.skills.length;
      return (
        <div data-testid="slot-fit">
          <span data-testid="fit-facts">{factCount}</span>
          <span data-testid="fit-title">{props.roleContext?.title ?? "none"}</span>
          {props.error ? <span role="alert">{props.error.message}</span> : null}
          <button onClick={props.onRefreshEvidence}>refresh-evidence</button>
          <button onClick={props.onConfirmApply}>confirm-apply</button>
          <button onClick={() => props.onChange({ kind: "selected_order", value: ["exp-01"] })}>
            select-facts
          </button>
          <button
            onClick={() => {
              // Codex review fix test: pure reorder of the current selection
              // (same fact IDs, reversed order) — must NOT be staged.
              const current = props.application.draft?.selected_order ?? [];
              props.onChange({ kind: "selected_order", value: [...current].reverse() });
            }}
          >
            reorder-facts
          </button>
          <button
            onClick={() =>
              props.onChange({
                kind: "capture_evidence",
                profile_revision: props.profile.revision,
                fact_ids: ["exp-01", "skill-01"],
              })
            }
          >
            capture-evidence
          </button>
        </div>
      );
    },
    notesReminder: (props) => {
      seen.notesReminder = props;
      return (
        <div data-testid="slot-notes">
          <span data-testid="notes-value">{props.notes ?? ""}</span>
          <button onClick={() => props.onChange({ kind: "notes", value: "Updated note" })}>
            edit-notes
          </button>
          <button onClick={() => props.onChange({ kind: "reminder_date", value: "2027-02-01" })}>
            edit-reminder
          </button>
        </div>
      );
    },
    handoff: (props) => {
      seen.handoff = props;
      return (
        <div data-testid="slot-handoff">
          <span data-testid="handoff-missing-cv">{String(props.missingCv)}</span>
          <span data-testid="handoff-missing-letter">{String(props.missingLetter)}</span>
          <span data-testid="handoff-ack-cv">{String(props.acknowledgements.cv)}</span>
          <span data-testid="handoff-ack-letter">{String(props.acknowledgements.letter)}</span>
          {props.error ? <span role="alert">{props.error.message}</span> : null}
          <button onClick={() => props.onAcknowledge("cv", true)}>ack-cv</button>
          <button onClick={() => props.onAcknowledge("letter", true)}>ack-letter</button>
          <button onClick={props.onConfirmSubmit}>confirm-submit</button>
          <button onClick={props.onCancel}>cancel-handoff</button>
        </div>
      );
    },
  };
  return { slots, seen };
}

// --- In-memory fake backend ------------------------------------------------------------

export interface BackendOptions {
  detail?: ApplicationDetail;
  profile?: CareerProfile;
  list?: ApplicationList;
  entry?: EntryContext;
}

export class FakeBackend implements ApplicationClient {
  detail: ApplicationDetail;
  profile: CareerProfile;
  list: ApplicationList;
  entry: EntryContext;

  updates: UpdateApplicationRequest[] = [];
  transitions: StatusTransitionRequest[] = [];
  deletes: { id: number; body: DeleteApplicationRequest }[] = [];
  creates: CreateApplicationRequest[] = [];
  profilePuts: CareerProfilePut[] = [];
  listQueries: ApplicationListQuery[] = [];
  entryReads: number[] = [];
  detailReads = 0;

  failNextUpdate: ApplicationErrorCode | null = null;
  failNextTransition: ApplicationErrorCode | null = null;
  failNextList: ApplicationErrorCode | null = null;
  createFailures: ApplicationErrorCode[] = [];
  /** Optional sequence of entry responses; shifts one per read when set. */
  entrySequence: EntryContext[] = [];
  updateGate: { promise: Promise<void> } | null = null;
  createGate: { promise: Promise<ApplicationDetail> } | null = null;
  transitionGate: { promise: Promise<void> } | null = null;
  entryGate: { promise: Promise<EntryContext> } | null = null;
  /** Task 15 correction — hold a recovery read across a second concealment. */
  profileGate: { promise: Promise<void> } | null = null;
  detailGate: { promise: Promise<void> } | null = null;

  constructor(options: BackendOptions = {}) {
    this.detail = structuredClone(options.detail ?? APPLICATION_NORMAL);
    this.profile = structuredClone(options.profile ?? PROFILE_NORMAL);
    this.list = structuredClone(options.list ?? APPLICATION_LIST);
    this.entry = structuredClone(options.entry ?? ENTRY_CONTEXT);
  }

  get revision(): number {
    return this.detail.revision;
  }

  private fail(code: ApplicationErrorCode): never {
    throw new ApplicationClientError(ERROR_STATUS[code], code, `fake ${code}`);
  }

  async getProfile(): Promise<CareerProfile> {
    const gate = this.profileGate;
    this.profileGate = null;
    if (gate) await gate.promise;
    return structuredClone(this.profile);
  }

  async putProfile(body: CareerProfilePut): Promise<CareerProfile> {
    this.profilePuts.push(structuredClone(body));
    if (body.revision !== this.profile.revision) this.fail("stale_revision");
    if (body.confirmed_clear) {
      this.profile = {
        ...this.profile,
        revision: this.profile.revision + 1,
        display_name: null,
        contact_email: null,
        contact_phone: null,
        summary: null,
        education: [],
        experience: [],
        skills: [],
        cleared_at: "2026-12-23T00:00:00Z",
      };
    } else {
      // The fake keeps server-assigned fact IDs; scalar fields follow the body.
      this.profile = {
        ...this.profile,
        revision: this.profile.revision + 1,
        display_name: body.display_name,
        contact_email: body.contact_email,
        contact_phone: body.contact_phone,
        summary: body.summary,
        cleared_at: null,
      };
    }
    return structuredClone(this.profile);
  }

  async getEntryContext(handle: number): Promise<EntryContext> {
    this.entryReads.push(handle);
    const gate = this.entryGate;
    this.entryGate = null;
    if (gate) return gate.promise;
    const sequenced = this.entrySequence.shift();
    return structuredClone({ ...(sequenced ?? this.entry), handle });
  }

  async listApplications(query: ApplicationListQuery): Promise<ApplicationList> {
    this.listQueries.push(structuredClone(query));
    if (this.failNextList) {
      const code = this.failNextList;
      this.failNextList = null;
      this.fail(code);
    }
    return structuredClone(this.list);
  }

  async createOrResume(body: CreateApplicationRequest): Promise<ApplicationDetail> {
    this.creates.push(structuredClone(body));
    const failure = this.createFailures.shift();
    if (failure) this.fail(failure);
    const gate = this.createGate;
    this.createGate = null;
    if (gate) return gate.promise;
    return structuredClone(this.detail);
  }

  async getApplication(id: number): Promise<ApplicationDetail> {
    this.detailReads += 1;
    void id;
    const gate = this.detailGate;
    this.detailGate = null;
    if (gate) await gate.promise;
    return structuredClone(this.detail);
  }

  async updateApplication(id: number, body: UpdateApplicationRequest): Promise<ApplicationDetail> {
    void id;
    this.updates.push(structuredClone(body));
    const gate = this.updateGate;
    this.updateGate = null;
    if (gate) await gate.promise;
    if (this.failNextUpdate) {
      const code = this.failNextUpdate;
      this.failNextUpdate = null;
      this.fail(code);
    }
    if (body.revision !== this.detail.revision) this.fail("stale_revision");
    const next = structuredClone(this.detail);
    if (body.notes !== undefined) next.notes = body.notes;
    if (body.reminder_date !== undefined) next.reminder_date = body.reminder_date;
    if (body.draft && next.draft) {
      const dr = body.draft;
      const draft = next.draft;
      if (dr.overrides != null) draft.overrides = dr.overrides;
      if (dr.selected_order != null) {
        draft.selected_order = dr.selected_order;
        // Deterministic staleness: a selection write without a letter write
        // marks an existing letter stale.
        if (dr.letter_text === undefined && draft.letter_text != null) draft.letter_stale = true;
      }
      if (dr.cv_text !== undefined) draft.cv_text = dr.cv_text;
      if (dr.letter_text !== undefined) {
        draft.letter_text = dr.letter_text;
        draft.letter_stale = false;
      }
      if (dr.letter_template != null) draft.letter_template = dr.letter_template;
      if (dr.progress !== undefined) draft.progress = dr.progress;
      if (dr.capture_profile_revision != null && dr.capture_fact_ids != null) {
        draft.snapshot = {
          profile_revision: dr.capture_profile_revision,
          captured_at: "2026-12-23T00:00:00Z",
          display_name: this.profile.display_name,
          contact_email: this.profile.contact_email,
          contact_phone: this.profile.contact_phone,
          summary: this.profile.summary,
          facts: [],
        };
      }
    }
    next.revision = this.detail.revision + 1;
    if (next.draft) next.draft.revision = next.revision;
    this.detail = next;
    return structuredClone(next);
  }

  async transitionStatus(id: number, body: StatusTransitionRequest): Promise<ApplicationDetail> {
    void id;
    this.transitions.push(structuredClone(body));
    const gate = this.transitionGate;
    this.transitionGate = null;
    if (gate) await gate.promise;
    if (this.failNextTransition) {
      const code = this.failNextTransition;
      this.failNextTransition = null;
      this.fail(code);
    }
    if (body.revision !== this.detail.revision) this.fail("stale_revision");
    const next = structuredClone(this.detail);
    next.history = [
      ...next.history,
      {
        from_status: next.status,
        to_status: body.to_status,
        recorded_at: "2026-12-23T00:00:00Z",
      },
    ];
    next.status = body.to_status;
    next.status_updated_at = "2026-12-23T00:00:00Z";
    if (body.to_status !== "preparing" && next.draft) next.draft.frozen = true;
    next.revision = this.detail.revision + 1;
    this.detail = next;
    return structuredClone(next);
  }

  async deleteApplication(id: number, body: DeleteApplicationRequest): Promise<DeleteResult> {
    this.deletes.push({ id, body: structuredClone(body) });
    // Revision is checked against the record the caller actually saw: the
    // list row when present, else the loaded detail.
    const item = this.list.items.find((i) => i.id === id);
    const expected = item ? item.revision : this.detail.revision;
    if (body.revision !== expected) this.fail("stale_revision");
    return { deleted: true, id };
  }
}

// --- Render helper -----------------------------------------------------------------------

export interface Harness {
  navigation: FakeNavigation;
  documents: FakeDocuments;
  seen: SeenSlots;
  ui: (root: WorkspaceRoot) => ReactElement;
}

export function createHarness(
  client: ApplicationClient,
  options: {
    autosaveDelayMs?: number;
    onDirtyStateChange?: (dirty: boolean) => void;
    /** Task 15 — host channels for concealment/discard tests. */
    concealHandlerRef?: { current: (() => void) | null };
    discardHandlerRef?: { current: (() => void) | null };
  } = {},
): Harness {
  const navigation = createNavigation();
  const documents = createDocuments();
  const { slots, seen } = createFakeSlots();
  const ui = (root: WorkspaceRoot) => (
    <WorkspaceController
      client={client}
      navigation={navigation}
      root={root}
      slots={slots}
      documents={documents}
      autosaveDelayMs={options.autosaveDelayMs ?? 0}
      onDirtyStateChange={options.onDirtyStateChange}
      concealHandlerRef={options.concealHandlerRef}
      discardHandlerRef={options.discardHandlerRef}
    />
  );
  return { navigation, documents, seen, ui };
}

export function renderHarness(harness: Harness, root: WorkspaceRoot) {
  return render(harness.ui(root));
}
