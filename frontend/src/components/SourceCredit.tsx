import { Fragment } from "react";
import { safeUrl } from "../format";
import type { Occurrence } from "../types";

/**
 * M09 retained-row attribution: one entry per distinct source occurrence
 * (dedup by source key, same as the previous plain-text join). The link
 * target is provider-correct: the occurrence's own original listing URL when
 * a safe http(s) one is recorded (for Remote OK that is the remoteok.com job
 * URL; for Himalayas the canonical himalayas.app guid), otherwise the source
 * site URL. A source with neither safe target stays plain text — provider
 * data is untrusted, so only safeUrl-validated URLs ever become anchors.
 */
export interface SourceCreditItem {
  key: string;
  name: string;
  url: string | null;
}

export function sourceCredits(occurrences: Occurrence[]): SourceCreditItem[] {
  const byKey = new Map<string, SourceCreditItem>();
  for (const occ of occurrences) {
    const key = occ.source.key || occ.source.name;
    if (byKey.has(key)) continue;
    byKey.set(key, {
      key,
      name: occ.source.name,
      url: safeUrl(occ.listing_url) ?? safeUrl(occ.source.url),
    });
  }
  return [...byKey.values()];
}

/** Inline source credit for a retained row: linked source names, comma
 * separated, inside the existing `job-source` styling. */
export function SourceCredit({ occurrences }: { occurrences: Occurrence[] }) {
  const credits = sourceCredits(occurrences);
  return (
    <span className="job-source">
      {credits.map((c, i) => (
        <Fragment key={c.key}>
          {i > 0 && ", "}
          {c.url ? (
            <a href={c.url} target="_blank" rel="noreferrer noopener">
              {c.name}
            </a>
          ) : (
            c.name
          )}
        </Fragment>
      ))}
    </span>
  );
}
