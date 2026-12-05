import type { Availability, DenmarkEligibility, Job, Relevance, WorkMode, WorkplaceVerdict } from "./types";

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
 * M05A: the workplace verdict comes from the backend's shared place matcher
 * (job.workplace) — there is deliberately no frontend area guess anymore.
 * Returns a short badge label for rows whose supported workplace evidence is
 * definitely outside the configured area.
 */
export function workplaceBadge(
  job: Pick<Job, "workplace" | "work_mode">,
): { label: string; title: string } | null {
  const w = job.workplace;
  if (!w) return null;
  if (w.verdict === "outside_area" && job.work_mode !== "remote") {
    return { label: "outside area", title: w.evidence || "Supported workplace evidence outside the configured area" };
  }
  return null;
}

/** Human-readable one-line workplace verdict for the detail view. */
export function workplaceLabel(w: WorkplaceVerdict | null): string {
  if (!w) return "unknown";
  switch (w.verdict) {
    case "in_area":
      return `in area (${w.municipality ?? "configured area"})`;
    case "outside_area":
      return "outside area";
    default:
      return "unresolved";
  }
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

/**
 * Availability state label (ADR 0005): "active" is the normal discovery state;
 * listing-level states (provider_closed, provider_expired, missing, unlisted,
 * recheck, stale), canonical_closed and no_link (fresh but linkless — M03C:
 * inspect-only, never in the normal discovery feed) are shown in inspection
 * mode with their reason. Listing-level closure is never presented as
 * confirmed vacancy closure.
 */
export function availabilityLabel(av: Availability | null): string {
  if (!av) return "unknown";
  switch (av.state) {
    case "active":
      return "available";
    case "verified_active":
    case "observed":
      return "available";
    case "provider_closed":
      return "listing closed";
    case "provider_expired":
      return "provider expired";
    case "missing":
      return "missing — recheck due";
    case "unlisted":
      return "unlisted (direct link only)";
    case "recheck":
      return "recheck due";
    case "stale":
      return "stale";
    case "canonical_closed":
      return "confirmed closed";
    case "no_link":
      return "no link recorded (inspect only)";
    default:
      return av.state;
  }
}

export function availabilityClass(av: Availability | null): string {
  if (!av || av.state === "active" || av.discoverable) return "badge badge-ok";
  if (av.state === "canonical_closed" || av.state === "provider_closed") return "badge badge-warn";
  return "badge badge-unknown";
}

/**
 * M06A suitability badge: a qualitative tier from the read-time relevance
 * assessment — never a score or a probability of employment/interview success.
 */
export function suitabilityClass(suitability: string): string {
  switch (suitability) {
    case "strong":
      return "badge badge-ok";
    case "plausible":
      return "badge badge-suitability-plausible";
    case "low":
      return "badge badge-warn";
    default:
      return "badge badge-unknown";
  }
}

/** Compact one-line reasons plus the full explanation (incl. unknowns) for the tooltip. */
export function relevanceTooltip(r: Relevance): string {
  const dims = r.dimensions
    .map((d) => `${d.dimension}: ${d.value}${d.unknown ? " (unknown)" : ""}${d.evidence.length ? ` — ${d.evidence.join("; ")}` : ""}`)
    .join("\n");
  const unknowns = r.unknowns.length ? `\nunknowns: ${r.unknowns.join(", ")}` : "";
  return (
    `Relevance (read-time, not saved; rules v${r.rules_version}, profile ${r.profile_source}, scope ${r.scope})\n` +
    `role match ${roleMatchLabel(r.role_match)} · suitability ${r.suitability} · uncertainty ${r.uncertainty} · order key [${r.sort_key.join(", ")}]\n` +
    dims +
    unknowns
  );
}

/** M06A.1: the occupational relevance label, shown separately from the
 * suitability badge. */
export function roleMatchLabel(roleMatch: string): string {
  switch (roleMatch) {
    case "preferred_family":
      return "preferred role family";
    case "core_family":
      return "core engineering family";
    case "adjacent":
      return "adjacent role";
    case "not_engineering":
      return "not engineering";
    default:
      return "role unknown";
  }
}

export function roleMatchClass(roleMatch: string): string {
  switch (roleMatch) {
    case "preferred_family":
      return "badge badge-ok";
    case "core_family":
      return "badge badge-suitability-plausible";
    case "adjacent":
      return "badge badge-unknown";
    case "not_engineering":
      return "badge badge-warn";
    default:
      return "badge badge-unknown";
  }
}

/** M06A.1: a live row is "in my area" when its transient assessment classified
 * the geography as an in-area workplace (known or unknown work mode). */
export function liveRowInArea(item: { relevance: Relevance | null; area_label?: string }): boolean {
  const geo = item.relevance?.dimensions.find((d) => d.dimension === "geography")?.value;
  if (geo === "local_area" || geo === "local_area_mode_unknown") return true;
  if (geo) return false;
  return item.area_label === "area";
}
