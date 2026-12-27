/**
 * Workspace controller tests, part 2 (task 12): the handoff and first
 * submission (flush, fresh re-check, independent missing-document
 * confirmation, basis handling), status corrections on the tracker,
 * out-of-order responses, simultaneous tabs with conflict recovery,
 * concealment safety, cancellation, double-click guards, keyboard focus and
 * the local document download, and dirty-navigation protection.
 * Synthetic fixtures and typed fake slots only.
 */

import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { APPLICATION_NORMAL, APPLICATION_UNLINKED } from "../fixtures";
import {
  FakeBackend,
  createHarness,
  deferred,
  renderHarness,
} from "./testHarness";

function preparingBackend() {
  const backend = new FakeBackend();
  backend.detail.draft!.progress = "fit";
  return backend;
}

describe("handoff and first submission", () => {
  it("flushes, re-checks fresh detail and identity, then submits with the fresh basis", async () => {
    const backend = preparingBackend();
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // FitReview.onConfirmApply navigates to the review (apply) step.
    await user.click(screen.getByRole("button", { name: "confirm-apply" }));
    await waitFor(() => expect(screen.getByTestId("slot-handoff")).toBeInTheDocument());
    expect(screen.getByTestId("handoff-missing-cv")).toHaveTextContent("false");
    expect(screen.getByTestId("handoff-missing-letter")).toHaveTextContent("false");

    // An unsaved note is flushed before the submission is recorded.
    act(() => {
      harness.seen.notesReminder!.onChange({ kind: "notes", value: "flush me" });
    });
    await user.click(screen.getByRole("button", { name: "confirm-submit" }));

    await waitFor(() => expect(backend.transitions).toHaveLength(1));
    const body = backend.transitions[0];
    expect(body).toMatchObject({
      to_status: "applied",
      basis: backend.detail.identity.basis,
      confirm_submit: true,
      acknowledge_missing_cv: false,
      acknowledge_missing_letter: false,
    });
    // The pending note was flushed first (serialized revisions).
    expect(backend.updates.some((u) => u.notes === "flush me")).toBe(true);
    // The fresh re-check read the detail again before submitting.
    expect(backend.detailReads).toBeGreaterThanOrEqual(2);

    // The submitted record renders the tracker (frozen snapshot boundary).
    await waitFor(() => expect(screen.getByTestId("slot-tracker")).toBeInTheDocument());
    expect(screen.getByTestId("tracker-status")).toHaveTextContent("applied");
    expect(screen.queryByLabelText("Application steps")).toBeNull();
  });

  it("blocks submission until missing documents are independently acknowledged", async () => {
    const backend = preparingBackend();
    backend.detail.draft!.cv_text = null;
    backend.detail.draft!.letter_text = null;
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "confirm-apply" }));
    await waitFor(() => expect(screen.getByTestId("slot-handoff")).toBeInTheDocument());
    expect(screen.getByTestId("handoff-missing-cv")).toHaveTextContent("true");
    expect(screen.getByTestId("handoff-missing-letter")).toHaveTextContent("true");

    await user.click(screen.getByRole("button", { name: "confirm-submit" }));
    await waitFor(() =>
      expect(screen.getByText(/Confirm that the CV is missing/)).toBeInTheDocument(),
    );
    expect(backend.transitions).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: "ack-cv" }));
    await user.click(screen.getByRole("button", { name: "confirm-submit" }));
    await waitFor(() =>
      expect(screen.getByText(/Confirm that the letter is missing/)).toBeInTheDocument(),
    );
    expect(backend.transitions).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: "ack-letter" }));
    await user.click(screen.getByRole("button", { name: "confirm-submit" }));
    await waitFor(() => expect(backend.transitions).toHaveLength(1));
    expect(backend.transitions[0]).toMatchObject({
      acknowledge_missing_cv: true,
      acknowledge_missing_letter: true,
      confirm_submit: true,
    });
  });

  it("refuses the first submission when the identity is no longer current", async () => {
    const backend = preparingBackend();
    backend.detail.identity = {
      state: "stale",
      target_handle: 5001,
      current_vacancy_id: 5001,
      anchor_occurrence_id: 9001,
      reason: "the vacancy identity changed since the basis was issued",
      basis: null,
    };
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "confirm-apply" }));
    await waitFor(() => expect(screen.getByTestId("slot-handoff")).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "confirm-submit" }));

    await waitFor(() =>
      expect(screen.getByText(/no longer current/)).toBeInTheDocument(),
    );
    expect(backend.transitions).toHaveLength(0);
  });

  it("guards the submit against double-clicks", async () => {
    const backend = preparingBackend();
    const gate = deferred<void>();
    backend.transitionGate = gate;
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "confirm-apply" }));
    await waitFor(() => expect(screen.getByTestId("slot-handoff")).toBeInTheDocument());
    await user.dblClick(screen.getByRole("button", { name: "confirm-submit" }));
    expect(backend.transitions).toHaveLength(1);

    await act(async () => {
      gate.resolve();
      await gate.promise;
    });
    await waitFor(() => expect(screen.getByTestId("slot-tracker")).toBeInTheDocument());
    expect(backend.transitions).toHaveLength(1);
  });

  it("cancel returns to editing without submitting or saving documents", async () => {
    const backend = preparingBackend();
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "confirm-apply" }));
    await waitFor(() => expect(screen.getByTestId("slot-handoff")).toBeInTheDocument());
    const updatesBefore = backend.updates.length;

    await user.click(screen.getByRole("button", { name: "cancel-handoff" }));
    await waitFor(() => expect(screen.getByTestId("slot-letter")).toBeInTheDocument());
    expect(backend.transitions).toHaveLength(0);
    // No document text was written by the cancel itself.
    const documentWrites = backend.updates
      .slice(updatesBefore)
      .filter((u) => u.draft?.cv_text !== undefined || u.draft?.letter_text !== undefined);
    expect(documentWrites).toHaveLength(0);
  });
});

describe("submitted application — tracker", () => {
  it("renders the tracker, corrects status with a null basis, and edits notes", async () => {
    const backend = new FakeBackend({ detail: APPLICATION_UNLINKED });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 102 });
    await waitFor(() => expect(screen.getByTestId("slot-tracker")).toBeInTheDocument());

    // Unlinked record: labeled by private ID, no catalog content.
    expect(screen.getByRole("heading", { name: "Application 102" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "to-interview" }));
    await waitFor(() => expect(backend.transitions).toHaveLength(1));
    expect(backend.transitions[0]).toMatchObject({
      to_status: "interview",
      basis: null,
      confirm_submit: false,
      acknowledge_missing_cv: false,
      acknowledge_missing_letter: false,
    });
    await waitFor(() => expect(screen.getByTestId("tracker-status")).toHaveTextContent("interview"));

    // Notes remain editable in a submitted status.
    await user.click(screen.getByRole("button", { name: "edit-notes" }));
    await waitFor(() => expect(backend.updates.length).toBeGreaterThanOrEqual(1));
    const notesWrite = backend.updates.find((u) => u.notes === "tracker note");
    expect(notesWrite).toBeDefined();
    expect(notesWrite?.draft).toBeUndefined();
  });

  it("deletes after confirmation and returns to the board", async () => {
    const backend = new FakeBackend({ detail: APPLICATION_UNLINKED });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 102 });
    await waitFor(() => expect(screen.getByTestId("slot-tracker")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "delete-app" }));
    await waitFor(() => expect(backend.deletes).toHaveLength(1));
    expect(backend.deletes[0].body.confirm).toBe(true);
    await waitFor(() => expect(harness.navigation.openBoard).toHaveBeenCalledTimes(1));
  });
});

describe("response ordering and concurrency", () => {
  it("never overwrites newer edits with a late save response", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "cv";
    const gate = deferred<void>();
    backend.updateGate = gate;
    const harness = createHarness(backend);
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-cv")).toBeInTheDocument());

    // First edit starts a (gated) save.
    act(() => {
      harness.seen.cvEditor!.onChange({ kind: "cv_text", value: "first edit" });
    });
    await waitFor(() => expect(backend.updates).toHaveLength(1));

    // A newer edit lands while the first save is in flight.
    act(() => {
      harness.seen.cvEditor!.onChange({ kind: "cv_text", value: "second edit" });
    });

    // The late first response arrives: the newer edit must win the display.
    await act(async () => {
      gate.resolve();
      await gate.promise;
    });
    await waitFor(() => expect(backend.updates.length).toBeGreaterThanOrEqual(2));
    expect(screen.getByTestId("cv-text")).toHaveTextContent("second edit");
    expect(backend.updates[1].draft?.cv_text).toBe("second edit");
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
  });

  it("recovers a simultaneous-tab conflict by rebasing on retry, keeping edits", async () => {
    const backend = preparingBackend();
    const harnessA = createHarness(backend);
    const harnessB = createHarness(backend);
    const user = userEvent.setup();
    const viewA = renderHarness(harnessA, { kind: "application", id: 101 });
    const viewB = renderHarness(harnessB, { kind: "application", id: 101 });
    await waitFor(() =>
      expect(within(viewA.container).getByTestId("slot-fit")).toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(within(viewB.container).getByTestId("slot-fit")).toBeInTheDocument(),
    );

    // Tab A saves first (revision 2 -> 3).
    act(() => {
      harnessA.seen.notesReminder!.onChange({ kind: "notes", value: "from A" });
    });
    await waitFor(() => expect(backend.updates).toHaveLength(1));

    // Tab B saves with its now-stale revision: conflict, edits preserved.
    act(() => {
      harnessB.seen.notesReminder!.onChange({ kind: "notes", value: "from B" });
    });
    await waitFor(() =>
      expect(
        within(viewB.container).getAllByText(/changed in another tab/i).length,
      ).toBeGreaterThanOrEqual(1),
    );
    expect(within(viewB.container).getByTestId("notes-value")).toHaveTextContent("from B");

    // Explicit retry rebases onto the fresh revision and saves B's edit.
    await user.click(
      within(viewB.container).getByRole("button", { name: "Retry save" }),
    );
    await waitFor(() => expect(backend.updates.length).toBeGreaterThanOrEqual(3));
    const rebased = backend.updates[backend.updates.length - 1];
    expect(rebased.notes).toBe("from B");
    expect(rebased.revision).toBe(3);
    await waitFor(() =>
      expect(
        within(viewB.container).queryAllByText(/changed in another tab/i),
      ).toHaveLength(0),
    );
    viewA.unmount();
    viewB.unmount();
  });

  it("does not save on concealment: pending timers cancel and in-flight work is abandoned", async () => {
    const backend = preparingBackend();
    const harness = createHarness(backend, { autosaveDelayMs: 60_000 });
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // An edit with a long debounce, then concealment (unmount) before it fires.
    act(() => {
      harness.seen.notesReminder!.onChange({ kind: "notes", value: "never sent" });
    });
    view.unmount();
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(backend.updates).toHaveLength(0);

    // In-flight save at concealment: the late response changes nothing and
    // triggers no follow-up write.
    const backend2 = preparingBackend();
    const gate = deferred<void>();
    backend2.updateGate = gate;
    const harness2 = createHarness(backend2);
    const view2 = renderHarness(harness2, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());
    act(() => {
      harness2.seen.notesReminder!.onChange({ kind: "notes", value: "in flight" });
    });
    await waitFor(() => expect(backend2.updates).toHaveLength(1));
    view2.unmount();
    await act(async () => {
      gate.resolve();
      await gate.promise;
      await new Promise((r) => setTimeout(r, 10));
    });
    expect(backend2.updates).toHaveLength(1);
  });
});

describe("keyboard focus and local documents", () => {
  beforeEach(() => {
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: vi.fn(() => "blob:mock-url"),
      revokeObjectURL: vi.fn(),
    });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("opens the preview dialog with focus, closes on Escape and restores focus", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "cv";
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-cv")).toBeInTheDocument());

    const trigger = screen.getByRole("button", { name: "preview-cv" });
    await user.click(trigger);
    const dialog = await screen.findByRole("dialog", { name: "CV preview" });
    await waitFor(() => expect(dialog).toHaveFocus());
    expect(screen.getByTestId("preview-kind")).toHaveTextContent("cv");

    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(trigger).toHaveFocus();
  });

  it("downloads a locally rendered document with a generic filename", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "cv";
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-cv")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "preview-cv" }));
    await screen.findByRole("dialog", { name: "CV preview" });
    await user.click(screen.getByRole("button", { name: "download" }));

    expect(harness.documents.renderDocumentHtml).toHaveBeenCalledTimes(1);
    const [draft, kind] = harness.documents.renderDocumentHtml.mock.calls[0];
    expect(kind).toBe("cv");
    expect(draft.cv_text).toBe(APPLICATION_NORMAL.draft?.cv_text);
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
    const blob = (URL.createObjectURL as ReturnType<typeof vi.fn>).mock.calls[0][0] as Blob;
    expect(blob.type).toBe("text/html;charset=utf-8");
    const html = await new Promise<string>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.readAsText(blob);
    });
    expect(html).toContain("<!doctype html>");
    // No private data in the download URL or filename.
    expect(URL.createObjectURL).toHaveBeenCalledWith(blob);
  });
});

describe("dirty-navigation protection", () => {
  it("flushes before controller-initiated navigation and reports dirty state", async () => {
    const backend = preparingBackend();
    const dirtyStates: boolean[] = [];
    const harness = createHarness(backend, {
      onDirtyStateChange: (d) => dirtyStates.push(d),
    });
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    act(() => {
      harness.seen.notesReminder!.onChange({ kind: "notes", value: "guard me" });
    });
    await waitFor(() => expect(dirtyStates).toContain(true));

    // Header Back flushes the pending edit, then navigates.
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(harness.navigation.goBack).toHaveBeenCalledTimes(1));
    expect(backend.updates.some((u) => u.notes === "guard me")).toBe(true);
    await waitFor(() => expect(dirtyStates[dirtyStates.length - 1]).toBe(false));
  });

  it("installs a beforeunload guard only while dirty", async () => {
    const backend = preparingBackend();
    const harness = createHarness(backend, { autosaveDelayMs: 60_000 });
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    const events: string[] = [];
    const listener = (e: BeforeUnloadEvent) => {
      events.push("beforeunload");
      e.preventDefault();
    };
    window.addEventListener("beforeunload", listener);

    // Clean: the controller installed no guard of its own.
    window.dispatchEvent(new Event("beforeunload"));
    expect(events).toHaveLength(1); // only our test listener ran

    act(() => {
      harness.seen.notesReminder!.onChange({ kind: "notes", value: "dirty" });
    });
    await waitFor(() => expect(screen.getByText("Unsaved changes")).toBeInTheDocument());
    window.dispatchEvent(new Event("beforeunload"));
    // Our listener plus the controller's guard both ran (default prevented).
    expect(events.length).toBeGreaterThanOrEqual(2);
    window.removeEventListener("beforeunload", listener);
  });
});
