/**
 * Task 15 correction pass — regression tests for the two behavioral fixes:
 *
 * 1. Unsaved-work protection across browser history traversal and temporary
 *    concealment: the conceal handler hands pending draft edits, staged fit
 *    selections and unsaved profile rows to a VOLATILE page-memory stash
 *    scoped to the record and revision; a same-page remount refetches first
 *    and reconciles (never a blind overwrite); deliberate discard and
 *    successful saves clear the stash; ordinary unmount never writes it.
 *
 * 2. Uncaptured evidence gate: a staged (uncaptured) fit selection blocks the
 *    first submission until the owner explicitly captures it or deliberately
 *    discards it; the manual path (no selection) is unaffected; changing a
 *    previous capture is gated the same way.
 *
 * Synthetic fixtures and typed fake slots only (task-01 fixtures).
 */

import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { ApplicationDetail } from "../contracts";
import { APPLICATION_NORMAL, PROFILE_NORMAL } from "../fixtures";
import { clearRecoveryStash, readRecoveryStash, writeRecoveryStash } from "./recoveryStash";
import {
  FakeBackend,
  createHarness,
  deferred,
  renderHarness,
} from "./testHarness";

/** A fresh draft: no snapshot, empty selection, no documents, at the fit step. */
function freshDraftDetail(): ApplicationDetail {
  const detail = structuredClone(APPLICATION_NORMAL);
  detail.revision = 5;
  detail.draft = {
    ...detail.draft!,
    revision: 5,
    snapshot: null,
    overrides: {},
    selected_order: [],
    cv_text: null,
    letter_text: null,
    letter_template: null,
    progress: "fit",
    frozen: false,
    letter_stale: false,
  };
  return detail;
}

/** APPLICATION_NORMAL but starting at the fit step (snapshot + selection kept). */
function capturedFitDetail(): ApplicationDetail {
  const detail = structuredClone(APPLICATION_NORMAL);
  detail.draft = { ...detail.draft!, progress: "fit" };
  return detail;
}

describe("uncaptured evidence gate (task 15 correction)", () => {
  beforeEach(() => clearRecoveryStash());
  afterEach(() => clearRecoveryStash());

  it("blocks the first submission while a fit selection is staged but uncaptured", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // Stage a selection WITHOUT capturing (the review-04 stage2 path).
    await user.click(screen.getByRole("button", { name: "select-facts" }));
    // The staged-selection banner calls it out on the fit step.
    await waitFor(() =>
      expect(screen.getByText(/has not been captured as evidence yet/i)).toBeInTheDocument(),
    );

    await user.click(screen.getByRole("button", { name: "confirm-apply" }));
    await waitFor(() => expect(screen.getByTestId("slot-handoff")).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "ack-cv" }));
    await user.click(screen.getByRole("button", { name: "ack-letter" }));
    await user.click(screen.getByRole("button", { name: "confirm-submit" }));

    // Blocked with the dedicated message; NO transition reached the server.
    await waitFor(() =>
      expect(screen.getByText(/Capture it in the Role fit step, or discard it, before submitting/i))
        .toBeInTheDocument(),
    );
    expect(backend.transitions).toHaveLength(0);
    // The staged selection is still held locally (not silently dropped).
    expect(harness.seen.handoff?.application.draft?.selected_order).toEqual(["exp-01"]);
  });

  it("keeps the manual path: no selection submits after acknowledging missing documents", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "confirm-apply" }));
    await waitFor(() => expect(screen.getByTestId("slot-handoff")).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "ack-cv" }));
    await user.click(screen.getByRole("button", { name: "ack-letter" }));
    await user.click(screen.getByRole("button", { name: "confirm-submit" }));

    await waitFor(() => expect(backend.transitions).toHaveLength(1));
    expect(backend.transitions[0]).toMatchObject({
      to_status: "applied",
      acknowledge_missing_cv: true,
      acknowledge_missing_letter: true,
    });
  });

  it("capture then submit proceeds: the capture travels as one atomic mutation", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "select-facts" }));
    await user.click(screen.getByRole("button", { name: "capture-evidence" }));
    // The capture flush sent selected_order + both capture fields together.
    await waitFor(() => expect(backend.updates.length).toBeGreaterThanOrEqual(1));
    const captureUpdate = backend.updates.find((u) => u.draft?.capture_profile_revision != null);
    expect(captureUpdate?.draft).toMatchObject({
      selected_order: ["exp-01", "skill-01"],
      capture_fact_ids: ["exp-01", "skill-01"],
    });
    expect(captureUpdate?.draft?.capture_profile_revision).toBe(backend.profile.revision);

    await user.click(screen.getByRole("button", { name: "confirm-apply" }));
    await waitFor(() => expect(screen.getByTestId("slot-handoff")).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "ack-cv" }));
    await user.click(screen.getByRole("button", { name: "ack-letter" }));
    await user.click(screen.getByRole("button", { name: "confirm-submit" }));
    await waitFor(() => expect(backend.transitions).toHaveLength(1));
  });

  it("gates a CHANGED previous capture the same way", async () => {
    const backend = new FakeBackend({ detail: capturedFitDetail() });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // The draft already holds a capture (selected_order ["exp-01","skill-01"]);
    // changing the selection stages a new, uncaptured one.
    await user.click(screen.getByRole("button", { name: "select-facts" }));
    await waitFor(() =>
      expect(screen.getByText(/has not been captured as evidence yet/i)).toBeInTheDocument(),
    );

    await user.click(screen.getByRole("button", { name: "confirm-apply" }));
    await waitFor(() => expect(screen.getByTestId("slot-handoff")).toBeInTheDocument());
    // Documents exist in this fixture, so no acknowledgements are needed.
    await user.click(screen.getByRole("button", { name: "confirm-submit" }));

    await waitFor(() =>
      expect(screen.getByText(/Capture it in the Role fit step, or discard it, before submitting/i))
        .toBeInTheDocument(),
    );
    expect(backend.transitions).toHaveLength(0);
  });

  it("deliberate discard of the staged selection reverts the display and unblocks submission", async () => {
    const backend = new FakeBackend({ detail: capturedFitDetail() });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "select-facts" }));
    await waitFor(() =>
      expect(screen.getByText(/has not been captured as evidence yet/i)).toBeInTheDocument(),
    );
    // The displayed selection is the staged one.
    expect(harness.seen.fitReview?.application.draft?.selected_order).toEqual(["exp-01"]);

    await user.click(screen.getByRole("button", { name: "Discard uncaptured selection" }));
    // Banner gone; display reverted to the server-confirmed selection.
    await waitFor(() =>
      expect(screen.queryByText(/has not been captured as evidence yet/i)).toBeNull(),
    );
    expect(harness.seen.fitReview?.application.draft?.selected_order).toEqual([
      "exp-01",
      "skill-01",
    ]);

    await user.click(screen.getByRole("button", { name: "confirm-apply" }));
    await waitFor(() => expect(screen.getByTestId("slot-handoff")).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "confirm-submit" }));
    await waitFor(() => expect(backend.transitions).toHaveLength(1));
  });

  it("Codex review: a pure reorder of already-captured facts is sendable without recapture", async () => {
    const backend = new FakeBackend({ detail: capturedFitDetail() });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // The draft holds a capture with selected_order ["exp-01", "skill-01"].
    expect(harness.seen.fitReview?.application.draft?.selected_order).toEqual([
      "exp-01",
      "skill-01",
    ]);

    // Pure reorder: same fact IDs, reversed order.
    await user.click(screen.getByRole("button", { name: "reorder-facts" }));

    // NOT staged: no uncaptured-selection banner.
    await waitFor(() =>
      expect(screen.queryByText(/has not been captured as evidence yet/i)).toBeNull(),
    );

    // The reorder is sendable: autosave persists it without a capture.
    await waitFor(() => expect(backend.updates.length).toBeGreaterThanOrEqual(1));
    const reorderUpdate = backend.updates.find((u) => u.draft?.selected_order != null);
    expect(reorderUpdate?.draft?.selected_order).toEqual(["skill-01", "exp-01"]);
    // No capture fields — this is a selection-only write within the snapshot.
    expect(reorderUpdate?.draft?.capture_profile_revision).toBeUndefined();
    expect(reorderUpdate?.draft?.capture_fact_ids).toBeUndefined();

    // Display reflects the reordered selection.
    expect(harness.seen.fitReview?.application.draft?.selected_order).toEqual([
      "skill-01",
      "exp-01",
    ]);
  });

  it("Codex review: changing WHICH facts are selected (deselection) is still staged", async () => {
    const backend = new FakeBackend({ detail: capturedFitDetail() });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // The draft holds a capture with selected_order ["exp-01", "skill-01"].
    // "select-facts" changes the set to ["exp-01"] — a deselection, not a reorder.
    await user.click(screen.getByRole("button", { name: "select-facts" }));

    // Still staged: the uncaptured-selection banner appears.
    await waitFor(() =>
      expect(screen.getByText(/has not been captured as evidence yet/i)).toBeInTheDocument(),
    );
  });
});

describe("concealment recovery stash (task 15 correction)", () => {
  beforeEach(() => clearRecoveryStash());
  afterEach(() => clearRecoveryStash());

  it("stashes pending draft edits and a staged selection on conceal, and restores them on a same-page remount", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    // Long debounce: edits stay pending until the concealment signal.
    const harness = createHarness(backend, { autosaveDelayMs: 60_000, concealHandlerRef });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // Unsaved draft text + a staged (uncaptured) selection.
    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    await user.click(screen.getByRole("button", { name: "select-facts" }));
    expect(harness.seen.notesReminder?.notes).toBe("Updated note");

    // Concealment signal (visibility change / pagehide): stash, no save.
    act(() => concealHandlerRef.current?.());
    const stash = readRecoveryStash();
    expect(stash).not.toBeNull();
    expect(stash?.rootKey).toBe(JSON.stringify({ kind: "application", id: 101 }));
    expect(stash?.baseRevision).toBe(backend.detail.revision);
    expect(backend.updates).toHaveLength(0); // nothing saved on concealment

    // Same page stays alive: unmount + remount (the shell's conceal/restore).
    view.unmount();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // Pending work restored on top of the fresh read; stash consumed.
    await waitFor(() => expect(harness.seen.notesReminder?.notes).toBe("Updated note"));
    expect(harness.seen.fitReview?.application.draft?.selected_order).toEqual(["exp-01"]);
    expect(readRecoveryStash()).toBeNull();
    // Still dirty (the work is unsaved), and nothing was auto-saved.
    expect(backend.updates).toHaveLength(0);
  });

  it("reconciles a moved revision without blind overwrite: kept fields surface a conflict", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    // Long debounce: edits stay pending until the concealment signal.
    const harness = createHarness(backend, { autosaveDelayMs: 60_000, concealHandlerRef });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    act(() => concealHandlerRef.current?.());

    // Another tab saved while the page was concealed.
    backend.detail = {
      ...backend.detail,
      revision: backend.detail.revision + 1,
      notes: "Concurrent note",
    };

    view.unmount();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // The owner's edit is kept and surfaced for deliberate review — the fresh
    // value does NOT silently replace it, and no write happened. (The message
    // renders in both the save banner and the fit slot's error area.)
    await waitFor(() =>
      expect(screen.getAllByText(/changed in another tab or session/i).length).toBeGreaterThan(0),
    );
    expect(harness.seen.notesReminder?.notes).toBe("Updated note");
    expect(backend.updates).toHaveLength(0);
  });

  it("drops recovered fields the fresh record already carries identically (our landed save)", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    // Long debounce: edits stay pending until the concealment signal.
    const harness = createHarness(backend, { autosaveDelayMs: 60_000, concealHandlerRef });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    act(() => concealHandlerRef.current?.());

    // Our in-flight save landed before the concealment took effect.
    backend.detail = {
      ...backend.detail,
      revision: backend.detail.revision + 1,
      notes: "Updated note",
    };

    view.unmount();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // Reconciled clean: no conflict banner, nothing left pending, no re-send.
    await waitFor(() => expect(harness.seen.notesReminder?.notes).toBe("Updated note"));
    expect(screen.queryAllByText(/changed in another tab or session/i)).toHaveLength(0);
    expect(backend.updates).toHaveLength(0);
  });

  it("deliberate discard clears pending work and the stash", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    const discardHandlerRef: { current: (() => void) | null } = { current: null };
    const harness = createHarness(backend, {
      autosaveDelayMs: 60_000,
      concealHandlerRef,
      discardHandlerRef,
    });
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull();

    // The owner confirms leaving (host guard confirm -> discard channel).
    act(() => discardHandlerRef.current?.());
    expect(readRecoveryStash()).toBeNull();
    expect(harness.seen.notesReminder?.notes).toBe(backend.detail.notes);
  });

  it("a successful save clears the recovery stash", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // A stash exists (e.g. written by an earlier concealment).
    writeRecoveryStash({
      rootKey: JSON.stringify({ kind: "application", id: 101 }),
      root: { kind: "application", id: 101 },
      baseRevision: backend.detail.revision,
      pending: { seq: 1, notes: "stale" },
      profileEditorState: null,
      profileBaseRevision: null,
    });
    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    await waitFor(() => expect(backend.updates.length).toBeGreaterThanOrEqual(1));
    expect(readRecoveryStash()).toBeNull();
  });

  it("ordinary unmount (deliberate navigation) writes no recovery state", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    view.unmount();
    expect(readRecoveryStash()).toBeNull();
  });

  it("profile root: stashes unsaved editor rows on conceal and restores them on remount", async () => {
    const backend = new FakeBackend({ profile: structuredClone(PROFILE_NORMAL) });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    const harness = createHarness(backend, { concealHandlerRef });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "profile" });
    await waitFor(() => expect(screen.getByTestId("slot-profile")).toBeInTheDocument());

    // The editor reports a local unsaved state (fake slot channel).
    await user.click(screen.getByRole("button", { name: "edit-profile-locally" }));
    act(() => concealHandlerRef.current?.());
    const stash = readRecoveryStash();
    expect(stash?.root.kind).toBe("profile");
    expect(stash?.profileEditorState).not.toBeNull();
    expect(stash?.profileBaseRevision).toBe(backend.profile.revision);
    expect(backend.profilePuts).toHaveLength(0); // nothing saved on concealment

    view.unmount();
    renderHarness(harness, { kind: "profile" });
    await waitFor(() => expect(screen.getByTestId("slot-profile")).toBeInTheDocument());
    // The recovered state was handed to the editor (same revision -> direct restore).
    await waitFor(() =>
      expect(screen.getByTestId("profile-initial-state")).toHaveTextContent("recovered"),
    );
    expect(harness.seen.profile?.conflictProfile ?? null).toBeNull();
    expect(readRecoveryStash()).toBeNull();
  });

  it("profile root: a moved revision keeps the local rows and surfaces the fresh profile for deliberate review", async () => {
    const backend = new FakeBackend({ profile: structuredClone(PROFILE_NORMAL) });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    const harness = createHarness(backend, { concealHandlerRef });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "profile" });
    await waitFor(() => expect(screen.getByTestId("slot-profile")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "edit-profile-locally" }));
    act(() => concealHandlerRef.current?.());

    // Concurrent profile save while concealed.
    backend.profile = {
      ...backend.profile,
      revision: backend.profile.revision + 1,
      display_name: "Concurrent Name",
    };

    view.unmount();
    renderHarness(harness, { kind: "profile" });
    await waitFor(() => expect(screen.getByTestId("slot-profile")).toBeInTheDocument());

    await waitFor(() =>
      expect(screen.getByTestId("profile-initial-state")).toHaveTextContent("recovered"),
    );
    // The fresh profile is surfaced as a conflict review, not a blind overwrite.
    expect(harness.seen.profile?.conflictProfile?.display_name).toBe("Concurrent Name");
    expect(backend.profilePuts).toHaveLength(0);
  });
});

describe("double concealment during recovery read (task 15 correction — data-loss race)", () => {
  beforeEach(() => clearRecoveryStash());
  afterEach(() => clearRecoveryStash());

  // The reproduced race: first concealment stashes unsaved work; the remounted
  // controller starts its recovery read; a SECOND concealment arrives while
  // the read is still in flight (controller has no detail/editor yet); the
  // old code cleared the still-unconsumed stash, so the fresh read replaced
  // the unsaved work with the old server value.

  it("profile root: unsaved display name survives a second concealment during the recovery read", async () => {
    const backend = new FakeBackend({ profile: structuredClone(PROFILE_NORMAL) });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    const harness = createHarness(backend, { concealHandlerRef });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "profile" });
    await waitFor(() => expect(screen.getByTestId("slot-profile")).toBeInTheDocument());

    // Unsaved local edit (display name changed, not saved).
    await user.click(screen.getByRole("button", { name: "edit-profile-locally" }));

    // First concealment: stash written.
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull();
    expect(backend.profilePuts).toHaveLength(0);

    // Remount: the recovery read starts but is HELD (delayed GET).
    const gate = deferred<void>();
    backend.profileGate = { promise: gate.promise };
    view.unmount();
    renderHarness(harness, { kind: "profile" });
    // The controller is now loading; the stash is still pending.
    expect(readRecoveryStash()).not.toBeNull();

    // Second concealment while "Loading career profile…" is visible.
    // The newly mounted controller has no profile loaded yet — the old code
    // cleared the stash here. The fix preserves it.
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull(); // stash survives

    // Release the delayed read; the recovery completes.
    gate.resolve();
    await waitFor(() => expect(screen.getByTestId("slot-profile")).toBeInTheDocument());

    // The unsaved editor state was recovered, not replaced by the server value.
    await waitFor(() =>
      expect(screen.getByTestId("profile-initial-state")).toHaveTextContent("recovered"),
    );
    expect(readRecoveryStash()).toBeNull(); // consumed
    expect(backend.profilePuts).toHaveLength(0); // no unintended writes
  });

  it("application root: unsaved draft text and staged selection survive a second concealment during the recovery read", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    const harness = createHarness(backend, { autosaveDelayMs: 60_000, concealHandlerRef });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // Unsaved draft text + staged (uncaptured) selection.
    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    await user.click(screen.getByRole("button", { name: "select-facts" }));

    // First concealment: stash written.
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull();
    expect(backend.updates).toHaveLength(0);

    // Remount: hold the recovery read (detail + profile).
    const gate = deferred<void>();
    backend.detailGate = { promise: gate.promise };
    view.unmount();
    renderHarness(harness, { kind: "application", id: 101 });
    expect(readRecoveryStash()).not.toBeNull();

    // Second concealment while loading — the stash must survive.
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull();

    // Release the delayed read.
    gate.resolve();
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // The unsaved work was recovered on top of the fresh read.
    await waitFor(() => expect(harness.seen.notesReminder?.notes).toBe("Updated note"));
    expect(harness.seen.fitReview?.application.draft?.selected_order).toEqual(["exp-01"]);
    expect(readRecoveryStash()).toBeNull();
    expect(backend.updates).toHaveLength(0); // no unintended writes
  });

  it("application root: a concurrent server revision still surfaces a conflict after a double concealment", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    const harness = createHarness(backend, { autosaveDelayMs: 60_000, concealHandlerRef });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull();

    // Hold the recovery read.
    const gate = deferred<void>();
    backend.detailGate = { promise: gate.promise };
    view.unmount();
    renderHarness(harness, { kind: "application", id: 101 });

    // Second concealment during the held read.
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull();

    // Another tab saved while concealed (revision moved).
    backend.detail = {
      ...backend.detail,
      revision: backend.detail.revision + 1,
      notes: "Concurrent note",
    };

    // Release the delayed read.
    gate.resolve();
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // The owner's edit is kept and surfaced for deliberate review — the fresh
    // value does NOT silently replace it, and no write happened.
    await waitFor(() =>
      expect(screen.getAllByText(/changed in another tab or session/i).length).toBeGreaterThan(0),
    );
    expect(harness.seen.notesReminder?.notes).toBe("Updated note");
    expect(backend.updates).toHaveLength(0);
  });

  it("profile root: a concurrent server revision still surfaces a conflict after a double concealment", async () => {
    const backend = new FakeBackend({ profile: structuredClone(PROFILE_NORMAL) });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    const harness = createHarness(backend, { concealHandlerRef });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "profile" });
    await waitFor(() => expect(screen.getByTestId("slot-profile")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "edit-profile-locally" }));
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull();

    // Hold the recovery read.
    const gate = deferred<void>();
    backend.profileGate = { promise: gate.promise };
    view.unmount();
    renderHarness(harness, { kind: "profile" });

    // Second concealment during the held read.
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull();

    // Concurrent profile save while concealed.
    backend.profile = {
      ...backend.profile,
      revision: backend.profile.revision + 1,
      display_name: "Concurrent Name",
    };

    // Release the delayed read.
    gate.resolve();
    await waitFor(() => expect(screen.getByTestId("slot-profile")).toBeInTheDocument());

    // Recovered state handed to the editor; fresh profile surfaced as conflict.
    await waitFor(() =>
      expect(screen.getByTestId("profile-initial-state")).toHaveTextContent("recovered"),
    );
    expect(harness.seen.profile?.conflictProfile?.display_name).toBe("Concurrent Name");
    expect(backend.profilePuts).toHaveLength(0);
  });

  it("deliberate discard during the held recovery read clears the stash — no resurrection", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    const discardHandlerRef: { current: (() => void) | null } = { current: null };
    const harness = createHarness(backend, {
      autosaveDelayMs: 60_000,
      concealHandlerRef,
      discardHandlerRef,
    });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull();

    // Hold the recovery read and remount.
    const gate = deferred<void>();
    backend.detailGate = { promise: gate.promise };
    view.unmount();
    renderHarness(harness, { kind: "application", id: 101 });

    // Second concealment — stash survives.
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull();

    // Owner deliberately discards (confirmed leave via the host guard).
    act(() => discardHandlerRef.current?.());
    expect(readRecoveryStash()).toBeNull();

    // Release the read — the stash is gone, nothing is resurrected.
    gate.resolve();
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());
    await waitFor(() => expect(harness.seen.notesReminder?.notes).toBe(backend.detail.notes));
    expect(readRecoveryStash()).toBeNull();
    expect(backend.updates).toHaveLength(0);
  });

  it("a stash for a DIFFERENT root is not preserved by a loading controller", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    const harness = createHarness(backend, { autosaveDelayMs: 60_000, concealHandlerRef });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()?.rootKey).toBe(JSON.stringify({ kind: "application", id: 101 }));

    // Remount on a DIFFERENT application root while the stash is pending.
    const gate = deferred<void>();
    backend.detailGate = { promise: gate.promise };
    view.unmount();
    renderHarness(harness, { kind: "application", id: 202 });

    // Second concealment on the new root: the stash belongs to id 101, not
    // 202 — it must NOT be preserved (no cross-record retention).
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).toBeNull();

    gate.resolve();
  });

  it("dirty state reflects a pending recovery stash during loading, guarding navigation", async () => {
    const backend = new FakeBackend({ detail: freshDraftDetail() });
    const concealHandlerRef: { current: (() => void) | null } = { current: null };
    let dirtyReported = false;
    const harness = createHarness(backend, {
      autosaveDelayMs: 60_000,
      concealHandlerRef,
      onDirtyStateChange: (d) => {
        dirtyReported = d;
      },
    });
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    act(() => concealHandlerRef.current?.());
    expect(readRecoveryStash()).not.toBeNull();

    // Remount with a held read — the controller is loading with a pending stash.
    const gate = deferred<void>();
    backend.detailGate = { promise: gate.promise };
    view.unmount();
    renderHarness(harness, { kind: "application", id: 101 });

    // While loading with a pending stash, dirty must be true so the host
    // guard prompts before navigation.
    await waitFor(() => expect(dirtyReported).toBe(true));

    gate.resolve();
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());
  });
});
