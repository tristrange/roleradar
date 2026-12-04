# M04B. Lever first, Greenhouse when its pilot clears review

Depends on the reviewed M04A registry and migration. Branch from the reviewed base. Use [the ATS evidence](04-ats-evidence.md), [employer census](04-employer-census-2026-12-03.md) and [ADR 0006](../decisions/0006-employer-board-identity.md). Keep Lever and Greenhouse independently reviewable as B1 and B2. Ship the higher-value authorized vendor first.

M04B1 is merged at `954ec4f`. The current Lever activation proposal is [M04E live lookup](04e-lever-live-lookup.md). Use the [source adoption review](04-source-adoption-review-2026-12-04.md) to decide whether to pursue B2.

## B1. Lever

Veo is the initial target. Inpay provides a second global tenant with smaller yield. SEB is a real EU endpoint example and an optional test or future pilot. Verify its current Danish engineering yield before recurring collection. Use the documented public list on the selected instance with ungrouped JSON and no city, department or commitment filter. Prefer conservative page sizes and cap requests, rows, time and decoded payload size. Schedule per actual API host, sharing any provider-wide cap across instances if the provider documents one. Validate forward progress, stable IDs and links within each verified instance. Keep the public posting ID separate from any requisition or display name. Roll out positive-only while list ordering and full-scope bounds are unresolved.

## B2. Greenhouse

Pilot Airtame and spektr if their access reviews clear and the small combined yield justifies the adapter. Verify the spektr EU hosted URL against the public API namespace before any matching. A historical Too Good To Go Greenhouse link is migration evidence, while the employer currently links Ashby. Validate the board token, count, post ID, default metadata fields and link forms for the current board. Use the list without `content=true`. `updated_at` is source update time. Carry publication only when the actual response field contract supports it. A position with missing work mode can still carry verified workplace evidence. Keep custom URLs opaque unless a reviewed route proves post-level identity. B2 may wait while M04C or M06A advances.

## Acceptance

- Prove keyless documented GET shape on the verified host, no redirects outside the allowed profile, and zero requests to disabled boards. Use stable namespace/ID evidence under the M04A registry even for identical Lever site strings in global and EU. Preserve job/apply links, UTC precision, unknown dates, alternate locations, optional workplace mode and independent candidate eligibility. Discard descriptions and personal fields.
- Fixture cases include 429, 404/410, bad JSON, invalid links, wrong tenant/region, response size cap, conflicting modes, duplicate IDs, numeric Greenhouse post vs internal/requisition IDs, multiple posts per job, distinct regional Lever posts, repeated page, early or capped termination and interruption. Parse supported rows without introducing unsafe merges. Public board outages and unlisting can't close a vacancy.
- Test typed verified ATS links, malformed and opaque tracking/link variants, supplied claim mismatch, cross-region claim, unsupported upstream format, replay in both orders, and M03 rejections/alias and purge regressions. Use no Freehire Greenhouse decoder without a privately verified exact mirror distinguishing post ID from internal ID. Report how many raw claims were eligible and how many links were applied. A regionless Lever claim remains inspection evidence without independent corroboration.
- Use M04A's bounded smoke protocol. For a live approved board, capture aggregate field availability, cases where workplace and remote eligibility differ, paging notes and first-pass relevant yield. Limit Lever to the agreed page/request budget, typically one page and one terminal check where appropriate, and Greenhouse to one list call. A bounded partial run may supply positive facts. Keep negatives off on every new board by default. A future explicit Greenhouse completeness certification should include correct `meta.total`, distinct usable IDs, whole unfiltered response, counted nonjob rows, quarantine against prior baseline and an omission fixture. A later Lever certification also needs verified stable traversal under mutations or a supported atomic export.
- Run the development checks against disposable PostgreSQL and synthetic HTTP. Hand back vendor and board evidence, allowed fields and retention, tested policy, output counts, accepted and unknown overlap, partial/failure behavior, exact commands and review decisions.

## Non-goals

Production activation based on reachability alone, application submissions, full-text acquisition, every supported ATS, aggressive refreshes, new negative availability evidence, approximate matching, tracking or public deployment.
