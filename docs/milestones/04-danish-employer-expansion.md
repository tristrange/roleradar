# M04. Danish employer acquisition

Planning brief based on merged M03C `03f6839`. Codex owns this architecture and review. Mistral implements each accepted batch. Optimize for actionable full-time software, backend, AI/ML and data engineering vacancies in Copenhagen and nearby configured municipalities, plus fully remote roles explicitly available from Denmark. Track experience suitability separately. Keep the existing private local app and public code/synthetic fixtures boundary.

## Recommended sequence

| Batch | Decision and exit evidence |
| --- | --- |
| [M04A registry and Ashby](04a-employer-registry-and-ashby.md) | Introduce explicit board bindings without identity or lifecycle regressions. Stage Too Good To Go and Corti for approved metadata collection. Light has no current local engineering hit in the bounded probe, so use it as an optional technical case. Probe and rights are distinct; existing Teton and Pandektes stay enabled through compatibility verification. |
| [M04B Lever and Greenhouse](04b-lever-and-greenhouse.md) | Start with Lever (Veo then Inpay; SEB proves a real EU endpoint and is lower yield on the sample). Greenhouse has simple board validation and Airtame/spektr as candidates, with much smaller observed yield and less work-mode data. Review and land these separately. |
| [M04C selected Danish path](04c-selected-danish-source-and-scheduling.md) | Investigate authorized Teamtailor RSS first (Flatpay, Lunar, Twoday Denmark). Follow with Netcompany via SmartRecruiters or Aeven via Talentech where access and relevant yield justify the work. Address measured shared-host wait and lock behavior as coverage grows. |
| [M04D evaluate and transition](04d-coverage-and-relevance-handoff.md) | Verify local discovery for confirmed workplaces with unknown mode. Measure reviewed incremental yield and overlap. Begin M06A when the collected shortlist is useful for ranking and provides a fair recency comparison. Greenhouse, further enterprise integrations and the seven-day operational trial can proceed independently. |

The [employer census](04-employer-census-2026-12-03.md) covers 62 employers. The [ATS evidence](04-ats-evidence.md) distinguishes official APIs and feeds, region, field availability, data limitations and permissions. Enable a small number of boards at a time. Twenty to thirty useful boards would be welcome when supported; the evidence for each board governs adoption. Where authorization is open, a disabled registry entry and working synthetic adapter can be independently reviewed. A public response supports technical verification. Record the intended recurring use and approved retained fields, retention duration, link/attribution, request budget and removal rules before onboarding. Prefer a short local metadata retention policy supported by that source, and keep historical retention or descriptions gated separately. Partner feed setup and direct employer permission are options for genuinely valuable gaps.

## Review of M03

Read the [release summary](03-release-summary-2026-12-03.md) and [M03A](03a-identity-and-erasure-report-2026-12-03.md), [M03B](03b-availability-and-discovery-report-2026-12-03.md) and [M03C](03c-operational-closeout-report-2026-12-03.md) completion reports. The shared partition planner, durable rejections, stable aliases, typed availability and removal, request ledger and failure isolation provide a sound basis for adding a small number of sources. The M03 “zero false merges” evaluation covers a labelled synthetic set and one real identified match. It offers limited evidence about unseen employer and aggregator representations.

| Priority | Observed risk at `03f6839` | M04 response |
| --- | --- | --- |
| Before onboarding | Planner derives board scope from source prefixes and accepts untyped `tenant:id` claims for three ATS vendors. Typed URL parsing also reconstructs the source name and has no regional dimension. Generic ATS URL patterns can run independently. [Planner](../../roleradar/catalog/planner.py), [matching config](../../roleradar/config.py) | Explicit mappings under [ADR 0006](../decisions/0006-employer-board-identity.md). Preview old/new partitions, keep verified Ashby mapping, leave unsupported new claims unresolved. |
| Before adopting negatives | Full trust derives from a validated Ashby board. Tier-0 board omission/unlisting can suppress an otherwise fresh mirror. Archive or stale responses can look superficially valid on other vendors. [Lifecycle](../../roleradar/catalog/lifecycle.py), [availability](../../roleradar/catalog/availability.py) | New boards positive-only. Certify full unfiltered scope, termination, quarantine and publication surface before allowing omission. Preserve authority separation from closure. |
| As boards grow | Current pass sorts enabled sources and holds one session advisory lock through fetching, pacing and retention. Shared pacing costs can compound and run budget is per source. Health and writes can contend; read API takes no writer lock. [Scheduler](../../roleradar/ingestion/scheduler.py), [service](../../roleradar/ingestion/service.py), [ledger](../../roleradar/ingestion/ledger.py) | Protect existing sources and measure delay and lock duration. Use slower cadences and due-source fairness before considering lock partitioning. |
| As catalog grows | Every committed page runs the global planner; materialization queries edges for each unchanged vacancy. The jobs API projects the active retained set before filtering/limit and reprojects serialized page items. [Catalog write](../../roleradar/catalog/service.py), [planner](../../roleradar/catalog/planner.py), [read path](../../roleradar/api/app.py) | Measure actual page commits and API totals as size grows. Batch edge reads if repeated queries materially affect lock hold. Profile the API before changing read semantics. |
| Discovery | `view=local` requires onsite/hybrid plus a substring match on workplace or raw geography. The summary's unresolved bin includes its outside bin. Candidate restrictions and real workplaces are separate concepts. [Read API](../../roleradar/api/app.py) | M04D uses verified workplace evidence and admits unknown mode with a label. Keep eligibility, work mode and municipality evidence separate. |

[ADR 0006](../decisions/0006-employer-board-identity.md) changes the binding contract. ADR 0004 still governs deterministic partitioning, reconciliation, stable handles, durable rejections and end-to-end removal. ADR 0005 still sets the availability and closure authority. Reuse the production read and write paths for release checks.

## Current local baseline

Measured read-only on the existing local PostgreSQL at **2026-12-03 21:05:44 UTC**, using the merged FastAPI app in-process with one frozen observation clock, standard visibility/projection and configured municipality list. Queried totals and paginated distinct actionable and inspection rows. The last of 49 recorded runs started 19:12 UTC. No provider calls, ingestion, scheduler start or catalog mutation were needed. This snapshot covers a short local collection history, with changing upstream times and different source scopes. The M02C 41/964 figure is historical; the current local API total happens to be 41 on a different catalog.

| Metric | Result and basis |
| --- | --- |
| Retained catalog | 1,828 canonical active handles and 1,829 source occurrences. No content-free or alias handles in the retained-row count. |
| Discoverable all | 1,826 / 1,828 canonical vacancies. Two additional provider-closed retained vacancies were inspectable. |
| Copenhagen-area | Current `view=local` 41 / 1,826. Independent exact configured-area *token* screen on workplace text found 41 non-remote workplace candidates, including 2 unknown mode. The definitions share 39 groups. Each adds two groups excluded by the other. The token screen is provisional until geographic review. |
| Denmark-eligible remote | 245 / 1,826 explicitly eligible. Current remote view 463 including 218 with unknown Denmark eligibility. Another 152 remote vacancies were explicitly ineligible. |
| Unknown or unresolved | 218 remote eligibility unknowns and 63 non-remote/unknown-mode rows with blank workplace text. Ambiguous/outside workplace text needs review and sits outside the blank count. Across all retained jobs, 1,158 had unknown work mode. The current summary's outside and unresolved bins overlap and are unsuitable for summation. |
| Engineering screen | 276 / 1,826 actionable title candidates across all geography. Of these, 13 local workplace-token candidates and 39 explicitly Denmark-eligible remote candidates, or 52 in target geography. |
| Full-time and early-career evidence | 16 / 52 have an explicit full-time type marker, 35 / 52 have blank type, 1 / 52 has another retained type label. 22 / 52 lack a recognizably senior title marker and are worth an experience review. 0 / 52 have an explicit junior/graduate style title marker in this screen. The current catalog lacks normalized years/experience evidence and an early-career suitability count remains unverified. |
| Cross-source overlap | 1 / 1,828 retained canonical groups, also 1 / 1,826 actionable groups, with two occurrences (Freehire and Teton). Confirmed group count captures only supported links. Recall against unlinked mirrors is unknown. |

**Screen.** Case-insensitive title and employment-type markers for explicit software engineer/developer roles, backend, frontend, full-stack, mobile, embedded/firmware, AI/ML, data/platform engineering and SRE/DevOps. Require a role-like token and exclude explicit internships, students, part-time and freelance markers. Seniority markers include senior, staff, principal, lead, head, manager, chief and architect. English and selected Danish tokens were used. Workplace screen uses bounded city-name tokens only and accepts unknown mode except remote. Explicit remote-Denmark measure uses the canonical eligibility projection, with no inference from workplace. Use this screen as a comparator, with separate human labels before acting on small differences.

**Sample review.** Inspected redacted role/mode/type indicators for all 13 local title candidates and every fourth remote title candidate in API order (10 of 39). Nine of 13 local and one of 10 remote sampled candidates had full-time markers. Three local and six remote sampled candidates had senior title markers. No sampled candidate carried an explicit early-career marker. Geography and experience were not independently verified from the redacted records. Also reviewed representative official role materials across Teton, Corti, Veo, Inpay, Flatpay, Lunar, Twoday, Netcompany, Airtame and 3Shape during the census. Examples separate backend/model development from business roles, experienced hands-on AI from junior evidence, QA/open applications from core jobs, and a technical graduate program from a confirmed full-time vacancy. These targeted examples are neither a random sample nor a validation of all 276 screened local-catalog titles. M04D specifies the stratified private review of raw evidence and work-mode/geography abstentions. [Employer evidence and denominators](04-employer-census-2026-12-03.md)

### Yield by existing source

All columns count actionable canonical groups on the same baseline. The last column is a provisional single-source count among the 52 target-geography title candidates. It avoids double-counting the known Teton/Freehire group and does not model field, partition or availability changes after source removal. For example, an authoritative board can improve location on an existing group. M04D defines the actual counterfactual.

| Source | Actionable groups represented | Area core candidates | Eligible remote core candidates | Target core represented only here |
| --- | ---: | ---: | ---: | ---: |
| Teton | 39 | 8 | 0 | 7 |
| Pandektes | 7 | 1 | 0 | 1 |
| Freehire | 84 | 5 | 0 | 4 |
| Himalayas | 49 | 0 | 5 | 5 |
| Remotive | 16 | 0 | 3 | 3 |
| We Work Remotely | 218 | 0 | 31 | 31 |
| Remote OK | 132 | 0 | 0 | 0 |
| Jobicy | 51 | 0 | 0 | 0 |
| Arbeitnow | 1,231 | 0 | 0 | 0 |

Arbeitnow represents 67% of this actionable catalog and contributes zero target-geography core candidates under the screen in this window. Determine whether this is scope or metadata before changing it. Keep the remote sources valued for distinct relevant hits. Raw retained Freehire claims included 7 Ashby board-prefixed UUID-shaped IDs and 26 Greenhouse board-prefixed numeric IDs. Numeric shape verifies neither post vs internal ID nor the board; no Lever claims were present in this local sample. Preserve the observed Ashby pair and leave new mappings evidence-gated. [M02C identity evidence](02c-broad-source-expansion-report-2026-12-03.md), [Freehire API](https://freehire.me/docs/api)

## Sequential scheduling at board scale

Ashby publishes a public posting interface with no numeric public GET quota in the reviewed docs. RoleRadar imposes 60 seconds between requests in the shared Ashby group, independently of per-source run intervals. Don't lower it to meet a board target. Keep the 90-second per-source budget inclusive of wait and retry. A fresh source can consume most of that budget waiting for the group, leaving little for retry/network timeout. Provider throttling or group budget can defer verification. Preserve Jobicy's shared and hourly constraints, all cross-invocation request accounting and applicable source policies. [Ashby API](https://developers.ashbyhq.com/docs/public-job-posting-api), [request settings](../../config.example.toml)

For `N` all-due one-request Ashby boards that finish faster than the gap, the last request starts at least `(N − 1) × 60 s` after the first. Network and page writes before that last request partly overlap the required spacing. The following is arithmetic, excluding other providers, retries and final writes. The pass-wide lock currently covers the elapsed time. Across all providers, if 30 source runs each use the full 90 seconds, the nominal source-budget sum is 45 minutes before pass overhead. Treat this as a stress envelope, not a shutdown or timing guarantee.

| Due Ashby boards | Earliest last request start after first |
| ---: | ---: |
| 2 | 1 minute |
| 5 | 4 minutes |
| 10 | 9 minutes |
| 20 | 19 minutes |
| 30 | 29 minutes |

Begin at 12–24 hours for approved additional employer boards, with a freshness policy reviewed against that interval and loss of a scheduled pass. Compare source value on refresh rather than repeatedly polling small boards. A cadence minimum is not a promise of service. Slower intervals reduce request volume but can still align on first start or after a long sleep. Measure due lag, first/last positions, blocked operator write time, and actual lock hold. If normal passes hold the lock over five minutes or another source repeatedly misses its reasonable service window, defer group-blocked sources to a later tick and select the oldest due runnable source with a deterministic tie-break. Recheck under the lock using the persistent ledger, leaving no catch-up backlog. Preserve pass-wide retention even when a group is blocked and verify cleanup if a tick stops partway. [M04C acceptance](04c-selected-danish-source-and-scheduling.md#scheduling-and-performance-acceptance)

On this Mac the launchd wrapper exists, but no scheduler process, loaded matching job or rendered LaunchAgent was observed, and no live install/start has been verified. No continuous collection is assumed. The independent seven-day measurement can resume when owner-authorized and should report actual times, coverage/downtime and known causes only. Sleeping or offline time yields no observations, so the feed freshness policy and manual refresh should make gaps evident. [M03 release summary](03-release-summary-2026-12-03.md), [operational recipe](../DEVELOPMENT.md#seven-day-operational-evaluation-m02d-non-blocking-scheduler-via-launchd-in-m03c)

### Initial performance evidence

On the existing 1,829-occurrence catalog, in-process FastAPI requests with PostgreSQL read-only gave warmed median 68 ms for local jobs, 72 ms for all jobs and 62 ms for summary (20-row job pages; five warm observations each). Read-only partition planning gave 26 ms. This captures response building but no browser or server-network path.

The following experiment used the merged schema in a disposable local PostgreSQL 17 container with synthetic eligible-for-discovery singleton groups, every tenth workplace in Copenhagen. A timed insert held the real advisory lock, ran `apply_page` with one new occurrence and committed. API calls included projection, counts and serialization. Asserted row totals, successful commit and 20 returned rows. Five warm repetitions after one warm-up, interleaved by operation, shown as median and range in milliseconds.

| Seed occurrences / source keys | Read-only plan | One-row page including commit and lock | Edge reads in final insert | Local / all jobs |
| --- | --- | --- | ---: | --- |
| 2,000 / 2 | 16 (15–16) | 507 (504–532) | 2,006 | 57 (56–58) / 71 (52–72) |
| 5,000 / 20 | 43 (41–59) | 1,259 (1,247–1,281) | 5,006 | 152 (137–167) / 148 (128–160) |
| 10,000 / 30 | 101 (83–106) | 2,519 (2,499–2,555) | 10,006 | 310 (295–322) / 299 (278–323) |

One per-vacancy edge query in materialization accounts for nearly all measured query calls, separate from read-only planning's two queries. This is a credible optimization target when scaling, with evidence of a write-path cost now. It does not measure CPU/DB share, concurrent reads, large pages, complex groups or full-pass latency. Repeat with representative pages and mixed data before optimizing. Shared pacing is a separate, predictable lock cost at scale. Keep availability, filtering, counts and pagination semantics when improving reads. [Planner materialization](../../roleradar/catalog/planner.py), [M04C acceptance](04c-selected-danish-source-and-scheduling.md#scheduling-and-performance-acceptance)

## First handoff

Mistral can begin independently from [M04A](04a-employer-registry-and-ashby.md) on a focused branch from the reviewed planning base. Confirm clean and populated migration, deterministic matching, source deactivation and erasure with synthetic fixtures first. Submit the dated completion report with reviewed source policies and only the permitted live evidence. Escalate scope, source rights, recurring cost, or durable data contract decisions to the owner. The owner authorizes publication, deployment and merge. M04 excludes scraping, LinkedIn, hosted infrastructure, new description retention and advanced ML.
