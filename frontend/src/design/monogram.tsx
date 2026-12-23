/** Deterministic local monograms derived only from the supplied employer
 * label. No remote logo or network request is involved. */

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

function hashString(input: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < input.length; i++) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

export function monogramInitials(employerLabel: string | null): string {
  if (!employerLabel) return "·";
  const words = employerLabel
    .trim()
    .split(/[\s\-–&,]+/)
    .map((word) => word.replace(/[^\p{L}\p{N}]/gu, ""))
    .filter((word) => word.length > 0);
  if (words.length === 0) return "·";
  if (words.length === 1) {
    const word = words[0];
    return (word.length >= 2 ? word.slice(0, 2) : word).toUpperCase();
  }
  return (words[0][0] + words[1][0]).toUpperCase();
}

export function monogramColor(employerLabel: string | null, seed = 0): string {
  const key = `${employerLabel ?? ""}#${seed}`;
  return MONOGRAM_COLORS[hashString(key) % MONOGRAM_COLORS.length];
}

export interface MonogramSpec {
  initials: string;
  color: string;
  label: string;
}

export function monogramFor(employerLabel: string | null, vacancyId = 0): MonogramSpec {
  const name = employerLabel ?? "Unknown employer";
  return {
    initials: monogramInitials(employerLabel),
    color: monogramColor(employerLabel, vacancyId),
    label: `Monogram for ${name}`,
  };
}

export interface MonogramProps {
  employerLabel: string | null;
  vacancyId?: number;
  /** Optional feature class; feature styles own dimensions and typography. */
  className?: string;
}

export function Monogram({
  employerLabel,
  vacancyId = 0,
  className = "rr-monogram",
}: MonogramProps) {
  const spec = monogramFor(employerLabel, vacancyId);
  return (
    <span
      className={className}
      style={{ background: spec.color }}
      aria-hidden="true"
      title={spec.label}
    >
      {spec.initials}
    </span>
  );
}
