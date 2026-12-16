import { render, screen, waitFor, within } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { JobList } from "./components/JobList";
import { JobDetail } from "./components/JobDetail";
import { ReviewView } from "./components/ReviewView";
import type { ReviewFx } from "./reviewActions";
import type { Job, Occurrence, ReviewList } from "./types";

/**
 * M09 retained-row attribution regression (synthetic fixtures only, example
 * domains): retained rows link each distinct source name to a provider-correct
 * target — the occurrence's original listing URL when a safe one is recorded,
 * otherwise the source site URL — and never link unsafe URLs. Content-free
 * reference rows stay without any link. Apply URLs and row click behaviour are
 * untouched (covered by the existing App/Review suites).
 */

function occurrence(partial: Partial<Occurrence> & { external_id: string }): Occurrence {
  return {
    source: { key: "remoteok", name: "Remote OK", url: "https://remoteok.example" },
    title: "Backend Engineer",
    employer_label: "Example ApS",
    location_text: "Worldwide",
    work_mode: "remote",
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
    first_observed_at: "2026-12-07T10:00:00+00:00",
    last_observed_at: "2026-12-07T11:00:00+00:00",
    last_verified_at: null,
    availability: {
      state: "active",
      reason: "discoverable_occurrence",
      evidence_at: null,
      discoverable: true,
      recheck_due: false,
    },
    ...partial,
  };
}

function job(partial: Partial<Job> & { id: number }): Job {
  return {
    title: "Backend Engineer",
    employer_label: "Example ApS",
    location_text: "Worldwide",
    work_mode: "remote",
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
    first_discovered_at: "2026-12-07T10:00:00+00:00",
    field_provenance: null,
    resolved_from: null,
    created_at: "2026-12-07T10:00:00+00:00",
    occurrences: [occurrence({ external_id: `ro-${partial.id}` })],
    availability: {
      state: "active",
      reason: "discoverable_occurrence",
      evidence_at: null,
      discoverable: true,
      recheck_due: false,
    },
    relevance: null,
    personal_state: "unreviewed",
    action_basis: `basis-${partial.id}`,
    ...partial,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("M09 linked source credit on retained rows", () => {
  it("links the source name to the occurrence's original listing URL", () => {
    const j = job({
      id: 1,
      occurrences: [
        occurrence({
          external_id: "ro-1",
          listing_url: "https://remoteok.example/jobs/abc123",
          apply_url: "https://apply.example.com/abc123",
        }),
      ],
    });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    const link = screen.getByRole("link", { name: "Remote OK" });
    expect(link).toHaveAttribute("href", "https://remoteok.example/jobs/abc123");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
    // The apply URL is not leaked into the row's source credit.
    expect(link).not.toHaveAttribute("href", "https://apply.example.com/abc123");
  });

  it("falls back to the source site URL when no listing URL is recorded", () => {
    const j = job({ id: 2, occurrences: [occurrence({ external_id: "ro-2", listing_url: null })] });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    expect(screen.getByRole("link", { name: "Remote OK" })).toHaveAttribute(
      "href",
      "https://remoteok.example",
    );
  });

  it("dedups repeated occurrences of one source into a single credit link", () => {
    const j = job({
      id: 3,
      occurrences: [
        occurrence({ external_id: "ro-3a", listing_url: "https://remoteok.example/jobs/aaa" }),
        occurrence({ external_id: "ro-3b", listing_url: "https://remoteok.example/jobs/bbb" }),
      ],
    });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    expect(screen.getAllByRole("link", { name: "Remote OK" })).toHaveLength(1);
  });

  it("renders plain text (no anchor) when neither listing nor site URL is safe", () => {
    const j = job({
      id: 4,
      occurrences: [
        occurrence({
          external_id: "ro-4",
          listing_url: "javascript:alert(1)",
          source: { key: "remoteok", name: "Remote OK", url: "" },
        }),
      ],
    });
    render(<JobList jobs={[j]} onSelect={() => {}} />);
    expect(screen.queryByRole("link", { name: "Remote OK" })).not.toBeInTheDocument();
    expect(screen.getByText("Remote OK")).toBeInTheDocument();
  });

  it("shows the linked source credit on the detail screen header (not only in the disclosure)", () => {
    const j = job({
      id: 5,
      occurrences: [occurrence({ external_id: "ro-5", listing_url: "https://remoteok.example/jobs/e5" })],
    });
    render(
      <JobDetail
        jobId={5}
        state={{ data: j, error: null, loading: false, reload: () => {} }}
        onClose={() => {}}
      />,
    );
    const dialog = screen.getByRole("dialog");
    // The header sub-line (visible without opening the occurrences disclosure)
    // carries the linked source credit; the occurrence card links it too.
    const header = dialog.querySelector(".detail-header") as HTMLElement;
    const link = within(header).getByRole("link", { name: "Remote OK" });
    expect(link).toHaveAttribute("href", "https://remoteok.example/jobs/e5");
  });
});

describe("M09 Review destination attribution", () => {
  const reviewFx: ReviewFx = {
    pending: false,
    undo: null,
    announce: "",
    error: null,
    act: vi.fn(async () => null),
    undoNow: vi.fn(async () => {}),
    clearError: vi.fn(),
  };

  function stubReviewApi(list: ReviewList) {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.startsWith("/review")) {
          return new Response(JSON.stringify(list), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response("not found", { status: 404 });
      }),
    );
  }

  it("links the source on a resolved retained row and keeps the content-free reference link-free", async () => {
    const resolved = job({
      id: 7,
      occurrences: [occurrence({ external_id: "ro-7", listing_url: "https://remoteok.example/jobs/r7" })],
    });
    const list: ReviewList = {
      items: [
        {
          kind: "vacancy",
          job: resolved,
          personal: { state: "saved", decision_ids: [900], decided_at: "2026-12-07T11:00:00+00:00", conflict: null, basis: "basis-7" },
        },
        {
          kind: "reference",
          decision_id: 901,
          state: "saved",
          decided_at: "2026-12-06T09:00:00+00:00",
          reference: { vacancy_id: 4242, resolution: "Reference needs review", reason: "anchor_erased" },
          basis: "ref-basis-901",
        },
      ],
      tab: "saved",
      limit: 25,
      offset: 0,
      total: 2,
      counts: { saved: 2, dismissed: 0, conflicts: 0 },
      now: "2026-12-07T12:00:00+00:00",
    };
    stubReviewApi(list);

    render(
      <ReviewView
        tab="saved"
        page={1}
        update={() => {}}
        replace={() => {}}
        reviewFx={reviewFx}
        reviewNonce={0}
        resultsHeadingRef={createRef<HTMLHeadingElement>()}
      />,
    );

    // Resolved retained row: the source name is a link to the original listing.
    await waitFor(() => expect(screen.getByRole("link", { name: "Remote OK" })).toBeInTheDocument());
    expect(screen.getByRole("link", { name: "Remote OK" })).toHaveAttribute(
      "href",
      "https://remoteok.example/jobs/r7",
    );

    // Content-free reference row: no anchor at all inside its row.
    const referenceText = await screen.findByText("Reference needs review");
    const referenceRow = referenceText.closest("li");
    expect(referenceRow).not.toBeNull();
    expect(within(referenceRow as HTMLElement).queryByRole("link")).not.toBeInTheDocument();
  });
});
