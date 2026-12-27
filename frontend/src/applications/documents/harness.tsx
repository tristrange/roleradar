/**
 * Test-only harness for the unbound task-10 slot components (no demo routes
 * in the shipped app). `applyDraftEvent` mirrors the optimistic local-draft
 * update the task-12 workspace controller must perform for each
 * `DraftChangeEvent` so controlled inputs stay responsive; the harness
 * records every emitted event for assertions.
 *
 * Not imported by any production module.
 */

import { useState } from "react";
import type { ReactNode } from "react";
import type {
  Draft,
  DraftChangeEvent,
  ProfileFactSnapshot,
  Snapshot,
} from "../contracts";

// --- Synthetic data builders (test-only; no real personal content) --------------

export function makeFact(
  partial: Partial<ProfileFactSnapshot> & { fact_id: string },
): ProfileFactSnapshot {
  return {
    kind: "experience",
    role: null,
    organization: null,
    institution: null,
    credential: null,
    start_date: null,
    end_date: null,
    skills: [],
    cv_line: null,
    evidence: null,
    note: null,
    skill: null,
    ...partial,
  };
}

export function makeSnapshot(
  facts: ProfileFactSnapshot[],
  identity: Partial<Omit<Snapshot, "facts">> = {},
): Snapshot {
  return {
    profile_revision: 7,
    captured_at: "2026-12-23T09:00:00Z",
    display_name: null,
    contact_email: null,
    contact_phone: null,
    summary: null,
    facts,
    ...identity,
  };
}

export function makeDraft(partial: Partial<Draft> = {}): Draft {
  return {
    revision: 1,
    snapshot: null,
    overrides: {},
    selected_order: [],
    cv_text: null,
    letter_text: null,
    letter_template: null,
    progress: "cv",
    updated_at: "2026-12-23T10:00:00Z",
    frozen: false,
    letter_stale: false,
    ...partial,
  };
}

export function applyDraftEvent(draft: Draft, event: DraftChangeEvent): Draft {
  switch (event.kind) {
    case "cv_text":
      return { ...draft, cv_text: event.value };
    case "letter_text":
      return { ...draft, letter_text: event.value };
    case "letter_template":
      return { ...draft, letter_template: event.value };
    case "progress":
      return { ...draft, progress: event.value };
    case "selected_order":
      return { ...draft, selected_order: event.value };
    case "override":
      return {
        ...draft,
        overrides: { ...draft.overrides, [event.fact_id]: event.override },
      };
    case "capture_evidence":
      // Evidence capture is validated server-side; the harness records it.
      return draft;
  }
}

export interface HarnessHandle {
  events: DraftChangeEvent[];
}

/**
 * Render-prop harness: holds draft state, applies emitted events optimistically
 * and exposes the recorded event log plus extra props for the slot under test.
 */
export function DraftHarness({
  initialDraft,
  children,
}: {
  initialDraft: Draft;
  children: (api: {
    draft: Draft;
    events: DraftChangeEvent[];
    onChange: (event: DraftChangeEvent) => void;
  }) => ReactNode;
}) {
  const [draft, setDraft] = useState<Draft>(initialDraft);
  const [events, setEvents] = useState<DraftChangeEvent[]>([]);
  const onChange = (event: DraftChangeEvent) => {
    setEvents((previous) => [...previous, event]);
    setDraft((previous) => applyDraftEvent(previous, event));
  };
  return <>{children({ draft, events, onChange })}</>;
}
