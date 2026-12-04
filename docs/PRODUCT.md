# Product

RoleRadar helps one person find roles worth applying for and check which sources consistently uncover them. Prioritize a useful, current feed over a large catalog. Use measured gaps to decide which sources and intelligence features to add.

## The job search

- Prioritize full-time software and backend engineering, applied AI including generative AI, machine learning engineering, and data engineering.
- Look for early-career opportunities without relying on titles such as Junior. Required and preferred experience can differ. A missing experience requirement is unknown. Seniority and experience estimates will support ranking before they support exclusions.
- Include Danish and English postings. Keep the original display title and location, and support search in both languages.
- Include Copenhagen and nearby municipalities in the first local feed. Define the boundary with an editable municipality list. Set the initial nearby entries when building the feed and reviewing actual workplace locations. Broader provider filters can gather candidates. Use workplace evidence to decide local inclusion and keep unresolved locations inspectable.
- Include fully remote openings where a person residing in Denmark can work. Keep ambiguous cases inspectable and mark the evidence. Hybrid roles belong in the local feed when the workplace fits. A verified workplace can remain useful when work mode is unknown, with an explicit label.

## What the user can do

The first milestone lets the owner fetch a small current sample, read source and job metadata, and open the provider's listing. The job discovery milestone adds local, remote, and combined views with explicit eligibility and freshness. A vacancy in both views appears once in the combined feed.

Later, the owner can save and dismiss vacancies, track applications, and compare the requirements with an editable experience profile. Ranking explains both the matches and the evidence gaps. Source performance and market summaries show their date range, coverage, and denominators.

## Public code and private data

Publish source code, documentation, tests, synthetic fixtures, and example configuration in the public repository. Keep the single-user job search instance private, including live vacancy data, credentials, the owner's profile and CV, application history, and any logs or backups that contain this data.

Plan a public portfolio demo with synthetic vacancies, profile data, and application records. Run it independently of the private instance. Revisit authentication, data isolation, and provider terms before adding users or sharing live listings.

## Open operational decisions

| Decision | Working assumption | When the answer matters |
| --- | --- | --- |
| Background operation | Run on the user's Mac when it is awake. Start with explicit runs. | If missed runs while the Mac sleeps make the feed stale, review the measured freshness window and resume one eligible pass per source after wake. Hosting and recurring cost need a separate decision. |
| Profile privacy | Keep the CV and application history local. Use an edited, structured profile first. | Before any hosted inference or external profile storage. |
