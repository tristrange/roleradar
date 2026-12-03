# ADR 0003. Posting-level evidence for URL-based identity

Status: accepted for M02D. [ADR 0004](0004-reconcilable-identity-and-removal.md) extends the host rule for verified ATS posting URLs in M03.

Date: 2026-12-03.

## Context

ADR 0002 allows an automatic cross-source merge when two occurrences carry an
identical canonical listing URL on a host no configured provider owns. M02D
review found that "host not provider-owned" alone does not establish that a URL
uniquely identifies one employer requisition: employers run generic careers
pages (`https://employer.example/careers`), shared application landing pages
(`https://employer.example/apply`), and team pages that many distinct
requisitions link to. Merging on those URLs would combine separate
requisitions — exactly the failure ADR 0002 excludes.

## Decision

A listing URL may drive an automatic `canonical_listing_url` merge only when
BOTH hold:

1. its host is not one of the configured providers' own hosts (unchanged from
   ADR 0002 — provider-owned aggregator/redirect links never merge), and
2. the URL matches one of the configured `matching.canonical_url_patterns` —
   host-anchored regular expressions that require a posting identifier segment
   (defaults: Ashby `jobs.ashbyhq.com/<board>/<uuid>`, Greenhouse
   `boards.greenhouse.io/<tenant>/jobs/<id>`, Lever `jobs.lever.co/<site>/<uuid>`).

Patterns live in configuration so a newly verified ATS shape can be added
without a code change; an invalid pattern is a config error. The authoritative
board-ID rule (`upstream_board_id`) is unchanged and remains the conservative
primary evidence. Passing an empty pattern list disables URL-based matching
entirely. Match decisions stay recorded and reversible per ADR 0002.

## Alternatives

Keeping the host-only rule was rejected: it merges on generic career URLs and
shared landing pages. A per-employer allowlist of "this employer's URLs are
posting-level" would work but needs per-employer verification evidence we do
not have yet; the pattern list encodes the same idea per URL *shape*, which is
verifiable from the ATS vendor's documented URL format.

## Consequences

- Fewer automatic merges by construction: only URLs that provably carry a
  posting id merge. Aggregator rows that expose an upstream board identity
  still merge through `upstream_board_id`.
- Persistent rejection of incorrect matches (remembering that a specific pair
  must never auto-merge again, e.g. after a human reverses a wrong match) is an
  M03 requirement and is not implemented here.
