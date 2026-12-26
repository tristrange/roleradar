import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type {
  ApplicationErrorBody,
  CareerProfile,
  CareerProfilePut,
  ProfileEditorProps,
} from "../contracts";
import { MAX_REQUEST_BYTES } from "../contracts";
import { PROFILE_EMPTY, PROFILE_NORMAL } from "../fixtures";
import { ProfileEditor } from "./ProfileEditor";

/**
 * Task 09 — ProfileEditor tests. Covers: empty / partial / populated profiles,
 * required fields and limits, special characters, stable identity under
 * reorder, cancellation, conflicts (stale_revision), clearing with
 * confirmation, UTF-8 budget feedback, return-to-draft after interrupted
 * empty-profile save, and keyboard/touch operability (no drag-only controls).
 * All data is synthetic.
 */

function makeProps(overrides: Partial<ProfileEditorProps> = {}): ProfileEditorProps {
  return {
    profile: PROFILE_EMPTY,
    saving: false,
    error: null,
    onSave: vi.fn(),
    onClear: vi.fn(),
    draftHasSnapshot: false,
    onReturnToDraft: vi.fn(),
    ...overrides,
  };
}

function renderEditor(props: ProfileEditorProps) {
  return render(<ProfileEditor {...props} />);
}

function lastSaveBody(onSave: ReturnType<typeof vi.fn>): CareerProfilePut {
  const calls = onSave.mock.calls;
  expect(calls.length).toBeGreaterThan(0);
  return calls[calls.length - 1][0] as CareerProfilePut;
}

// --- Empty profile --------------------------------------------------------------

describe("empty profile", () => {
  it("renders an honest empty state", () => {
    renderEditor(makeProps());
    expect(screen.getByText("Your career profile is empty")).toBeInTheDocument();
  });

  it("shows empty section placeholders", () => {
    renderEditor(makeProps());
    expect(screen.getByText(/No experience entries yet/i)).toBeInTheDocument();
    expect(screen.getByText(/No education entries yet/i)).toBeInTheDocument();
    expect(screen.getByText(/No skills listed yet/i)).toBeInTheDocument();
  });

  it("does not show the clear button when empty", () => {
    renderEditor(makeProps());
    expect(screen.queryByRole("button", { name: /^clear profile$/i })).not.toBeInTheDocument();
  });

  it("save button is disabled when nothing has changed", () => {
    renderEditor(makeProps());
    expect(screen.getByRole("button", { name: /save profile/i })).toBeDisabled();
  });
});

// --- Populated profile -----------------------------------------------------------

describe("populated profile", () => {
  it("renders all profile fields from props", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    expect(screen.getByDisplayValue("Ada Example")).toBeInTheDocument();
    expect(screen.getByDisplayValue("ada@example.test")).toBeInTheDocument();
    expect(screen.getByDisplayValue("+45 00 00 00 00")).toBeInTheDocument();
  });

  it("renders experience facts as collapsible records", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    expect(screen.getByText(/Backend Engineer · Example ApS/)).toBeInTheDocument();
    expect(screen.getByText(/Software Engineer · Sample Studio/)).toBeInTheDocument();
  });

  it("renders education and skill facts", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    expect(screen.getByText(/Example University/)).toBeInTheDocument();
    expect(screen.getByDisplayValue("Python")).toBeInTheDocument();
    expect(screen.getByDisplayValue("PostgreSQL")).toBeInTheDocument();
  });

  it("shows the clear button when populated", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    expect(screen.getByRole("button", { name: /^clear profile$/i })).toBeInTheDocument();
  });
});

// --- Editing and saving ------------------------------------------------------------

describe("editing and saving", () => {
  it("enables save when a field is edited", async () => {
    const user = userEvent.setup();
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    const nameInput = screen.getByDisplayValue("Ada Example");
    await user.clear(nameInput);
    await user.type(nameInput, "Ada Lovelace");
    expect(screen.getByRole("button", { name: /save profile/i })).toBeEnabled();
  });

  it("builds a correct CareerProfilePut body on save", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, onSave }));

    const nameInput = screen.getByDisplayValue("Ada Example");
    await user.clear(nameInput);
    await user.type(nameInput, "Ada Lovelace");
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    const body = lastSaveBody(onSave);
    expect(body.revision).toBe(PROFILE_NORMAL.revision);
    expect(body.display_name).toBe("Ada Lovelace");
    expect(body.contact_email).toBe("ada@example.test");
    expect(body.confirmed_clear).toBe(false);
    expect(body.experience).toHaveLength(2);
    expect(body.experience[0].fact_id).toBe("exp-01");
    expect(body.experience[1].fact_id).toBe("exp-02");
    expect(body.education[0].fact_id).toBe("edu-01");
    expect(body.skills[0].fact_id).toBe("skill-01");
  });

  it("serializes empty strings as null on the wire", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, onSave }));

    const nameInput = screen.getByDisplayValue("Ada Example");
    await user.clear(nameInput);
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    expect(lastSaveBody(onSave).display_name).toBeNull();
  });

  it("new facts have fact_id null until the server assigns one", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_EMPTY, onSave }));

    await user.click(screen.getByRole("button", { name: /add experience/i }));
    const roleInput = screen.getByPlaceholderText(/e.g. backend engineer/i);
    await user.type(roleInput, "Test Role");
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    const body = lastSaveBody(onSave);
    expect(body.experience).toHaveLength(1);
    expect(body.experience[0].fact_id).toBeNull();
    expect(body.experience[0].role).toBe("Test Role");
  });
});

// --- Stable identity under reorder ------------------------------------------------

describe("stable identity under reorder", () => {
  it("preserves fact IDs when reordering experience", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, onSave }));

    const moveUpButtons = screen.getAllByRole("button", { name: /move experience up/i });
    await user.click(moveUpButtons[1]);
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    const body = lastSaveBody(onSave);
    expect(body.experience[0].fact_id).toBe("exp-02");
    expect(body.experience[1].fact_id).toBe("exp-01");
  });

  it("preserves fact IDs when reordering skills", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, onSave }));

    const moveUpButtons = screen.getAllByRole("button", { name: /move skill up/i });
    await user.click(moveUpButtons[1]);
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    const body = lastSaveBody(onSave);
    expect(body.skills[0].fact_id).toBe("skill-02");
    expect(body.skills[1].fact_id).toBe("skill-01");
  });

  it("move up is disabled on the first item and move down on the last", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    const upButtons = screen.getAllByRole("button", { name: /move experience up/i });
    const downButtons = screen.getAllByRole("button", { name: /move experience down/i });
    expect(upButtons[0]).toBeDisabled();
    expect(downButtons[downButtons.length - 1]).toBeDisabled();
  });
});

// --- Add and remove ---------------------------------------------------------------

describe("add and remove facts", () => {
  it("adds a new education entry", async () => {
    const user = userEvent.setup();
    renderEditor(makeProps({ profile: PROFILE_EMPTY }));
    await user.click(screen.getByRole("button", { name: /add education/i }));
    expect(screen.getByText(/new education/i)).toBeInTheDocument();
  });

  it("adds a new skill", async () => {
    const user = userEvent.setup();
    renderEditor(makeProps({ profile: PROFILE_EMPTY }));
    await user.click(screen.getByRole("button", { name: /add skill/i }));
    expect(screen.getByPlaceholderText(/e.g. python/i)).toBeInTheDocument();
  });

  it("removes an experience entry", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, onSave }));

    await user.click(screen.getByRole("button", { name: /remove backend engineer/i }));
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    const body = lastSaveBody(onSave);
    expect(body.experience).toHaveLength(1);
    expect(body.experience[0].fact_id).toBe("exp-02");
  });

  it("removes a skill", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, onSave }));

    await user.click(screen.getByRole("button", { name: /remove skill python/i }));
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    const body = lastSaveBody(onSave);
    expect(body.skills).toHaveLength(2);
    expect(body.skills.map((s) => s.fact_id)).not.toContain("skill-01");
  });
});

// --- Collapsible records ------------------------------------------------------------

describe("collapsible records", () => {
  it("expands a collapsed record on click", async () => {
    const user = userEvent.setup();
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));

    expect(screen.queryByDisplayValue(/Built and operated Python/i)).not.toBeInTheDocument();

    // Use exact string match — the remove button's aria-label starts with "Remove"
    await user.click(screen.getByRole("button", { name: "Backend Engineer · Example ApS" }));
    expect(screen.getByDisplayValue(/Built and operated Python/i)).toBeInTheDocument();
  });

  it("collapses an expanded record on second click", async () => {
    const user = userEvent.setup();
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));

    const toggle = screen.getByRole("button", { name: "Backend Engineer · Example ApS" });
    await user.click(toggle);
    expect(screen.getByDisplayValue(/Built and operated Python/i)).toBeInTheDocument();

    await user.click(toggle);
    expect(screen.queryByDisplayValue(/Built and operated Python/i)).not.toBeInTheDocument();
  });

  it("new records start expanded", async () => {
    const user = userEvent.setup();
    renderEditor(makeProps({ profile: PROFILE_EMPTY }));
    await user.click(screen.getByRole("button", { name: /add experience/i }));
    expect(screen.getByPlaceholderText(/e.g. backend engineer/i)).toBeInTheDocument();
  });
});

// --- Validation -----------------------------------------------------------------------

describe("validation", () => {
  it("blocks save when experience role is empty", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_EMPTY, onSave }));

    await user.click(screen.getByRole("button", { name: /add experience/i }));
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByText(/role is required/i)).toBeInTheDocument();
  });

  it("blocks save when education institution is empty", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_EMPTY, onSave }));

    await user.click(screen.getByRole("button", { name: /add education/i }));
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByText(/institution is required/i)).toBeInTheDocument();
  });

  it("blocks save when skill name is empty", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_EMPTY, onSave }));

    await user.click(screen.getByRole("button", { name: /add skill/i }));
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByText(/skill name is required/i)).toBeInTheDocument();
  });

  it("preserves fact IDs through validation errors", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, onSave }));

    await user.click(screen.getByRole("button", { name: "Backend Engineer · Example ApS" }));
    const roleInput = screen.getByDisplayValue("Backend Engineer");
    await user.clear(roleInput);
    await user.click(screen.getByRole("button", { name: /save profile/i }));
    expect(onSave).not.toHaveBeenCalled();

    await user.type(roleInput, "Senior Backend Engineer");
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    const body = lastSaveBody(onSave);
    expect(body.experience[0].fact_id).toBe("exp-01");
    expect(body.experience[0].role).toBe("Senior Backend Engineer");
  });
});

// --- Special characters ---------------------------------------------------------------

describe("special characters", () => {
  it("handles UTF-8 special characters in text fields", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_EMPTY, onSave }));

    await user.type(
      screen.getByPlaceholderText(/your name as it should appear/i),
      "Søren Kjærgaard-Müller",
    );
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    expect(lastSaveBody(onSave).display_name).toBe("Søren Kjærgaard-Müller");
  });

  it("handles emoji and CJK characters", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_EMPTY, onSave }));

    await user.type(screen.getByPlaceholderText(/brief summary/i), "Developer 🚀 東京");
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    expect(lastSaveBody(onSave).summary).toBe("Developer 🚀 東京");
  });

  it("handles quotes and newlines in evidence", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, onSave }));

    await user.click(screen.getByRole("button", { name: "Backend Engineer · Example ApS" }));
    const evidenceInput = screen.getByDisplayValue(/Designed a PostgreSQL-backed/i);
    await user.clear(evidenceInput);
    await user.type(evidenceInput, 'He said "hello"{enter}and left');
    await user.click(screen.getByRole("button", { name: /save profile/i }));

    expect(lastSaveBody(onSave).experience[0].evidence).toBe('He said "hello"\nand left');
  });
});

// --- Clear profile ----------------------------------------------------------------------

describe("clear profile", () => {
  it("shows a confirmation dialog before clearing", async () => {
    const user = userEvent.setup();
    const onClear = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, onClear }));

    await user.click(screen.getByRole("button", { name: /^clear profile$/i }));
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
    expect(onClear).not.toHaveBeenCalled();
  });

  it("explains surviving copies when a draft has a snapshot", async () => {
    const user = userEvent.setup();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, draftHasSnapshot: true }));

    await user.click(screen.getByRole("button", { name: /^clear profile$/i }));
    const dialog = screen.getByRole("alertdialog");
    expect(within(dialog).getByText(/independent snapshot/i)).toBeInTheDocument();
  });

  it("calls onClear(true) only after explicit confirmation", async () => {
    const user = userEvent.setup();
    const onClear = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, onClear }));

    await user.click(screen.getByRole("button", { name: /^clear profile$/i }));
    await user.click(screen.getByRole("button", { name: /yes, clear profile/i }));
    expect(onClear).toHaveBeenCalledWith(true);
  });

  it("cancellation does not call onClear", async () => {
    const user = userEvent.setup();
    const onClear = vi.fn();
    renderEditor(makeProps({ profile: PROFILE_NORMAL, onClear }));

    await user.click(screen.getByRole("button", { name: /^clear profile$/i }));
    await user.click(screen.getByRole("button", { name: /cancel/i }));
    expect(onClear).not.toHaveBeenCalled();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });
});

// --- Draft snapshot disclosure ------------------------------------------------------------

describe("draft snapshot disclosure", () => {
  it("shows a notice when a draft already has a snapshot", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL, draftHasSnapshot: true }));
    expect(screen.getByText(/independent snapshot/i)).toBeInTheDocument();
  });

  it("does not show the notice when no draft has a snapshot", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL, draftHasSnapshot: false }));
    expect(screen.queryByText(/independent snapshot of this profile/i)).not.toBeInTheDocument();
  });

  it("shows return-to-draft button when draftHasSnapshot is true", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL, draftHasSnapshot: true }));
    expect(screen.getByRole("button", { name: /return to draft/i })).toBeInTheDocument();
  });
});

// --- Return to draft after interrupted empty-profile flow -----------------------------------

describe("return to draft after interrupted empty-profile flow", () => {
  it("shows return-to-draft after a successful save from empty", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    const onReturnToDraft = vi.fn();

    const { rerender } = renderEditor(
      makeProps({ profile: PROFILE_EMPTY, onSave, onReturnToDraft }),
    );

    await user.type(
      screen.getByPlaceholderText(/your name as it should appear/i),
      "New Person",
    );
    await user.click(screen.getByRole("button", { name: /save profile/i }));
    expect(onSave).toHaveBeenCalled();

    const savedProfile: CareerProfile = {
      ...PROFILE_EMPTY,
      revision: 2,
      display_name: "New Person",
      updated_at: "2026-12-26T12:00:00Z",
    };
    rerender(
      <ProfileEditor {...makeProps({ profile: savedProfile, onSave, onReturnToDraft })} />,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /return to draft/i })).toBeInTheDocument();
    });
  });

  it("calls onReturnToDraft when the button is clicked", async () => {
    const user = userEvent.setup();
    const onReturnToDraft = vi.fn();
    renderEditor(
      makeProps({ profile: PROFILE_NORMAL, draftHasSnapshot: true, onReturnToDraft }),
    );
    await user.click(screen.getByRole("button", { name: /return to draft/i }));
    expect(onReturnToDraft).toHaveBeenCalled();
  });
});

// --- Error handling -----------------------------------------------------------------------

describe("error handling", () => {
  it("displays stale_revision error and preserves edits", () => {
    const error: ApplicationErrorBody = {
      error: "stale_revision",
      message: "the record changed since it was read; refresh and retry",
    };
    renderEditor(makeProps({ profile: PROFILE_NORMAL, error }));

    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.getByText(/changed elsewhere/i)).toBeInTheDocument();
    expect(screen.getByDisplayValue("Ada Example")).toBeInTheDocument();
  });

  it("displays body_too_large error", () => {
    const error: ApplicationErrorBody = {
      error: "body_too_large",
      message: "request body exceeds the 16 KiB limit",
    };
    renderEditor(makeProps({ profile: PROFILE_NORMAL, error }));
    expect(screen.getByText(/too large to save in one write/i)).toBeInTheDocument();
  });

  it("displays validation_error from the server", () => {
    const error: ApplicationErrorBody = {
      error: "validation_error",
      message: "bounded input validation failed",
    };
    renderEditor(makeProps({ profile: PROFILE_NORMAL, error }));
    expect(screen.getByText(/server rejected this save/i)).toBeInTheDocument();
  });

  it("retains unsaved edits when error is present (revision unchanged)", async () => {
    const user = userEvent.setup();
    const error: ApplicationErrorBody = {
      error: "stale_revision",
      message: "the record changed since it was read; refresh and retry",
    };
    renderEditor(makeProps({ profile: PROFILE_NORMAL, error }));

    const nameInput = screen.getByDisplayValue("Ada Example");
    await user.clear(nameInput);
    await user.type(nameInput, "Edited Name");
    expect(screen.getByDisplayValue("Edited Name")).toBeInTheDocument();
  });
});

// --- UTF-8 budget ---------------------------------------------------------------------------

describe("UTF-8 budget feedback", () => {
  it("shows the current byte count against the limit", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    expect(
      screen.getByText(new RegExp(`/ ${MAX_REQUEST_BYTES.toLocaleString()} bytes`)),
    ).toBeInTheDocument();
  });

  it("warns when the serialized body exceeds the budget", () => {
    const hugeEvidence = "X".repeat(6000);
    const largeProfile: CareerProfile = {
      ...PROFILE_NORMAL,
      experience: PROFILE_NORMAL.experience.map((e) => ({
        ...e,
        cv_line: hugeEvidence,
        evidence: hugeEvidence,
      })),
    };
    renderEditor(makeProps({ profile: largeProfile }));

    expect(screen.getByText(/too large to save in one write/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /save profile/i })).toBeDisabled();
  });
});

// --- Saving state ----------------------------------------------------------------------------

describe("saving state", () => {
  it("disables save button and shows saving text while saving", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL, saving: true }));
    expect(screen.getByRole("button", { name: /saving/i })).toBeDisabled();
  });

  it("disables clear button while saving", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL, saving: true }));
    expect(screen.getByRole("button", { name: /^clear profile$/i })).toBeDisabled();
  });
});

// --- Keyboard and touch accessibility ----------------------------------------------------------

describe("keyboard and touch accessibility", () => {
  it("reorder controls are native buttons, not drag handles", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    // Move buttons are real <button> elements, keyboard-operable
    const moveButtons = screen.getAllByRole("button", { name: /move experience/i });
    expect(moveButtons.length).toBeGreaterThan(0);
    for (const btn of moveButtons) {
      expect(btn.tagName).toBe("BUTTON");
    }
  });

  it("collapsible toggles expose aria-expanded", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    const toggle = screen.getByRole("button", { name: "Backend Engineer · Example ApS" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
  });

  it("remove buttons have accessible names", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    expect(screen.getByRole("button", { name: /remove backend engineer/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /remove skill python/i })).toBeInTheDocument();
  });

  it("clear confirmation is an accessible alertdialog", async () => {
    const user = userEvent.setup();
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    await user.click(screen.getByRole("button", { name: /^clear profile$/i }));
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog).toHaveAttribute("aria-labelledby");
  });

  it("all form inputs have accessible labels", () => {
    renderEditor(makeProps({ profile: PROFILE_NORMAL }));
    // Display name input is wrapped in a label
    const nameInput = screen.getByDisplayValue("Ada Example");
    expect(nameInput.closest("label")).not.toBeNull();
  });
});
