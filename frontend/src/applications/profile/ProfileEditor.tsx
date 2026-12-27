/**
 * Task 09 — Career profile and evidence editor (M07B, ADR 0010).
 *
 * The editable master career profile: display name, contact lines, summary,
 * and ordered education / experience / skill facts with server-assigned
 * stable IDs. New facts carry `fact_id: null` until the server assigns one;
 * reorders and edits never regenerate an existing ID.
 *
 * This component is intentionally self-contained: it owns only local edit
 * state and renders the editor. All persistence goes through the injected
 * `onSave` / `onClear` callbacks (the workspace controller, task 12, wires
 * them to the ApplicationClient). Unsaved text is never written to browser
 * storage; nothing is inferred; no file parsing or AI is involved.
 *
 * Accessibility: every control is a native button / input / textarea /
 * details element. Reordering uses explicit up/down buttons (never
 * drag-only), so keyboard and touch users have full parity.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import {
  MAX_FACTS,
  MAX_LINE,
  MAX_REQUEST_BYTES,
  MAX_SKILL_LEN,
  MAX_SKILLS,
  MAX_TEXT,
} from "../contracts";
import type {
  CareerProfile,
  CareerProfilePut,
  EducationFactInput,
  ExperienceFactInput,
  ProfileEditorProps,
  SkillFactInput,
} from "../contracts";
import { Icon } from "../../design/Icon";
import "./profile.css";

// --- Local editable state -----------------------------------------------------
// Each editable fact carries a stable client `key` for React rendering plus
// the wire `fact_id` (null for new facts until the server assigns one).
// Text fields use "" locally; they serialize to null on the wire when empty.

interface EditableSkill {
  key: string;
  fact_id: string | null;
  name: string;
}

interface EditableEducation {
  key: string;
  fact_id: string | null;
  institution: string;
  credential: string;
  start_date: string;
  end_date: string;
  note: string;
}

interface EditableExperience {
  key: string;
  fact_id: string | null;
  role: string;
  organization: string;
  start_date: string;
  end_date: string;
  /** Comma-separated input; parsed to string[] on save. */
  skillsText: string;
  cv_line: string;
  evidence: string;
}

/**
 * Task 15 correction — exported for the volatile recovery handoff: the
 * workspace controller keeps this state in page memory only (never browser
 * storage, URL or logs) across temporary concealment and hands it back on
 * remount, scoped to the profile revision it was built against.
 */
export interface EditorState {
  displayName: string;
  contactEmail: string;
  contactPhone: string;
  summary: string;
  education: EditableEducation[];
  experience: EditableExperience[];
  skills: EditableSkill[];
}

// --- Helpers ------------------------------------------------------------------

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

function isValidDateOnly(v: string): boolean {
  if (v === "") return true; // empty = null on wire
  if (!DATE_RE.test(v)) return false;
  const d = new Date(v + "T00:00:00Z");
  return !isNaN(d.getTime()) && d.toISOString().slice(0, 10) === v;
}

function parseSkills(text: string): string[] {
  return text
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
}

function strOrNull(v: string): string | null {
  const trimmed = v.trim();
  return trimmed === "" ? null : trimmed;
}

function profileToState(profile: CareerProfile): EditorState {
  return {
    displayName: profile.display_name ?? "",
    contactEmail: profile.contact_email ?? "",
    contactPhone: profile.contact_phone ?? "",
    summary: profile.summary ?? "",
    education: profile.education.map((e) => ({
      key: e.fact_id,
      fact_id: e.fact_id,
      institution: e.institution,
      credential: e.credential ?? "",
      start_date: e.start_date ?? "",
      end_date: e.end_date ?? "",
      note: e.note ?? "",
    })),
    experience: profile.experience.map((e) => ({
      key: e.fact_id,
      fact_id: e.fact_id,
      role: e.role,
      organization: e.organization ?? "",
      start_date: e.start_date ?? "",
      end_date: e.end_date ?? "",
      skillsText: e.skills.join(", "),
      cv_line: e.cv_line ?? "",
      evidence: e.evidence ?? "",
    })),
    skills: profile.skills.map((s) => ({
      key: s.fact_id,
      fact_id: s.fact_id,
      name: s.name,
    })),
  };
}

function isStateEmpty(state: EditorState): boolean {
  return (
    state.displayName.trim() === "" &&
    state.contactEmail.trim() === "" &&
    state.contactPhone.trim() === "" &&
    state.summary.trim() === "" &&
    state.education.length === 0 &&
    state.experience.length === 0 &&
    state.skills.length === 0
  );
}

function buildPutBody(state: EditorState, revision: number): CareerProfilePut {
  const education: EducationFactInput[] = state.education.map((e) => ({
    fact_id: e.fact_id,
    institution: e.institution.trim(),
    credential: strOrNull(e.credential),
    start_date: strOrNull(e.start_date),
    end_date: strOrNull(e.end_date),
    note: strOrNull(e.note),
  }));
  const experience: ExperienceFactInput[] = state.experience.map((e) => ({
    fact_id: e.fact_id,
    role: e.role.trim(),
    organization: strOrNull(e.organization),
    start_date: strOrNull(e.start_date),
    end_date: strOrNull(e.end_date),
    skills: parseSkills(e.skillsText),
    cv_line: strOrNull(e.cv_line),
    evidence: strOrNull(e.evidence),
  }));
  const skills: SkillFactInput[] = state.skills.map((s) => ({
    fact_id: s.fact_id,
    name: s.name.trim(),
  }));
  return {
    revision,
    display_name: strOrNull(state.displayName),
    contact_email: strOrNull(state.contactEmail),
    contact_phone: strOrNull(state.contactPhone),
    summary: strOrNull(state.summary),
    education,
    experience,
    skills,
    confirmed_clear: false,
  };
}

function utf8ByteLength(body: CareerProfilePut): number {
  return new TextEncoder().encode(JSON.stringify(body)).length;
}

/**
 * Task 14 — merge a successful save response into the local editor state when
 * the owner kept editing WHILE the save was in flight. The server response is
 * the canonical base (it carries the server-assigned fact IDs), but edits made
 * during the flight must survive: scalar fields keep the newer local value,
 * and fact rows keep their current content and order while their `fact_id` is
 * fixed up from the server response (matched by stable client key, then by
 * fact_id, then by position for facts that were new at save time). Facts added
 * during the flight were never sent, so they correctly keep `fact_id: null`.
 */
function mergeSaveResponse(
  atSave: EditorState,
  current: EditorState,
  server: CareerProfile,
): EditorState {
  const serverState = profileToState(server);
  const scalar = (
    key: "displayName" | "contactEmail" | "contactPhone" | "summary",
  ): string => (current[key] !== atSave[key] ? current[key] : serverState[key]);

  const mergeKind = <T extends { key: string; fact_id: string | null }>(
    atSaveArr: T[],
    currentArr: T[],
    serverArr: T[],
  ): T[] => {
    // Map each at-save client key to the server-assigned fact_id.
    const serverIdByKey = new Map<string, string | null>();
    const usedServer = new Set<number>();
    for (const f of atSaveArr) {
      if (f.fact_id === null) continue;
      const idx = serverArr.findIndex((s, i) => !usedServer.has(i) && s.fact_id === f.fact_id);
      if (idx >= 0) {
        usedServer.add(idx);
        serverIdByKey.set(f.key, serverArr[idx].fact_id);
      }
    }
    // Facts that were new at save time (fact_id null) match the remaining
    // server rows in order — the server returns facts in the order sent.
    const remaining = serverArr.map((s, i) => ({ s, i })).filter(({ i }) => !usedServer.has(i));
    let ri = 0;
    for (const f of atSaveArr) {
      if (f.fact_id !== null || serverIdByKey.has(f.key)) continue;
      if (ri < remaining.length) {
        const { s, i } = remaining[ri];
        usedServer.add(i);
        ri += 1;
        serverIdByKey.set(f.key, s.fact_id);
      } else {
        serverIdByKey.set(f.key, null);
      }
    }
    // Rebuild in the CURRENT order so in-flight adds/removes/reorders survive.
    return currentArr.map((cur) => {
      const wasAtSave = atSaveArr.some((f) => f.key === cur.key);
      if (!wasAtSave) return cur; // added during the flight: never sent, id stays null.
      return { ...cur, fact_id: serverIdByKey.get(cur.key) ?? cur.fact_id };
    });
  };

  return {
    displayName: scalar("displayName"),
    contactEmail: scalar("contactEmail"),
    contactPhone: scalar("contactPhone"),
    summary: scalar("summary"),
    education: mergeKind(atSave.education, current.education, serverState.education),
    experience: mergeKind(atSave.experience, current.experience, serverState.experience),
    skills: mergeKind(atSave.skills, current.skills, serverState.skills),
  };
}

// --- Validation ---------------------------------------------------------------

interface FieldErrors {
  displayName?: string;
  contactEmail?: string;
  summary?: string;
  education: Record<string, string>; // key -> message
  experience: Record<string, string>;
  skills: Record<string, string>;
}

function validateState(state: EditorState): FieldErrors {
  const errors: FieldErrors = { education: {}, experience: {}, skills: {} };

  if (state.displayName.length > MAX_LINE) {
    errors.displayName = `Display name must be ${MAX_LINE} characters or fewer.`;
  }
  if (state.contactEmail.length > MAX_LINE) {
    errors.contactEmail = `Contact email must be ${MAX_LINE} characters or fewer.`;
  }
  if (state.summary.length > MAX_TEXT) {
    errors.summary = `Summary must be ${MAX_TEXT} characters or fewer.`;
  }

  if (state.education.length > MAX_FACTS) {
    errors.education["__limit"] = `At most ${MAX_FACTS} education entries.`;
  }
  for (const edu of state.education) {
    if (edu.institution.trim() === "") {
      errors.education[edu.key] = "Institution is required.";
    } else if (edu.institution.length > MAX_LINE) {
      errors.education[edu.key] = `Institution must be ${MAX_LINE} characters or fewer.`;
    } else if (!isValidDateOnly(edu.start_date)) {
      errors.education[edu.key] = "Start date must be YYYY-MM-DD.";
    } else if (!isValidDateOnly(edu.end_date)) {
      errors.education[edu.key] = "End date must be YYYY-MM-DD.";
    } else if (edu.credential.length > MAX_LINE) {
      errors.education[edu.key] = `Credential must be ${MAX_LINE} characters or fewer.`;
    } else if (edu.note.length > MAX_TEXT) {
      errors.education[edu.key] = `Note must be ${MAX_TEXT} characters or fewer.`;
    }
  }

  if (state.experience.length > MAX_FACTS) {
    errors.experience["__limit"] = `At most ${MAX_FACTS} experience entries.`;
  }
  for (const exp of state.experience) {
    if (exp.role.trim() === "") {
      errors.experience[exp.key] = "Role is required.";
    } else if (exp.role.length > MAX_LINE) {
      errors.experience[exp.key] = `Role must be ${MAX_LINE} characters or fewer.`;
    } else if (!isValidDateOnly(exp.start_date)) {
      errors.experience[exp.key] = "Start date must be YYYY-MM-DD.";
    } else if (!isValidDateOnly(exp.end_date)) {
      errors.experience[exp.key] = "End date must be YYYY-MM-DD.";
    } else if (exp.organization.length > MAX_LINE) {
      errors.experience[exp.key] = `Organization must be ${MAX_LINE} characters or fewer.`;
    } else if (exp.cv_line.length > MAX_TEXT) {
      errors.experience[exp.key] = `CV line must be ${MAX_TEXT} characters or fewer.`;
    } else if (exp.evidence.length > MAX_TEXT) {
      errors.experience[exp.key] = `Evidence must be ${MAX_TEXT} characters or fewer.`;
    } else {
      const skills = parseSkills(exp.skillsText);
      if (skills.length > MAX_SKILLS) {
        errors.experience[exp.key] = `At most ${MAX_SKILLS} skills per entry.`;
      } else if (skills.some((s) => s.length > MAX_SKILL_LEN)) {
        errors.experience[exp.key] = `Each skill must be ${MAX_SKILL_LEN} characters or fewer.`;
      }
    }
  }

  if (state.skills.length > MAX_FACTS) {
    errors.skills["__limit"] = `At most ${MAX_FACTS} profile skills.`;
  }
  for (const skill of state.skills) {
    if (skill.name.trim() === "") {
      errors.skills[skill.key] = "Skill name is required.";
    } else if (skill.name.length > MAX_SKILL_LEN) {
      errors.skills[skill.key] = `Skill name must be ${MAX_SKILL_LEN} characters or fewer.`;
    }
  }

  return errors;
}

function hasErrors(errors: FieldErrors): boolean {
  return (
    errors.displayName !== undefined ||
    errors.contactEmail !== undefined ||
    errors.summary !== undefined ||
    Object.keys(errors.education).length > 0 ||
    Object.keys(errors.experience).length > 0 ||
    Object.keys(errors.skills).length > 0
  );
}

// --- Small presentational pieces -----------------------------------------------

function Field({
  label,
  error,
  children,
  hint,
}: {
  label: string;
  error?: string;
  children: ReactNode;
  hint?: string;
}) {
  return (
    <div className="rr-profile-field">
      <label className="rr-profile-label">
        <span className="rr-profile-label-text">{label}</span>
        {children}
      </label>
      {hint && !error && <p className="rr-profile-hint">{hint}</p>}
      {error && (
        <p className="rr-profile-field-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

function MoveButtons({
  index,
  total,
  onMove,
  label,
}: {
  index: number;
  total: number;
  onMove: (from: number, to: number) => void;
  label: string;
}) {
  return (
    <div className="rr-profile-move" role="group" aria-label={`${label} order`}>
      <button
        type="button"
        className="rr-profile-icon-btn"
        disabled={index === 0}
        onClick={() => onMove(index, index - 1)}
        aria-label={`Move ${label} up`}
        title="Move up"
      >
        <Icon name="back" size={16} />
      </button>
      <button
        type="button"
        className="rr-profile-icon-btn"
        disabled={index === total - 1}
        onClick={() => onMove(index, index + 1)}
        aria-label={`Move ${label} down`}
        title="Move down"
      >
        <Icon name="next" size={16} />
      </button>
    </div>
  );
}

// --- Main component -------------------------------------------------------------

export function ProfileEditor({
  profile,
  saving,
  error,
  onSave,
  onClear,
  draftHasSnapshot,
  onReturnToDraft,
  conflictProfile = null,
  onResolveConflict,
  onDirtyChange,
  initialEditorState = null,
  onEditorStateSnapshot,
}: ProfileEditorProps) {
  // Client-side key counter for new facts (stable across renders).
  const keyCounter = useRef(0);
  const nextKey = () => `new-${++keyCounter.current}`;

  // Task 15 correction — recovery restore: when the controller hands back a
  // volatile stashed editor state (same page survived a concealment, base
  // revision still matches), initialize from it so unsaved rows survive.
  // The controller only passes a state scoped to the current base revision;
  // a concurrent server change arrives as conflictProfile instead.
  const [state, setState] = useState<EditorState>(
    () => initialEditorState ?? profileToState(profile),
  );
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [showClearConfirm, setShowClearConfirm] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({
    education: {},
    experience: {},
    skills: {},
  });
  const [showValidation, setShowValidation] = useState(false);

  // Track whether the profile was empty when we mounted (interrupted flow).
  const wasEmptyOnMount = useRef(
    isStateEmpty(initialEditorState ?? profileToState(profile)),
  );
  // Track whether a save has succeeded since mount (revision changed).
  const lastRevision = useRef(profile.revision);
  const [saveSucceeded, setSaveSucceeded] = useState(false);

  // Task 14 — conflict-safe reset. A revision change on the `profile` prop is
  // treated as authoritative ONLY when it is this editor's own completed save
  // (a save was in flight and the revision advanced past the one sent).
  // Any other revision change — a concurrent tab's save, a conflict refetch —
  // must NEVER reset local state: the owner's edits, row IDs and order are
  // preserved and surfaced for deliberate review instead. This is the fix for
  // the integration finding where a 409 refetch wiped unsaved edits.
  const saveInFlightRef = useRef<{ revision: number; stateAtSave: EditorState } | null>(null);
  const [externalChange, setExternalChange] = useState(false);

  useEffect(() => {
    if (profile.revision === lastRevision.current) return;
    const flight = saveInFlightRef.current;
    const ownSaveCompleted =
      flight !== null && !saving && profile.revision > flight.revision;
    lastRevision.current = profile.revision;
    if (ownSaveCompleted) {
      saveInFlightRef.current = null;
      // Preserve edits made while the save was in flight; otherwise take the
      // canonical server state (which carries the assigned fact IDs).
      setState((cur) =>
        JSON.stringify(cur) === JSON.stringify(flight.stateAtSave)
          ? profileToState(profile)
          : mergeSaveResponse(flight.stateAtSave, cur, profile),
      );
      setFieldErrors({ education: {}, experience: {}, skills: {} });
      setShowValidation(false);
      setSaveSucceeded(true);
      setExternalChange(false);
    } else {
      // External revision change (not our save): keep every local edit.
      saveInFlightRef.current = null;
      setExternalChange(true);
      setSaveSucceeded(false);
    }
  }, [profile, saving]);

  // Task 14 — report unsaved-change state so the host can guard navigation.
  const isDirty = useMemo(() => {
    const original = profileToState(profile);
    return JSON.stringify(state) !== JSON.stringify(original);
  }, [state, profile]);
  useEffect(() => {
    onDirtyChange?.(isDirty || conflictProfile != null);
  }, [isDirty, conflictProfile, onDirtyChange]);

  // Task 15 correction — report the current local editor state so the
  // controller can hand it to the volatile recovery stash on concealment.
  // Page memory only; fires on mount and every edit.
  useEffect(() => {
    onEditorStateSnapshot?.(state);
  }, [state, onEditorStateSnapshot]);

  // Compute the byte budget for the current edit state.
  const putBody = useMemo(
    () => buildPutBody(state, profile.revision),
    [state, profile.revision],
  );
  const byteLength = useMemo(() => utf8ByteLength(putBody), [putBody]);
  const bytePercent = Math.min(100, Math.round((byteLength / MAX_REQUEST_BYTES) * 100));
  const overBudget = byteLength > MAX_REQUEST_BYTES;

  // Live validation (only shown after first save attempt or on blur).
  const liveErrors = useMemo(() => validateState(state), [state]);
  const displayedErrors = showValidation ? liveErrors : fieldErrors;

  const isEmpty = isStateEmpty(state);

  // --- State updaters ---------------------------------------------------------

  const updateField = <K extends keyof EditorState>(key: K, value: EditorState[K]) => {
    setState((prev) => ({ ...prev, [key]: value }));
  };

  const updateEducation = (key: string, patch: Partial<EditableEducation>) => {
    setState((prev) => ({
      ...prev,
      education: prev.education.map((e) => (e.key === key ? { ...e, ...patch } : e)),
    }));
  };

  const updateExperience = (key: string, patch: Partial<EditableExperience>) => {
    setState((prev) => ({
      ...prev,
      experience: prev.experience.map((e) => (e.key === key ? { ...e, ...patch } : e)),
    }));
  };

  const updateSkill = (key: string, patch: Partial<EditableSkill>) => {
    setState((prev) => ({
      ...prev,
      skills: prev.skills.map((s) => (s.key === key ? { ...s, ...patch } : s)),
    }));
  };

  const addEducation = () => {
    const key = nextKey();
    setState((prev) => ({
      ...prev,
      education: [
        ...prev.education,
        {
          key,
          fact_id: null,
          institution: "",
          credential: "",
          start_date: "",
          end_date: "",
          note: "",
        },
      ],
    }));
    setExpanded((prev) => new Set(prev).add(key));
  };

  const addExperience = () => {
    const key = nextKey();
    setState((prev) => ({
      ...prev,
      experience: [
        ...prev.experience,
        {
          key,
          fact_id: null,
          role: "",
          organization: "",
          start_date: "",
          end_date: "",
          skillsText: "",
          cv_line: "",
          evidence: "",
        },
      ],
    }));
    setExpanded((prev) => new Set(prev).add(key));
  };

  const addSkill = () => {
    const key = nextKey();
    setState((prev) => ({
      ...prev,
      skills: [...prev.skills, { key, fact_id: null, name: "" }],
    }));
  };

  const removeEducation = (key: string) => {
    setState((prev) => ({
      ...prev,
      education: prev.education.filter((e) => e.key !== key),
    }));
  };

  const removeExperience = (key: string) => {
    setState((prev) => ({
      ...prev,
      experience: prev.experience.filter((e) => e.key !== key),
    }));
  };

  const removeSkill = (key: string) => {
    setState((prev) => ({
      ...prev,
      skills: prev.skills.filter((s) => s.key !== key),
    }));
  };

  const moveItem = <T,>(arr: T[], from: number, to: number): T[] => {
    const next = [...arr];
    const [item] = next.splice(from, 1);
    next.splice(to, 0, item);
    return next;
  };

  const moveEducation = (from: number, to: number) => {
    setState((prev) => ({ ...prev, education: moveItem(prev.education, from, to) }));
  };

  const moveExperience = (from: number, to: number) => {
    setState((prev) => ({ ...prev, experience: moveItem(prev.experience, from, to) }));
  };

  const moveSkill = (from: number, to: number) => {
    setState((prev) => ({ ...prev, skills: moveItem(prev.skills, from, to) }));
  };

  const toggleExpanded = (key: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  // --- Save / clear handlers ----------------------------------------------------

  const handleSave = () => {
    const errors = validateState(state);
    if (hasErrors(errors)) {
      setFieldErrors(errors);
      setShowValidation(true);
      return;
    }
    if (overBudget) return; // button is disabled; guard anyway
    const body = buildPutBody(state, profile.revision);
    // Record the in-flight save so the reset effect can tell our own
    // completed save apart from an external revision change.
    saveInFlightRef.current = { revision: profile.revision, stateAtSave: state };
    setExternalChange(false);
    onSave(body);
  };

  const handleClearConfirm = () => {
    setShowClearConfirm(false);
    onClear(true);
  };

  // Task 14 — deliberate conflict resolution. Both choices require the owner
  // to have reviewed the separately shown server version; neither is a blind
  // overwrite and neither silently drops local edits.
  const handleRetryConflict = () => {
    if (!conflictProfile) return;
    const errors = validateState(state);
    if (hasErrors(errors)) {
      setFieldErrors(errors);
      setShowValidation(true);
      return;
    }
    // Re-save the owner's local edits against the fresh conflict revision.
    const body = buildPutBody(state, conflictProfile.revision);
    saveInFlightRef.current = { revision: conflictProfile.revision, stateAtSave: state };
    onResolveConflict?.("retry");
    onSave(body);
  };

  const handleDiscardConflict = () => {
    if (!conflictProfile) return;
    // Accept the server version deliberately: reset local state to it and tell
    // the controller to re-base. Pre-empt the prop update so the reset effect
    // does not misread it as an external change.
    lastRevision.current = conflictProfile.revision;
    saveInFlightRef.current = null;
    setState(profileToState(conflictProfile));
    setFieldErrors({ education: {}, experience: {}, skills: {} });
    setShowValidation(false);
    setSaveSucceeded(false);
    setExternalChange(false);
    onResolveConflict?.("discard");
  };

  // --- Render -------------------------------------------------------------------

  const showReturnToDraft =
    draftHasSnapshot || (wasEmptyOnMount.current && saveSucceeded);

  return (
    <div className="rr-profile-view">
      <header className="rr-profile-header">
        {/* Task 14 — this slot owns the page h1 for the profile root (the
            host AppHeader omits a competing title here), so the page keeps a
            single h1 and no duplicate heading. Section headings stay h2. */}
        <h1 className="rr-profile-heading" tabIndex={-1}>
          Career profile
        </h1>
        <p className="rr-profile-subtitle">
          Your master profile for applications. This is separate from the
          ranking profile used for job recommendations — editing here never
          changes your rankings.
        </p>
      </header>

      {/* Snapshot disclosure */}
      {draftHasSnapshot && (
        <div className="rr-profile-notice" role="status">
          <Icon name="info" size={18} />
          <p>
            A draft application already holds an independent snapshot of this
            profile. Editing or clearing the profile here does not change what
            that draft captured — its snapshot survives independently.
          </p>
        </div>
      )}

      {/* Return to draft (interrupted flow) */}
      {showReturnToDraft && (
        <div className="rr-profile-return" role="status">
          <p>
            {wasEmptyOnMount.current && saveSucceeded
              ? "Profile saved. You can now return to your draft."
              : "You have a draft in progress."}
          </p>
          <button
            type="button"
            className="rr-profile-btn rr-profile-btn-primary"
            onClick={onReturnToDraft}
          >
            Return to draft
          </button>
        </div>
      )}

      {/* Task 14 — save-conflict review. The server version is shown
          SEPARATELY; local edits below are untouched until the owner chooses. */}
      {conflictProfile && (
        <div className="rr-profile-conflict" role="alert" aria-labelledby="rr-profile-conflict-title">
          <h2 id="rr-profile-conflict-title" className="rr-profile-section-title">
            This profile changed in another tab or session
          </h2>
          <p>
            Your edits are kept below, exactly as you left them — nothing was
            overwritten. The current saved version is shown here. Review it,
            then choose deliberately: save your edits on top of it, or discard
            your edits and accept it.
          </p>
          <div className="rr-profile-conflict-server">
            <h3 className="rr-profile-conflict-subheading">Current saved version</h3>
            <dl className="rr-profile-conflict-facts">
              <div>
                <dt>Display name</dt>
                <dd>{conflictProfile.display_name ?? "—"}</dd>
              </div>
              <div>
                <dt>Summary</dt>
                <dd>{conflictProfile.summary ?? "—"}</dd>
              </div>
              <div>
                <dt>Experience</dt>
                <dd>
                  {conflictProfile.experience.length === 0
                    ? "None"
                    : conflictProfile.experience.map((f) => f.role).join(", ")}
                </dd>
              </div>
              <div>
                <dt>Education</dt>
                <dd>
                  {conflictProfile.education.length === 0
                    ? "None"
                    : conflictProfile.education
                        .map((f) => f.credential ?? f.institution)
                        .join(", ")}
                </dd>
              </div>
              <div>
                <dt>Skills</dt>
                <dd>
                  {conflictProfile.skills.length === 0
                    ? "None"
                    : conflictProfile.skills.map((s) => s.name).join(", ")}
                </dd>
              </div>
            </dl>
          </div>
          <div className="rr-profile-conflict-actions">
            <button
              type="button"
              className="rr-profile-btn rr-profile-btn-primary"
              onClick={handleRetryConflict}
              disabled={saving}
            >
              Keep my edits and save on top
            </button>
            <button
              type="button"
              className="rr-profile-btn rr-profile-btn-danger"
              onClick={handleDiscardConflict}
              disabled={saving}
            >
              Discard my edits and accept the saved version
            </button>
          </div>
        </div>
      )}

      {/* External (non-conflict) revision change notice */}
      {externalChange && !conflictProfile && (
        <div className="rr-profile-notice" role="status">
          <Icon name="info" size={18} />
          <p>
            This profile changed elsewhere. Your unsaved edits below are kept;
            review them before saving again.
          </p>
        </div>
      )}

      {/* Server error (conflicts with a fetched server version use the review
          panel above; a bare stale_revision still explains itself here). */}
      {error && !conflictProfile && (
        <div className="rr-profile-error" role="alert">
          <strong>
            {error.error === "stale_revision"
              ? "This profile changed elsewhere. "
              : error.error === "body_too_large"
                ? "This profile is too large to save in one write. "
                : error.error === "validation_error"
                  ? "The server rejected this save. "
                  : "Save failed. "}
          </strong>
          {error.message} Your edits are preserved below
          {error.error === "stale_revision" ? " — review the current version and retry." : "."}
        </div>
      )}

      {/* Empty state */}
      {isEmpty && (
        <div className="rr-profile-empty">
          <Icon name="briefcase" size={32} />
          <h2>Your career profile is empty</h2>
          <p>
            Add your name, contact details, experience, education and skills
            below. Everything you enter here is stored only on this device and
            used only for your own applications. Nothing is inferred or
            imported.
          </p>
        </div>
      )}

      {/* Identity fields */}
      <section className="rr-profile-section" aria-labelledby="rr-profile-identity">
        <h2 id="rr-profile-identity" className="rr-profile-section-title">
          About you
        </h2>
        <Field label="Display name" error={displayedErrors.displayName}>
          <input
            type="text"
            className="rr-profile-input"
            value={state.displayName}
            onChange={(e) => updateField("displayName", e.target.value)}
            maxLength={MAX_LINE}
            autoComplete="name"
            placeholder="Your name as it should appear on documents"
          />
        </Field>
        <div className="rr-profile-row">
          <Field label="Contact email" error={displayedErrors.contactEmail}>
            <input
              type="email"
              className="rr-profile-input"
              value={state.contactEmail}
              onChange={(e) => updateField("contactEmail", e.target.value)}
              maxLength={MAX_LINE}
              autoComplete="email"
              placeholder="you@example.com"
            />
          </Field>
          <Field label="Contact phone">
            <input
              type="tel"
              className="rr-profile-input"
              value={state.contactPhone}
              onChange={(e) => updateField("contactPhone", e.target.value)}
              maxLength={MAX_LINE}
              autoComplete="tel"
              placeholder="+45 …"
            />
          </Field>
        </div>
        <Field
          label="Summary"
          error={displayedErrors.summary}
          hint={`A short professional summary (max ${MAX_TEXT} characters). Plain text only — paste directly.`}
        >
          <textarea
            className="rr-profile-textarea"
            value={state.summary}
            onChange={(e) => updateField("summary", e.target.value)}
            maxLength={MAX_TEXT}
            rows={4}
            placeholder="A brief summary of your background and focus."
          />
        </Field>
      </section>

      {/* Experience */}
      <section className="rr-profile-section" aria-labelledby="rr-profile-experience">
        <div className="rr-profile-section-header">
          <h2 id="rr-profile-experience" className="rr-profile-section-title">
            Experience
          </h2>
          <button
            type="button"
            className="rr-profile-btn rr-profile-btn-small"
            onClick={addExperience}
            disabled={state.experience.length >= MAX_FACTS}
          >
            + Add experience
          </button>
        </div>
        {displayedErrors.experience["__limit"] && (
          <p className="rr-profile-field-error" role="alert">
            {displayedErrors.experience["__limit"]}
          </p>
        )}
        {state.experience.length === 0 ? (
          <p className="rr-profile-section-empty">
            No experience entries yet. Add roles you want to draw on for
            applications.
          </p>
        ) : (
          <ul className="rr-profile-fact-list">
            {state.experience.map((exp, index) => {
              const isOpen = expanded.has(exp.key);
              const err = displayedErrors.experience[exp.key];
              const summary = [exp.role, exp.organization]
                .filter(Boolean)
                .join(" · ");
              return (
                <li key={exp.key} className="rr-profile-fact">
                  <div className="rr-profile-fact-header">
                    <button
                      type="button"
                      className="rr-profile-fact-toggle"
                      onClick={() => toggleExpanded(exp.key)}
                      aria-expanded={isOpen}
                      aria-controls={`rr-profile-exp-${exp.key}`}
                    >
                      <Icon
                        name="down"
                        size={16}
                        className={isOpen ? "rr-profile-chevron-open" : ""}
                      />
                      <span className="rr-profile-fact-summary">
                        {summary || "New experience"}
                        {exp.fact_id === null && (
                          <span className="rr-profile-new-badge">new</span>
                        )}
                      </span>
                    </button>
                    <div className="rr-profile-fact-actions">
                      <MoveButtons
                        index={index}
                        total={state.experience.length}
                        onMove={moveExperience}
                        label="experience"
                      />
                      <button
                        type="button"
                        className="rr-profile-icon-btn rr-profile-icon-btn-danger"
                        onClick={() => removeExperience(exp.key)}
                        aria-label={`Remove ${summary || "experience"}`}
                        title="Remove"
                      >
                        <Icon name="close" size={16} />
                      </button>
                    </div>
                  </div>
                  {isOpen && (
                    <div
                      id={`rr-profile-exp-${exp.key}`}
                      className="rr-profile-fact-body"
                    >
                      {err && (
                        <p className="rr-profile-field-error" role="alert">
                          {err}
                        </p>
                      )}
                      <Field label="Role *">
                        <input
                          type="text"
                          className="rr-profile-input"
                          value={exp.role}
                          onChange={(e) =>
                            updateExperience(exp.key, { role: e.target.value })
                          }
                          maxLength={MAX_LINE}
                          placeholder="e.g. Backend Engineer"
                        />
                      </Field>
                      <Field label="Organization">
                        <input
                          type="text"
                          className="rr-profile-input"
                          value={exp.organization}
                          onChange={(e) =>
                            updateExperience(exp.key, {
                              organization: e.target.value,
                            })
                          }
                          maxLength={MAX_LINE}
                          placeholder="e.g. Example ApS"
                        />
                      </Field>
                      <div className="rr-profile-row">
                        <Field label="Start date">
                          <input
                            type="date"
                            className="rr-profile-input"
                            value={exp.start_date}
                            onChange={(e) =>
                              updateExperience(exp.key, {
                                start_date: e.target.value,
                              })
                            }
                          />
                        </Field>
                        <Field label="End date" hint="Leave blank if ongoing">
                          <input
                            type="date"
                            className="rr-profile-input"
                            value={exp.end_date}
                            onChange={(e) =>
                              updateExperience(exp.key, {
                                end_date: e.target.value,
                              })
                            }
                          />
                        </Field>
                      </div>
                      <Field
                        label="Skills"
                        hint="Comma-separated (e.g. Python, PostgreSQL). Plain text."
                      >
                        <input
                          type="text"
                          className="rr-profile-input"
                          value={exp.skillsText}
                          onChange={(e) =>
                            updateExperience(exp.key, {
                              skillsText: e.target.value,
                            })
                          }
                          placeholder="Python, PostgreSQL, …"
                        />
                      </Field>
                      <Field
                        label="CV line"
                        hint={`One line for the CV (max ${MAX_TEXT} characters).`}
                      >
                        <textarea
                          className="rr-profile-textarea"
                          value={exp.cv_line}
                          onChange={(e) =>
                            updateExperience(exp.key, {
                              cv_line: e.target.value,
                            })
                          }
                          maxLength={MAX_TEXT}
                          rows={2}
                          placeholder="A single line describing this role for your CV."
                        />
                      </Field>
                      <Field
                        label="Supporting evidence"
                        hint={`Fuller detail that supports this experience (max ${MAX_TEXT} characters). Paste plain text directly.`}
                      >
                        <textarea
                          className="rr-profile-textarea"
                          value={exp.evidence}
                          onChange={(e) =>
                            updateExperience(exp.key, {
                              evidence: e.target.value,
                            })
                          }
                          maxLength={MAX_TEXT}
                          rows={4}
                          placeholder="Projects, outcomes, technologies — the evidence behind this role."
                        />
                      </Field>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {/* Education */}
      <section className="rr-profile-section" aria-labelledby="rr-profile-education">
        <div className="rr-profile-section-header">
          <h2 id="rr-profile-education" className="rr-profile-section-title">
            Education
          </h2>
          <button
            type="button"
            className="rr-profile-btn rr-profile-btn-small"
            onClick={addEducation}
            disabled={state.education.length >= MAX_FACTS}
          >
            + Add education
          </button>
        </div>
        {displayedErrors.education["__limit"] && (
          <p className="rr-profile-field-error" role="alert">
            {displayedErrors.education["__limit"]}
          </p>
        )}
        {state.education.length === 0 ? (
          <p className="rr-profile-section-empty">
            No education entries yet.
          </p>
        ) : (
          <ul className="rr-profile-fact-list">
            {state.education.map((edu, index) => {
              const isOpen = expanded.has(edu.key);
              const err = displayedErrors.education[edu.key];
              const summary = [edu.institution, edu.credential]
                .filter(Boolean)
                .join(" · ");
              return (
                <li key={edu.key} className="rr-profile-fact">
                  <div className="rr-profile-fact-header">
                    <button
                      type="button"
                      className="rr-profile-fact-toggle"
                      onClick={() => toggleExpanded(edu.key)}
                      aria-expanded={isOpen}
                      aria-controls={`rr-profile-edu-${edu.key}`}
                    >
                      <Icon
                        name="down"
                        size={16}
                        className={isOpen ? "rr-profile-chevron-open" : ""}
                      />
                      <span className="rr-profile-fact-summary">
                        {summary || "New education"}
                        {edu.fact_id === null && (
                          <span className="rr-profile-new-badge">new</span>
                        )}
                      </span>
                    </button>
                    <div className="rr-profile-fact-actions">
                      <MoveButtons
                        index={index}
                        total={state.education.length}
                        onMove={moveEducation}
                        label="education"
                      />
                      <button
                        type="button"
                        className="rr-profile-icon-btn rr-profile-icon-btn-danger"
                        onClick={() => removeEducation(edu.key)}
                        aria-label={`Remove ${summary || "education"}`}
                        title="Remove"
                      >
                        <Icon name="close" size={16} />
                      </button>
                    </div>
                  </div>
                  {isOpen && (
                    <div
                      id={`rr-profile-edu-${edu.key}`}
                      className="rr-profile-fact-body"
                    >
                      {err && (
                        <p className="rr-profile-field-error" role="alert">
                          {err}
                        </p>
                      )}
                      <Field label="Institution *">
                        <input
                          type="text"
                          className="rr-profile-input"
                          value={edu.institution}
                          onChange={(e) =>
                            updateEducation(edu.key, {
                              institution: e.target.value,
                            })
                          }
                          maxLength={MAX_LINE}
                          placeholder="e.g. Example University"
                        />
                      </Field>
                      <Field label="Credential">
                        <input
                          type="text"
                          className="rr-profile-input"
                          value={edu.credential}
                          onChange={(e) =>
                            updateEducation(edu.key, {
                              credential: e.target.value,
                            })
                          }
                          maxLength={MAX_LINE}
                          placeholder="e.g. BSc Computer Science"
                        />
                      </Field>
                      <div className="rr-profile-row">
                        <Field label="Start date">
                          <input
                            type="date"
                            className="rr-profile-input"
                            value={edu.start_date}
                            onChange={(e) =>
                              updateEducation(edu.key, {
                                start_date: e.target.value,
                              })
                            }
                          />
                        </Field>
                        <Field label="End date" hint="Leave blank if ongoing">
                          <input
                            type="date"
                            className="rr-profile-input"
                            value={edu.end_date}
                            onChange={(e) =>
                              updateEducation(edu.key, {
                                end_date: e.target.value,
                              })
                            }
                          />
                        </Field>
                      </div>
                      <Field label="Note">
                        <textarea
                          className="rr-profile-textarea"
                          value={edu.note}
                          onChange={(e) =>
                            updateEducation(edu.key, { note: e.target.value })
                          }
                          maxLength={MAX_TEXT}
                          rows={2}
                          placeholder="Optional note."
                        />
                      </Field>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {/* Skills */}
      <section className="rr-profile-section" aria-labelledby="rr-profile-skills">
        <div className="rr-profile-section-header">
          <h2 id="rr-profile-skills" className="rr-profile-section-title">
            Skills
          </h2>
          <button
            type="button"
            className="rr-profile-btn rr-profile-btn-small"
            onClick={addSkill}
            disabled={state.skills.length >= MAX_FACTS}
          >
            + Add skill
          </button>
        </div>
        {displayedErrors.skills["__limit"] && (
          <p className="rr-profile-field-error" role="alert">
            {displayedErrors.skills["__limit"]}
          </p>
        )}
        {state.skills.length === 0 ? (
          <p className="rr-profile-section-empty">
            No skills listed yet. Add skills as standalone facts you can
            select for applications.
          </p>
        ) : (
          <ul className="rr-profile-fact-list rr-profile-skill-list">
            {state.skills.map((skill, index) => {
              const err = displayedErrors.skills[skill.key];
              return (
                <li key={skill.key} className="rr-profile-skill">
                  <div className="rr-profile-skill-row">
                    <input
                      type="text"
                      className="rr-profile-input rr-profile-skill-input"
                      value={skill.name}
                      onChange={(e) =>
                        updateSkill(skill.key, { name: e.target.value })
                      }
                      maxLength={MAX_SKILL_LEN}
                      placeholder="e.g. Python"
                      aria-label={`Skill ${index + 1}`}
                    />
                    {skill.fact_id === null && (
                      <span className="rr-profile-new-badge">new</span>
                    )}
                    <MoveButtons
                      index={index}
                      total={state.skills.length}
                      onMove={moveSkill}
                      label="skill"
                    />
                    <button
                      type="button"
                      className="rr-profile-icon-btn rr-profile-icon-btn-danger"
                      onClick={() => removeSkill(skill.key)}
                      aria-label={`Remove skill ${skill.name || index + 1}`}
                      title="Remove"
                    >
                      <Icon name="close" size={16} />
                    </button>
                  </div>
                  {err && (
                    <p className="rr-profile-field-error" role="alert">
                      {err}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {/* Byte budget */}
      <div
        className={`rr-profile-budget${overBudget ? " rr-profile-budget-over" : ""}`}
        role="status"
        aria-live="polite"
      >
        <div className="rr-profile-budget-bar">
          <div
            className="rr-profile-budget-fill"
            style={{ width: `${bytePercent}%` }}
          />
        </div>
        <span className="rr-profile-budget-text">
          {byteLength.toLocaleString()} / {MAX_REQUEST_BYTES.toLocaleString()}{" "}
          bytes
          {overBudget && " — too large to save in one write. Trim content."}
        </span>
      </div>

      {/* Actions */}
      <div className="rr-profile-actions">
        <button
          type="button"
          className="rr-profile-btn rr-profile-btn-primary"
          onClick={handleSave}
          disabled={saving || overBudget || !isDirty || conflictProfile != null}
        >
          {saving ? "Saving…" : conflictProfile != null ? "Resolve the conflict above to save" : "Save profile"}
        </button>
        {!isEmpty && (
          <button
            type="button"
            className="rr-profile-btn rr-profile-btn-danger"
            onClick={() => setShowClearConfirm(true)}
            disabled={saving}
          >
            Clear profile
          </button>
        )}
      </div>

      {/* Clear confirmation */}
      {showClearConfirm && (
        <div
          className="rr-profile-confirm-backdrop"
          role="presentation"
          onClick={() => setShowClearConfirm(false)}
        >
          <div
            className="rr-profile-confirm"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="rr-profile-clear-title"
            aria-describedby="rr-profile-clear-desc"
            onClick={(e) => e.stopPropagation()}
          >
            <h2 id="rr-profile-clear-title">Clear your career profile?</h2>
            <div id="rr-profile-clear-desc">
              <p>
                This removes your name, contact details, summary, experience,
                education and skills from the master profile.
              </p>
              {draftHasSnapshot && (
                <p>
                  <strong>Your draft applications are not affected.</strong>{" "}
                  Each draft holds an independent snapshot of the profile as it
                  was when captured. Those snapshots survive this clear.
                </p>
              )}
              <p>This cannot be undone.</p>
            </div>
            <div className="rr-profile-confirm-actions">
              <button
                type="button"
                className="rr-profile-btn"
                onClick={() => setShowClearConfirm(false)}
                autoFocus
              >
                Cancel
              </button>
              <button
                type="button"
                className="rr-profile-btn rr-profile-btn-danger"
                onClick={handleClearConfirm}
              >
                Yes, clear profile
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
