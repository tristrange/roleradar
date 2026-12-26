import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { ApplicationDetail, Draft, FitReviewProps, RoleContext } from "../contracts";
import {
  APPLICATION_NORMAL,
  ERROR_STALE_REVISION,
  PROFILE_EMPTY,
  PROFILE_NORMAL,
  ROLE_CONTEXT_RESOLVED,
} from "../fixtures";
import { FitReview } from "./FitReview";

/**
 * Task 11 — FitReview tests. Covers role-context rendering from the real
 * projection fields only, per-occurrence attribution with separate listing vs
 * apply links, explicit selection events, capture_evidence emission with
 * profile revision + IDs, sparse/empty-evidence manual paths, source loss,
 * notes exclusion, read-only submitted state and error surfacing.
 * Synthetic fixtures only.
 */

function appWith(overrides: Partial<ApplicationDetail>): ApplicationDetail {
  return { ...APPLICATION_NORMAL, ...overrides };
}

function draftWith(overrides: Partial<Draft>): Draft {
  const base = APPLICATION_NORMAL.draft;
  if (!base) throw new Error("fixture draft missing");
  return { ...base, ...overrides };
}

function roleWith(overrides: Partial<RoleContext>): RoleContext {
  return { ...ROLE_CONTEXT_RESOLVED, ...overrides };
}

function setup(overrides: Partial<FitReviewProps> = {}) {
  const onChange = vi.fn();
  const onRefreshEvidence = vi.fn();
  const onConfirmApply = vi.fn();
  const props: FitReviewProps = {
    application: APPLICATION_NORMAL,
    roleContext: ROLE_CONTEXT_RESOLVED,
    profile: PROFILE_NORMAL,
    onChange,
    onRefreshEvidence,
    onConfirmApply,
    error: null,
    ...overrides,
  };
  const utils = render(<FitReview {...props} />);
  return { onChange, onRefreshEvidence, onConfirmApply, props, ...utils };
}

describe("FitReview role panel", () => {
  it("renders only the fields the RoleContext projection serves", () => {
    setup();
    // "Backend Engineer" appears as both the role title and a fact heading.
    expect(screen.getAllByText("Backend Engineer").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Example ApS")).toBeInTheDocument();
    expect(screen.getByText(/Work mode: Hybrid/)).toBeInTheDocument();
    expect(screen.getByText(/Denmark-eligible/)).toBeInTheDocument();
    expect(screen.getByText(/Availability: Open/)).toBeInTheDocument();
    // No assumed description or requirements content exists in the projection.
    expect(screen.queryByText(/description/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/requirements/i)).not.toBeInTheDocument();
  });

  it("surfaces eligibility uncertainty when unverified", () => {
    setup({ roleContext: roleWith({ denmark_eligibility: null }) });
    expect(screen.getByText(/Denmark eligibility unverified/)).toBeInTheDocument();
  });

  it("warns honestly when availability is not active", () => {
    setup({
      roleContext: roleWith({
        availability_state: "provider_closed",
        availability_reason: "closed_by_provider",
      }),
    });
    expect(screen.getByText(/not currently marked active/)).toBeInTheDocument();
  });

  it("renders per-occurrence attribution with the original listing link only", () => {
    setup();
    expect(screen.getByText("Freehire")).toBeInTheDocument();
    const listing = screen.getByRole("link", { name: "Original listing" });
    expect(listing).toHaveAttribute("href", "https://freehire.example/jobs/synth-1");
    // The apply URL is never rendered as a link on the fit surface.
    const hrefs = screen.queryAllByRole("link").map((link) => link.getAttribute("href") ?? "");
    expect(hrefs.some((href) => href.includes("/apply/"))).toBe(false);
    expect(
      screen.getByText(/Application link handled at the review & apply step/),
    ).toBeInTheDocument();
  });

  it("shows an honest source-loss message for an unlinked record", () => {
    setup({
      application: appWith({
        identity: {
          state: "unlinked",
          target_handle: 5002,
          current_vacancy_id: null,
          anchor_occurrence_id: null,
          reason: "the captured occurrence was erased",
          basis: null,
        },
        role_context: null,
      }),
      roleContext: null,
    });
    expect(screen.getByText(/no longer linked to a catalog entry/)).toBeInTheDocument();
  });

  it("shows a generic unavailable message and refreshes on request", async () => {
    const user = userEvent.setup();
    const { onRefreshEvidence } = setup({ roleContext: null });
    expect(screen.getByText(/Role evidence is currently unavailable/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Refresh role evidence" }));
    expect(onRefreshEvidence).toHaveBeenCalledTimes(1);
  });
});

describe("FitReview evidence selection", () => {
  it("groups facts and exposes accessible checkbox names", () => {
    setup();
    expect(screen.getByRole("group", { name: "Experience" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Education" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Skills" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /Backend Engineer/ })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Software Engineer/ })).not.toBeChecked();
  });

  it("emits selected_order when a fact is toggled on and off", async () => {
    const user = userEvent.setup();
    const { onChange } = setup();
    await user.click(screen.getByRole("checkbox", { name: /Software Engineer/ }));
    expect(onChange).toHaveBeenLastCalledWith({
      kind: "selected_order",
      value: ["exp-01", "skill-01", "exp-02"],
    });
    await user.click(screen.getByRole("checkbox", { name: /Backend Engineer/ }));
    expect(onChange).toHaveBeenLastCalledWith({ kind: "selected_order", value: ["skill-01"] });
  });

  it("toggles via keyboard on a focused checkbox", async () => {
    const user = userEvent.setup();
    const { onChange } = setup();
    const checkbox = screen.getByRole("checkbox", { name: /Software Engineer/ });
    checkbox.focus();
    await user.keyboard(" ");
    expect(onChange).toHaveBeenCalledWith({
      kind: "selected_order",
      value: ["exp-01", "skill-01", "exp-02"],
    });
  });

  it("labels suggestions as exact phrase matches, never a score", () => {
    setup();
    expect(screen.getAllByText(/not a score/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Suggested")).toBeInTheDocument();
    expect(screen.queryByText(/\d+\s?%/)).not.toBeInTheDocument();
  });

  it("adds suggested facts only on explicit request", async () => {
    const user = userEvent.setup();
    const { onChange } = setup({
      application: appWith({ draft: draftWith({ selected_order: [] }) }),
    });
    const addButton = screen.getByRole("button", { name: "Add suggested facts" });
    expect(onChange).not.toHaveBeenCalled();
    await user.click(addButton);
    expect(onChange).toHaveBeenCalledWith({ kind: "selected_order", value: ["exp-01"] });
  });

  it("directs to manual selection when no phrase matches", () => {
    setup({ roleContext: roleWith({ title: "Astronaut" }) });
    expect(screen.getByText(/No profile phrase exactly matches/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add suggested facts" })).not.toBeInTheDocument();
  });

  it("supports a genuine empty profile with a manual path", () => {
    setup({ profile: PROFILE_EMPTY });
    expect(screen.getByText(/Your career profile is empty/)).toBeInTheDocument();
    expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
    // The workflow is never blocked: the continue action remains available.
    expect(screen.getByRole("button", { name: /Review & apply/ })).toBeEnabled();
  });

  it("warns when selected facts no longer exist in the profile", () => {
    setup({ application: appWith({ draft: draftWith({ selected_order: ["exp-01", "ghost-9"] }) }) });
    expect(screen.getByText(/no longer exist in the current profile/)).toBeInTheDocument();
  });
});

describe("FitReview evidence capture", () => {
  it("emits capture_evidence with the profile revision and selected IDs", async () => {
    const user = userEvent.setup();
    const { onChange } = setup();
    await user.click(screen.getByRole("button", { name: /Capture evidence/ }));
    expect(onChange).toHaveBeenCalledWith({
      kind: "capture_evidence",
      profile_revision: 3,
      fact_ids: ["exp-01", "skill-01"],
    });
  });

  it("shows the captured snapshot status", () => {
    setup();
    // Task 14 — developer copy (raw revision numbers) removed; the capture
    // time and fact count are the user-facing status.
    expect(screen.getByText(/Evidence captured on/)).toBeInTheDocument();
  });

  it("warns when the profile changed since the snapshot", () => {
    setup({ profile: { ...PROFILE_NORMAL, revision: 4 } });
    expect(screen.getByText(/Your career profile has changed since/)).toBeInTheDocument();
  });

  it("shows when no snapshot has been captured", () => {
    setup({ application: appWith({ draft: draftWith({ snapshot: null }) }) });
    expect(screen.getByText(/No evidence captured yet/)).toBeInTheDocument();
  });
});

describe("FitReview safety and honesty", () => {
  it("never renders private notes", () => {
    setup();
    expect(screen.queryByText(/Referred by a former colleague/)).not.toBeInTheDocument();
  });

  it("surfaces errors via an alert", () => {
    setup({ error: ERROR_STALE_REVISION });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "the record changed since it was read; refresh and retry",
    );
  });

  it("calls onConfirmApply without emitting draft changes", async () => {
    const user = userEvent.setup();
    const { onConfirmApply, onChange } = setup();
    await user.click(screen.getByRole("button", { name: /Review & apply/ }));
    expect(onConfirmApply).toHaveBeenCalledTimes(1);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("is read-only once the application is submitted", () => {
    setup({ application: appWith({ status: "applied" }) });
    expect(screen.getByText(/This application has been submitted/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Review & apply/ })).not.toBeInTheDocument();
    const checkboxes = screen.getAllByRole("checkbox");
    expect(checkboxes.length).toBeGreaterThan(0);
    for (const checkbox of checkboxes) expect(checkbox).toBeDisabled();
  });

  it("writes nothing to browser storage", () => {
    setup();
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });
});
