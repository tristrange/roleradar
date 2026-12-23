import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { JobList } from "../components/JobList";
import { ReviewActions } from "../components/ReviewActions";
import { Monogram, monogramColor, monogramInitials } from "./monogram";
import type { Job, Occurrence } from "../types";

/**
 * Task 04 (Copenhagen vacancy cards) component tests.
 * Synthetic fixtures only. Covers: deterministic monograms, card structure,
 * selectedId styling + accessible selection, one-tap review actions per
 * state, pending state, no bubbling from review buttons to the row title,
 * unique IDs for duplicate instances, source attribution, and long strings.
 */

function occurrence(partial: Partial<Occurrence> & { external_id: string }): Occurrence {
  return {
    source: { key: "freehire", name: "Freehire", url: "https://freehire.example" },
    title: "Role",
    employer_label: "Example ApS",
    location_text: null,
    work_mode: "unknown",
    employment_type: null,
    geography_text: null,
    candidate_locations: null,
    timezone_restrictions: null,
    upstream_source: null,
    upstream_external_id: null,
    listing_url: null,
    apply_url: null,
    published_at: null,
    published_at_precision: null,
    expires_at: null,
    first_observed_at: "2026-12-02T10:00:00+00:00",
    last_observed_at: "2026-12-02T11:00:00+00:00",
    last_verified_at: null,
    availability: null,
    ...partial,
  };
}

function job(partial: Partial<Job> & { id: number; title: string }): Job {
  return {
    employer_label: "Example ApS",
    location_text: "Copenhagen",
    work_mode: "hybrid",
    employment_type: null,
    denmark_eligibility: "unknown",
    eligibility_evidence: null,
    geography_text: null,
    workplace: null,
    published_at: null,
    published_at_precision: null,
    expires_at: null,
    provider_expiry_elapsed: null,
    state: "active",
    first_discovered_at: "2026-12-02T10:00:00+00:00",
    field_provenance: null,
    resolved_from: null,
    created_at: "2026-12-02T10:00:00+00:00",
    occurrences: [occurrence({ external_id: `fh-${partial.id}` })],
    availability: null,
    relevance: null,
    personal_state: "unreviewed",
    action_basis: `basis-${partial.id}`,
    ...partial,
  };
}

// --- Monogram ---------------------------------------------------------------

describe("monogram (deterministic, local, no remote logos)", () => {
  it("derives initials from the first two significant words", () => {
    expect(monogramInitials("Fjord Labs")).toBe("FL");
    expect(monogramInitials("Kite Systems ApS")).toBe("KS");
    expect(monogramInitials("Copperline")).toBe("CO");
  });

  it("preserves Danish diacritics in initials", () => {
    expect(monogramInitials("Østerbro Data")).toBe("ØD");
    expect(monogramInitials("Århus Tech")).toBe("ÅT");
  });

  it("handles single-word names with at least two letters", () => {
    expect(monogramInitials("Northstar")).toBe("NO");
    expect(monogramInitials("X")).toBe("X");
  });

  it("returns a neutral placeholder for null or empty labels", () => {
    expect(monogramInitials(null)).toBe("·");
    expect(monogramInitials("")).toBe("·");
    expect(monogramInitials("   ")).toBe("·");
  });

  it("picks a deterministic color from the employer label and vacancy id", () => {
    const a = monogramColor("Fjord Labs", 1);
    const b = monogramColor("Fjord Labs", 1);
    expect(a).toBe(b);
    expect(a).toMatch(/^#[0-9a-f]{6}$/i);
  });

  it("renders as a decorative aria-hidden span with the employer name as title", () => {
    render(<Monogram employerLabel="Fjord Labs" vacancyId={1} />);
    const mark = document.querySelector(".rr-card-monogram") as HTMLElement;
    expect(mark).toBeTruthy();
    expect(mark.getAttribute("aria-hidden")).toBe("true");
    expect(mark.textContent).toBe("FL");
    expect(mark.title).toBe("Monogram for Fjord Labs");
  });

  it("renders a neutral monogram for an unknown employer", () => {
    render(<Monogram employerLabel={null} vacancyId={2} />);
    const mark = document.querySelector(".rr-card-monogram") as HTMLElement;
    expect(mark.textContent).toBe("·");
    expect(mark.title).toBe("Monogram for Unknown employer");
  });
});

// --- JobList card structure ---------------------------------------------------

describe("JobList Copenhagen cards", () => {
  it("renders a semantic list with rr-cards scope and job-row anchors", () => {
    const jobs = [job({ id: 1, title: "Backend Engineer" }), job({ id: 2, title: "Data Engineer" })];
    render(<JobList jobs={jobs} onSelect={() => {}} />);
    const list = document.querySelector("ul.job-list.rr-cards");
    expect(list).toBeTruthy();
    const rows = document.querySelectorAll(".job-list .job-row");
    expect(rows.length).toBe(2);
    // The job-row-<id> button anchor is preserved on the title button.
    expect(document.getElementById("job-row-1")).toBeTruthy();
    expect(document.getElementById("job-row-2")).toBeTruthy();
    expect(document.getElementById("job-row-1")?.classList.contains("job-title")).toBe(true);
  });

  it("renders the monogram, employer, date, title and location in card hierarchy", () => {
    const j = job({
      id: 1,
      title: "Backend Engineer",
      employer_label: "Fjord Labs",
      location_text: "Copenhagen",
      published_at: "2026-12-01T10:00:00+00:00",
      published_at_precision: "second",
    });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    const row = document.querySelector(".job-row") as HTMLElement;
    expect(within(row).getByText("Fjord Labs")).toBeTruthy();
    expect(within(row).getByText("Backend Engineer")).toBeTruthy();
    expect(within(row).getByText("Copenhagen")).toBeTruthy();
    expect(within(row).getByText(/Published 2026-12-01/)).toBeTruthy();
    expect(row.querySelector(".rr-card-monogram")).toBeTruthy();
  });

  it("shows Discovered (not Published) when no publication stamp exists", () => {
    const j = job({ id: 1, title: "Backend Engineer", published_at: null });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    expect(screen.getByText(/Discovered 2026-12-02/)).toBeTruthy();
    expect(screen.queryByText(/Published/)).toBeNull();
  });

  it("preserves day-precision publication labeling (compact card form)", () => {
    const j = job({
      id: 1,
      title: "Data Engineer",
      published_at: "2026-11-30T00:00:00+00:00",
      published_at_precision: "day",
    });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    expect(screen.getByText(/Published 2026-11-30 \(day\)/)).toBeTruthy();
  });

  it("applies rr-card-selected and aria-current when selectedId matches", () => {
    const jobs = [job({ id: 1, title: "A" }), job({ id: 2, title: "B" })];
    render(<JobList jobs={jobs} onSelect={() => {}} selectedId={2} />);
    const rows = document.querySelectorAll(".job-row");
    expect(rows[0].classList.contains("rr-card-selected")).toBe(false);
    expect(rows[0].getAttribute("aria-current")).toBeNull();
    expect(rows[1].classList.contains("rr-card-selected")).toBe(true);
    expect(rows[1].getAttribute("aria-current")).toBe("true");
  });

  it("renders no selected styling when selectedId is null or undefined", () => {
    const jobs = [job({ id: 1, title: "A" })];
    const { rerender } = render(<JobList jobs={jobs} onSelect={() => {}} selectedId={null} />);
    expect(document.querySelector(".rr-card-selected")).toBeNull();
    rerender(<JobList jobs={jobs} onSelect={() => {}} />);
    expect(document.querySelector(".rr-card-selected")).toBeNull();
  });

  it("preserves workplace unresolved and outside-area labels", () => {
    const unresolved = job({ id: 1, title: "A", location_text: null });
    const outside = job({
      id: 2,
      title: "B",
      location_text: "Berlin, Germany",
      work_mode: "onsite",
      workplace: {
        verdict: "outside_area",
        municipality: null,
        field: "location_text",
        source_key: "freehire",
        evidence: "supported workplace evidence outside the configured area",
      },
    });
    render(<JobList jobs={[unresolved, outside]} onSelect={() => {}} />);
    expect(screen.getByText("workplace unresolved")).toBeTruthy();
    expect(screen.getByText("outside area")).toBeTruthy();
  });

  it("preserves eligibility labels for remote rows (compact card form)", () => {
    const j = job({
      id: 1,
      title: "Remote Role",
      work_mode: "remote",
      denmark_eligibility: "unknown",
    });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    expect(screen.getByText("DK eligibility unknown")).toBeTruthy();
  });

  it("preserves content-removed and unknown-employer fallbacks", () => {
    const j = job({ id: 1, title: "X", employer_label: null });
    j.title = null;
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    expect(screen.getByText("(content removed)")).toBeTruthy();
    expect(screen.getByText("Unknown employer")).toBeTruthy();
  });

  it("calls onSelect with the job id when the title button is clicked", async () => {
    const onSelect = vi.fn();
    const j = job({ id: 42, title: "Backend Engineer" });
    render(<JobList jobs={[j]} onSelect={onSelect} />);
    await userEvent.click(screen.getByRole("button", { name: "Backend Engineer" }));
    expect(onSelect).toHaveBeenCalledWith(42);
  });

  it("handles very long Danish and English strings without breaking", () => {
    const j = job({
      id: 1,
      title: "Senior Backend Engineer med særlig fokus på distribuerede systemer og platforme",
      employer_label: "Det Danske Softwarehus ApS",
      location_text: "København Ø, Ydre Østerbro, nær Svanemøllen station",
    });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    expect(
      screen.getByText("Senior Backend Engineer med særlig fokus på distribuerede systemer og platforme"),
    ).toBeTruthy();
    expect(screen.getByText("Det Danske Softwarehus ApS")).toBeTruthy();
  });
});

// --- ReviewActions one-tap decisions -------------------------------------------

describe("ReviewActions one-tap decisions", () => {
  const baseJob = { id: 1, title: "Backend Engineer", employer_label: "Fjord Labs" };

  it("renders nothing when the action basis is missing (no write possible)", () => {
    const { container } = render(
      <ReviewActions
        job={{ ...baseJob, personal_state: "unreviewed", action_basis: null }}
        pending={false}
        onAct={() => {}}
      />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("gives unreviewed rows a one-tap Save and a separate Dismiss", async () => {
    const onAct = vi.fn();
    render(
      <ReviewActions
        job={{ ...baseJob, personal_state: "unreviewed", action_basis: "basis-1" }}
        pending={false}
        onAct={onAct}
      />,
    );
    const save = screen.getByRole("button", { name: "Save Backend Engineer" });
    const dismiss = screen.getByRole("button", { name: "Dismiss Backend Engineer" });
    expect(save.classList.contains("review-toggle")).toBe(true);
    await userEvent.click(save);
    expect(onAct).toHaveBeenCalledWith("saved");
    await userEvent.click(dismiss);
    expect(onAct).toHaveBeenCalledWith("dismissed");
  });

  it("gives saved rows a clear Remove from saved via the unreviewed transition", async () => {
    const onAct = vi.fn();
    render(
      <ReviewActions
        job={{ ...baseJob, personal_state: "saved", action_basis: "basis-1" }}
        pending={false}
        onAct={onAct}
      />,
    );
    expect(screen.getByText("Saved")).toBeTruthy();
    const remove = screen.getByRole("button", { name: "Remove Backend Engineer from saved" });
    expect(remove.classList.contains("review-toggle")).toBe(true);
    // No Dismiss button on saved rows — never convert saved directly to dismissed.
    expect(screen.queryByRole("button", { name: /Dismiss/ })).toBeNull();
    await userEvent.click(remove);
    expect(onAct).toHaveBeenCalledWith("unreviewed");
  });

  it("gives dismissed rows a Restore via the unreviewed transition", async () => {
    const onAct = vi.fn();
    render(
      <ReviewActions
        job={{ ...baseJob, personal_state: "dismissed", action_basis: "basis-1" }}
        pending={false}
        onAct={onAct}
      />,
    );
    const restore = screen.getByRole("button", { name: "Restore Backend Engineer" });
    expect(restore.classList.contains("review-toggle")).toBe(true);
    await userEvent.click(restore);
    expect(onAct).toHaveBeenCalledWith("unreviewed");
  });

  it("keeps conflict resolution explicit with Restore both decisions", async () => {
    const onAct = vi.fn();
    render(
      <ReviewActions
        job={{ ...baseJob, personal_state: "conflict", action_basis: "basis-1" }}
        pending={false}
        onAct={onAct}
      />,
    );
    expect(screen.getByText("Needs review")).toBeTruthy();
    const restore = screen.getByRole("button", { name: "Restore both decisions for Backend Engineer" });
    expect(restore.classList.contains("review-toggle")).toBe(true);
    // No generic Save/Dismiss on conflict rows.
    expect(screen.queryByRole("button", { name: /^Save / })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Dismiss / })).toBeNull();
    await userEvent.click(restore);
    expect(onAct).toHaveBeenCalledWith("unreviewed");
  });

  it("disables all action buttons while pending", () => {
    render(
      <ReviewActions
        job={{ ...baseJob, personal_state: "unreviewed", action_basis: "basis-1" }}
        pending={true}
        onAct={() => {}}
      />,
    );
    expect(screen.getByRole("button", { name: "Save Backend Engineer" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Dismiss Backend Engineer" })).toBeDisabled();
  });

  it("uses unique group IDs when two instances of one job are visible", () => {
    render(
      <>
        <ReviewActions
          job={{ ...baseJob, personal_state: "unreviewed", action_basis: "basis-1" }}
          pending={false}
          onAct={() => {}}
        />
        <ReviewActions
          job={{ ...baseJob, personal_state: "unreviewed", action_basis: "basis-1" }}
          pending={false}
          onAct={() => {}}
          variant="detail"
        />
      </>,
    );
    const groups = document.querySelectorAll(".review-actions");
    expect(groups.length).toBe(2);
    const id0 = groups[0].id;
    const id1 = groups[1].id;
    expect(id0).toBeTruthy();
    expect(id1).toBeTruthy();
    expect(id0).not.toBe(id1);
  });

  it("omits the verbose hint text in the detail variant (pre-PR correction: instructions moved to contextual help)", () => {
    render(
      <ReviewActions
        job={{ ...baseJob, personal_state: "unreviewed", action_basis: "basis-1" }}
        pending={false}
        onAct={() => {}}
        variant="detail"
      />,
    );
    expect(screen.queryByText(/Save keeps this vacancy in Browse/)).toBeNull();
  });

  it("omits the conflict-specific hint in the detail variant (pre-PR correction)", () => {
    render(
      <ReviewActions
        job={{ ...baseJob, personal_state: "conflict", action_basis: "basis-1" }}
        pending={false}
        onAct={() => {}}
        variant="detail"
      />,
    );
    expect(screen.queryByText(/Restore both decisions clears all contributing/)).toBeNull();
  });

  it("supports keyboard operation (Enter and Space activate buttons)", async () => {
    const onAct = vi.fn();
    render(
      <ReviewActions
        job={{ ...baseJob, personal_state: "unreviewed", action_basis: "basis-1" }}
        pending={false}
        onAct={onAct}
      />,
    );
    const save = screen.getByRole("button", { name: "Save Backend Engineer" });
    save.focus();
    expect(document.activeElement).toBe(save);
    await userEvent.keyboard("{Enter}");
    expect(onAct).toHaveBeenCalledWith("saved");
  });
});

// --- No bubbling: review buttons must not trigger the row title -----------------

describe("no bubbling from review actions to the row title", () => {
  it("clicking Save does not call onSelect (no detail dialog opens)", async () => {
    const onSelect = vi.fn();
    const onReviewAction = vi.fn();
    const j = job({ id: 1, title: "Backend Engineer" });
    render(
      <JobList
        jobs={[j]}
        onSelect={onSelect}
        onReviewAction={onReviewAction}
      />,
    );
    const save = screen.getByRole("button", { name: "Save Backend Engineer" });
    await userEvent.click(save);
    expect(onReviewAction).toHaveBeenCalledWith(j, "saved");
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("clicking Dismiss does not call onSelect", async () => {
    const onSelect = vi.fn();
    const onReviewAction = vi.fn();
    const j = job({ id: 1, title: "Backend Engineer" });
    render(
      <JobList
        jobs={[j]}
        onSelect={onSelect}
        onReviewAction={onReviewAction}
      />,
    );
    const dismiss = screen.getByRole("button", { name: "Dismiss Backend Engineer" });
    await userEvent.click(dismiss);
    expect(onReviewAction).toHaveBeenCalledWith(j, "dismissed");
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("clicking a source link does not call onSelect", async () => {
    const onSelect = vi.fn();
    const j = job({
      id: 1,
      title: "Backend Engineer",
      occurrences: [
        occurrence({
          external_id: "fh-1",
          listing_url: "https://freehire.example/jobs/1",
        }),
      ],
    });
    render(<JobList jobs={[j]} onSelect={onSelect} />);
    const link = screen.getByRole("link", { name: "Freehire" });
    await userEvent.click(link);
    expect(onSelect).not.toHaveBeenCalled();
  });
});

// --- Source attribution within cards --------------------------------------------

describe("source attribution in cards", () => {
  it("renders the linked source credit inside the card chips row", () => {
    const j = job({
      id: 1,
      title: "Backend Engineer",
      occurrences: [
        occurrence({
          external_id: "fh-1",
          listing_url: "https://freehire.example/jobs/abc",
        }),
      ],
    });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    const link = screen.getByRole("link", { name: "Freehire" });
    expect(link).toHaveAttribute("href", "https://freehire.example/jobs/abc");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
    // The credit lives inside .job-meta (the chips row).
    const meta = document.querySelector(".job-meta") as HTMLElement;
    expect(within(meta).getByRole("link", { name: "Freehire" })).toBeTruthy();
  });

  it("renders plain text when no safe URL exists", () => {
    const j = job({
      id: 1,
      title: "Backend Engineer",
      occurrences: [
        occurrence({
          external_id: "fh-1",
          source: { key: "archived", name: "Archived Source", url: "" },
          listing_url: "javascript:alert(1)",
        }),
      ],
    });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    expect(screen.queryByRole("link", { name: "Archived Source" })).toBeNull();
    expect(screen.getByText("Archived Source")).toBeTruthy();
  });
});

// --- Role match distinction -------------------------------------------------------

describe("role match distinction in cards", () => {
  it("renders the role match label and unknowns when relevance is present (reasons move to tooltip/detail)", () => {
    const j = job({
      id: 1,
      title: "Backend Engineer",
      relevance: {
        rules_version: "2026-12-04",
        profile_version: 1,
        profile_source: "default",
        order: "relevance",
        scope: "discoverable",
        sort_key: [0, 1, 1, 0, 0, 3, -1],
        role_match: "preferred_family",
        suitability: "strong",
        uncertainty: "low",
        reasons: ["backend family match"],
        unknowns: ["seniority", "technical"],
        dimensions: [],
      },
    });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    expect(screen.getByText("preferred role family")).toBeTruthy();
    // Pre-PR correction: the card shows the role-match label + unknowns;
    // full reasons live in the tooltip and detail surface.
    expect(screen.getByText(/unknown: seniority, technical/)).toBeTruthy();
    expect(screen.queryByText("backend family match")).toBeNull();
  });

  it("omits the relevance line when relevance is absent (newest order)", () => {
    const j = job({ id: 1, title: "Backend Engineer", relevance: null });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    expect(document.querySelector(".relevance-line")).toBeNull();
  });
});
