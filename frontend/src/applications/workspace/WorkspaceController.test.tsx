/**
 * Workspace controller tests, part 1 (task 12): board root, prepare root,
 * profile root, and core application-workspace behaviors — loading, step
 * jumps with focus, optimistic edits, serialized autosave bodies, stale
 * letter handling, deliberate evidence capture, empty profile, and API
 * failure recovery. Synthetic fixtures and typed fake slots only.
 */

import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { APPLICATION_NORMAL, ENTRY_CONTEXT, ENTRY_CONTEXT_CONFLICT, PROFILE_EMPTY } from "../fixtures";
import {
  FakeBackend,
  createHarness,
  deferred,
  renderHarness,
} from "./testHarness";

describe("board root", () => {
  it("loads the list, opens records, filters, and deletes with revision + confirm", async () => {
    const backend = new FakeBackend();
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "board" });

    await waitFor(() => expect(screen.getByTestId("slot-board")).toBeInTheDocument());
    expect(screen.getByTestId("board-total")).toHaveTextContent("3");
    expect(backend.listQueries[0]).toMatchObject({ limit: 20, offset: 0 });

    await user.click(screen.getByRole("button", { name: "open-101" }));
    expect(harness.navigation.openApplication).toHaveBeenCalledWith(101);

    await user.click(screen.getByRole("button", { name: "filter-applied" }));
    await waitFor(() =>
      expect(backend.listQueries.some((q) => q.status === "applied")).toBe(true),
    );

    // First row is application 102 at revision 4 in the fixture list.
    await user.click(screen.getByRole("button", { name: "delete-first" }));
    await waitFor(() => expect(backend.deletes).toHaveLength(1));
    expect(backend.deletes[0]).toEqual({ id: 102, body: { revision: 4, confirm: true } });
    // The list reloads after a confirmed delete.
    await waitFor(() => expect(backend.listQueries.length).toBeGreaterThanOrEqual(3));
  });

  it("surfaces an API failure with a working retry", async () => {
    const backend = new FakeBackend();
    backend.failNextList = "unavailable";
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "board" });

    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("fake unavailable"));
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("slot-board")).toBeInTheDocument());
  });
});

describe("prepare root", () => {
  it("reads entry context on mount (never POSTs) and creates only on explicit activation", async () => {
    const backend = new FakeBackend();
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "prepare", handle: 5001 });

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Prepare application" })).toBeInTheDocument(),
    );
    // Entry is a read: exactly one entry read, zero creations so far.
    expect(backend.entryReads).toEqual([5001]);
    expect(backend.creates).toHaveLength(0);
    // The returned role is shown before authorizing creation.
    expect(screen.getByRole("heading", { name: "Backend Engineer" })).toBeInTheDocument();
    expect(screen.getByText("Example ApS")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Prepare application" }));
    await waitFor(() => expect(backend.creates).toHaveLength(1));
    expect(backend.creates[0]).toEqual({
      target_handle: 5001,
      basis: ENTRY_CONTEXT.basis,
    });
    await waitFor(() =>
      expect(harness.navigation.openApplication).toHaveBeenCalledWith(APPLICATION_NORMAL.id),
    );
  });

  it("guards the sole pending creation against double-clicks", async () => {
    const backend = new FakeBackend();
    const gate = deferred<typeof APPLICATION_NORMAL>();
    backend.createGate = gate;
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "prepare", handle: 5001 });

    const button = await screen.findByRole("button", { name: "Prepare application" });
    await user.dblClick(button);
    expect(backend.creates).toHaveLength(1);

    await act(async () => {
      gate.resolve(structuredClone(APPLICATION_NORMAL));
      await gate.promise;
    });
    await waitFor(() => expect(harness.navigation.openApplication).toHaveBeenCalledTimes(1));
  });

  it("offers the board (no guessing) when the entry context is a conflict", async () => {
    const backend = new FakeBackend({ entry: ENTRY_CONTEXT_CONFLICT });
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "prepare", handle: 5006 });

    const choose = await screen.findByRole("button", { name: "Choose on the applications board" });
    expect(screen.queryByRole("button", { name: "Prepare application" })).toBeNull();
    await user.click(choose);
    expect(harness.navigation.openBoard).toHaveBeenCalledTimes(1);
    expect(backend.creates).toHaveLength(0);
  });

  it("shows the reason and no create control when the target cannot take a write", async () => {
    const backend = new FakeBackend({
      entry: {
        ...ENTRY_CONTEXT,
        state: "unavailable",
        basis: null,
        role_context: null,
        reason: "this target is withheld by the private read boundary",
      },
    });
    const harness = createHarness(backend);
    renderHarness(harness, { kind: "prepare", handle: 5004 });

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("withheld by the private read boundary"),
    );
    expect(screen.queryByRole("button", { name: "Prepare application" })).toBeNull();
    expect(screen.getByRole("button", { name: "Open applications board" })).toBeInTheDocument();
  });

  it("redirects to the board when creation answers conflict", async () => {
    const backend = new FakeBackend();
    backend.createFailures = ["conflict"];
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "prepare", handle: 5001 });

    await user.click(await screen.findByRole("button", { name: "Prepare application" }));
    await waitFor(() => expect(harness.navigation.openBoard).toHaveBeenCalledTimes(1));
    expect(harness.navigation.openApplication).not.toHaveBeenCalled();
  });

  it("discards a stale basis, re-fetches entry, keeps the title visible and re-confirms", async () => {
    const backend = new FakeBackend();
    backend.createFailures = ["stale_basis"];
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "prepare", handle: 5001 });

    // Mount read completes with the original title.
    await screen.findByRole("button", { name: "Prepare application" });
    expect(screen.getByRole("heading", { name: "Backend Engineer" })).toBeInTheDocument();

    // The re-fetch after the stale basis returns a changed identity.
    backend.entrySequence = [
      {
        ...ENTRY_CONTEXT,
        role_context: { ...ENTRY_CONTEXT.role_context!, title: "Changed Title" },
      },
    ];
    await user.click(screen.getByRole("button", { name: "Prepare application" }));
    // The stale token is discarded and the entry context re-fetched.
    await waitFor(() => expect(backend.entryReads).toHaveLength(2));
    expect(harness.navigation.openApplication).not.toHaveBeenCalled();

    // The changed identity is shown with a notice; creation needs a fresh
    // explicit confirmation.
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Changed Title" })).toBeInTheDocument(),
    );
    expect(screen.getByText(/Review the current role and confirm again/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Prepare application" }));
    await waitFor(() => expect(harness.navigation.openApplication).toHaveBeenCalledTimes(1));
  });

  it("ignores a late entry response after the screen changed", async () => {
    const backend = new FakeBackend();
    const gate = deferred<typeof ENTRY_CONTEXT>();
    backend.entryGate = gate;
    const harness = createHarness(backend);
    const view = renderHarness(harness, { kind: "prepare", handle: 5001 });

    // Navigate away before the entry read resolves.
    view.rerender(harness.ui({ kind: "board" }));
    await waitFor(() => expect(screen.getByTestId("slot-board")).toBeInTheDocument());

    await act(async () => {
      gate.resolve(structuredClone(ENTRY_CONTEXT));
      await gate.promise;
    });
    // The late response is discarded: no prepare UI reappears.
    expect(screen.queryByLabelText("Confirm application creation")).toBeNull();
    expect(screen.getByTestId("slot-board")).toBeInTheDocument();
    expect(backend.creates).toHaveLength(0);
  });
});

describe("profile root", () => {
  it("loads the profile, saves through the client, and returns to the draft", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "fit";
    const harness = createHarness(backend);
    const user = userEvent.setup();
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // Profile setup interrupts preparation; the controller remembers the return.
    view.rerender(harness.ui({ kind: "profile" }));
    await waitFor(() => expect(screen.getByTestId("slot-profile")).toBeInTheDocument());
    expect(screen.getByTestId("profile-name")).toHaveTextContent("Ada Example");
    // The draft holds an independent snapshot: disclosed.
    expect(screen.getByTestId("profile-has-snapshot")).toHaveTextContent("true");

    await user.click(screen.getByRole("button", { name: "save-profile" }));
    await waitFor(() => expect(backend.profilePuts).toHaveLength(1));
    expect(backend.profilePuts[0].summary).toBe("Updated summary");

    await user.click(screen.getByRole("button", { name: "return-to-draft" }));
    expect(harness.navigation.openApplication).toHaveBeenCalledWith(101);
  });

  it("clears only on explicit confirmation with confirmed_clear and no content", async () => {
    const backend = new FakeBackend();
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "profile" });
    await waitFor(() => expect(screen.getByTestId("slot-profile")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "clear-profile" }));
    await waitFor(() => expect(backend.profilePuts).toHaveLength(1));
    expect(backend.profilePuts[0]).toMatchObject({
      confirmed_clear: true,
      display_name: null,
      summary: null,
      education: [],
      experience: [],
      skills: [],
    });
  });
});

describe("application workspace — loading and steps", () => {
  it("loads detail + profile, shows header/title/status, and renders the fit step", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "fit";
    const harness = createHarness(backend);
    renderHarness(harness, { kind: "application", id: 101 });

    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());
    expect(screen.getByRole("heading", { name: "Backend Engineer" })).toBeInTheDocument();
    expect(screen.getByText("Preparing")).toBeInTheDocument();
    expect(screen.getByTestId("fit-facts")).toHaveTextContent("6");
    expect(screen.getByTestId("fit-title")).toHaveTextContent("Backend Engineer");
    expect(screen.getByText("Saved")).toBeInTheDocument();
  });

  it("validates direct step jumps, persists progress, notifies the host and moves focus", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "fit";
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "CV" }));
    await waitFor(() => expect(screen.getByTestId("slot-cv")).toBeInTheDocument());

    // Host notified; focus moved to the step panel for keyboard users.
    expect(harness.navigation.goToStep).toHaveBeenCalledWith("cv");
    expect(screen.getByRole("main", { name: "CV" })).toHaveFocus();

    // Progress persisted through the draft write.
    await waitFor(() => expect(backend.updates.length).toBeGreaterThanOrEqual(1));
    const progressWrite = backend.updates.find((u) => u.draft?.progress === "cv");
    expect(progressWrite).toBeDefined();
    expect(progressWrite?.draft?.revision).toBe(progressWrite?.revision);
  });

  it("restores the persisted step on re-entry (refresh)", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "letter";
    const harness = createHarness(backend);
    const view = renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-letter")).toBeInTheDocument());

    // Full remount (browser refresh): state rebuilt from the server.
    view.unmount();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-letter")).toBeInTheDocument());
  });

  it("labels an unlinked record by its private ID with no catalog content", async () => {
    const backend = new FakeBackend();
    backend.detail = structuredClone(APPLICATION_NORMAL);
    backend.detail.draft!.progress = "fit";
    backend.detail.identity = {
      state: "unlinked",
      target_handle: 5002,
      current_vacancy_id: null,
      anchor_occurrence_id: null,
      reason: "the captured occurrence was erased",
      basis: null,
    };
    backend.detail.role_context = null;
    const harness = createHarness(backend);
    renderHarness(harness, { kind: "application", id: 101 });

    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());
    expect(screen.getByRole("heading", { name: "Application 101" })).toBeInTheDocument();
    expect(screen.getByText("the captured occurrence was erased")).toBeInTheDocument();
    expect(screen.getByTestId("fit-title")).toHaveTextContent("none");
  });
});

describe("application workspace — edits and autosave", () => {
  it("applies edits optimistically and sends only the changed field", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "cv";
    const harness = createHarness(backend);
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-cv")).toBeInTheDocument());

    act(() => {
      harness.seen.cvEditor!.onChange({ kind: "cv_text", value: "New CV text" });
    });
    // Optimistic display before the server confirms.
    expect(screen.getByTestId("cv-text")).toHaveTextContent("New CV text");
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();

    await waitFor(() => expect(backend.updates).toHaveLength(1));
    const body = backend.updates[0];
    expect(Object.keys(body).sort()).toEqual(["draft", "revision"]);
    expect(Object.keys(body.draft ?? {}).sort()).toEqual(["cv_text", "revision"]);
    expect(body.draft?.cv_text).toBe("New CV text");
    expect(body.revision).toBe(2);
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
  });

  it("stages a selection change locally and never sends a bare selected_order (task 14)", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "fit";
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    // Task 14 — a fit selection is STAGED locally: the server rejects a bare
    // selected_order write (422) until the facts are captured, so toggling a
    // fact must not PUT anything on its own.
    await user.click(screen.getByRole("button", { name: "select-facts" }));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(backend.updates).toHaveLength(0);
    // The staged selection is displayed optimistically through the overlay.
    await waitFor(() =>
      expect(harness.seen.fitReview?.application.draft?.selected_order).toEqual(["exp-01"]),
    );

    // Only the explicit capture sends the selection — together with the
    // capture fields in ONE mutation, and still never a bare letter_text.
    await user.click(screen.getByRole("button", { name: "capture-evidence" }));
    await waitFor(() => expect(backend.updates).toHaveLength(1));
    const body = backend.updates[0];
    expect(body.draft?.selected_order).toEqual(["exp-01", "skill-01"]);
    expect(body.draft?.capture_profile_revision).toBe(3);
    expect(body.draft?.capture_fact_ids).toEqual(["exp-01", "skill-01"]);
    expect(body.draft?.letter_text).toBeUndefined();
  });

  it("resends the unchanged letter only on a deliberate keep", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "letter";
    backend.detail.draft!.letter_stale = true;
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-letter")).toBeInTheDocument());
    expect(screen.getByTestId("letter-stale")).toHaveTextContent("true");

    const originalLetter = backend.detail.draft!.letter_text;
    await user.click(screen.getByRole("button", { name: "keep-letter" }));
    await waitFor(() => expect(backend.updates).toHaveLength(1));
    expect(backend.updates[0].draft?.letter_text).toBe(originalLetter);
    await waitFor(() => expect(screen.getByTestId("letter-stale")).toHaveTextContent("false"));
  });

  it("sends a deliberate capture_evidence event immediately with revision and IDs", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "fit";
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "capture-evidence" }));
    await waitFor(() => expect(backend.updates).toHaveLength(1));
    expect(backend.updates[0].draft?.capture_profile_revision).toBe(3);
    expect(backend.updates[0].draft?.capture_fact_ids).toEqual(["exp-01", "skill-01"]);
  });

  it("refreshes role evidence by refetching without mutating snapshot or selection", async () => {
    const backend = new FakeBackend({ profile: PROFILE_EMPTY });
    backend.detail.draft!.progress = "fit";
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());
    expect(screen.getByTestId("fit-facts")).toHaveTextContent("0");

    const readsBefore = backend.detailReads;
    await user.click(screen.getByRole("button", { name: "refresh-evidence" }));

    // Codex review fix: refresh refetches the application detail (fresh role
    // context) WITHOUT recapturing profile facts into the draft snapshot.
    await waitFor(() => expect(backend.detailReads).toBeGreaterThan(readsBefore));
    expect(backend.updates).toHaveLength(0); // no capture mutation sent
  });

  it("keeps unsent edits and explains the failure, then recovers on retry", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "cv";
    backend.failNextUpdate = "writer_busy";
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-cv")).toBeInTheDocument());

    act(() => {
      harness.seen.cvEditor!.onChange({ kind: "cv_text", value: "Unsaved yet" });
    });
    await waitFor(() => expect(screen.getByText("Not saved")).toBeInTheDocument());
    expect(screen.getByText("fake writer_busy")).toBeInTheDocument();
    // The edit is preserved locally.
    expect(screen.getByTestId("cv-text")).toHaveTextContent("Unsaved yet");

    await user.click(screen.getByRole("button", { name: "Retry save" }));
    await waitFor(() => expect(backend.updates).toHaveLength(2));
    expect(backend.updates[1].draft?.cv_text).toBe("Unsaved yet");
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
  });

  it("edits notes and reminder through the shared field path", async () => {
    const backend = new FakeBackend();
    backend.detail.draft!.progress = "fit";
    const harness = createHarness(backend);
    const user = userEvent.setup();
    renderHarness(harness, { kind: "application", id: 101 });
    await waitFor(() => expect(screen.getByTestId("slot-fit")).toBeInTheDocument());

    await user.click(within(screen.getByTestId("slot-notes")).getByRole("button", { name: "edit-notes" }));
    await waitFor(() => expect(backend.updates).toHaveLength(1));
    expect(backend.updates[0].notes).toBe("Updated note");
    expect(backend.updates[0].draft).toBeUndefined();

    await user.click(
      within(screen.getByTestId("slot-notes")).getByRole("button", { name: "edit-reminder" }),
    );
    await waitFor(() => expect(backend.updates).toHaveLength(2));
    expect(backend.updates[1].reminder_date).toBe("2027-02-01");
  });
});
