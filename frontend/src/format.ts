import type { DenmarkEligibility, Job, WorkMode } from "./types";

/** Format an ISO instant as a compact UTC stamp. */
export function formatDateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} UTC`;
}

/** Published date with its precision: a day-precision stamp is not an instant. */
export function formatPublished(iso: string | null, precision: "second" | "day" | null): string {
  if (!iso) return "unknown";
  const base = formatDateTime(iso);
  return precision === "day" ? `${base.slice(0, 10)} (day precision)` : base;
}

export function workModeLabel(mode: WorkMode): string {
  switch (mode) {
    case "remote":
      return "Remote";
    case "hybrid":
      return "Hybrid";
    case "onsite":
      return "Onsite";
    case "unknown":
      return "Mode unknown";
  }
}

/** Eligibility is a separate fact from work mode; unknown means unverified. */
export function eligibilityLabel(eligibility: DenmarkEligibility): string {
  switch (eligibility) {
    case "eligible":
      return "Denmark-eligible";
    case "ineligible":
      return "Not Denmark-eligible";
    case "unknown":
      return "Denmark eligibility unverified";
  }
}

export function eligibilityClass(eligibility: DenmarkEligibility): string {
  switch (eligibility) {
    case "eligible":
      return "badge badge-ok";
    case "ineligible":
      return "badge badge-warn";
    case "unknown":
      return "badge badge-unknown";
  }
}

/**
 * The "Discovered" timestamp of a vacancy is its FIRST RoleRadar observation
 * across all source occurrences (ISO strings compare lexicographically in
 * UTC). Last-observed stays a per-occurrence fact shown in the detail view;
 * publication, discovery, last observation and verification stay distinct.
 */
export function firstDiscoveredAt(job: Job): string {
  const stamps = job.occurrences.map((o) => o.first_observed_at).filter(Boolean);
  if (stamps.length === 0) return job.created_at;
  return stamps.reduce((a, b) => (a < b ? a : b));
}

/**
 * Mirror of the backend's read-side area match: case-insensitive literal
 * substring of the raw location/geography evidence against any configured
 * area entry. Used only to label rows honestly ("outside area" vs
 * "unresolved"); the backend remains the source of truth for filtering.
 */
export function locationMatchesArea(
  job: Pick<Job, "location_text" | "geography_text">,
  areaMunicipalities: readonly string[],
): boolean {
  const haystacks = [job.location_text ?? "", job.geography_text ?? ""];
  return areaMunicipalities.some((m) =>
    haystacks.some((h) => h.toLowerCase().includes(m.toLowerCase())),
  );
}

/**
 * Provider links are untrusted data: only http(s) URLs become anchors.
 * Returns null for anything else so callers render plain text instead.
 */
export function safeUrl(url: string | null): string | null {
  if (!url) return null;
  try {
    const u = new URL(url);
    return u.protocol === "http:" || u.protocol === "https:" ? url : null;
  } catch {
    return null;
  }
}
