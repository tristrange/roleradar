import { Fragment } from "react";
import { safeUrl } from "../format";
import type { Occurrence } from "../types";

// Retained rows can outlive a source's configuration; keep the required link-backs.
const requiredSourceSites = new Map([
  ["arbeitnow", "https://www.arbeitnow.com"],
  ["himalayas", "https://himalayas.app"],
  ["remoteok", "https://remoteok.com"],
  ["remotive", "https://remotive.com"],
  ["weworkremotely", "https://weworkremotely.com"],
]);

function providerListingUrl(rawListing: string | null, site: string | null): string | null {
  const listing = safeUrl(rawListing);
  if (!listing || !site) return null;
  const target = new URL(listing);
  const provider = new URL(site);
  if (target.username || target.password || target.port !== provider.port) return null;
  return target.hostname.replace(/^www\./, "") === provider.hostname.replace(/^www\./, "")
    ? listing
    : null;
}

export function SourceCredit({ occurrences }: { occurrences: Occurrence[] }) {
  const credits = new Map<string, { name: string; site: string | null; listing: string | null }>();
  for (const { source, listing_url } of occurrences) {
    const key = source.key || source.name;
    const existing = credits.get(key);
    if (existing?.listing) continue;

    const site = requiredSourceSites.get(key) ?? safeUrl(source.url) ?? existing?.site ?? null;
    credits.set(key, { name: source.name, site, listing: providerListingUrl(listing_url, site) });
  }

  return (
    <span className="job-source">
      {[...credits].map(([key, { name, site, listing }], index) => {
        const href = listing ?? site;
        return (
          <Fragment key={key}>
            {index > 0 && ", "}
            {href ? (
              <a href={href} target="_blank" rel="noreferrer noopener">
                {name}
              </a>
            ) : (
              name
            )}
          </Fragment>
        );
      })}
    </span>
  );
}
