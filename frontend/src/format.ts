import type { DenmarkEligibility, WorkMode } from "./types";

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
