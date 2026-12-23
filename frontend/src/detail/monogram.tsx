/**
 * Company monogram — initials or a neutral glyph derived from the
 * authoritatively supplied employer label. Never fetches a company logo;
 * the brief forbids logo fetches and the product boundary ships no remote
 * imagery. When the employer is unknown the monogram is a neutral dot.
 *
 * The hue rotates deterministically from the label so repeated rows for the
 * same employer keep the same tint; it is decorative, never a data signal.
 */

const HUES = [206, 160, 24, 280, 340, 190, 120, 260];

function initials(label: string): string {
  const words = label
    .replace(/[^\p{L}\p{N} ]/gu, " ")
    .split(/\s+/)
    .filter(Boolean);
  if (words.length === 0) return "";
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return (words[0][0] + words[words.length - 1][0]).toUpperCase();
}

function hueFor(label: string): number {
  let h = 0;
  for (let i = 0; i < label.length; i++) h = (h * 31 + label.charCodeAt(i)) >>> 0;
  return HUES[h % HUES.length];
}

export function Monogram({
  employer,
  size = "md",
}: {
  employer: string | null;
  size?: "md" | "lg";
}) {
  const label = employer?.trim() ?? "";
  const text = label ? initials(label) : "";
  const hue = label ? hueFor(label) : 150;
  return (
    <span
      className={`rr-detail-monogram rr-detail-monogram-${size}`}
      style={{
        background: `hsl(${hue} 42% 38%)`,
      }}
      aria-hidden="true"
    >
      {text || <span className="rr-detail-monogram-dot" />}
    </span>
  );
}
