# Product

RoleRadar helps one person find roles worth applying for and check which sources consistently uncover them. Prioritize a useful, current feed over a large catalog. Use measured gaps to decide which sources and intelligence features to add.

## The job search

- Prioritize full-time software and backend engineering, applied AI including generative AI, machine learning engineering, and data engineering.
- Look for early-career opportunities without relying on titles such as Junior. Required and preferred experience can differ. A missing experience requirement is unknown. Seniority and experience estimates will support ranking before they support exclusions.
- Include Danish and English postings. Keep the original display title and location, and support search in both languages.
- Include Copenhagen and nearby municipalities in the first local feed. Define the boundary with an editable municipality list. Set the initial nearby entries when building the feed and reviewing actual workplace locations. Broader provider filters can gather candidates. Use workplace evidence to decide local inclusion and keep unresolved locations inspectable.
- Include fully remote openings where a person residing in Denmark can work. Keep ambiguous cases inspectable and mark the evidence. Hybrid roles belong in the local feed when the workplace fits. A verified workplace can remain useful when work mode is unknown, with an explicit label.

## What the user can do

The owner browses a discovery dashboard with local, remote, and combined views, explicit eligibility and freshness labels, evidence-based filters, and deterministic relevance ranking. A vacancy in both local and remote views appears once in the combined feed. The responsive workspace keeps desktop list and detail independent, requires explicit phone selection, and offers optional Focus only over the current loaded page. Personal review actions (save, dismiss, restore, undo) track decisions on retained vacancies and collect them in Saved. Bounded live lookup and search supplement the retained catalog with transient, memory-only results. Source health and operational metrics are visible in the Operations destination.

The owner maintains a private career profile of owner-authored facts and prepares an application from a retained role: select supporting evidence, tailor a CV and cover letter, and download them locally. Recording a submission happens only on explicit confirmation after applying on the employer site; status then follows an append-only UTC history (applied, interview, offer, rejected, withdrawn) with explicit correction among submitted statuses. Private notes and date-only reminders stay editable, submitted documents freeze as independent snapshots that survive later profile edits and source loss, and no application or profile text appears in logs, URLs, caches, browser storage, or telemetry ([ADR 0010](decisions/0010-application-tracking-and-private-documents.md)).

Future slices (see [Roadmap](ROADMAP.md)): interviews/deadlines analytics, outcomes reporting, skill-gap analysis, and market trends.

## Public code and private data

Publish source code, documentation, tests, synthetic fixtures, and example configuration in the public repository. Keep the single-user job search instance private, including live vacancy data, credentials, the owner's profile and CV, application history, and any logs or backups that contain this data.

Plan a public portfolio demo with synthetic vacancies, profile data, and application records. Run it independently of the private instance. Revisit authentication, data isolation, and provider terms before adding users or sharing live listings.

## Open operational decisions

| Decision | Current state | When the answer matters |
| --- | --- | --- |
| Background operation | Owner-controlled launchd scheduler (M09A.2, merged); activation and seven-day evaluation remain explicit owner gates. | If missed runs while the Mac sleeps make the feed stale, review the measured freshness window. Hosting and recurring cost need a separate decision. |
| Profile privacy | Ranking profile stays local and git-ignored. CV and application history stay local. | Before any hosted inference or external profile storage. |
