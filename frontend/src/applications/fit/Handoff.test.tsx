import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { ApplicationDetail, HandoffProps, RoleContext } from "../contracts";
import {
  APPLICATION_NORMAL,
  ERROR_WRITER_BUSY,
  IDENTITY_STALE,
  ROLE_CONTEXT_RESOLVED,
} from "../fixtures";
import { Handoff } from "./Handoff";

/**
 * Task 11 — Handoff tests. Covers review-before-apply rendering from
 * application.role_context, listing vs application link separation, https-only
 * apply navigation, malicious/missing links, multiple sources with explicit
 * selection, missing-document acknowledgements, the accessible return-
 * confirmation dialog, repeated-click guards, owner cancellation, stale
 * targets, failed-save retry, submitted read-only state, notes exclusion,
 * interrupted sessions and storage silence. Synthetic fixtures only.
 */

function appWith(overrides: Partial<ApplicationDetail>): ApplicationDetail {
  return { ...APPLICATION_NORMAL, ...overrides };
}

function roleWith(overrides: Partial<RoleContext>): RoleContext {
  return { ...ROLE_CONTEXT_RESOLVED, ...overrides };
}

function setup(overrides: Partial<HandoffProps> = {}) {
  const onAcknowledge = vi.fn();
  const onConfirmSubmit = vi.fn();
  const onCancel = vi.fn();
  const props: HandoffProps = {
    application: APPLICATION_NORMAL,
    missingCv: false,
    missingLetter: false,
    acknowledgements: { cv: false, letter: false },
    onAcknowledge,
    onConfirmSubmit,
    onCancel,
    error: null,
    ...overrides,
  };
  const utils = render(<Handoff {...props} />);
  return { onAcknowledge, onConfirmSubmit, onCancel, props, ...utils };
}

const RECORD_BUTTON = /I have submitted — record application/;
const CONFIRM_BUTTON = /Yes, record as applied/;

describe("Handoff review and links", () => {
  it("renders the role from application.role_context", () => {
    setup();
    expect(screen.getByText("Backend Engineer")).toBeInTheDocument();
    expect(screen.getByText("Example ApS")).toBeInTheDocument();
    expect(screen.getByText(/CV: attached/)).toBeInTheDocument();
    expect(screen.getByText(/Cover letter: attached/)).toBeInTheDocument();
  });

  it("distinguishes the original listing from the application URL", () => {
    setup();
    expect(screen.getByText("Original listing:")).toBeInTheDocument();
    expect(screen.getByText("Application site:")).toBeInTheDocument();
    const listing = screen.getByRole("link", { name: "freehire.example" });
    expect(listing).toHaveAttribute("href", "https://freehire.example/jobs/synth-1");
    const open = screen.getByRole("link", { name: /Open application site/ });
    expect(open).toHaveAttribute("href", "https://freehire.example/apply/synth-1");
    expect(open).toHaveAttribute("target", "_blank");
    expect(open).toHaveAttribute("rel", expect.stringContaining("noreferrer"));
    expect(open).toHaveAttribute("rel", expect.stringContaining("noopener"));
  });

  it("never navigates on render and never records from opening the site", () => {
    const { onConfirmSubmit } = setup();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    const open = screen.getByRole("link", { name: /Open application site/ });
    // Prevent jsdom's unimplemented navigation while still dispatching the click.
    open.addEventListener("click", (event) => event.preventDefault());
    fireEvent.click(open);
    expect(onConfirmSubmit).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("rejects a malicious apply URL and says so honestly", () => {
    setup({
      application: appWith({
        role_context: roleWith({
          occurrences: [
            {
              source_key: "evil",
              source_name: "EvilSource",
              listing_url: null,
              apply_url: "javascript:alert(1)",
              observed_at: "2026-12-21T08:00:00Z",
            },
          ],
        }),
      }),
    });
    expect(screen.queryByRole("link", { name: /Open application site/ })).not.toBeInTheDocument();
    expect(screen.getByText(/not usable \(unsafe protocol\)/)).toBeInTheDocument();
    expect(screen.getByText(/No usable application link is available/)).toBeInTheDocument();
  });

  it("handles a missing apply link and still allows manual off-platform recording", () => {
    setup({
      application: appWith({
        role_context: roleWith({
          occurrences: [
            {
              source_key: "freehire",
              source_name: "Freehire",
              listing_url: "https://freehire.example/jobs/synth-1",
              apply_url: null,
              observed_at: "2026-12-21T08:00:00Z",
            },
          ],
        }),
      }),
    });
    expect(screen.getByText(/no application link/)).toBeInTheDocument();
    expect(screen.getByText(/No usable application link is available/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: RECORD_BUTTON })).toBeEnabled();
  });

  it("requires explicit selection among multiple application links", async () => {
    const user = userEvent.setup();
    setup({
      application: appWith({
        role_context: roleWith({
          occurrences: [
            {
              source_key: "a",
              source_name: "SourceA",
              listing_url: "https://a.example/jobs/1",
              apply_url: "https://a.example/apply/1",
              observed_at: "2026-12-21T08:00:00Z",
            },
            {
              source_key: "b",
              source_name: "SourceB",
              listing_url: "https://b.example/jobs/2",
              apply_url: "https://b.example/apply/2",
              observed_at: "2026-12-21T09:00:00Z",
            },
          ],
        }),
      }),
    });
    const radios = screen.getAllByRole("radio");
    expect(radios).toHaveLength(2);
    expect(screen.queryByRole("link", { name: /Open application site/ })).not.toBeInTheDocument();
    await user.click(radios[1]);
    const open = screen.getByRole("link", { name: /Open application site/ });
    expect(open).toHaveAttribute("href", "https://b.example/apply/2");
  });

  it("warns when availability is not active", () => {
    setup({
      application: appWith({
        role_context: roleWith({ availability_state: "provider_closed" }),
      }),
    });
    expect(screen.getByText(/Verify the listing is still open/)).toBeInTheDocument();
  });

  it("states honestly when role evidence is unavailable", () => {
    setup({ application: appWith({ role_context: null }) });
    expect(screen.getByText(/Role evidence is unavailable for this record/)).toBeInTheDocument();
  });
});

describe("Handoff missing-document acknowledgements", () => {
  it("requires explicit acknowledgment of a missing CV before recording", async () => {
    const user = userEvent.setup();
    const { onAcknowledge, onConfirmSubmit, props, rerender } = setup({ missingCv: true });
    expect(screen.getByText(/CV: missing/)).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: /applying without a CV/ }));
    expect(onAcknowledge).toHaveBeenCalledWith("cv", true);

    await user.click(screen.getByRole("button", { name: RECORD_BUTTON }));
    const confirm = screen.getByRole("button", { name: CONFIRM_BUTTON });
    expect(confirm).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent(/Acknowledge the missing document/);

    rerender(
      <Handoff {...props} acknowledgements={{ cv: true, letter: false }} />,
    );
    const enabled = screen.getByRole("button", { name: CONFIRM_BUTTON });
    expect(enabled).toBeEnabled();
    await user.click(enabled);
    expect(onConfirmSubmit).toHaveBeenCalledTimes(1);
  });

  it("requires explicit acknowledgment of a missing letter", async () => {
    const user = userEvent.setup();
    const { onAcknowledge } = setup({ missingLetter: true });
    expect(screen.getByText(/Cover letter: missing/)).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: /applying without a cover letter/ }));
    expect(onAcknowledge).toHaveBeenCalledWith("letter", true);
  });

  it("uses plural wording when both documents are missing", async () => {
    const user = userEvent.setup();
    setup({ missingCv: true, missingLetter: true });
    await user.click(screen.getByRole("button", { name: RECORD_BUTTON }));
    expect(screen.getByRole("alert")).toHaveTextContent(/Acknowledge the missing documents/);
  });
});

describe("Handoff return confirmation", () => {
  it("records only through the accessible dialog, once per confirmation", async () => {
    const user = userEvent.setup();
    const { onConfirmSubmit } = setup();
    const trigger = screen.getByRole("button", { name: RECORD_BUTTON });
    await user.click(trigger);
    await user.click(trigger); // repeated click: still exactly one dialog
    const dialogs = screen.getAllByRole("dialog");
    expect(dialogs).toHaveLength(1);
    expect(dialogs[0]).toHaveAttribute("aria-modal", "true");

    const confirm = screen.getByRole("button", { name: CONFIRM_BUTTON });
    await user.click(confirm);
    expect(onConfirmSubmit).toHaveBeenCalledTimes(1);
    // Repeated clicks while recording are guarded.
    const recording = screen.getByRole("button", { name: /Recording/ });
    expect(recording).toBeDisabled();
    await user.click(recording);
    expect(onConfirmSubmit).toHaveBeenCalledTimes(1);
  });

  it("focuses the dialog on open and closes on Escape without recording", async () => {
    const user = userEvent.setup();
    const { onConfirmSubmit } = setup();
    await user.click(screen.getByRole("button", { name: RECORD_BUTTON }));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveFocus();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(onConfirmSubmit).not.toHaveBeenCalled();
  });

  it("cancels the dialog without recording", async () => {
    const user = userEvent.setup();
    const { onConfirmSubmit } = setup();
    await user.click(screen.getByRole("button", { name: RECORD_BUTTON }));
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(onConfirmSubmit).not.toHaveBeenCalled();
  });

  it("calls onCancel on owner cancellation without recording", async () => {
    const user = userEvent.setup();
    const { onCancel, onConfirmSubmit } = setup();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onConfirmSubmit).not.toHaveBeenCalled();
  });

  it("disables recording when the target basis is not fresh", () => {
    setup({ application: appWith({ identity: IDENTITY_STALE }) });
    expect(screen.getByRole("button", { name: RECORD_BUTTON })).toBeDisabled();
    expect(screen.getByText(/A fresh target confirmation is required/)).toBeInTheDocument();
  });

  it("disables the dialog confirm if the target goes stale while open", async () => {
    const user = userEvent.setup();
    const { props, rerender } = setup();
    await user.click(screen.getByRole("button", { name: RECORD_BUTTON }));
    expect(screen.getByRole("button", { name: CONFIRM_BUTTON })).toBeEnabled();
    rerender(<Handoff {...props} application={appWith({ identity: IDENTITY_STALE })} />);
    expect(screen.getByRole("button", { name: CONFIRM_BUTTON })).toBeDisabled();
  });

  it("re-enables an explicit retry after a failed save", async () => {
    const user = userEvent.setup();
    const { onConfirmSubmit, props, rerender } = setup();
    await user.click(screen.getByRole("button", { name: RECORD_BUTTON }));
    await user.click(screen.getByRole("button", { name: CONFIRM_BUTTON }));
    expect(onConfirmSubmit).toHaveBeenCalledTimes(1);
    rerender(<Handoff {...props} error={ERROR_WRITER_BUSY} />);
    expect(screen.getByRole("alert")).toHaveTextContent(
      "another catalog writer holds the database lock; retry shortly",
    );
    const retry = screen.getByRole("button", { name: CONFIRM_BUTTON });
    expect(retry).toBeEnabled();
    await user.click(retry);
    expect(onConfirmSubmit).toHaveBeenCalledTimes(2);
  });

  it("is read-only with no record action once submitted", () => {
    setup({ application: appWith({ status: "applied" }) });
    expect(screen.getByText(/already been submitted/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: RECORD_BUTTON })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Open application site/ })).not.toBeInTheDocument();
  });

  it("records nothing across an interrupted session (remount)", async () => {
    const user = userEvent.setup();
    const { onConfirmSubmit, unmount } = setup();
    await user.click(screen.getByRole("button", { name: RECORD_BUTTON }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    unmount();
    const onConfirmSubmit2 = vi.fn();
    render(
      <Handoff
        application={APPLICATION_NORMAL}
        missingCv={false}
        missingLetter={false}
        acknowledgements={{ cv: false, letter: false }}
        onAcknowledge={vi.fn()}
        onConfirmSubmit={onConfirmSubmit2}
        onCancel={vi.fn()}
        error={null}
      />,
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(onConfirmSubmit).not.toHaveBeenCalled();
    expect(onConfirmSubmit2).not.toHaveBeenCalled();
  });

  it("never renders private notes and writes nothing to storage", async () => {
    const user = userEvent.setup();
    setup();
    expect(screen.queryByText(/Referred by a former colleague/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: RECORD_BUTTON }));
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });
});
