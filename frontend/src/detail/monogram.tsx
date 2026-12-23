import { Monogram as SharedMonogram } from "../design/monogram";

/** Compatibility wrapper for the original detail-local props. */
export function Monogram({
  employer,
  size = "md",
}: {
  employer: string | null;
  size?: "md" | "lg";
}) {
  return (
    <SharedMonogram
      employerLabel={employer}
      className={`rr-detail-monogram rr-detail-monogram-${size}`}
    />
  );
}
