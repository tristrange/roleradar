/**
 * M07B task 11 — link safety helpers (pure functions).
 *
 * The RoleContext projection carries per-occurrence links that are distinct
 * facts: `listing_url` is the original public listing, `apply_url` is where
 * applications go. They are rendered and followed separately, and only after
 * client-side validation:
 *
 * - `safeListingUrl` allows http/https display links (source credits), but
 *   rejects embedded credentials and non-web protocols.
 * - `permittedApplyUrl` is stricter: external application navigation is
 *   allowed only over https, with no embedded credentials. Plain http,
 *   `javascript:`, `data:`, `ftp:`, protocol-relative and malformed URLs are
 *   never followed. This is defense in depth on top of the server's read
 *   projection; the server remains authoritative for what is lawful.
 *
 * Both functions are pure and side-effect free: they never navigate, never
 * fetch, and never persist anything.
 */

function parseWebUrl(raw: string | null): URL | null {
  if (!raw || raw.trim().length === 0) return null;
  try {
    const url = new URL(raw);
    if (url.username || url.password) return null;
    return url;
  } catch {
    return null;
  }
}

/** Safe original-listing link for display: http/https, no credentials. */
export function safeListingUrl(raw: string | null): string | null {
  const url = parseWebUrl(raw);
  if (!url) return null;
  return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
}

/**
 * Permitted application link for explicit owner-confirmed external
 * navigation: https only, no credentials. Anything else returns null and the
 * UI shows an honest "no usable application link" state instead.
 */
export function permittedApplyUrl(raw: string | null): string | null {
  const url = parseWebUrl(raw);
  if (!url) return null;
  return url.protocol === "https:" ? url.href : null;
}

/** Host label for displaying a validated web URL without rendering it as a link. */
export function urlHost(raw: string | null): string | null {
  const url = parseWebUrl(raw);
  if (!url) return null;
  if (url.protocol !== "http:" && url.protocol !== "https:") return null;
  return url.host;
}
