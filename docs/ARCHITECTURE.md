# Architecture

RoleRadar runs as one Python application and one PostgreSQL database. The ingestion CLI writes job data. A local FastAPI service reads the same database. Both entry points use the same domain types and application services. [ADR 0001](decisions/0001-local-modular-monolith.md) records the stack decision.

```mermaid
flowchart LR
    CLI[Ingestion CLI] --> Runner[Ingestion service]
    Runner --> Provider[Provider adapters]
    Provider --> Sources[HTTP APIs, feeds, MCP, ATS]
    Runner --> Catalog[Vacancy catalog]
    Catalog --> DB[(PostgreSQL)]
    API[Read API] --> Catalog
    Inspector[API client or future dashboard] --> API
```

## Module ownership

| Module | Owns |
| --- | --- |
| Providers | External requests and protocol sessions, response validation, mapping into observations, and provider-specific URLs, pagination, and rate constraints. |
| Ingestion | Runs, budgets, retry policy, failure reporting, and the order in which pages are committed. |
| Vacancy catalog | Shared normalization rules, occurrence identity, canonical vacancy membership, field provenance, lifecycle evidence, and read projections. |
| Persistence | PostgreSQL mapping, migrations, constraints, and transaction boundaries. Catalog writes use one path. |
| Entry points | Local CLI and HTTP schemas, configuration and dependency wiring. Future scheduling invokes the CLI. |

Keep modules in one package. An adapter receives a configured source and fetches one page at a time. The ingestion service owns paging and hands each validated page to the catalog. Keep HTTP, MCP, Pydantic response models, and database entities on their respective sides of the contract.

```python
# Contract sketch for milestone 01. The names are illustrative.
report = ingest(source_key="freehire", scope=copenhagen_sample, max_pages=2)
jobs = list_jobs(source_key="freehire", limit=20)


class Provider(Protocol):
    def fetch_page(self, scope: SearchScope, position: PagePosition | None) -> ObservationPage: ...
```

An `ObservationPage` contains observations, a continuation position, and counts for rejected rows. The runner passes the position through as supplied by the adapter. A provider can report retryable transport, throttling, permanent request, or invalid response failures. Keep source policy and fetch scope in configuration. Add snapshot coverage declarations and durable incrementality when a source can prove their semantics. A pagination position for a changing search is scoped to one run.

An observation carries a provider-issued listing ID, source attribution and links, observed title, employer label, and available source claims. Claims can include location, language, employment type, work mode, geographic restrictions, publication, deadline, and expiry. Apply shared normalization and validation before writing the catalog. Preserve useful original values and leave fields unknown when the evidence is absent or ambiguous.

## Vacancy and occurrence identity

| Record | Purpose |
| --- | --- |
| Canonical vacancy | Stable internal identity used by searches, saved jobs, and application tracking. Several occurrences can point to it. |
| Source occurrence | Listing in one provider namespace. It stores that provider's claims, links, first and last observations, and later its verification state. |
| Ingestion run | A source and query scope, start and finish times, limits, outcome, counters, and a safe failure summary. |
| Employer and board registry | Later, verified employer key and aliases plus one or more board identities and dated evidence. A display-name match alone cannot establish identity. |

Use the provider's listing identifier within its dataset or board namespace. Query filters, cursors, employer display names, and redirects do not belong in the uniqueness key. Store immutable first observation time and update last observation with the latest successful observation. Keep publication and explicit verification separate. Use UTC for instants. Preserve date-only precision when the source provides a date without a time.

M01 creates a canonical vacancy for each new occurrence and updates existing occurrences on replay. **M02C adds deterministic cross-source matching**, now superseded by the M03A planner below. **M03A (ADR 0004) replaces first-hit matching with one shared partition planner** (`roleradar/catalog/planner.py`) used by ingest, `reconcile-matches`, the `matches` correction commands and purge: an automatic link happens only on strong posting-level evidence — an upstream authoritative board identity, a typed allowlisted ATS posting URL (`[[matching.ats_posting_rules]]`, e.g. Ashby `jobs.ashbyhq.com/<tenant>/<uuid>`), or an identical canonical employer listing URL that carries posting-level identity evidence (ADR 0003: configured `matching.canonical_url_patterns`, host not provider-owned; generic careers pages and shared application landing pages never merge). Occurrences asserting incompatible posting keys are excluded; durable `match_rejections` block re-application including through transitive bridges, and any component still connecting a rejected pair abstains into individual unresolved occurrences. No title-only, fuzzy, embedding, or LLM matching; distinct requisitions stay separate. Groups are materialized with stable handles: merges keep the earliest-created handle, absorbed IDs stay resolvable via `vacancy_aliases`, splits keep the anchor's handle and restore eligible absorbed handles, and emptied groups leave content-free handles (nullable title, explicit unavailable result via the API). Evidence is typed and minimal in `match_edges` with explicit endpoints on both sides; the M02 snapshot-based reversal is retired. Sources with `auto_match = false` (Himalayas) never join automatic matching. [ADR 0002](decisions/0002-vacancy-identity-and-evidence.md), [ADR 0003](decisions/0003-posting-level-url-identity.md), [ADR 0004](decisions/0004-reconcilable-identity-and-removal.md).

Canonical vacancy fields resolve per field from the occurrence with the best **authority tier** (config `authority_tier`; employer ATS boards are 0, aggregators 1), ties broken by most recent observation — never last-write-wins. Every occurrence keeps its own claims, links, and timestamps, so attribution and conflicting evidence stay visible. Read APIs page over unique vacancy ids before limit/offset and eager-load occurrences (selectinload).

## Writes, errors, and lifecycle

A page commits as a unit. The transaction creates or updates occurrences and their canonical membership and records the committed page counters. Network calls and retry waits stay outside write transactions. If a later fetch fails, earlier committed pages remain usable. A new run can replay them without duplicating vacancies. A failed page write leaves its vacancy changes and counters uncommitted. A hard interruption can leave an interrupted run to reconcile on the next lock acquisition.

M01 runs sources sequentially. A session-scoped PostgreSQL advisory lock on a dedicated connection guards an ingestion invocation and releases when that connection closes. Database uniqueness also protects the occurrence invariant. Read-only API calls continue while ingestion runs.

Track what the source proved. A search result is a listing observation. Failed calls, limited pages, arbitrary filters, and rolling windows give no basis for marking an occurrence missing. A complete authoritative board can support a missing observation and recheck. An explicit status response can verify availability for that occurrence. Only evidence about the underlying vacancy can confirm canonical closure. Provider expiry can suppress provider content from active views without asserting canonical closure.

### M03 design (M03A implemented on `feat/m03a-identity-and-erasure`)

M03A implements deterministic partitioning of supported posting-level evidence: a single catalog planner (`roleradar/catalog/planner.py`) serves ingestion, reconciliation, correction, and removal under the writer lock. Durable rejections are checked across candidate groups, including transitive paths. Stable vacancy handles resolve through surviving anchors (`vacancy_aliases`) and retain a content-free unresolved state where appropriate; `first_discovered_at` and per-field `field_provenance` are projected separately from handle creation. Source removal recomputes membership, field provenance and first discovery from lawful evidence and keeps only allowlisted operational audit data (`occurrence_removals`: source, time, reason, counts). [ADR 0004](decisions/0004-reconcilable-identity-and-removal.md).

Availability is projected from independent observations, status checks, complete-board coverage, and applicable expiry. Normal discovery requires a usable listing. Inspection retains permitted evidence for stale and suppressed listings. Explicit provider listing closure and authoritative vacancy closure have different evidence requirements. The single database writer lock covers every catalog mutation, and the request ledger can enforce shared provider/host limits alongside per-source limits. [ADR 0005](decisions/0005-availability-evidence.md), [M03 brief](milestones/03-identity-and-lifecycle.md).

**M03B (availability and discovery, ADR 0005)** keeps compact typed LATEST facts per occurrence — direct listing status with separate local receipt / provider response / effective evidence time, attempt health, validated complete-board omission and unlisting facts with their proving run — plus a trusted `board_coverage` baseline per complete-board source, typed `vacancy_closure_facts` for explicit underlying-vacancy closure (synthetic evidence only in M03), and a durable `source_policies` store so retention survives configuration changes. `roleradar/catalog/availability.py` derives the per-occurrence and canonical per-vacancy state at read time from one clock: listing-level closed/expired/missing/unlisted/stale never confirm canonical closure; board omission suppresses mirror-only discovery; a fresh authoritative closure with a conflicting fresh active occurrence projects recheck. Ashby snapshot negatives are accepted only from a validated whole-board response of the registered tenant (unique usable IDs, zero unaccounted rows, committed page); empty-for-a-populated-board, >50% shrink, schema drift and wrong-tenant snapshots are quarantined with counts visible and apply nothing. Jobicy batch status (≤100 known positive numeric IDs, exact ID set, response time inside the freshness budget) runs INSIDE the source's own eligible pass — same lock, cadence, retry budget and shared request groups, never a parallel poller — with oldest-attempt-first selection so capped budgets cannot starve IDs. Shared `[[request_groups]]` charge every recorded attempt to the group window in addition to the source scope (migration `0005` backfills pre-upgrade rows by host). The read API applies the visible/qualifying projection BEFORE filtering, counting, distinct-ID pagination and source filtering, using one clock and one REPEATABLE READ snapshot per response; `GET /jobs?availability=inspect` is an explicit inspection mode independent of the geographic view, returning reason and evidence time for hidden or uncertain entries. The dashboard shows a small availability label per row and an inspection toggle.

## Location, eligibility, and ranking

Represent work mode and eligibility independently. Work mode can be remote, hybrid, onsite, or unknown. Denmark eligibility can be eligible, ineligible, or unknown, with source evidence and the basis used to decide. Keep countries, regions, and time-zone restrictions separately when available. Resolve conflicting requirements conservatively. A provider's Denmark filter is a discovery signal.

**M02C adds a deterministic geographic eligibility classifier** (`roleradar/catalog/geo.py`, corrected in M02D): it reads only explicit, provider-stated restrictions kept as structured claims on occurrences (`candidate_locations`, e.g. Himalayas `locationRestrictions`, Jobicy `jobGeo`, Remotive `candidate_required_location`, Remote OK/WWR region-country-state; and `timezone_restrictions`, e.g. Himalayas UTC offsets). It never infers candidate ineligibility from an employer's office address, workplace location text stays separate, and contradictory evidence about the same restriction kind resolves to `unknown`. Alternatives within one restriction are OR; separate mandatory restriction kinds (locations vs timezones) are AND, so a broad location restriction combined with a restrictive mandatory timezone is ineligible. The mere presence of the word Denmark is not proof Denmark is permitted ("Worldwide except Denmark" / "Denmark not supported" are exclusions), and unrecognized alternatives never silently become confirmed exclusions — unknown beats unsupported. Where explicit evidence establishes a remote vacancy cannot be performed from Denmark, the normal remote view excludes it (still inspectable in the all view and via the `eligibility` filter); the classifier's evidence is stored on the vacancy and exposed by the API. Geographic eligibility is not employment authorization.

The local feed applies the configured municipality list to normalized workplace evidence. Keep that list independent of acquisition filters, which can return a wider set of candidates. [Product scope](PRODUCT.md#the-job-search).

Build an explainable baseline before model inference. Match role, seniority and experience claims, eligibility, and required versus preferred skills. Later, compare lexical search and ranking with a local model on the same held-out examples. Cache enrichment by vacancy content revision, model, and prompt or schema version. Deduplicate first and send only data permitted by the source and user. Store derived claims with evidence and their version.

## Operation

Log run and source identifiers, elapsed time, retries, counts, and sanitized failures. Keep the application and database on loopback. Treat provider links and content as untrusted. Keep browser-facing descriptions as plain text initially. Fetch only configured, reviewed provider API origins, and validate pagination and redirect targets before following them. Use source-specific display, retention, and outbound link rules at ingestion and reading boundaries.

**M02D operational ingestion** (WS-7) keeps the same single-process shape — no queue, no workers, no paid services:

- `roleradar ingest --all` runs every enabled source once under one lock (one run record per source); `roleradar schedule --tick-seconds N` repeats that pass in-process and shuts down cleanly on SIGINT/SIGTERM. A launchd/cron unit invoking `ingest --all` hourly is the documented alternative. Disabled and lookup-only sources are skipped with zero requests.
- Limits are enforced per SOURCE, never per scope, and across separate invocations: every request is recorded in the persistent `provider_requests` ledger, which paces the minimum interval and enforces a rolling window cap (`max_requests_in_window` / `request_window_seconds`) from the wall clock, so e.g. Jobicy's one automated pass per hour and Remotive's ~4 requests/day hold across runs. The in-memory pacing gate still bounds each run by its budget.
- Scope rotation is deterministic and observable: with `--scope next` (the `--all`/schedule default) each source runs its least-recently-run named scope (never-run scopes first, ties by name), recorded on the run record. Rotation never creates extra provider passes — the source-level run cadence still gates how often the source runs at all.
- Missed runs never backlog: eligibility derives from the latest run's start time only, so a Mac that slept through several cadence windows runs each source at most once on wake.
- Source health is queryable at `GET /sources` and `GET /sources/{key}` (state, cadence, last attempted run vs last success, freshness, last serviced scope, counts, next eligible run, sanitized failures, retention state) and shown in the dashboard.
- Retention enforcement (`roleradar/catalog/retention.py`, `roleradar retention`) applies the per-source rules from the register: a source with `retention.remove_expired` (Himalayas — its terms require removal of expired listings) has stored occurrences deleted once their provider-stated expiry elapses, at the end of every run, on schedule passes, and via the CLI. Removal is provider-content removal, never canonical closure: when an occurrence leaves a multi-source vacancy, the other occurrences are preserved, canonical fields/provenance/eligibility are recomputed, and the vacancy survives; when no occurrence remains, the handle stays as a content-free vacancy. **M03A:** the purge deletes match evidence referencing the removed endpoint on either side, scrubs URL-shaped rejection endpoints, rebuilds groups via the shared planner in the same transaction, writes only the allowlisted `occurrence_removals` audit (source, time, reason, counts — the M02D content-bearing snapshot audit was scrubbed by migration `0004`), and approved expiry is also enforced as a read-time visibility constraint so delayed cleanup cannot show expired restricted content. Unattended acquisition stays enabled only for sources whose retention requirements are satisfied.
- The seven-day operational evaluation (`roleradar schedule` + `roleradar eval-report`) runs alongside later milestones and never gates them; see DEVELOPMENT.md for the recipe.

Manual CLI and the local loop remain supported. Use observed run gaps and freshness to decide whether an OS schedule is worthwhile. Attributing a gap to Mac sleep requires corroborating evidence. Add a job queue or separate services only if observed workload and failure isolation call for them.
