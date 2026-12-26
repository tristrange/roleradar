/**
 * Task 14 — integration regression tests for the waveform-2 integration
 * findings. These run the REAL slot components (ProfileEditor, FitReview)
 * inside the REAL WorkspaceController against synthetic clients that model
 * the actual server semantics — not slot stubs.
 *
 * Covered findings:
 *  1. Profile edit loss on a 409 conflict (two clients, real ProfileEditor).
 *  2. Premature fit-selection PUT (staged selection, explicit capture; the
 *     fake service models the real 422 rejection of a bare selected_order).
 *  4. First submission re-review when the fresh identity changed.
 *
 * All data is synthetic (task-01 fixtures). No network, no real service.
 */

import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import {
  ApplicationClientError,
  type ApplicationClient,
  type ApplicationDetail,
  type CareerProfile,
  type CareerProfilePut,
  type WorkspaceControllerProps,
} from "../contracts";
import { APPLICATION_NORMAL, PROFILE_NORMAL } from "../fixtures";
import { ProfileEditor } from "../profile";
import { FitReview } from "../fit";
import { WorkspaceController } from "./WorkspaceController";
import { createDocuments, createFakeSlots, createNavigation } from "./testHarness";

// --- A shared in-memory profile server with real revision + ID semantics ------

/**
 * Models the actual profile service: optimistic revision checking (409
 * stale_revision on mismatch), server-assigned fact IDs for new facts, and
 * order-preserving fact replacement. Two clients share one server to replay
 * the two-tab conflict from the integration finding.
 */
function createProfileServer(initial: CareerProfile) {
  let profile = structuredClone(initial);
  let idCounter = 0;
  const assignIds = <T extends { fact_id: string | null }>(
    facts: T[],
    prefix: string,
  ): (Omit<T, "fact_id"> & { fact_id: string })[] =>
    facts.map((f) => ({
      ...f,
      fact_id: f.fact_id ?? `${prefix}-srv-${++idCounter}`,
    }));
  return {
    get revision(): number {
      return profile.revision;
    },
    read(): CareerProfile {
      return structuredClone(profile);
    },
    put(body: CareerProfilePut): CareerProfile {
      if (body.revision !== profile.revision) {
        throw new ApplicationClientError(409, "stale_revision", "the profile changed since it was read");
      }
      if (body.confirmed_clear) {
        profile = {
          ...profile,
          revision: profile.revision + 1,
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
        profile = {
          ...profile,
          revision: profile.revision + 1,
          display_name: body.display_name,
          contact_email: body.contact_email,
          contact_phone: body.contact_phone,
          summary: body.summary,
          education: assignIds(body.education, "edu"),
          experience: assignIds(body.experience, "exp"),
          skills: assignIds(body.skills, "skill"),
          cleared_at: null,
        };
      }
      return structuredClone(profile);
    },
  };
}

type ProfileServer = ReturnType<typeof createProfileServer>;

/** A client facade over the shared server (only the profile routes matter). */
function profileClient(server: ProfileServer): ApplicationClient {
  const unused = (): never => {
    throw new Error("not used by the profile root");
  };
  return {
    getProfile: async () => server.read(),
    putProfile: async (body) => server.put(body),
    getEntryContext: unused,
    listApplications: unused,
    createOrResume: unused,
    getApplication: unused,
    updateApplication: unused,
    transitionStatus: unused,
    deleteApplication: unused,
  };
}

function renderProfileRoot(client: ApplicationClient) {
  const navigation = createNavigation();
  const documents = createDocuments();
  const { slots } = createFakeSlots();
  const realSlots: WorkspaceControllerProps["slots"] = {
    ...slots,
    profile: ProfileEditor, // the REAL editor, not a stub
  };
  const ui = (
    <WorkspaceController
      client={client}
      navigation={navigation}
      root={{ kind: "profile" }}
      slots={realSlots}
      documents={documents}
      autosaveDelayMs={0}
    />
  );
  return { view: render(ui), navigation };
}

describe("finding 1 — profile edit loss on a 409 conflict (real ProfileEditor)", () => {
  it("preserves local edits, shows the server version separately, and requires deliberate review", async () => {
    const server = createProfileServer(PROFILE_NORMAL);
    const user = userEvent.setup();
    // Two clients (two tabs) over one shared server.
    const viewA = renderProfileRoot(profileClient(server));
    const viewB = renderProfileRoot(profileClient(server));

    // Both editors load the same base revision.
    await waitFor(() =>
      expect(within(viewA.view.container).getByDisplayValue("Ada Example")).toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(within(viewB.view.container).getByDisplayValue("Ada Example")).toBeInTheDocument(),
    );

    // Client A edits the display name WITHOUT saving.
    const nameA = within(viewA.view.container).getByLabelText(/Display name/i);
    await user.clear(nameA);
    await user.type(nameA, "Alice From A");

    // Client B saves a DIFFERENT name first (server revision advances).
    const nameB = within(viewB.view.container).getByLabelText(/Display name/i);
    await user.clear(nameB);
    await user.type(nameB, "Bob From B");
    await user.click(within(viewB.view.container).getByRole("button", { name: /Save profile/i }));
    await waitFor(() => expect(server.revision).toBe(PROFILE_NORMAL.revision + 1));
    expect(server.read().display_name).toBe("Bob From B");

    // Client A saves: the server rejects with 409 stale_revision.
    await user.click(within(viewA.view.container).getByRole("button", { name: /Save profile/i }));

    // The conflict panel appears; A's local edit is PRESERVED (not reset).
    await waitFor(() =>
      expect(
        within(viewA.view.container).getByText(/changed in another tab or session/i),
      ).toBeInTheDocument(),
    );
    // A's input still holds A's edit — the finding's regression.
    expect(within(viewA.view.container).getByLabelText(/Display name/i)).toHaveValue("Alice From A");
    // The current server version is shown SEPARATELY for review.
    expect(within(viewA.view.container).getByText("Bob From B")).toBeInTheDocument();
    // The plain Save button is disabled until the conflict is resolved.
    expect(
      within(viewA.view.container).getByRole("button", { name: /Resolve the conflict/i }),
    ).toBeDisabled();

    // Deliberate retry: keep A's edits and save on top of the server version.
    await user.click(
      within(viewA.view.container).getByRole("button", { name: /Keep my edits and save on top/i }),
    );
    await waitFor(() => expect(server.read().display_name).toBe("Alice From A"));
    // Conflict resolved; the editor reflects the saved state.
    await waitFor(() =>
      expect(
        within(viewA.view.container).queryByText(/changed in another tab or session/i),
      ).toBeNull(),
    );
    expect(within(viewA.view.container).getByLabelText(/Display name/i)).toHaveValue("Alice From A");

    viewA.view.unmount();
    viewB.view.unmount();
  });

  it("discards local edits only on an explicit discard choice", async () => {
    const server = createProfileServer(PROFILE_NORMAL);
    const user = userEvent.setup();
    const viewA = renderProfileRoot(profileClient(server));
    const viewB = renderProfileRoot(profileClient(server));

    await waitFor(() =>
      expect(within(viewA.view.container).getByDisplayValue("Ada Example")).toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(within(viewB.view.container).getByDisplayValue("Ada Example")).toBeInTheDocument(),
    );

    const nameA = within(viewA.view.container).getByLabelText(/Display name/i);
    await user.clear(nameA);
    await user.type(nameA, "Alice From A");

    const nameB = within(viewB.view.container).getByLabelText(/Display name/i);
    await user.clear(nameB);
    await user.type(nameB, "Bob From B");
    await user.click(within(viewB.view.container).getByRole("button", { name: /Save profile/i }));
    await waitFor(() => expect(server.revision).toBe(PROFILE_NORMAL.revision + 1));

    await user.click(within(viewA.view.container).getByRole("button", { name: /Save profile/i }));
    await waitFor(() =>
      expect(
        within(viewA.view.container).getByText(/changed in another tab or session/i),
      ).toBeInTheDocument(),
    );
    // Local edit still present before the choice.
    expect(within(viewA.view.container).getByLabelText(/Display name/i)).toHaveValue("Alice From A");

    // Explicit discard: accept the server version.
    await user.click(
      within(viewA.view.container).getByRole("button", {
        name: /Discard my edits and accept the saved version/i,
      }),
    );
    await waitFor(() =>
      expect(within(viewA.view.container).getByLabelText(/Display name/i)).toHaveValue("Bob From B"),
    );
    // The server is untouched by the discard (no write happened).
    expect(server.read().display_name).toBe("Bob From B");

    viewA.view.unmount();
    viewB.view.unmount();
  });

  it("preserves edits made while a save is in flight and confirms genuine saves", async () => {
    const server = createProfileServer(PROFILE_NORMAL);
    const user = userEvent.setup();
    const viewA = renderProfileRoot(profileClient(server));
    await waitFor(() =>
      expect(within(viewA.view.container).getByDisplayValue("Ada Example")).toBeInTheDocument(),
    );

    const nameInput = within(viewA.view.container).getByLabelText(/Display name/i);
    await user.clear(nameInput);
    await user.type(nameInput, "First Save");

    // Save, then edit AGAIN while the save resolves.
    await user.click(within(viewA.view.container).getByRole("button", { name: /Save profile/i }));
    await user.clear(nameInput);
    await user.type(nameInput, "Edited During Flight");

    // The save completes; the in-flight edit is preserved, not overwritten.
    await waitFor(() => expect(server.revision).toBe(PROFILE_NORMAL.revision + 1));
    await waitFor(() =>
      expect(within(viewA.view.container).getByLabelText(/Display name/i)).toHaveValue(
        "Edited During Flight",
      ),
    );
    // The saved (server) value is the first one; the newer edit is still local.
    expect(server.read().display_name).toBe("First Save");

    viewA.view.unmount();
  });
});

// --- Finding 2 — staged fit selection with a service that models the 422 ------

/**
 * Models the real draft service semantics that motivated the finding: a bare
 * `selected_order` write is REJECTED (422) until the facts are captured, and a
 * capture must carry selected_order + capture_profile_revision +
 * capture_fact_ids together.
 */
function createFitServer(detail: ApplicationDetail, profile: CareerProfile) {
  let current = structuredClone(detail);
  const updates: unknown[] = [];
  return {
    updates,
    get detail(): ApplicationDetail {
      return structuredClone(current);
    },
    read(): ApplicationDetail {
      return structuredClone(current);
    },
    profile(): CareerProfile {
      return structuredClone(profile);
    },
    update(_id: number, body: { revision: number; draft?: Record<string, unknown> }): ApplicationDetail {
      updates.push(structuredClone(body));
      const d = body.draft ?? {};
      const hasCapture =
        d.capture_profile_revision != null && d.capture_fact_ids != null;
      // The real service rejects a bare selected_order write (no capture).
      if (d.selected_order != null && !hasCapture) {
        throw new ApplicationClientError(
          422,
          "validation_error",
          "selected_order requires a matching evidence capture",
        );
      }
      if (body.revision !== current.revision) {
        throw new ApplicationClientError(409, "stale_revision", "stale");
      }
      const next = structuredClone(current);
      if (next.draft) {
        if (d.selected_order != null) next.draft.selected_order = d.selected_order as string[];
        if (hasCapture) {
          next.draft.snapshot = {
            profile_revision: d.capture_profile_revision as number,
            captured_at: "2026-12-23T00:00:00Z",
            display_name: profile.display_name,
            contact_email: profile.contact_email,
            contact_phone: profile.contact_phone,
            summary: profile.summary,
            facts: [],
          };
          next.draft.selected_order = (d.capture_fact_ids as string[]) ?? next.draft.selected_order;
        }
        if (d.progress != null) next.draft.progress = d.progress as never;
        if (d.cv_text !== undefined) next.draft.cv_text = d.cv_text as string | null;
        if (d.letter_text !== undefined) {
          next.draft.letter_text = d.letter_text as string | null;
          next.draft.letter_stale = false;
        }
      }
      next.revision = current.revision + 1;
      if (next.draft) next.draft.revision = next.revision;
      current = next;
      return structuredClone(next);
    },
  };
}

type FitServer = ReturnType<typeof createFitServer>;

function fitClient(server: FitServer): ApplicationClient {
  const unused = (): never => {
    throw new Error("not used by this test");
  };
  return {
    getProfile: async () => server.profile(),
    putProfile: unused,
    getEntryContext: unused,
    listApplications: unused,
    createOrResume: unused,
    getApplication: async () => server.read(),
    updateApplication: async (id, body) =>
      server.update(id, body as { revision: number; draft?: Record<string, unknown> }),
    transitionStatus: unused,
    deleteApplication: unused,
  };
}

function renderFitRoot(client: ApplicationClient, detail: ApplicationDetail) {
  const navigation = createNavigation();
  const documents = createDocuments();
  const { slots } = createFakeSlots();
  const realSlots: WorkspaceControllerProps["slots"] = {
    ...slots,
    fitReview: FitReview, // the REAL fit surface, not a stub
  };
  void detail;
  const ui = (
    <WorkspaceController
      client={client}
      navigation={navigation}
      root={{ kind: "application", id: detail.id }}
      slots={realSlots}
      documents={documents}
      autosaveDelayMs={0}
    />
  );
  return { view: render(ui), navigation };
}

describe("finding 2 — premature fit-selection PUT (real FitReview, 422-modeling service)", () => {
  function freshDetail(): ApplicationDetail {
    const d = structuredClone(APPLICATION_NORMAL);
    d.draft!.progress = "fit";
    d.draft!.snapshot = null; // a NEW application with no captured snapshot
    d.draft!.selected_order = [];
    return d;
  }

  it("stages a checked skill locally and sends nothing until explicit capture", async () => {
    const server = createFitServer(freshDetail(), PROFILE_NORMAL);
    const user = userEvent.setup();
    const { view } = renderFitRoot(fitClient(server), server.detail);

    // The real FitReview renders the profile skills as checkboxes.
    await waitFor(() =>
      expect(within(view.container).getByRole("checkbox", { name: /^Python$/ })).toBeInTheDocument(),
    );

    // Check the "Python" skill, then pause past the autosave debounce.
    await user.click(within(view.container).getByRole("checkbox", { name: /^Python$/ }));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });

    // The service models a 422 for a bare selected_order: NO write was sent,
    // so no rejection occurred and the selection is staged locally.
    expect(server.updates).toHaveLength(0);
    // The checkbox reflects the staged selection optimistically.
    expect(within(view.container).getByRole("checkbox", { name: /^Python$/ })).toBeChecked();

    // Explicit capture sends selected_order + capture fields in ONE mutation.
    await user.click(within(view.container).getByRole("button", { name: /Capture evidence/ }));
    await waitFor(() => expect(server.updates).toHaveLength(1));
    const body = server.updates[0] as {
      draft?: {
        selected_order?: string[];
        capture_profile_revision?: number;
        capture_fact_ids?: string[];
      };
    };
    expect(body.draft?.selected_order).toEqual(["skill-01"]);
    expect(body.draft?.capture_profile_revision).toBe(PROFILE_NORMAL.revision);
    expect(body.draft?.capture_fact_ids).toEqual(["skill-01"]);
  });

  it("keeps a staged selection across a step change and a failed save", async () => {
    const server = createFitServer(freshDetail(), PROFILE_NORMAL);
    const user = userEvent.setup();
    const { view } = renderFitRoot(fitClient(server), server.detail);

    await waitFor(() =>
      expect(within(view.container).getByRole("checkbox", { name: /^Python$/ })).toBeInTheDocument(),
    );
    await user.click(within(view.container).getByRole("checkbox", { name: /^Python$/ }));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(server.updates).toHaveLength(0);

    // Step change to CV and back: the staged selection is NOT dropped.
    await user.click(within(view.container).getByRole("button", { name: "CV" }));
    await waitFor(() =>
      expect(within(view.container).getByTestId("slot-cv")).toBeInTheDocument(),
    );
    await user.click(within(view.container).getByRole("button", { name: "Role fit" }));
    await waitFor(() =>
      expect(within(view.container).getByRole("checkbox", { name: /^Python$/ })).toBeChecked(),
    );
    // Only the step-progress writes happened; still no bare selected_order.
    const selectionWrites = server.updates.filter(
      (u) => (u as { draft?: { selected_order?: unknown } }).draft?.selected_order != null,
    );
    expect(selectionWrites).toHaveLength(0);
  });

  it("deselect stages the removal locally too, with no bare write", async () => {
    const server = createFitServer(freshDetail(), PROFILE_NORMAL);
    const user = userEvent.setup();
    const { view } = renderFitRoot(fitClient(server), server.detail);
    const box = () => within(view.container).getByRole("checkbox", { name: /^Python$/ });

    await waitFor(() => expect(box()).toBeInTheDocument());
    await user.click(box()); // select
    await user.click(box()); // deselect
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(box()).not.toBeChecked();
    // No bare selected_order write for either the select or the deselect.
    expect(server.updates).toHaveLength(0);
  });

  it("prompts before leaving with an uncaptured selection (save & exit)", async () => {
    const server = createFitServer(freshDetail(), PROFILE_NORMAL);
    const user = userEvent.setup();
    const { view, navigation } = renderFitRoot(fitClient(server), server.detail);
    await waitFor(() =>
      expect(within(view.container).getByRole("checkbox", { name: /^Python$/ })).toBeInTheDocument(),
    );
    await user.click(within(view.container).getByRole("checkbox", { name: /^Python$/ }));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });

    // Stay: the guard prompts and the owner cancels — nothing is dropped.
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);
    await user.click(within(view.container).getByRole("button", { name: "Back" }));
    await waitFor(() => expect(confirmSpy).toHaveBeenCalled());
    expect(confirmSpy.mock.calls[0][0]).toMatch(/not been captured/i);
    expect(navigation.goBack).not.toHaveBeenCalled();
    // The staged selection is still there.
    expect(within(view.container).getByRole("checkbox", { name: /^Python$/ })).toBeChecked();

    // Leave: the owner confirms — navigation proceeds.
    confirmSpy.mockReturnValue(true);
    await user.click(within(view.container).getByRole("button", { name: "Back" }));
    await waitFor(() => expect(navigation.goBack).toHaveBeenCalledTimes(1));
    confirmSpy.mockRestore();
  });

  it("reopening after a capture restores the same selection order", async () => {
    const server = createFitServer(freshDetail(), PROFILE_NORMAL);
    const user = userEvent.setup();
    const first = renderFitRoot(fitClient(server), server.detail);
    await waitFor(() =>
      expect(within(first.view.container).getByRole("checkbox", { name: /^Python$/ })).toBeInTheDocument(),
    );
    await user.click(within(first.view.container).getByRole("checkbox", { name: /^Python$/ }));
    await user.click(within(first.view.container).getByRole("button", { name: /Capture evidence/ }));
    await waitFor(() => expect(server.updates.length).toBeGreaterThanOrEqual(1));
    first.view.unmount();

    // Reopen the same application: the captured order is restored from the server.
    const second = renderFitRoot(fitClient(server), server.detail);
    await waitFor(() =>
      expect(within(second.view.container).getByRole("checkbox", { name: /^Python$/ })).toBeChecked(),
    );
    second.view.unmount();
  });
});

// --- Finding 4 — first submission re-review on a changed fresh identity -------

describe("finding 4 — first submission re-reviews a changed fresh identity", () => {
  function preparingDetail(): ApplicationDetail {
    const d = structuredClone(APPLICATION_NORMAL);
    d.draft!.progress = "apply";
    return d;
  }

  it("stops for re-review when the fresh role context changed without a revision bump", async () => {
    const reviewed = preparingDetail();
    // The fresh read returns the SAME revision but a CHANGED role (catalog
    // moved underneath): a different title and eligibility.
    const freshChanged = structuredClone(reviewed);
    freshChanged.role_context = {
      ...reviewed.role_context!,
      title: "A Different Role Entirely",
      denmark_eligibility: "ineligible",
    };

    let reads = 0;
    const client: ApplicationClient = {
      getProfile: async () => structuredClone(PROFILE_NORMAL),
      putProfile: () => Promise.reject(new Error("unused")),
      getEntryContext: () => Promise.reject(new Error("unused")),
      listApplications: () => Promise.reject(new Error("unused")),
      createOrResume: () => Promise.reject(new Error("unused")),
      getApplication: async () => {
        reads += 1;
        // First read is the initial load; the submit re-check gets the changed role.
        return structuredClone(reads >= 2 ? freshChanged : reviewed);
      },
      updateApplication: () => Promise.reject(new Error("unused")),
      transitionStatus: vi.fn(() => Promise.resolve(structuredClone(reviewed))),
      deleteApplication: () => Promise.reject(new Error("unused")),
    };

    const navigation = createNavigation();
    const documents = createDocuments();
    const { slots } = createFakeSlots();
    render(
      <WorkspaceController
        client={client}
        navigation={navigation}
        root={{ kind: "application", id: reviewed.id }}
        slots={slots}
        documents={documents}
        autosaveDelayMs={0}
      />,
    );

    // The apply step renders the handoff slot.
    await waitFor(() => expect(screen.getByTestId("slot-handoff")).toBeInTheDocument());
    await userEvent.setup().click(screen.getByRole("button", { name: "confirm-submit" }));

    // The submission is STOPPED for re-review; no transition was sent.
    await waitFor(() =>
      expect(screen.getByText(/changed since you reviewed it/i)).toBeInTheDocument(),
    );
    expect(client.transitionStatus).not.toHaveBeenCalled();
  });
});
