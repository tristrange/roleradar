// Deterministic local monograms for vacancy cards (Copenhagen redesign).
// No remote logos are ever fetched: the monogram is derived entirely from
// the employer label already present in the read projection. A stable hash
// picks a muted background color and the initials come from the name, so the
// same employer always renders the same mark across sessions and viewports.

/** Muted, design-token-compatible monogram backgrounds (desktop prototype
 *  palette, darkened for white-text contrast). */
const MONOGRAM_COLORS = [
  "#2556e5",
  "#7148cf",
  "#c4532d",
  "#00877b",
  "#293951",
  "#43864c",
  "#a03266",
  "#594ace",
] as const;

/** FNV-1a 32-bit hash — deterministic across engines and sessions. */
function hashString(input: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < input.length; i++) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

/**
 * Initials from an employer label: first letter of the first two significant
 * words, or the first two letters of a single-word name. Diacritics are
 * preserved (Danish employer names keep their characters). Empty or
 * whitespace-only labels yield a neutral single dot placeholder.
 */
export function monogramInitials(employerLabel: string | null): string {
  if (!employerLabel) return "·";
  const words = employerLabel
    .trim()
    .split(/[\s\-–&,]+/)
    .map((w) => w.replace(/[^\p{L}\p{N}]/gu, ""))
    .filter((w) => w.length > 0);
  if (words.length === 0) return "·";
  if (words.length === 1) {
    const w = words[0];
    return (w.length >= 2 ? w.slice(0, 2) : w).toUpperCase();
  }
  return (words[0][0] + words[1][0]).toUpperCase();
}

/** Deterministic background color for an employer label. */
export function monogramColor(employerLabel: string | null, seed: number): string {
  const key = `${employerLabel ?? ""}#${seed}`;
  return MONOGRAM_COLORS[hashString(key) % MONOGRAM_COLORS.length];
}

export interface MonogramSpec {
  initials: string;
  color: string;
  /** Accessible label describing the monogram (decorative in most contexts). */
  label: string;
}

/**
 * Build the full monogram spec for a vacancy row. The vacancy id seeds the
 * color so two vacancies from the same employer still get distinguishable
 * marks when the employer label is missing or generic.
 */
export function monogramFor(employerLabel: string | null, vacancyId: number): MonogramSpec {
  const name = employerLabel ?? "Unknown employer";
  return {
    initials: monogramInitials(employerLabel),
    color: monogramColor(employerLabel, vacancyId),
    label: `Monogram for ${name}`,
  };
}

/**
 * Deterministic local monogram for a vacancy card. Derived entirely from the
 * employer label already in the read projection — no remote logo is ever
 * fetched. The mark is decorative (aria-hidden); the employer name is always
 * rendered as text beside it.
 */
export function Monogram({
  employerLabel,
  vacancyId,
}: {
  employerLabel: string | null;
  vacancyId: number;
}) {
  const spec = monogramFor(employerLabel, vacancyId);
  return (
    <span
      className="rr-card-monogram"
      style={{ background: spec.color }}
      aria-hidden="true"
      title={spec.label}
    >
      {spec.initials}
    </span>
  );
}
